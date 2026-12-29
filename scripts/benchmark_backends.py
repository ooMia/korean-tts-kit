"""Run stub-only synthesis through mock and/or a private loopback HTTP vendor."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
import csv
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import math
from pathlib import Path
from queue import Empty, Queue
import re
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
import wave
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from controller.app import ControllerHandler, commercial_only, make_server
from engines.registry import EngineRegistry
from engines.base import EngineError, SynthesisRequest
from engines.http_vendor import HttpVendorEngine
from engines.mock import MockEngine
from engines.vendor_stub import local_vendor
from recorder.scripts.quality_gate_cli import analyze_wav

DEFAULT_SENTENCES = ROOT / "pipeline/scripts/eval_sentences_ko.tsv"


def reference_digest(bundle):
    """Verify the export index and one current WAV. Never extract archive paths."""
    folder = bundle.is_dir()
    with nullcontext() if folder else ZipFile(bundle) as archive:
        def read(name, limit):
            if folder:
                path = bundle / name
                if not path.resolve().is_relative_to(bundle.resolve()) or not path.is_file():
                    raise ValueError
                stream = path.open("rb")
            else:
                if archive.namelist().count(name) != 1:
                    raise ValueError
                stream = archive.open(name)
            with stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                raise ValueError
            return data

        manifest = json.loads(read("voices_manifest.json", 16 << 20))
        items = manifest["items"]
        index = json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
        if manifest["schema_version"] != 1 or sha256(index).hexdigest() != manifest["sha256"]:
            raise ValueError
        ref, = [item for item in items if item["is_current_ref"] is True]
        name = ref["rel_path"]
        if ref["kind"] != "ref" or not re.fullmatch(r"audio/ref-[0-9]+\.wav", name):
            raise ValueError
        data = read(name, 100 << 20)
        digest = sha256(data).hexdigest()
        if digest != ref["sha256"]:
            raise ValueError
        with wave.open(BytesIO(data)) as wav:
            frames = wav.getnframes()
            expected = frames * wav.getnchannels() * wav.getsampwidth()
            if not frames or len(wav.readframes(frames)) != expected:
                raise ValueError
        return digest


def sentences(path):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            key, text = row["prompt_id"], row["text"].strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key) or key in rows or not text:
                raise ValueError
            rows[key] = text
    if not rows:
        raise ValueError
    return rows


BUDGET_MS = 500
PROBE_TIMEOUT = 5


@contextmanager
def controller_probe(engine):
    """Sequential local probes only. No changes to the production HTTP protocol."""
    completed = Queue()

    class ProbeHandler(ControllerHandler):
        def _send(self, status, data, content_type, extra=None):
            ready = perf_counter()
            super()._send(status, data, content_type, extra)
            if self.headers.get("X-Benchmark-Cancel") == "1":
                completed.put((status, ready, perf_counter()))

    with make_server("127.0.0.1", 0, registry=EngineRegistry([engine])) as server:
        server.RequestHandlerClass = ProbeHandler
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield server.server_address, completed
        finally:
            server.shutdown()
            thread.join()


def audio_start(address, body, engine_id, expected):
    """Time the controller response, excluding TCP connect. Only the stub emits this fixed PCM layout."""
    with closing(HTTPConnection(*address, timeout=PROBE_TIMEOUT)) as client:
        client.connect()
        start = perf_counter()
        client.request("POST", "/v1/synthesize", body, {"Content-Type": "application/json"})
        with client.getresponse() as response:
            if response.status != 200 or response.getheader("X-TTS-Engine") != engine_id:
                raise RuntimeError("unexpected controller response")
            first = response.read(1)
            ttfb = perf_counter() - start
            header = first + response.read(43)
            sample = response.read(1)
            pcm = perf_counter() - start
            if header[36:40] != b"data" or not sample or header + sample + response.read() != expected:
                raise RuntimeError("unexpected stub WAV")
    return ttfb * 1000, pcm * 1000


def cancel_latency(address, body, completed):
    """Abort a second POST after sending it. Measure residual work, not GPU preemption."""
    for _ in range(3):
        with closing(HTTPConnection(*address, timeout=PROBE_TIMEOUT)) as client:
            client.request("POST", "/v1/synthesize", body,
                           {"Content-Type": "application/json", "X-Benchmark-Cancel": "1"})
            cancel = perf_counter()
            client.sock.shutdown(socket.SHUT_RDWR)
        try:
            status, ready, end = completed.get(timeout=PROBE_TIMEOUT)
        except Empty as exc:
            raise RuntimeError("cancel probe timeout") from exc
        if status != 200:
            raise RuntimeError("cancel probe rejected")
        if ready >= cancel:
            return (end - cancel) * 1000
        # Already synthesized before the client could cancel. Never count it as zero.
    raise RuntimeError("no in-flight cancel sample")


def percentile(values, p):
    if not values:
        return None
    return round(sorted(values)[math.ceil(len(values) * p) - 1], 3)


def measure(engine, prompts, digest, scratch, *, probe=None):
    results = []
    timings = []
    gates = Counter()
    metrics = {"ttfb": [], "first_pcm": [], "cancel": []}
    for key, text in prompts.items():
        # Both paths get identical tones keyed by reference and text, never raw voice.
        seed = sha256((digest + text).encode()).digest()
        request = SynthesisRequest(text=text, options={
            "frequency": 220 + int.from_bytes(seed[:2], "big") % 660,
        })
        try:
            start = perf_counter()
            audio = engine.synthesize(request)
            elapsed = (perf_counter() - start) * 1000
            scratch.write_bytes(audio)
            quality = analyze_wav(scratch)
        except (EngineError, ValueError, wave.Error, EOFError):
            results.append({"prompt_id": key, "ok": False})
            continue
        transport = {}
        if probe is not None:
            address, completed = probe
            body = json.dumps(dict(engine=engine.engine_id, text=text, options=request.options)).encode()
            ttfb, pcm = audio_start(address, body, engine.engine_id, audio)
            cancel = cancel_latency(address, body, completed)
            for metric, value in (("ttfb", ttfb), ("first_pcm", pcm), ("cancel", cancel)):
                metrics[metric].append(value)
                transport[f"{metric}_ms"] = round(value, 3)
        timings.append(elapsed)
        gates[quality["status"]] += 1
        results.append(dict(prompt_id=key, ok=True, **transport, latency_ms=round(elapsed, 3),
                            sha256=sha256(audio).hexdigest(), sample_rate=quality["sample_rate"],
                            duration_sec=quality["duration_sec"], quality_gate=quality["status"],
                            failed_checks=[check["id"] for check in quality["checks"]
                                           if check["status"] == "fail"]))
    stats = {}
    for metric, values in metrics.items():
        stats[f"{metric}_p50_ms"] = percentile(values, .50)
        stats[f"{metric}_p95_ms"] = percentile(values, .95)
        stats[f"{metric}_over_budget"] = sum(value > BUDGET_MS for value in values)
    return dict(successes=len(timings), total=len(results), success_rate=len(timings) / len(results),
                p50_ms=percentile(timings, .50), p95_ms=percentile(timings, .95),
                quality_gate=dict(gates), items=results, **stats)


def benchmark(names, prompts, digest):
    if commercial_only():
        raise RuntimeError("stub engines are not commercially approved")
    report = {"mode": "stub-only", "budget_ms": BUDGET_MS, "reference_sha256": digest,
              "cancel_scope": "client_disconnect_to_controller_send_return", "backends": {}}
    # Never use registry/environment vendor credentials or an externally supplied URL.
    vendor = local_vendor() if "http-vendor" in names else nullcontext()
    with vendor as url, TemporaryDirectory() as tmp:
        for name in names:
            engine = MockEngine() if name == "mock" else HttpVendorEngine(url)
            if not engine.health()["ok"]:
                raise RuntimeError("local engine unavailable")
            engine.capabilities()
            with controller_probe(engine) as probe:
                report["backends"][name] = measure(engine, prompts, digest, Path(tmp) / "tone.wav", probe=probe)
    if len(names) == 2:
        direct, http = report["backends"].values()
        report["matched_wavs"] = sum(
            left["ok"] and right["ok"] and left["sha256"] == right["sha256"]
            for left, right in zip(direct["items"], http["items"], strict=True)
        )
    return report


def summary(report):
    lines = ["# stub-only | Local test tones", "", "Reference SHA-256: " + report["reference_sha256"], "",
             "| Backend | Success | p50 ms | p95 ms | Gate pass / warn / fail |",
             "|---|---:|---:|---:|---:|"]
    for name, result in report["backends"].items():
        gates = " / ".join(str(result["quality_gate"].get(key, 0)) for key in ("pass", "warn", "fail"))
        lines.append(f"| {name} | {result['successes']}/{result['total']} ({result['success_rate']:.1%}) "
                     f"| {result['p50_ms']} | {result['p95_ms']} | {gates} |")
    lines.extend(["", f"stub-only / loopback HTTP / {BUDGET_MS} ms reference budget",
                  "", "| Backend | Metric | p50 ms | p95 ms | Over budget |", "|---|---|---:|---:|---:|"])
    for name, result in report["backends"].items():
        for key, label in (("ttfb", "TTFB (WAV)"), ("first_pcm", "First PCM"), ("cancel", "Cancel drain")):
            lines.append(f"| {name} | {label} | {result[key + '_p50_ms']} | {result[key + '_p95_ms']} "
                         f"| {result[key + '_over_budget']} |")
    lines.extend(["", "Cancel drain measures residual work after disconnect. GPU and playback unmeasured."])
    if "matched_wavs" in report:
        lines.extend(["", f"Matching WAV hashes: {report['matched_wavs']}"])
    lines.extend(["", "Gate failures on test tones are separate from request failures."])
    return "\n".join(lines)


def markdown(report):
    lines = [summary(report), "", "| Backend | Prompt | TTFB ms | First PCM ms | Cancel ms | Hz | Seconds | Gate | WAV SHA-256 |",
             "|---|---|---:|---:|---:|---:|---:|---|---|"]
    for name, result in report["backends"].items():
        for row in result["items"]:
            cells = [str(row.get(k, "-")) for k in ("prompt_id", "ttfb_ms", "first_pcm_ms", "cancel_ms", "sample_rate", "duration_sec", "quality_gate", "sha256")]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path, help="private export directory or ZIP")
    parser.add_argument("--sentences", type=Path, default=DEFAULT_SENTENCES)
    parser.add_argument("--backends", default="mock,http-vendor")
    parser.add_argument("--dry-run", action="store_true", help="explicit stub-only mode (always enforced)")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data/benchmark", help="new report directory")
    args = parser.parse_args()
    names = args.backends.split(",")
    if len(set(names)) != len(names) or set(names) - {"mock", "http-vendor"}:
        parser.error("stub-only: choose mock and/or http-vendor once each")
    if args.out_dir.exists():
        parser.error("choose a new --out-dir")
    try:
        digest = reference_digest(args.bundle)
        prompts = sentences(args.sentences)
    except (OSError, BadZipFile, ValueError, TypeError, AttributeError, KeyError, RuntimeError, csv.Error, wave.Error, EOFError):
        parser.error("check TSV and export index, exactly one current WAV and matching hashes required")
    try:
        report = benchmark(names, prompts, digest)
    except (EngineError, RuntimeError, OSError, HTTPException):
        parser.error("stub-only: check commercial policy, loopback probes and temporary storage")
    try:
        args.out_dir.mkdir(parents=True)
        (args.out_dir / "benchmark.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (args.out_dir / "benchmark.md").write_text(markdown(report), encoding="utf-8")
    except OSError:
        parser.error("cannot write reports, check --out-dir and permissions")
    print(summary(report))
    failed = any(r["success_rate"] < 1 for r in report["backends"].values())
    return int(failed or report.get("matched_wavs", len(prompts)) != len(prompts))


if __name__ == "__main__":
    sys.exit(main())

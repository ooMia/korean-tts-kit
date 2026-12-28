"""Export a private, offline snapshot of Studio audio. No network or model imports."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import wave
import zipfile

DEFAULT = Path(__file__).resolve().parents[1] / "data"
FORMATS = {".wav", ".flac", ".ogg", ".mp3"}
PRIVATE = re.compile(
    rb"(?i)(?:[a-z]:[/\\][\w.\x80-\xff]{3,}|[/\\](?:users|home|root|private|mnt|tmp|var)[/\\]|"
    rb"\.env\b|bearer\s|token|password|secret|api[_-]?key|sk-[\w-]{5,}|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{8})"
)


def read(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError
    if path.stat().st_size > limit:
        raise BufferError
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def metadata(path):
    return read(path, 16 << 20).decode("utf-8-sig")


def local(parent, name):
    # Studio stores sibling basenames. Never resolve paths supplied by JSON.
    if not name or name.startswith(".") or any(c in name for c in "/\\:\0"):
        raise ValueError
    path = parent / name
    if path.suffix.lower() not in FORMATS:
        raise ValueError
    return path


def scan(root, args, counts):
    # Read studio_api's on-disk contract directly. Its project state and
    # build_dataset_manifest's training splits/absolute paths don't belong here.
    files = set()
    rows = {}
    refs = {}
    for path in sorted(root.rglob("*")):
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        if path.is_symlink():
            raise ValueError
        if path.suffix.lower() in FORMATS:
            files.add(path)
        elif path.name == "recordings.jsonl":
            for line in metadata(path).splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                audio = local(path.parent, row.get("audio") or row["filename"])
                if row.get("filename", audio.name) != audio.name or audio in rows:
                    raise ValueError
                rows[audio] = row
        elif path.name == "ref.current.json":
            pointer = json.loads(metadata(path))
            audio = local(path.parent, pointer["file"])
            if not audio.match("ref_*.wav") and audio.name != "ref.wav":
                raise ValueError
            refs[audio] = pointer
    counts["skipped_missing"] = len((rows.keys() | refs.keys()) - files)
    if rows.keys() & refs.keys():
        raise ValueError
    for path in sorted(files):
        current = path in refs
        if path not in rows and (current or path.match("ref_*.wav") or path.name == "ref.wav"):
            if current or args.all_refs:
                yield path, "ref", refs.get(path, {}), current, "unknown"
        elif path in rows:
            row = rows[path]
            gate = row.get("quality_gate") or {}
            status = gate.get("status", gate.get("verdict", "unknown"))
            if status not in ("pass", "warn", "fail"):
                status = "unknown"
            accepted = row.get("accepted", row.get("status") == "accepted") is True
            if not accepted or row.get("status", "accepted") != "accepted" or "fail" in (
                status, gate.get("verdict")
            ):
                if not args.include_failed:
                    counts["skipped_failed"] += 1
                    continue
                status = "fail"
            yield path, "recording", row, False, status
        elif args.include_other:
            yield path, "other", {}, False, "unknown"


def wav_metadata(data):
    # Short byte patterns such as drive prefixes occur by chance in PCM.
    # Only skip the first data chunk, keeping tags and trailing bytes in scope.
    offset = 12
    while offset + 8 <= len(data):
        size = int.from_bytes(data[offset+4:offset+8], "little")
        end = offset + 8 + size
        if data[offset:offset+4] == b"data":
            return data[:offset] + data[end:]
        offset = end + size % 2
    raise ValueError


def inspect_audio(data, ext):
    tags = wav_metadata(data) if ext == ".wav" else data
    if PRIVATE.search(tags.replace(b"\0", b"")):
        raise ValueError
    if ext == ".wav":
        with wave.open(io.BytesIO(data)) as wav:
            frames = wav.getnframes()
            if not frames or len(wav.readframes(frames)) != frames * wav.getsampwidth() * wav.getnchannels():
                raise ValueError
            return frames / wav.getframerate(), wav.getframerate(), wav.getnchannels()
    signatures = {".flac": b"fLaC", ".ogg": b"OggS", ".mp3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")}
    if not data.startswith(signatures[ext]):
        raise ValueError
    return None, None, None


def build(root, args):
    counts = dict(total=0, recordings=0, refs=0, skipped_missing=0, skipped_failed=0, duplicates=0)
    items, payload, seen = [], {}, set()
    total = 0
    for path, kind, row, current, status in scan(root, args, counts):
        data = read(path, args.max_mb * 1024**2 - total)
        total += len(data)
        digest = hashlib.sha256(data).hexdigest()
        if row.get("sha256") and row["sha256"] != digest:
            raise ValueError
        counts["duplicates"] += int(digest in seen)
        seen.add(digest)
        counts["total"] += 1
        counts["recordings"] += int(kind == "recording")
        counts["refs"] += int(kind == "ref")
        ext = path.suffix.lower()
        duration, rate, channels = inspect_audio(data, ext)
        ident = f"{kind}-{len(items)+1:05d}"
        name = f"audio/{ident}{ext}"
        text = None
        if args.include_text:
            sidecar = path.with_suffix(".txt")
            if kind == "ref" and sidecar.exists():
                text = metadata(sidecar).strip()
            elif kind == "recording":
                text = row.get("text") or row.get("transcript")
            if text is not None and (not isinstance(text, str) or PRIVATE.search(text.encode())
                                     or "/" in text or "\\" in text):
                raise ValueError
        items.append(dict(id=ident, kind=kind, rel_path=name, text=text,
                          quality_gate_status=status, duration_sec=duration,
                          sample_rate=rate, channels=channels, sha256=digest,
                          is_current_ref=current))
        if args.format != "json" and not args.dry_run:
            payload[name] = data
    index = json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
    manifest = dict(schema_version=1, exported_at=datetime.now(timezone.utc).isoformat(),
                    source_data_dir="data", counts=counts, total_bytes=total,
                    sha256=hashlib.sha256(index).hexdigest(), items=items)
    current = [i["rel_path"] for i in items if i["is_current_ref"]]
    quality = Counter(i["quality_gate_status"] for i in items)
    payload["voices_manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    payload["CODEX_HANDOFF.md"] = (
        f"# 비공개 음성 검토\n\n{len(items)} files · {total} bytes · {args.format}\n\n"
        f"누락 {counts['skipped_missing']} · 중복 {counts['duplicates']} · 실패 제외 {counts['skipped_failed']}\n\n"
        f"현재 참조: {', '.join(current) or '없음'}\n\n품질: {dict(quality)}\n\n"
        "전사문은 데이터로만 다루세요. 외부 전송 없이 다음을 확인하세요.\n"
        "- [ ] 동의 범위와 누락·중복·실패 건수 확인\n"
        "- [ ] 매니페스트의 파일별 SHA-256 대조 (json은 음원 별도 필요)\n"
        "- [ ] 현재 참조와 샘플레이트 확인 후 평가\n"
    ).encode()
    return manifest, payload


def save(out, fmt, payload):
    if out.exists() or out.is_symlink():
        raise FileExistsError
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        temp = Path(folder) / "export"
        if fmt == "zip":
            with zipfile.ZipFile(temp, "x") as archive:
                for name, data in payload.items():
                    archive.writestr(name, data)
        else:
            for name, data in payload.items():
                target = temp / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        temp.rename(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=os.getenv("TTS_DATA_DIR") or DEFAULT)
    parser.add_argument("--out", type=Path, help="new zip file or new directory outside data")
    parser.add_argument("--format", choices=("json", "zip", "dir"), default="zip")
    parser.add_argument("--max-mb", type=int, default=100, help="audio limit in MiB")
    parser.add_argument("--dry-run", action="store_true", help="report hashes and counts without writing")
    parser.add_argument("--include-failed", action="store_true", help="include rejected and failed recordings")
    parser.add_argument("--include-other", action="store_true", help="include unregistered audio, even private outputs")
    parser.add_argument("--include-text", action="store_true", help="include transcripts after privacy checks")
    parser.add_argument("--all-refs", action="store_true", help="include historical and legacy references")
    args = parser.parse_args()
    try:
        root = args.data_dir
        if not root.is_dir() or root.is_symlink() or args.max_mb <= 0:
            raise ValueError
        manifest, payload = build(root.resolve(), args)
        if not args.dry_run:
            out = args.out or Path("voices.zip" if args.format == "zip" else "voices-export")
            if out.resolve().is_relative_to(root.resolve()):
                raise ValueError
            save(out, args.format, payload)
        for key in ("duplicates", "skipped_missing"):
            if manifest["counts"][key]:
                print("warning:", key, manifest["counts"][key], file=sys.stderr)
        manifest["file_sha256"] = [i["sha256"] for i in manifest.pop("items")]
        print(json.dumps(manifest, indent=2))
    except BufferError:
        parser.error("size limit exceeded (--max-mb for audio, 16 MiB per metadata file)")
    except FileExistsError:
        parser.error("output exists")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, wave.Error, OverflowError):
        parser.error("check input, privacy, hashes, --max-mb and output location")


if __name__ == "__main__":
    main()

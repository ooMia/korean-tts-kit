import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import wave
import zipfile

CLI = Path(__file__).resolve().with_name("export_voices_cli.py")


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "private"
        self.root.mkdir()
        self.audio = self.root / "personal.wav"
        with wave.open(str(self.audio), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(bytes(32000))
        self.data = self.audio.read_bytes()
        self.rows = self.root / "recordings.jsonl"
        self.row = dict(audio=self.audio.name, accepted=True, text="안녕하세요",
                        quality_gate={"verdict": "pass"})
        self.write_rows(self.row)
        (self.root / ".env").write_text("SECRET")
        self.out = self.base / "result"

    def write_rows(self, *rows):
        self.rows.write_text("\n".join(map(json.dumps, rows)))

    def cli(self, *args, error=False):
        result = subprocess.run(
            [sys.executable, str(CLI), "--out", str(self.out), *args],
            cwd=self.base, env=dict(os.environ, TTS_DATA_DIR=str(self.root)),
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2 if error else 0, result.stderr)
        for marker in (str(self.root), "personal", "SECRET", "Traceback"):
            self.assertNotIn(marker, result.stdout + result.stderr)
        if not error:
            return json.loads(result.stdout)

    def test_dry_run(self):
        self.write_rows(self.row, dict(self.row, audio="missing.wav"))
        report = self.cli("--dry-run")
        self.assertEqual(report["counts"]["skipped_missing"], 1)
        self.assertEqual(report["file_sha256"], [hashlib.sha256(self.data).hexdigest()])
        self.assertFalse(self.out.exists())

    def test_zip_and_dir(self):
        (self.root / "ref_123.wav").write_bytes(self.data)
        (self.root / "ref.current.json").write_text('{"file":"ref_123.wav"}')
        report = self.cli()
        self.assertEqual(report["counts"]["duplicates"], 1)
        with zipfile.ZipFile(self.out) as archive:
            files = {key: archive.read(key) for key in archive.namelist()}
        self.assertEqual(len(files), 4)
        self.assertNotIn(b"personal", b"".join(files.values()))
        self.assertNotIn(b"SECRET", b"".join(files.values()))
        self.out = self.base / "dir"
        directory = self.cli("--format", "dir")
        self.assertEqual(directory["sha256"], report["sha256"])
        manifest = json.loads(files["voices_manifest.json"])
        self.assertTrue(manifest["items"][1]["is_current_ref"])
        for item in manifest["items"]:
            self.assertEqual(item["duration_sec"], 1)
            self.assertIsNone(item["text"])
            self.assertEqual(files[item["rel_path"]], (self.out / item["rel_path"]).read_bytes())

    def test_json_and_no_overwrite(self):
        self.cli("--format", "json", "--include-text")
        self.assertEqual(len(list(self.out.iterdir())), 2)
        item = json.loads((self.out / "voices_manifest.json").read_bytes())["items"][0]
        self.assertEqual(item["text"], "안녕하세요")
        self.cli(error=True)

    def test_exclusions(self):
        self.write_rows(dict(self.row, accepted=False))
        (self.root / "ref_old.wav").write_bytes(self.data)
        (self.root / "unlisted.wav").write_bytes(self.data)
        counts = self.cli("--dry-run")["counts"]
        self.assertEqual((counts["total"], counts["skipped_failed"]), (0, 1))
        self.assertEqual(self.cli("--include-failed", "--include-other", "--all-refs")["counts"]["total"], 3)

    def test_traversal(self):
        for audio in ("../private/personal.wav", "/tmp/test.wav", r"C:\x.wav", ".env"):
            self.write_rows(dict(self.row, audio=audio))
            self.cli(error=True)
        self.assertFalse(self.out.exists())

    def test_binary_prefix_is_not_a_path(self):
        other = self.root / "sample.flac"
        other.write_bytes(b"fLaC" + bytes([128]) + b"v:/" + bytes([1]))
        self.assertEqual(self.cli("--include-other", "--dry-run")["counts"]["total"], 2)
        other.write_bytes(b"fLaC" + b"ARTIST=Z:/private/name")
        self.cli("--include-other", error=True)

    def test_pointer_escape(self):
        (self.root / "ref.current.json").write_text('{"file":"../ref_outside.wav"}')
        self.cli(error=True)

    def test_nested_and_compressed(self):
        folder = self.root / "inbox" / "studio"
        folder.mkdir(parents=True)
        self.rows.rename(folder / "recordings.jsonl")
        self.audio.rename(folder / self.audio.name)
        for ext, signature in (("ogg", b"OggS"), ("mp3", b"ID3"), ("flac", b"fLaC")):
            (folder / ("sample." + ext)).write_bytes(signature)
        self.assertEqual(self.cli("--include-other")["counts"]["total"], 4)

    def test_symlink(self):
        (self.root / "link").symlink_to(self.base, target_is_directory=True)
        self.cli(error=True)

    def test_privacy(self):
        for text in ("Bearer SECRET", r"C:\private\x", "/home/user", "api_key=SECRET"):
            self.write_rows(dict(self.row, text=text))
            self.cli("--include-text", error=True)
        self.audio.write_bytes(self.data + b"token=SECRET")
        self.cli(error=True)

    def test_hash_and_limit(self):
        self.write_rows(dict(self.row, sha256="wrong"))
        self.cli(error=True)
        self.write_rows(self.row)
        self.audio.write_bytes(self.data + bytes(1024**2))
        self.cli("--max-mb", "1", error=True)
        self.assertFalse(self.out.exists())

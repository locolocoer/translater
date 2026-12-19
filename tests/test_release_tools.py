from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import make_release_manifest as rel
import prepare_engine_asset as eng
import make_dependency_manifest as dep


class ReleaseToolTests(unittest.TestCase):
    def test_release_manifest_and_notes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exe = root / "built.exe"; exe.write_bytes(b"MZ-test-update")
            changelog = root / "CHANGELOG.md"
            changelog.write_text("# Changelog\n\n## [1.1.0] - date\n\n- 自动更新\n- OSS 下载\n\n## [1.0.0]\n- old\n", encoding="utf-8")
            self.assertIn("自动更新", rel.notes_from_changelog(changelog, "1.1.0"))
            old_argv = sys.argv
            try:
                sys.argv = ["make_release_manifest.py", "--version", "1.1.0", "--exe", str(exe), "--output-dir", str(root / "out"),
                            "--changelog", str(changelog), "--oss-base", "https://example.test/jpai", "--repo", "locolocoer/translater"]
                self.assertEqual(rel.main(), 0)
            finally:
                sys.argv = old_argv
            m = json.loads((root / "out" / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(m["version"], "1.1.0")
            self.assertEqual(m["asset"]["size"], len(b"MZ-test-update"))
            self.assertEqual(m["asset"]["sha256"], hashlib.sha256(b"MZ-test-update").hexdigest())
            self.assertTrue(m["asset"]["urls"][0].startswith("https://example.test/jpai/releases/v1.1.0/"))
            self.assertTrue(m["asset"]["urls"][1].endswith("/releases/download/v1.1.0/JpAi-Studio-v1.1.0.exe"))
            self.assertTrue((root / "out" / "JpAi-Studio-v1.1.0.exe").is_file())

    def test_engine_packaging_root_layout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "extracted" / "Faster-Whisper-XXL"
            (src / "_xxl_data").mkdir(parents=True)
            (src / "faster-whisper-xxl.exe").write_bytes(b"exe")
            (src / "ffmpeg.exe").write_bytes(b"ffmpeg")
            (src / "_xxl_data" / "x.txt").write_bytes(b"data")
            meta = eng.package_engine(src, root / "out.zip", "test-release")
            self.assertEqual(meta["file_count"], 3)
            self.assertEqual(meta["release"], "test-release")
            self.assertGreater(meta["sha256"].__len__(), 10)
            with zipfile.ZipFile(root / "out.zip") as z:
                self.assertIn("faster-whisper-xxl.exe", z.namelist())
                self.assertIn("_xxl_data/x.txt", z.namelist())

    def test_make_dependency_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            em = {"id": "faster-whisper-xxl", "release": "r245.4", "artifact": "engine.zip", "size": 123, "sha256": "a" * 64,
                  "extracted_size": 456, "upstream_url": "https://example.test/up.7z", "upstream_size": 100, "upstream_sha256": "b" * 64}
            mm = {"id": "faster-whisper-large-v3", "repository": "Systran/faster-whisper-large-v3", "revision": "abc", "license": "MIT",
                  "files": [{"path": "model.bin", "size": 42, "sha256": "c" * 64}]}
            (root / "e.json").write_text(json.dumps(em)); (root / "m.json").write_text(json.dumps(mm))
            old = sys.argv
            try:
                sys.argv = ["x", "--engine-meta", str(root / "e.json"), "--model-meta", str(root / "m.json"),
                            "--oss-base", "https://example.test/jpai/", "--output", str(root / "deps.json")]
                self.assertEqual(dep.main(), 0)
            finally:
                sys.argv = old
            out = json.loads((root / "deps.json").read_text())
            self.assertEqual(out["schema"], 1)
            self.assertEqual(out["engine"]["urls"], ["https://example.test/jpai/deps/engine.zip"])
            self.assertEqual(out["model"]["files"][0]["urls"], ["https://example.test/jpai/deps/faster-whisper-large-v3/abc/model.bin"])


if __name__ == "__main__":
    unittest.main()

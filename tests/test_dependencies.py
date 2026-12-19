from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import jpai_dependencies as deps
import jpai_update as updater
from tests.support import LocalServer


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        files = self.root / "server"
        files.mkdir()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("Faster-Whisper-XXL/faster-whisper-xxl.exe", b"synthetic-engine")
            z.writestr("Faster-Whisper-XXL/ffmpeg.exe", b"synthetic-ffmpeg")
            z.writestr("Faster-Whisper-XXL/_xxl_data/runtime.txt", b"runtime")
        self.engine_zip = buf.getvalue()
        (files / "engine.zip").write_bytes(self.engine_zip)
        self.model = {}
        for name in deps.MODEL_REQUIRED:
            data = (f"model:{name}:" * 1000).encode()
            (files / name).write_bytes(data)
            self.model[name] = data
        self.files = files
        self.install = self.root / "installed app"
        self.install.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def manifest(self, srv):
        return {"schema": 1, "engine": {"release": "test", "urls": [srv.url("engine.zip")], "size": len(self.engine_zip),
                                          "sha256": sha(self.engine_zip), "extracted_size": 200},
                "model": {"id": "faster-whisper-large-v3", "revision": "test", "files": [
                    {"path": name, "urls": [srv.url(name)], "size": len(data), "sha256": sha(data)} for name, data in self.model.items()]}}

    def test_validate_and_install_both(self):
        with LocalServer(self.files) as srv:
            manifest = self.manifest(srv)
            self.assertIs(deps.validate_dependency_manifest(manifest), manifest)
            events = []
            result = deps.install_dependencies(manifest, self.install, event_cb=events.append)
        self.assertEqual(result["missing"], [])
        self.assertTrue((deps.engine_dir(self.install) / "faster-whisper-xxl.exe").is_file())
        self.assertTrue((deps.engine_dir(self.install) / "ffmpeg.exe").is_file())
        self.assertTrue((deps.engine_dir(self.install) / "_xxl_data" / "runtime.txt").is_file())
        for name, data in self.model.items():
            self.assertEqual((deps.model_dir(self.install) / name).read_bytes(), data)
        self.assertEqual(events[0]["status"], "running")
        self.assertEqual(events[-1]["status"], "done")
        self.assertAlmostEqual(events[-1]["percent"], 1.0)
        self.assertFalse((self.install / "data" / "downloads" / "faster-whisper-xxl-windows.zip").exists())
        self.assertFalse((self.install / "models" / ".faster-whisper-large-v3.installing").exists())

    def test_model_resume_from_part_file(self):
        with LocalServer(self.files) as srv:
            manifest = self.manifest(srv)
            stage = self.install / "models" / ".faster-whisper-large-v3.installing"
            stage.mkdir(parents=True)
            for name in ("config.json",):
                data = self.model[name]
                (stage / (name + ".part")).write_bytes(data[:100])
            result = deps.install_dependencies(manifest, self.install, ["model"])
            self.assertTrue(result["model_installed"])
            self.assertEqual((deps.model_dir(self.install) / "config.json").read_bytes(), self.model["config.json"])
            self.assertTrue(any((x or "").startswith("bytes=100-") for x in srv.ranges))

    def test_cancel_before_download(self):
        with LocalServer(self.files) as srv:
            manifest = self.manifest(srv)
            cancel = threading.Event(); cancel.set()
            with self.assertRaises(updater.DownloadCancelled):
                deps.install_dependencies(manifest, self.install, ["model"], cancel=cancel)
            self.assertFalse(deps.state(self.install)["model_installed"])

    def test_bad_manifest_rejected(self):
        with LocalServer(self.files) as srv:
            m = self.manifest(srv)
            m["model"]["files"] = [x for x in m["model"]["files"] if x["path"] != "model.bin"]
            with self.assertRaises(deps.DependencyError):
                deps.validate_dependency_manifest(m)
            m = self.manifest(srv); m["model"]["files"][0]["path"] = "../escape"
            with self.assertRaises(deps.DependencyError):
                deps.validate_dependency_manifest(m)

    def test_zip_slip_rejected(self):
        bad = io.BytesIO()
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("../escape.txt", "bad")
        archive = self.root / "bad.zip"; archive.write_bytes(bad.getvalue())
        with self.assertRaises(deps.DependencyError):
            deps._safe_extract_zip(archive, self.root / "extract")

    def test_existing_component_skipped(self):
        with LocalServer(self.files) as srv:
            manifest = self.manifest(srv)
            deps.install_dependencies(manifest, self.install, ["model"])
            requests_before = len(srv.ranges)
            events = []
            result = deps.install_dependencies(manifest, self.install, None, event_cb=events.append)
            # Only the missing engine archive is requested; the five model files are kept.
            self.assertEqual(len(srv.ranges), requests_before + 1)
            self.assertTrue(result["engine_installed"])
            self.assertTrue(result["model_installed"])
            self.assertEqual(result["missing"], [])
            self.assertEqual(events[-1]["status"], "done")


if __name__ == "__main__":
    unittest.main()

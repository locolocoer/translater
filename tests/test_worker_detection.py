from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import jpai_worker as worker


def fake_engine(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    for n in ("faster-whisper-xxl.exe", "ffmpeg.exe"):
        (root / n).write_bytes(b"stub")
    (root / "_xxl_data").mkdir(exist_ok=True)


def fake_model(root: Path):
    m = root / "faster-whisper-large-v3"
    m.mkdir(parents=True, exist_ok=True)
    for n in ("model.bin", "config.json", "tokenizer.json", "vocabulary.json", "preprocessor_config.json"):
        (m / n).write_bytes(b"stub")


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = {k: os.environ.get(k) for k in ("JPAI_INSTALL_DIR", "POTPLAYER_DIR")}
        os.environ["JPAI_INSTALL_DIR"] = str(self.root / "app")
        os.environ["POTPLAYER_DIR"] = str(self.root / "pot")

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def settings(self):
        return {"whisper_engine_dir": "", "whisper_model_dir": "", "whisper_model": "large-v3", "device": "cpu"}

    def test_app_directory_is_preferred(self):
        app = self.root / "app"
        fake_engine(app / "engines" / "Faster-Whisper-XXL")
        fake_model(app / "models")
        pot = self.root / "pot"
        fake_engine(pot / "Engine" / "Faster-Whisper-XXL")
        fake_model(pot / "Model")
        w = worker.detect_whisper(self.settings())
        self.assertTrue(w["ready"])
        self.assertEqual(w["engine_source"], "application")
        self.assertEqual(w["model_source"], "application")
        self.assertEqual(Path(w["engine_exe"]).parent, app / "engines" / "Faster-Whisper-XXL")
        self.assertEqual(Path(w["model_root"]), app / "models")
        self.assertEqual(w["app_components"]["missing"], [])

    def test_potplayer_fallback_still_works(self):
        pot = self.root / "pot"
        fake_engine(pot / "Engine" / "Faster-Whisper-XXL")
        fake_model(pot / "Model")
        w = worker.detect_whisper(self.settings())
        self.assertTrue(w["ready"])
        self.assertEqual(w["engine_source"], "PotPlayer")
        self.assertEqual(w["model_source"], "PotPlayer")
        self.assertEqual(set(w["app_components"]["missing"]), {"engine", "model"})

    def test_manual_paths_override(self):
        manual = self.root / "manual"
        fake_engine(manual / "eng")
        fake_model(manual / "models")
        s = self.settings()
        s["whisper_engine_dir"] = str(manual / "eng")
        s["whisper_model_dir"] = str(manual / "models")
        w = worker.detect_whisper(s)
        self.assertTrue(w["ready"])
        self.assertEqual(w["engine_source"], "manual")
        self.assertEqual(w["model_source"], "manual")

    def test_partial_app_model_falls_back_cleanly(self):
        app = self.root / "app"
        (app / "engines" / "Faster-Whisper-XXL").mkdir(parents=True)
        (app / "models").mkdir(parents=True)  # created by a failed model download, but no model.bin
        pot = self.root / "pot"
        fake_engine(pot / "Engine" / "Faster-Whisper-XXL")
        fake_model(pot / "Model")
        w = worker.detect_whisper(self.settings())
        self.assertTrue(w["ready"])
        self.assertEqual(w["model_source"], "PotPlayer")
        self.assertIn("engine", w["app_components"]["missing"])


if __name__ == "__main__":
    unittest.main()

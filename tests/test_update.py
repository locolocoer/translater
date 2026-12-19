from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import jpai_update as updater
from tests.support import LocalServer


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "files").mkdir()
        self.payload = (b"JpAi-update-payload-" * 30000) + os.urandom(123)
        (self.root / "files" / "JpAi.exe").write_bytes(self.payload)
        self.sha = hashlib.sha256(self.payload).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_version_compare(self):
        self.assertEqual(updater.parse_version("v1.2.3"), (1, 2, 3))
        self.assertTrue(updater.is_newer("1.2.0", "1.1.9"))
        self.assertTrue(updater.is_newer("v2.0", "1.9.9"))
        self.assertFalse(updater.is_newer("1.1.0", "1.1.0"))
        self.assertFalse(updater.is_newer("bad", "1.0.0"))

    def test_download_and_fallback(self):
        with LocalServer(self.root) as srv:
            urls = [srv.url("missing.exe"), srv.url("files/JpAi.exe")]
            seen = []
            dest = updater.download_file(urls, self.root / "out.exe", expected_size=len(self.payload),
                                          expected_sha256=self.sha, progress=lambda a, b: seen.append((a, b)))
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertEqual(seen[-1], (len(self.payload), len(self.payload)))
            self.assertFalse(dest.with_name(dest.name + ".part").exists())

    def test_resume_range(self):
        part = self.root / "out.exe.part"
        part.write_bytes(self.payload[:50000])
        with LocalServer(self.root) as srv:
            dest = updater.download_file(srv.url("files/JpAi.exe"), self.root / "out.exe",
                                          expected_size=len(self.payload), expected_sha256=self.sha)
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertIn("bytes=50000-", srv.ranges)

    def test_corrupt_download_rejected(self):
        with LocalServer(self.root) as srv:
            target = self.root / "bad.exe"
            with self.assertRaises(updater.UpdateError):
                updater.download_file(srv.url("files/JpAi.exe"), target, expected_size=len(self.payload),
                                      expected_sha256="0" * 64)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name(target.name + ".part").exists())

    def test_cancel_download(self):
        cancel = threading.Event()
        cancel.set()
        with LocalServer(self.root) as srv:
            with self.assertRaises(updater.DownloadCancelled):
                updater.download_file(srv.url("files/JpAi.exe"), self.root / "cancel.exe", expected_size=len(self.payload),
                                      expected_sha256=self.sha, cancel=cancel)

    def test_manifest_and_cached_update(self):
        info = {"version": "9.9.9", "notes": "test", "asset": {"size": len(self.payload), "sha256": self.sha,
                "url": "https://example.invalid/app.exe", "name": "app.exe"}}
        (self.root / "latest.json").write_text(json.dumps(info), encoding="utf-8")
        got = updater.check_for_update("1.0.0", [self.root.joinpath("latest.json").as_uri()])
        self.assertEqual(got["version"], "9.9.9")
        self.assertIsNone(updater.check_for_update("9.9.9", [self.root.joinpath("latest.json").as_uri()]))

    def test_prepare_update_downloads_once(self):
        with LocalServer(self.root) as srv:
            url = srv.url("files/JpAi.exe")
            info = {"version": "2.0.0", "asset": {"urls": [url], "size": len(self.payload), "sha256": self.sha}}
            first = updater.prepare_update(info, self.root / "updates")
            self.assertEqual(first.read_bytes(), self.payload)
            requests_before = len(srv.ranges)
            again = updater.prepare_update(info, self.root / "updates")
            self.assertEqual(again, first)
            self.assertEqual(len(srv.ranges), requests_before)

    def test_swap_script_is_unicode_safe_and_writes_log(self):
        target = self.root / "安装 目录" / "JpAi字幕工坊.exe"
        target.parent.mkdir()
        target.write_bytes(b"old")
        new = self.root / "新版本.exe"
        new.write_bytes(b"new")
        script = updater.write_swap_script(target, new, 999999, self.root / "updates")
        text = script.read_text(encoding="utf-8-sig")
        # write_swap_script resolves paths (on GitHub runners 8.3 names can expand).
        self.assertIn(str(target.resolve()), text)
        self.assertIn(str(new.resolve()), text)
        self.assertIn("999999", text)
        self.assertIn("Move-Item", text)
        self.assertIn("ProcessStartInfo", text)
        self.assertIn("UseShellExecute = $false", text)
        self.assertIn("Copy-Item", text)
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r\r\n", raw)
        self.assertIn("-Encoding UTF8", text)

    def test_validate_rejects_bad_manifests(self):
        for bad in ({}, {"version": "1.2.0"}, {"version": "1.2.0", "asset": {"url": "x", "size": 1, "sha256": "bad"}}):
            with self.assertRaises(updater.UpdateError):
                updater.validate_update_manifest(bad)


if __name__ == "__main__":
    unittest.main()

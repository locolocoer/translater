#!/usr/bin/env python3
"""Fetch the pinned MIT-licensed faster-whisper-large-v3 files from Hugging Face."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from jpai_update import download_file, sha256_file  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lock", type=Path, default=ROOT / "assets" / "model.lock.json")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "dist-deps" / "model")
    ap.add_argument("--meta", type=Path, default=ROOT / "dist-deps" / "model-artifact.json")
    args = ap.parse_args()
    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    repo, rev = lock["repository"], lock["revision"]
    meta_files = []
    for item in lock["files"]:
        name, size, digest = item["path"], int(item["size"]), item["sha256"].lower()
        dest = out / name
        if dest.exists() and dest.stat().st_size == size and sha256_file(dest).lower() == digest:
            print(f"cached {name} ({size / 1048576:.1f} MiB)", flush=True)
        else:
            url = f"https://huggingface.co/{repo}/resolve/{rev}/{name}?download=true"
            last = [0.0]
            def progress(done, total):
                now = time.monotonic()
                if now - last[0] >= 15 or done == total:
                    print(f"{name}: {done / 1048576:.1f} / {(total or size) / 1048576:.1f} MiB", flush=True)
                    last[0] = now
            print(f"download {name} ({size / 1048576:.1f} MiB) from pinned revision {rev[:12]}...", flush=True)
            download_file([url], dest, expected_size=size, expected_sha256=digest, progress=progress, timeout=120)
        meta_files.append({"path": name, "size": size, "sha256": digest})
    meta = {"id": lock["id"], "repository": repo, "revision": rev, "license": lock.get("license", ""), "files": meta_files}
    args.meta.parent.mkdir(parents=True, exist_ok=True)
    args.meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Model manifest written: {args.meta}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

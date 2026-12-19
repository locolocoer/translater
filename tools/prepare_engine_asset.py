#!/usr/bin/env python3
"""Download upstream Faster-Whisper-XXL, validate it, and repack for OSS.

This is run on a GitHub Actions runner. It never bundles the engine into the
small application EXE; the result is a public, checksummed ZIP for the client's
in-app "download components" feature.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def download_upstream(url: str, dest: Path, expected_size: int) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == expected_size:
        print(f"Upstream archive already present: {dest}", flush=True)
        return sha256(dest)
    part = dest.with_suffix(dest.suffix + ".part")
    offset = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "JpAi-Studio-release-bot"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    req = urllib.request.Request(url, headers=headers)
    h = hashlib.sha256()
    if offset:
        with part.open("rb") as old:
            for block in iter(lambda: old.read(1024 * 1024), b""):
                h.update(block)
    with urllib.request.urlopen(req, timeout=120) as resp, part.open("ab" if offset and getattr(resp, "status", 200) == 206 else "wb") as out:
        if offset and getattr(resp, "status", 0) != 206:
            offset = 0
            h = hashlib.sha256()
        done = offset
        last = time.monotonic()
        while True:
            block = resp.read(1024 * 1024)
            if not block:
                break
            out.write(block)
            h.update(block)
            done += len(block)
            if time.monotonic() - last > 10:
                print(f"download {done / 1048576:.0f} / {expected_size / 1048576:.0f} MiB", flush=True)
                last = time.monotonic()
    if part.stat().st_size != expected_size:
        raise SystemExit(f"upstream size mismatch: expected {expected_size}, got {part.stat().st_size}")
    os.replace(part, dest)
    return h.hexdigest()


def find_7zip() -> str:
    for name in ("7z", "7zz", "7za"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if Path(candidate).exists():
            return candidate
    raise SystemExit("7-Zip is required to extract the upstream .7z archive")


def find_engine_root(extracted: Path) -> Path:
    exe = next(extracted.rglob("faster-whisper-xxl.exe"), None)
    if exe is None:
        raise SystemExit("faster-whisper-xxl.exe not found in extracted archive")
    root = exe.parent
    if not (root / "ffmpeg.exe").is_file() or not (root / "_xxl_data").is_dir():
        raise SystemExit("Unexpected engine archive layout: ffmpeg.exe or _xxl_data missing")
    return root


def package_engine(root: Path, output: Path, release: str) -> dict:
    """Repack an extracted engine folder into a client-installable ZIP."""
    output.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in root.rglob("*") if p.is_file())
    if not files:
        raise SystemExit("Engine folder is empty")
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as zf:
        for p in files:
            zf.write(p, p.relative_to(root).as_posix())
    extracted_size = sum(p.stat().st_size for p in files)
    return {"release": release, "artifact": output.name, "size": output.stat().st_size,
            "sha256": sha256(output), "extracted_size": extracted_size, "file_count": len(files)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lock", type=Path, default=ROOT / "assets" / "engine.lock.json")
    ap.add_argument("--work-dir", type=Path, default=ROOT / "dist-deps" / "work-engine")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "dist-deps")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    lock = json.loads(args.lock.read_text(encoding="utf-8"))
    work = args.work_dir.resolve()
    out = args.out_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    archive = work / lock["asset_name"]
    print("Downloading pinned Faster-Whisper-XXL upstream release...", flush=True)
    source_hash = download_upstream(lock["upstream_url"], archive, int(lock["upstream_size"]))
    extracted = work / "extracted"
    if extracted.exists():
        shutil.rmtree(extracted)
    extracted.mkdir(parents=True)
    sevenzip = find_7zip()
    print("Extracting upstream .7z...", flush=True)
    subprocess.run([sevenzip, "x", "-y", f"-o{extracted}", str(archive)], check=True, stdout=subprocess.DEVNULL)
    root = find_engine_root(extracted)
    output = out / lock["output"]
    print("Repacking normalized Windows ZIP for OSS...", flush=True)
    meta = package_engine(root, output, lock["release"])
    meta.update({"id": lock["id"], "project": lock["project"], "upstream_url": lock["upstream_url"],
                 "upstream_size": int(lock["upstream_size"]), "upstream_sha256": source_hash,
                 "required": lock.get("required", [])})
    meta_path = out / "engine-artifact.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2), flush=True)
    if not args.keep:
        shutil.rmtree(extracted, ignore_errors=True)
        archive.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Fetch and verify every pinned Systran/faster-whisper collection model for OSS.

Downloaded bytes are verified against the Hugging Face LFS SHA-256 (model.bin)
or the immutable Git blob SHA-1 (small JSON/tokenizer files). The resulting
metadata contains SHA-256 for every file for the desktop downloader.
"""
from __future__ import annotations
import argparse, hashlib, json, os, sys, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def sha(data: bytes, algo="sha256") -> str:
    return hashlib.new(algo, data).hexdigest()

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", type=Path, default=ROOT / "assets" / "models.catalog.json")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--meta", type=Path, required=True)
    args = ap.parse_args()
    cat = json.loads(args.catalog.read_text(encoding="utf-8"))
    out = args.out_dir.resolve()
    models_meta = []
    for idx, m in enumerate(cat["models"], 1):
        folder = "faster-" + m["short"]
        alias = m["short"]
        if alias.startswith("whisper-"): alias = alias[len("whisper-"):]
        elif alias.startswith("distil-whisper-"): alias = "distil-" + alias[len("distil-whisper-"):]
        target_dir = out / folder / m["revision"]
        target_dir.mkdir(parents=True, exist_ok=True)
        files_meta = []
        print(f"[{idx}/{len(cat['models'])}] {m['id']} @ {m['revision'][:12]} ({m['total_size']/1048576:.1f} MiB)", flush=True)
        for item in m["files"]:
            name, size = item["path"], int(item["size"])
            dest = target_dir / name
            if not (dest.exists() and dest.stat().st_size == size):
                url = f"https://huggingface.co/{m['id']}/resolve/{m['revision']}/{name}?download=true"
                part = dest.with_suffix(dest.suffix + ".part")
                req = urllib.request.Request(url, headers={"User-Agent": "Jpai-OSS-model-mirror"})
                start = part.stat().st_size if part.exists() else 0
                if start: req.add_header("Range", f"bytes={start}-")
                with urllib.request.urlopen(req, timeout=120) as resp, part.open("ab" if start else "wb") as f:
                    done = start; last = time.monotonic()
                    while True:
                        block = resp.read(1024 * 1024)
                        if not block: break
                        f.write(block); done += len(block)
                        if time.monotonic() - last > 20:
                            print(f"    {name}: {done/1048576:.1f}/{size/1048576:.1f} MiB", flush=True); last = time.monotonic()
                os.replace(part, dest)
            data = dest.read_bytes()
            if len(data) != size: raise SystemExit(f"size mismatch: {dest}")
            actual_sha256 = sha(data)
            if item.get("sha256") and actual_sha256 != item["sha256"]:
                raise SystemExit(f"SHA-256 mismatch: {dest}")
            if item.get("git_sha1"):
                git_hash = sha(f"blob {len(data)}\0".encode() + data, "sha1")
                if git_hash != item["git_sha1"]:
                    raise SystemExit(f"Git blob SHA-1 mismatch: {dest}")
            files_meta.append({"path": name, "size": size, "sha256": actual_sha256})
        models_meta.append({"id": m["id"], "short": m["short"], "alias": alias, "folder": folder,
                            "language_mode": m["language_mode"], "supports_japanese": bool(m["supports_japanese"]),
                            "license": m.get("license", ""), "revision": m["revision"], "total_size": m["total_size"],
                            "files": files_meta})
    meta = {"collection": cat.get("collection", ""), "models": models_meta}
    args.meta.parent.mkdir(parents=True, exist_ok=True)
    args.meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verified and wrote metadata for {len(models_meta)} models: {args.meta}", flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

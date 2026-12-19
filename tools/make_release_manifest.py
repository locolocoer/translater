#!/usr/bin/env python3
"""Create latest.json for JpAi Studio's self-updater."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def notes_from_changelog(changelog: Path, version: str) -> str:
    text = changelog.read_text(encoding="utf-8")
    m = re.search(r"(?ms)^##\s+\[?" + re.escape(version) + r"\]?[^\n]*\n(.*?)(?=^##\s+|\Z)", text)
    if not m:
        return f"JpAi 字幕工坊 v{version}"
    return m.group(1).strip() or f"JpAi 字幕工坊 v{version}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--exe", required=True, type=Path)
    ap.add_argument("--output-dir", required=True, type=Path, help="Directory to receive manifest and a stable ASCII-named EXE")
    ap.add_argument("--oss-base", default=os.environ.get("JPAI_OSS_BASE", "https://fryappstore.oss-cn-beijing.aliyuncs.com/jpai"))
    ap.add_argument("--repo", default="locolocoer/translater")
    ap.add_argument("--changelog", type=Path, default=ROOT / "CHANGELOG.md")
    ap.add_argument("--notes", default="")
    ap.add_argument("--notes-output", type=Path, default=None)
    ap.add_argument("--installer", type=Path, default=None)
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    version = args.version.lstrip("v")
    tag = args.tag or f"v{version}"
    asset_name = f"JpAi-Studio-v{version}.exe"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    release_exe = args.output_dir / asset_name
    if release_exe.resolve() != args.exe.resolve():
        shutil.copy2(args.exe, release_exe)
    notes = args.notes.strip() or notes_from_changelog(args.changelog, version)
    if args.notes_output is not None:
        args.notes_output.parent.mkdir(parents=True, exist_ok=True)
        args.notes_output.write_text(notes + "\n", encoding="utf-8")
    oss_base = args.oss_base.rstrip("/")
    manifest = {
        "schema": 1,
        "version": version,
        "tag": tag,
        "published_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "notes": notes,
        "asset": {
            "name": asset_name,
            "size": release_exe.stat().st_size,
            "sha256": sha256(release_exe),
            "urls": [
                f"{oss_base}/releases/v{version}/{asset_name}",
                f"https://github.com/{args.repo}/releases/download/{tag}/{asset_name}",
            ],
        },
    }
    if args.installer is not None:
        manifest["installer"] = {"name": args.installer.name, "size": args.installer.stat().st_size, "sha256": sha256(args.installer),
                                 "urls": [f"{oss_base}/releases/v{version}/{args.installer.name}", f"https://github.com/{args.repo}/releases/download/{tag}/{args.installer.name}"]}
    out = args.output_dir / "latest.json"
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"EXE: {release_exe} ({manifest['asset']['size']} bytes, sha256 {manifest['asset']['sha256']})")
    print(f"Manifest: {out} version {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Verify that a release tag matches src/jpai_release.py."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_version() -> str:
    text = (ROOT / "src" / "jpai_release.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("Cannot read APP_VERSION from src/jpai_release.py")
    return m.group(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="", help="Git tag such as v1.1.0 (optional for a branch build)")
    args = ap.parse_args()
    version = read_version()
    if args.tag and args.tag.lstrip("vV") != version:
        print(f"ERROR: tag {args.tag} does not match APP_VERSION {version}; update both before tagging.")
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main())

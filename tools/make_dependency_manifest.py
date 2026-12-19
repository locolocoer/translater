#!/usr/bin/env python3
"""Build dependencies.json from engine/model build metadata."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine-meta", type=Path, required=True)
    ap.add_argument("--model-meta", type=Path, required=True)
    ap.add_argument("--oss-base", default="https://fryappstore.oss-cn-beijing.aliyuncs.com/jpai")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    engine = json.loads(args.engine_meta.read_text(encoding="utf-8"))
    model = json.loads(args.model_meta.read_text(encoding="utf-8"))
    base = args.oss_base.rstrip("/")
    for f in model["files"]:
        f["urls"] = [f"{base}/deps/faster-whisper-large-v3/{model['revision']}/{f['path']}"]
    manifest = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "engine": {
            "id": engine["id"], "release": engine["release"], "urls": [f"{base}/deps/{engine['artifact']}"],
            "size": engine["size"], "sha256": engine["sha256"], "extracted_size": engine["extracted_size"],
            "upstream_url": engine["upstream_url"], "upstream_size": engine["upstream_size"], "upstream_sha256": engine["upstream_sha256"],
        },
        "model": {
            "id": model["id"], "repository": model["repository"], "revision": model["revision"],
            "license": model.get("license", ""), "files": model["files"],
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}: engine {engine['size']} bytes, model {sum(f['size'] for f in model['files'])} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

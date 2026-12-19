#!/usr/bin/env python3
"""Build the public dependency manifest from verified CI build metadata."""
from __future__ import annotations
import argparse, json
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
    model_meta = json.loads(args.model_meta.read_text(encoding="utf-8"))
    base = args.oss_base.rstrip("/")
    models = []
    for m in model_meta["models"]:
        m = dict(m)
        m["files"] = [dict(f, urls=[f"{base}/models/{m['folder']}/{m['revision']}/{f['path']}"]) for f in m["files"]]
        models.append(m)
    large = next((m for m in models if m["short"] == "whisper-large-v3"), None)
    manifest = {
        "schema": 1, "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "engine": {"id": engine["id"], "release": engine["release"], "urls": [f"{base}/deps/{engine['artifact']}"],
                   "size": engine["size"], "sha256": engine["sha256"], "extracted_size": engine["extracted_size"],
                   "upstream_url": engine["upstream_url"], "upstream_size": engine["upstream_size"], "upstream_sha256": engine["upstream_sha256"]},
        "model": large, "models": models,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}: {len(models)} models, total {sum(m['total_size'] for m in models)} bytes")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())

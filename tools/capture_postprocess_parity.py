"""Developer-only: dump real reference ASR candidates before/after Rust-port targets."""
import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--clip", required=True)
parser.add_argument("--out-dir", required=True)
args = parser.parse_args()
root = Path(args.superwhisper)
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))
sys.path.insert(0, str(root / "app"))

import jvt_asr.pipeline as pipeline

out = Path(args.out_dir)
out.mkdir(parents=True, exist_ok=True)
original_filter = pipeline.filter_candidates
original_dedupe = pipeline.deduplicate_records


def dump_records(name, records):
    serial = []
    for r in records:
        serial.append({k: (float(v) if isinstance(v, (int, float)) else v) for k, v in r.items()})
    (out / name).write_text(json.dumps(serial, ensure_ascii=False, indent=2), encoding="utf-8")


def wrapped_filter(records):
    dump_records("candidates.json", records)
    kept, rejected = original_filter(records)
    dump_records("filtered.json", kept)
    (out / "rejected.json").write_text(json.dumps(rejected, indent=2), encoding="utf-8")
    return kept, rejected


def wrapped_dedupe(records):
    dump_records("before-dedupe.json", records)
    final = original_dedupe(records)
    dump_records("final-records.json", final)
    return final


pipeline.filter_candidates = wrapped_filter
pipeline.deduplicate_records = wrapped_dedupe
raise SystemExit(pipeline.run_pipeline(args.clip))

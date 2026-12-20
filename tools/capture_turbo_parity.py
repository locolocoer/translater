"""Developer-only: reference faster-whisper raw-PCM word timestamps for native comparison."""
import argparse
import json
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--input-f32", required=True)
parser.add_argument("--output", required=True)
args = parser.parse_args()
root = Path(args.superwhisper)
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))
sys.path.insert(0, str(root / "runtime" / "cuda"))

import numpy as np
from faster_whisper import WhisperModel

audio = np.fromfile(args.input_f32, dtype="<f4")
started = time.perf_counter()
model = WhisperModel(str(root / "models" / "whisper" / "large-v3-turbo"), device="cuda", compute_type="float16")
loaded = time.perf_counter()
segments, info = model.transcribe(
    audio, language="ja", task="transcribe", beam_size=5, best_of=5, temperature=0.0,
    condition_on_previous_text=True, vad_filter=False, word_timestamps=True, without_timestamps=False,
)
result = []
for seg in segments:
    result.append({
        "start": seg.start, "end": seg.end, "text": seg.text,
        "words": [{"start": w.start, "end": w.end, "word": w.word, "probability": w.probability}
                  for w in (seg.words or [])],
    })
finished = time.perf_counter()
Path(args.output).write_text(json.dumps({"load_s": loaded - started, "decode_s": finished - loaded, "segments": result}, ensure_ascii=False, indent=2), encoding="utf-8")
print("load", round(loaded - started, 3), "decode", round(finished - loaded, 3), "segments", len(result), "words", [len(x["words"]) for x in result], flush=True)

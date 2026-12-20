"""Developer-only: capture reference ClearVoice input/output float32 waveforms."""
import argparse
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--clip", required=True)
parser.add_argument("--out-dir", required=True)
args = parser.parse_args()
root = Path(args.superwhisper)
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))
sys.path.insert(0, str(root / "app"))

import numpy as np
from faster_whisper.audio import decode_audio
from jvt_asr.audio import enhance_audio_for_vad
from jvt_asr.config import SAMPLE_RATE

out = Path(args.out_dir)
out.mkdir(parents=True, exist_ok=True)
wave = np.asarray(decode_audio(args.clip, sampling_rate=SAMPLE_RATE), dtype=np.float32)
wave.tofile(out / "input.f32")
print("input", wave.shape, wave.dtype, "seconds", len(wave) / SAMPLE_RATE, flush=True)
started = time.perf_counter()
enhanced = np.asarray(enhance_audio_for_vad(wave), dtype=np.float32)
print("enhanced", enhanced.shape, enhanced.dtype, "seconds", round(time.perf_counter() - started, 3), flush=True)
print("stats", float(enhanced.min()), float(enhanced.max()), float(enhanced.std()), flush=True)
enhanced.tofile(out / "reference-enhanced.f32")

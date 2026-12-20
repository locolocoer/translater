"""Developer-only: capture reference Silero frame probabilities and VAD regions."""
import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--enhanced-f32", required=True)
parser.add_argument("--out-dir", required=True)
args = parser.parse_args()
root = Path(args.superwhisper)
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))
sys.path.insert(0, str(root / "app"))

import numpy as np
from faster_whisper import vad as fw_vad
from jvt_asr.vad import run_silero_dual_pass

audio = np.fromfile(args.enhanced_f32, dtype="<f4")
model = fw_vad.SileroVADModel(str(Path(fw_vad.__file__).parent / "assets" / "silero_vad_v6.onnx"))
window = 512
pad = (window - len(audio) % window) % window
padded = np.pad(audio, (0, pad))
probs = np.asarray(model(padded), dtype=np.float32)
out = Path(args.out_dir)
probs.tofile(out / "probs.f32")
result = run_silero_dual_pass(audio.astype(np.float32, copy=False))
payload = {
    "audio_samples": len(audio),
    "padded_samples": len(padded),
    "probabilities": len(probs),
    "primary": result["primary"],
    "sensitive": result["sensitive"],
    "combined": result["regions"],
}
(out / "reference-vad.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
print({k: (len(v) if isinstance(v, list) and k != "probabilities" else v) for k, v in payload.items()}, flush=True)
print("prob range", float(probs.min()), float(probs.max()), flush=True)

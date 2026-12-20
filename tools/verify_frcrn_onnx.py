"""Developer-only parity check between reference FRCRN/Torch and exported ONNX."""
import argparse
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--onnx", required=True)
args = parser.parse_args()
root = Path(args.superwhisper)
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))

import numpy as np
import torch
import onnxruntime as ort
from clearvoice.network_wrapper import network_wrapper

original = network_wrapper.load_args_se


def portable(self):
    original(self)
    self.args.checkpoint_dir = str(root / "checkpoints" / "FRCRN_SE_16K")


network_wrapper.load_args_se = portable
try:
    holder = network_wrapper()("speech_enhancement", "FRCRN_SE_16K")
    model = holder.model.cuda().eval()
finally:
    network_wrapper.load_args_se = original

so = ort.SessionOptions()
so.intra_op_num_threads = 4
sess = ort.InferenceSession(args.onnx, so, providers=["CPUExecutionProvider"])
print("ort providers", sess.get_providers(), "input", sess.get_inputs()[0].shape, sess.get_inputs()[0].type, flush=True)

rng = np.random.default_rng(1234)
for n in (16000, 32000, 160000):
    wave = (rng.standard_normal(n, dtype=np.float32) * 0.05)
    with torch.no_grad():
        ref = model.inference(torch.from_numpy(wave).cuda().unsqueeze(0)).cpu().numpy().reshape(-1)
    started = time.time()
    got = sess.run(None, {sess.get_inputs()[0].name: wave[None, :]})[0].reshape(-1)
    elapsed = time.time() - started
    diff = np.abs(ref - got)
    denom = float(np.sqrt(np.sum(ref * ref) * np.sum(got * got))) or 1.0
    corr = float(np.sum(ref * got) / denom)
    print(f"n={n} ref_len={len(ref)} got_len={len(got)} max_abs={float(diff.max()):.3e} mean_abs={float(diff.mean()):.3e} corr={corr:.9f} ort_cpu_s={elapsed:.2f}", flush=True)

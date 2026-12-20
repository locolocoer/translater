"""Developer-only: trace reference ClearVoice FRCRN to TorchScript for Rust tch."""
import argparse
import sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--output", required=True)
args = parser.parse_args()
root = Path(args.superwhisper)
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))

import torch
import torch.nn as nn
from clearvoice.network_wrapper import network_wrapper


class Exportable(nn.Module):
    def __init__(self, inner):
        super().__init__()
        self.inner = inner

    def forward(self, waveform):
        # [B=1, T] -> [B=1, T], the contract of decode_one_audio_frcrn_se_16k.
        return self.inner.inference(waveform.unsqueeze(0)).unsqueeze(0)


original = network_wrapper.load_args_se


def portable(self):
    original(self)
    self.args.checkpoint_dir = str((root / "checkpoints" / "FRCRN_SE_16K").resolve())


network_wrapper.load_args_se = portable
try:
    holder = network_wrapper()("speech_enhancement", "FRCRN_SE_16K")
    inner = holder.model.cpu().eval()
finally:
    network_wrapper.load_args_se = original

wrapper = Exportable(inner).eval()
dummy = torch.randn(1, 16000, dtype=torch.float32)
with torch.no_grad():
    traced = torch.jit.trace(wrapper, dummy, check_trace=True)
traced.save(args.output)
size = Path(args.output).stat().st_size
print("saved", args.output, size, flush=True)

loaded = torch.jit.load(args.output, map_location="cpu").eval()
with torch.no_grad():
    for n in (16000, 32000, 271200):
        wave = torch.randn(1, n, dtype=torch.float32)
        ref = wrapper(wave)
        got = loaded(wave)
        diff = (ref - got).abs()
        print("length", n, "shape", tuple(got.shape), "max_abs", float(diff.max()), "mean_abs", float(diff.mean()), flush=True)

"""Developer-only: export the reference ClearVoice FRCRN model to ONNX.

Run with the SuperWhisper bundled Python after installing `onnx` and
`onnxscript` into an isolated directory. The shipped app never runs Python.
"""
import argparse
import os
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--superwhisper", required=True)
parser.add_argument("--onnx-deps", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--length", type=int, default=16000)
parser.add_argument("--fixed", action="store_true", help="export fixed --length instead of dynamic time")
args = parser.parse_args()

root = Path(args.superwhisper)
sys.path.insert(0, str(Path(args.onnx_deps)))
sys.path.insert(0, str(root / "runtime" / "python" / "Lib" / "site-packages"))

import torch
import torch.nn as nn
from clearvoice.network_wrapper import network_wrapper


class Exportable(nn.Module):
    def __init__(self, inner):
        super().__init__()
        self.inner = inner

    def forward(self, waveform):
        # decode_one_audio_frcrn_se_16k calls the model's `.inference`.
        return self.inner.inference(waveform.unsqueeze(0)).unsqueeze(0)


checkpoint_dir = root / "checkpoints" / "FRCRN_SE_16K"
original_load_args = network_wrapper.load_args_se


def portable_args(self):
    original_load_args(self)
    self.args.checkpoint_dir = str(checkpoint_dir.resolve())


network_wrapper.load_args_se = portable_args
try:
    wrapper = network_wrapper()
    holder = wrapper("speech_enhancement", "FRCRN_SE_16K")
    inner = holder.model.cuda().eval()
finally:
    network_wrapper.load_args_se = original_load_args

print("exporting", type(inner).__name__, "parameters", sum(p.numel() for p in inner.parameters()), flush=True)
dummy = torch.randn(1, args.length, device="cuda", dtype=torch.float32)
with torch.no_grad():
    reference = inner.inference(dummy)
print("reference", tuple(reference.shape), float(reference.abs().mean()), float(reference.std()), flush=True)

out = Path(args.output)
out.parent.mkdir(parents=True, exist_ok=True)
started = time.time()
# Legacy TorchScript exporter handles this convolution-only model without
# changing inference code or downloading weights.
torch.onnx.export(
    Exportable(inner), dummy, str(out), input_names=["waveform"], output_names=["enhanced"],
    dynamic_axes=None if args.fixed else {"waveform": {1: "length"}, "enhanced": {1: "length"}},
    opset_version=17, do_constant_folding=True, dynamo=False,
)
print("exported", out, out.stat().st_size, "seconds", round(time.time() - started, 1), flush=True)

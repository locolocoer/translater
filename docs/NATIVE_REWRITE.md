# SuperWhisper → Rust native engine: work log

Production v2.5.1 keeps the Rust GUI / DeepSeek path and offers the reference
pipeline through its portable Python runtime. The goal of this work log is a
second, native backend with **no Python process**. Compiled inference runtimes
(LibTorch, ONNX Runtime / Silero, CTranslate2 or whisper.cpp, llama.cpp) are
allowed; their orchestration and all data processing belong in Rust.

Reference root used for measurements:
`D:\baidudown\AI视频中文字幕生成工具\SuperWhisper\SuperWhisper`.

## 1. ClearVoice FRCRN experiments

### ONNX route (works, not fast enough yet)

- `tools/export_frcrn_onnx.py`: exported reference FRCRN (13,963,604
  parameters) with TorchScript ONNX exporter. Dynamic model 57,445,783 bytes.
- `tools/verify_frcrn_onnx.py`: Torch CUDA vs ORT CPU on random inputs
  (scale 0.05):

  | samples | max abs | mean abs | cosine correlation |
  |---:|---:|---:|---:|
  | 16,000 | 5.19e-5 | 3.28e-6 | 0.9999816 |
  | 32,000 | 9.45e-5 | 3.10e-6 | 0.9999422 |
  | 160,000 | 9.33e-5 | 2.78e-6 | 0.9999643 |

- Native Rust probe (`ort = 2.0.0-rc.15`, ndarray input) with DirectML produced
  correct outputs. Warm inference:

  | samples | warm ms |
  |---:|---:|
  | 16,000 | ~510 |
  | 32,000 | ~1,120 |
  | 160,000 | ~5,030 |
  | 512,000 | ~16,915 |

  First run per shape adds ~1.5–2 seconds. This is far below reference CUDA
  throughput.
- ORT CUDA EP (`ort` features `cuda,directml`) with the reference CUDA DLLs on
  PATH ran correctly but took ~4.7–4.9 seconds for 32,000 samples warm. Not
  competitive.
- Exporting a static 512,000-sample graph was attempted; tracing exceeded 5
  minutes / ~8 GB RAM and was stopped. Do not retry unbounded static export
  without a different strategy.
- A later optimization idea is DirectML with a dimension override, but current
  measurements strongly favour the Torch native route below.

### Rust `tch` + TorchScript route (selected for ClearVoice)

- `tools/export_frcrn_torchscript.py` traces the reference wrapper on CPU.
  Artifact `frcrn_traced.pt` is 59,939,160 bytes.
- Reloaded TorchScript on CPU for lengths 16000, 32000, 271200: reference and
  traced outputs matched element-for-element (max abs 0.0). For 271,200 input
  samples the network returns 271,040 samples; the reference enhancer's outer
  chunk logic handles this crop/padding window.
- `tch = 0.20.0` links against bundled Python PyTorch 2.8 headers/libs using
  `LIBTORCH=<...>\site-packages\torch`; `tch 0.22` expects PyTorch 2.9 APIs and
  fails compiling against 2.8. TorchScript files were produced by exact bundled
  PyTorch 2.8, so use the same DLL version when loading.
- **Windows critical fix:** the MSVC linker dropped `torch_cuda.dll` from the
  import table because the CPU path referenced no CUDA symbol. CUDA reported
  zero devices until Rust explicitly `LoadLibrary`'d
  `<torch>\lib\torch_cuda.dll` (kept alive for the process lifetime). Leaking
  that library handle is deliberate; dropping it before Torch's global
  destructors caused `0xC0000005` at process exit.
- PATH must include `<torch>\lib`, `<torch>\bin`, and the reference CUDA runtime
  directory. `TORCH_LIB_DIR` was a probe-only env pointing at `<torch>\lib`.

Native Rust `tch` GPU timings after warm-up (four identical-shape calls):

| samples | run 1 | run 2 | warm run 3/4 |
|---:|---:|---:|---:|
| 32,000 | 1,825 ms | 3,495 ms | 71 / 65 ms |
| 271,200 | 1,639–2,224 ms | 3,297–4,398 ms | 573–577 ms |
| 512,000 | 2,633 ms | 6,247 ms | 1,213–1,218 ms |

Model load was ~0.6–1.0 s. Reference ClearVoice reported ~1.1–1.4 s for a real
12-second chunk including its outer 30s core + 1s context handling, so warm
Rust `tch` is in the same class. First calls are slower while CUDA/cuDNN selects
algorithms. Repeated GPU outputs vary by a few ppm; parity acceptance should use
tolerance, not byte equality.

### Full enhanced-waveform parity (round 3)

`tools/capture_clearvoice_parity.py` decoded a real 12-second MP4 selection to
271,209 float32 samples and captured reference `enhance_audio_for_vad` output.
Rust `tch` then reproduced the reference's outer decoding protocol:

- 30s core (480,000 samples) + 1s context on both sides.
- FRCRN decoder's own padding rule for its 1s window / 0.75s stride.
- crop the enhanced tensor to the core, zero-pad a short final tensor, return
  exactly the input sample count.

The real input was 271,209 samples, decoder-padded to 290,418, neural output
290,240, cropped to 271,209. Comparison with the reference enhanced waveform:

| metric | value |
|---|---:|
| max absolute error | 1.317e-5 |
| mean absolute error | 3.164e-7 |
| cosine correlation | 0.999999999928 |
| reference std / Rust std | 0.05933211 / 0.05933201 |

Rust `tch` loaded model in 726ms and completed the real chunk in 1,956ms first
call (2.68s total). The reference Python enhancement function measured 6.48s
for that capture including its model initialization; its printed enhance time
alone was 1.2s. So native Rust ClearVoice is functionally equivalent within
GPU float tolerance and same performance order. No Python process was started
by the Rust binary during inference.

## 2. Silero VAD native port (round 4)

- Reference model: bundled `faster_whisper/assets/silero_vad_v6.onnx`, 1,245,151
  bytes. It is tiny and runs on CPU in the reference.
- `native/silero-probe`: Rust `ort` feeds the same 576-sample frames (512 frame
  samples + 64-sample context), zero initial h/c [1,1,128], and obtains the
  `speech_probs` output. On the reference-enhanced real clip: 271,360 padded
  samples, 530 frames, native run ~20 ms.
- Frame probability parity: 530/530 values **bit-exact**, max abs error 0.0.
- `native/vad-core`: pure Rust port of faster-whisper's hysteresis state
  machine (`get_speech_timestamps`) and SuperWhisper's dual-pass wrapper.
  Constants: primary threshold 0.35, min speech 120ms, silences 350ms,
  padding 500ms; sensitive threshold 0.18, 80ms, 250ms, 700ms; both max 15s;
  merge gap 150ms; recovery gaps >=0.8s with 8s windows / 2s overlap, RMS
  gate 0.0005.
- Real-clip parity:

  | output | reference | Rust | result |
  |---|---|---|---|
  | primary | 7 regions | 7 regions | exact start/end arrays |
  | sensitive | 6 regions | 6 regions | exact start/end arrays |
  | combined | [(0,48576),(76352,271209)] | same | exact |
  | uncovered gap / recovery window | (48576,76352) | (48576,76352) | exact |

  Primary: `0,18240;22208,41280;79552,114496;121024,154368;154368,169728;169728,195584;195584,271209`.
  Sensitive: `0,48576;76352,114944;114944,157952;157952,171008;171008,194048;194048,271209`.
  Combined: `0,48576;76352,271209`.

## 3. CTranslate2 / turbo native Rust probe (round 5)

- `native/ct2-probe` uses `ct2rs 0.12.0` (Rust bindings around CTranslate2),
  default features disabled, features `whisper,ruy` for the first CPU probe.
  The crate includes the CTranslate2 C++ source submodule. Build requires
  CMake (found in Visual Studio 18) on PATH.
- First link failed mixing static CRT `sentencepiece` with dynamic Rust CRT.
  Following the ct2rs README, rebuilding with
  `RUSTFLAGS="-C target-feature=+crt-static"` links successfully. Total rebuild
  was about four minutes. Probe release executable ~8.4 MB (CTranslate2
  statically linked; weights are external).
- The Rust probe loaded the actual reference
  `models\whisper\large-v3-turbo` directory (`Whisper::new`, CPU float32) in
  ~3.9s. It accepted decoded raw PCM directly as a Rust `Vec<f32>`.
- On VAD region 0 (48,576 samples, 3.036s), native `generate_segments` with
  language `ja`, beam_size 5, returned one segment 0.020–1.420s, text
  「もう一度飲むことができました」 (14 Japanese characters), word
  probability ~0.2835. This confirms the real weights, tokenizer and
  CTranslate2 inference run without Python. It differs from the reference
  candidate, which supplies its own initial prompt and additional decoding
  settings not yet exposed through this simple ct2rs probe.
- **CPU performance is not viable:** transcription alone took 60.7 seconds for
  that 3-second region. Product native backend needs the CUDA build.
- **Alignment caveat:** ct2rs `Segment.words` returned only one entry covering
  the whole 0.020–1.420s phrase for Japanese, not sub-phrase word boundaries.
  The reference Python faster-whisper feeds these into 0.45s-gap splitting.
  Before claiming split parity, inspect ct2rs token/alignment output and, if
  needed, implement alignment refinement from CTranslate2 token timings in
  Rust rather than assuming `words` has the same granularity.
- Reference full ASR capture for the 12-second MP4 took ~13.4 seconds on CUDA
  and wrote four SRT cues (279 bytes).

## 4. CUDA CTranslate2 via bundled native DLL (round 6)

### Source CUDA build blocked by host compiler

- The reference's `ctranslate2.dll` is version 4.9.0 CUDA-enabled; ct2rs-sys
  0.12.0 bundles CTranslate2 source 4.9.2.
- Enabling `ct2rs` features `cuda,cuda-dynamic-loading` with system CUDA 12.8
  launched nvcc, but CMake's default Visual Studio generator could not find a
  CUDA toolset for VS18. Switching to VS developer environment + Ninja reached
  nvcc, which refuses MSVC 19.51 (supports only versions < 1950).
  `-allow-unsupported-compiler` plus `-D__NV_NO_HOST_COMPILER_CHECK` got past
  the header guard but `cudafe++` then died with `0xC0000005`. This source
  build path is abandoned on this machine; do not treat it as usable.

### Working native reuse of bundled CUDA DLL

- Generated `ctranslate2.def` from `dumpbin /exports` (13,913 exports) and an
  x64 import library `ctranslate2.lib` via MSVC `lib.exe`.
- Used a workspace copy of `ct2rs-sys` in `system` mode, removing only the
  separate `cpu_features` link (contained in the DLL) and the static
  cudart/cublas flags (CUDA loading is already inside the bundled DLL).
  Features: `whisper,system`; `ct2rs-sys` dynamic-loading feature made local.
- Linked Rust executable is 4.4 MB and dynamically depends on the reference's
  `ctranslate2.dll` + CUDA libraries; no Python interpreter is loaded or run.
- Runtime PATH: bundled `ctranslate2` dir, bundled `torch\lib` for CUDA/cuDNN
  dependencies, reference `runtime\cuda`, then normal PATH.
- Rust configured `Device::CUDA`, `ComputeType::FLOAT16`, same as reference
  faster-whisper.

### Real measurements (RTX 4070 Laptop GPU)

| task | native Rust ct2rs GPU |
|---|---:|
| model load | 1.29–1.30 s |
| VAD region 0: 3.036s / 48,576 samples, first call | 933 ms |
| full decoded clip: 16.951s / 271,209 samples | 602 ms |

- CPU vs GPU on region 0 produced identical text and times
  (0.020–1.420s); word probability differed only at ~5th decimal
  (0.28351 CPU / 0.28344 GPU).
- Full raw clip run produced one segment 0.020–16.360s, 40 Japanese chars,
  7 word entries. This is a raw model test; reference additionally applies its
  VAD region offsets, word-gap splitting, hallucination filters and dedupe.
- Sampled `nvidia-smi` GPU used during the full run peaked at 4,335 MiB;
  after exit baseline was 2,043 MiB, so incremental peak was about
  2,292 MiB (~2.24 GiB), including CUDA context.
- **Remaining alignment gap:** ct2rs grouped Japanese text into coarse chunks
  (7 word entries for 40 chars). It cannot feed the reference's 0.45s word-gap
  splitter directly. Raw CTranslate2 alignment/token timings or a Japanese
  token splitter must be implemented and validated before claiming split
  parity.

## 5. Japanese token alignment experiment (round 7)

### Reference algorithm

faster-whisper tokenizer.py `split_tokens_on_unicode` is used for `ja` (and
other no-space languages): starting from each token, progressively decode the
token IDs until the accumulated string contains no Unicode replacement
character; that boundary is one “word”. Then `merge_punctuations` appends
closing/full-width punctuation (`"'.。,，!！?？:：”)]}、`) to the previous word
unless the previous word ends with a space. This gives many short Japanese
units; the reference pipeline later splits segments at word gaps >=0.45s.

### Patch to vendored ct2rs

- Stock ct2rs only starts a new word at space-like tokens or ASCII punctuation,
  so Japanese collapsed to one word covering a phrase.
- Workspace source `native/ct2rs-japanese-patch/whisper.rs` and `hf.rs` add raw
  token-ID decoding through the Hugging Face tokenizer and, for
  `zh/ja/th/lo/my/yue`, group at complete-Unicode token boundaries while
  skipping timestamp/special tokens. It also adds the reference append
  punctuation policy. (Merged probability currently uses a conservative
  approximation; not yet equality-tested.)
- Native Rust GPU time remained ~598ms for the full 16.951s PCM. The text still
  concatenates to 40 Japanese characters (exactly the stock ct2rs decoded text).

### Reference vs native, same raw full PCM, ja / beam 5 / word timestamps

| | reference faster-whisper Python | Rust ct2rs + patch |
|---|---:|---:|
| decode time | 0.596s | 0.598s |
| model load | 1.276s | ~1.269s |
| segments | 7 | 1 |
| word entries | 32 | 31 |
| decoded text chars | 41 | 40 |

The reference with `condition_on_previous_text=True` and temperature fallback
settings produced an extra interjection 「ね」 absent from the simple ct2rs
probe output. Native first word boundary also differed (0.02s vs 1.32s) and
some later boundaries differ. **This is not parity yet.** Still, granularity
moved from 7 coarse chunks to 31 Unicode units and the remaining differences
are now concrete: restore reference decoder options/temperature fallback and
validate token-to-alignment index mapping (timestamp/special token offset).
The shared `tools/capture_turbo_parity.py` captures the Python baseline.

## 6. Pure Rust candidate filtering + deduplication (round 8)

- `native/postprocess-core` implements SuperWhisper's reference logic with no
  Python: NFKC/case-normalization, prompt-echo detection, pathological
  repetition checks, weak boilerplate hallucination rules, repeated and
  adjacent boilerplate clusters, WINDOW-ASR confidence gates, Ratcliff/Obershelp
  style similarity, overlap/containment matching, quality-ranked dedupe and
  stable temporal ordering.
- `tools/capture_postprocess_parity.py` monkeypatches the reference pipeline to
  dump real records entering filtering/dedupe and expected outputs.
- Real 12s clip: reference raw candidates 5 → filtered 4 → final 4.
  Rejection counts: repetition 1, all other categories 0. Rust kept records,
  all rejection counts, final records text/timing/confidence values match the
  Python reference **exactly**.
- Synthetic real-API records (18) exercise empty/invalid timing, repetition,
  repeated/adjacent boilerplate, WINDOW low confidence and long-weak gates,
  overlapping duplicate replacement preferring VAD/higher quality, and
  non-duplicate similar-timed lines. Reference vs Rust kept=7/final=6 and every
  rejection count match **exactly**.
- Fixtures are stored under `native/postprocess-core/tests/data`; two Rust
  integration tests compare deserialized records and counts directly to those
  reference outputs and pass.
- Caveat: a standalone `boilerplate_hallucination` rejection was not isolated
  in the synthetic set because repeated occurrences get rejected by the
  repeated-boilerplate rule first. That direct branch is implemented and
  shares the verified confidence rules, but should gain a dedicated single-
  occurrence fixture in a later round.

## 7. Word-gap sentence split and SRT writer (round 9)

- `native/segment-core` ports `_split_segment_by_word_gaps` and
  `subtitle.format_timestamp`/SRT writing to pure Rust.
- Behavior: trim words, reject invalid/out-of-segment word timings, sort by
  start/end, start a new record whenever next.start − previous.end >= 0.45s.
  Text is concatenated per group; reconstruction is compared with the original
  segment ignoring whitespace. Empty grouping or reconstruction mismatch falls
  back to the unmodified original segment (same conservative reference rule).
  Output timing is offset and clipped to valid bounds.
- Reference fixture: feeding the patched native ct2rs 31-word/1-segment full
  clip output into Python `_split_segment_by_word_gaps` gave **11 records**.
  Rust split the same words into **11 records** with every start/end/text/
  source field identical. Both generated **499-byte SRT with UTF-8 BOM**, and
  the files matched byte-for-byte. Reference's confidence placeholder fields
  (`avg_logprob=-10`, `no_speech_prob=0`, `compression_ratio=0`) are not yet
  part of this small segment struct; production assembly must carry the real
  confidence metadata for WINDOW filters.
- Tests cover the 0.45s threshold, a .46s split, reconstruct mismatch fallback
  to original text, and timestamp formatting. Two integration tests pass.

## 8. Unified native runner prototype (round 10)

- `native/runner` assembles the verified native components into one Rust
  executable flow: raw f32le 16k PCM → native tch ClearVoice → Silero helper
  → pure-Rust dual VAD/combine/recovery → patched ct2rs CUDA turbo with
  Japanese Unicode word groups → Rust word-gap split → Rust confidence
  filters/dedupe → Rust SRT writer.
- The Silero inference remains a separate already-built native Rust helper
  (`ort-probe.exe`, ~24 MB) invoked as a child because compiling a second copy
  of the downloaded ONNX Runtime crate inside the runner stalled on its build
  download. It launches no Python. The unified runner itself is ~5.27 MB and
  dynamically uses reference LibTorch/CTranslate2/CUDA DLLs.
- Build environment: `LIBTORCH=<reference torch>`, `RUSTFLAGS="-C
  target-feature=+crt-static"`; local patched ct2rs-sys + generated
  ctranslate2 import library. Runtime PATH needs reference `ctranslate2`,
  `torch\lib`, `torch\bin`, `runtime\cuda`. Runner command:
  `jpai-native-runner.exe audio.f32 <SuperWhisperRoot> frcrn_traced.pt out.srt
  <path-to-native-Silero-helper.exe>`.
- **Actual real-clip run succeeded**, exit code 0, wall epoch 6.65s for
  16.951s PCM, without starting Python. Reported numbers:

  | stage | measured |
  |---|---:|
  | FRCRN TorchScript load | 591 ms |
  | ClearVoice enhance one chunk | 1,545 ms |
  | Silero frames 530 | 929 ms |
  | dual VAD merge | 2.5 ms |
  | turbo model load | 1,214 ms |
  | VAD region 0..48576 transcribe | 359 ms |
  | VAD region 76352..271209 transcribe | 372 ms |
  | recovery 48576..76352 transcribe | 219 ms |

- **Not yet quality-equivalent:** the simple ct2rs runner produced 9 final
  cues / 452-byte SRT; reference Python on this clip produced 4 cues / 279
  bytes. The native pipeline did not yet restore reference `initial_prompt`,
  decoder temperature fallback / previous-text behavior, or propagate true
  segment confidence metadata. Its word boundaries inherited the known
  remaining alignment differences. Filters therefore rejected 0 candidates
  natively, whereas the real reference run rejected one repetition candidate.
  This is a working architecture prototype, not a product-ready battery.

## 9. Remaining native work

- [ ] Move the tch probe into the product crate behind an optional native
      backend feature; package/provision the required native LibTorch subset
      (large). Keep existing built-in engine default.
- [x] Port reference audio.py chunking (16 kHz mono, 30 s core + 1 s context,
      crop/pad), and compare the entire enhanced waveform with reference
      (real 271,209-sample clip: max abs 1.317e-5, mean abs 3.164e-7).
- [ ] Native Silero VAD model + Rust dual-threshold merge, split, gap recovery,
      RMS gate. **Model inference bit-exact; region merge/split/recovery arrays
      exact on real clip.** Energy-gate helper added; multi-chunk real audio
      recovery (>15s regions, multiple recovery windows) still needs coverage.
- [ ] Native CTranslate2 or whisper.cpp backend for large-v3-turbo with word
      timestamps and decoder parity tests. CPU and CUDA-via-bundled-DLL
      ct2rs both run real weights; GPU is ~65x faster than CPU on the first
      3s region. Finer Japanese word alignment and full reference decoder
      options (initial prompt etc.) remain.
- [ ] Port word-gap split, confidence filters, repetition/boilerplate checks,
      overlap dedupe, SRT writer from Python to Rust. **Confidence filters and
      overlap dedupe now match real + synthetic reference outputs exactly.**
      Japanese Unicode token grouping prototype exists; decoder options and
      exact boundaries still differ from Python reference. **Word-gap splitting
      and SRT writer now match the reference on the native word fixture.**
      Confidence metadata still needs to be propagated from the native ASR.
- [ ] Native llama.cpp management/binding for Qwen3-8B translation (optional
      full-offline mode); keep DeepSeek path.
- [ ] End-to-end real-clip parity (text/time/quality), speed, peak VRAM/RAM,
      no-Python environment test, packaging and release.
      Native end-to-end run exists (6.65s) but cue count/text differs
      (9 native vs 4 reference on this clip); decoder options, confidence
      propagation, alignment and packaging remain.

## 10. Developer-only export tooling

The Python files under `tools/export_frcrn_*.py` and
`tools/verify_frcrn_onnx.py` are build-time research scripts. They are not part
of the product, are not spawned by JpAi Studio, and require the reference
PyTorch environment. ONNX export needed an isolated onnx 1.17 / numpy 1.26
target because the bundled runtime's numpy is 1.26.

## 11. Initial prompt and alignment-token experiment (round 11)

- Added a native-only `generate_segments_with_prompt` to the workspace ct2rs
  fork. It encodes a reference-style initial prompt without BOS/EOS tokens,
  prepends `<|startofprev|>`, then the normal Whisper start/language/task
  prompt. Runner builds the reference base prompt and optional vocabulary.
- Packaged reference vocabulary is named `ja_adult_vocab.txt.txt`, while its
  loader asks for `ja_adult_vocab.txt`; the actual Python reference therefore
  uses the base initial prompt only (70 Unicode chars). Native matched that
  missing-file fallback and reported `vocab_file_found=false`.
- First prompt-enabled run (stock ct2rs alignment): **7 cues / 339 bytes**,
  down from 9 / 452 without prompt. All word recognition still differed in
  places and boundaries split phrases mid-word.
- Stock ct2rs passes timestamp/special tokens into CTranslate2 alignment.
  Native now filters those from `text_tokens`, then maps returned filtered
  token indices/probabilities back to original token positions. Alignment
  start sequence was corrected to standard start/lang/transcribe tokens, not
  the initial-prompt token sequence. Prompt stays on generation only.
- Real clip after these fixes: **6 cues / 305 bytes**, wall 8.71s (timings
  fluctuate with GPU/cache); reference remains 4 cues / 279 bytes. Text is
  closer and no repetition is reported, but native still splits continuous
  speech at comma/sentence boundaries that reference keeps together. Example:
  reference has one 20-char cue across the long phrase, native emits three
  cues. Word alignment and actual segment confidence metadata remain
  non-equivalent; no GUI integration/release was done in this round.

## 12. Product integration and v2.6.0 experimental release (round 12)

- Config accepts optional `recognition_engine = "superwhisper-native"`; default
  remains `builtin`. New `native_runtime_dir` (empty = `<install>\native`) plus
  native runner/Silero helper/FRCRN readiness. Native readiness deliberately
  checks only native DLLs/weights and assets, NOT `python.exe`, app bridge, or
  Python checkpoints. ffmpeg remains the common audio decoder.
- GUI Whisper settings offer **SuperWhisper 原生实验 · 无 Python（分段未等价）**,
  show native runtime status, and clearly label the experiment and current
  segmentation limitation. Existing SuperWhisper Python bridge and built-in
  FFX engine remain selectable. DeepSeek translation/quality/log path is
  unchanged after the native SRT comes back.
- Core native branch uses ffmpeg output WAV->Rust PCM f32 conversion, hidden
  child process with cancellation PID registration, explicit native DLL PATH,
  runner stdout propagated to the GUI job log, and runner stderr saved per job.
  New `--native-test <input> <log>` is a headless smoke entry for the same
  production branch.
- Installer v2.6.0 bundles the three native runtime payloads
  (`jpai-native-runner.exe`, `jpai-silero-helper.exe`, `frcrn_traced.pt`)
  under `<install>\native`. They are NOT committed to Git: CI downloads them
  from the hash-pinned native runtime release assets / OSS mirror
  `jpai/native/v1/`, verifies SHA-256 and stages `assets/native` for the
  build. Publish job mirrors them to OSS. NSIS uses solid LZMA to avoid map failure.
  The installer remains ~58 MB. v2.5.1 auto-update replacing only EXE does not
  add this directory; use the v2.6.0 installer/complete portable folder.
- Verified installed artifact in an isolated directory: exe version 2.6.0,
  all three payload SHA-256 hashes equal repo assets, silent install exit 0,
  `--native-test` via that installed exe exit 0 and produced 6-cue/305-byte
  SRT. Rust tests 10/10 pass.
- **Release claim is intentionally narrow:** an optional experimental native
  backend is integrated and packaged; it is NOT claimed equivalent to
  SuperWhisper reference (6/305 vs 4/279 on the test clip), no full local
  Qwen translation rewrite, no new long-form VRAM benchmark, and no claim
  “perfect”. Existing default engine/DeepSeek features retained.

## 13. On-demand native runtime provisioning (v2.6.1)

- v2.6.0 only bundled payloads in the full installer; an auto-updated old EXE
  had no `native` directory and selecting the native engine showed not-ready
  without downloading. This was a product oversight.
- Empty `native_runtime_dir` now prefers an existing complete `<install>\native`
  payload, otherwise uses writable `%LOCALAPPDATA%\JpAiStudio\native-runtime\v1`.
- Startup with the native engine already selected, or selecting it in settings,
  starts `updater::install_native_runtime` in the background. Settings shows
  progress/cancel/retry; Start automatically provisions if still missing.
- Three OSS-first (GitHub fallback) downloads: native runner (7,291,904),
  Silero native helper (24,374,272), FRCRN TorchScript weights (59,939,160),
  total 91,605,336 bytes. Existing correct files are skipped; `.part` resume,
  size/SHA-256 checks and atomic replacement are shared with the updater.
- Actual empty-directory downloader test: exit 0, 6.9 seconds, every hash matches
  the release assets. No user running app was terminated during this check.
- Scope: auto-provisions OUR native runner/helper/FRCRN weights only. Reference
  SuperWhisper CUDA/CTranslate2 libraries and its large-v3-turbo weights still
  come from the configured SuperWhisper root; the completed UI message tells
  the user if those are still missing.

## 14. Chinese-only output no longer leaves a visible Japanese sidecar (v2.6.2)

- Reported behavior: selecting Chinese still saved Japanese subtitles beside
  the video. Root cause was not recognition language: `run_job` deliberately
  copied the recognized Japanese source to `video.ja.srt` for future reuse,
  unconditionally and before translating. Chinese `.zh.srt` was a separate
  output; the extra Japanese file could be picked by a player or mistaken for
  the result.
- New generated Japanese sources go only to
  `%LOCALAPPDATA%\JpAiStudio\source-cache\<key>.ja.srt`, keyed by input path,
  size and modification time. Existing external `.ja.srt` sources remain
  reusable. After successful target output, a legacy visible sidecar is moved
  out only if its bytes equal the saved cache; arbitrary differing subtitles
  are never deleted.
- Real `run_job` with a local mock DeepSeek endpoint (no real API spending):
  reused legacy fixture produced only `sample.zh.srt` (317 bytes, six Chinese
  test cues), removed visible legacy copy, one private cache file; fresh run
  with actual native recognition took 7.28s, produced only `fresh.zh.srt`
  (317 bytes) plus one private cache file and no `.ja.srt` beside video.

## 15. Multilingual model selection for the native engine (v2.7.0)

- New `native_model` config, default `large-v3-turbo` (reference directory).
  Other supported aliases: large-v3, large-v2, large-v1, medium, small, base,
  tiny. They resolve to existing installed CTranslate2 packs under `models_dir`;
  English-only models are omitted from native selection. Missing multilingual
  models use the existing dependency installer; native model alias is passed to
  that installer instead of the built-in engine's separate selection.
- Updated native runner accepts optional sixth argument = model directory.
  Five-argument calls still use reference turbo. Core appends `native_model_dir`;
  logs/TaskResult show the chosen model and runner prints native_model_choice.
- Built-in faster-whisper packs lacked preprocessor_config.json and initially
  failed ct2rs load with os error 2. Fork now derives the standard Whisper
  frontend only when that file is absent, from model config num_mel_bins:
  80 filters for medium, 128 for large-v3. No model directory writes or weight
  copies. Explicit preprocessor_config.json remains authoritative.
- Real 16.951s PCM tests:
  - medium: native runner exit 0, 9.13s, 5 cues / 283 bytes. GUI job with real
    model selection, simulated DeepSeek and no cache: exit 0, 7.18s, log choice
    `faster-whisper-medium`, final only medium.zh.srt with 5 mock-Chinese cues.
  - large-v3: native runner exit 0, 12.38s, model load 3.86s, 9 cues / 476
    bytes. It worked with 128-mel inference but fragmentation on this clip was
    worse than medium/turbo; model size alone is not a quality guarantee.
- Runtime v2 pins: runner 7,319,040 bytes, SHA-256
  176809fcb494c3bee6584c8a78e5017dc5d50056453445e4be5e6c22a8450b57.
  Existing native_runtime_dir without this exact runner is not ready and auto
  provisioning replaces it. OSS/GitHub URLs moved to native/v2 and
  native-runtime-v2 so v2.6.x still pinned to v1 remains consistent.

## 16. Partial PCM salvage for damaged source audio (v2.7.1)

- Reproduced from a 69-minute real MP4 whose AAC stream became corrupt near
  181s. ffmpeg 6.1.1 emitted numerous AAC decode errors and interpreted a bad
  frame as 23 channels; mono conversion failed in auto_aresample with
  “Rematrix is needed between 23 channels and mono” and `Invalid argument`.
  `-err_detect ignore_err`, `-fflags +discardcorrupt`, `aac_fixed`, and seeking
  past 181s did not recover usable audio. Diagnostic PyAV/FFmpeg libs62 also
  emitted overwhelmingly bad frames with only a few isolated stereo frames
  after 180s, not a reliable continuous alternative for production.
- extract_audio now reads actual PCM before rejection. On ffmpeg non-zero exit,
  valid RIFF/WAVE with >=1s of time-aligned PCM is retained and a warning is
  written to the job. Normal successes and short failures unchanged.
- Real failed-source test via GUI extraction code: exit 0, 5,800,204-byte WAV,
  extracted duration 181.25s; warning states decoded 03:01 / source 01:09:16,
  ffmpeg code -22, subtitles only cover beginning. JobResult.warning propagates
  to a persistent amber result card, not just the job log.
- Scope: this is a transparent partial-result fallback for irrecoverably
  damaged audio, not a claim that subtitles cover the entire video.

## 17. Reset stale job view when selecting a new input (v2.7.2)

- Live UI inspection after a failed/damaged-source attempt showed the filename
  had changed to a new video while the AI log still showed the previous job's
  587 chars ending at ClearVoice chunk 2/7; no runner process remained and the
  start button was enabled. FilePicked cleared input/result/error but not
  job_log/status/progress, creating the appearance that switching never
  completed.
- Picking a new input now clears all visible previous-job state immediately.
  The Replace button is disabled while a job is running (tooltip asks to cancel
  or wait), preventing late old-job updates from being shown against new input.

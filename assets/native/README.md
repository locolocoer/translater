# Native runtime payloads

Large binaries are intentionally not stored in Git. They are published as release
assets under `native-runtime-v2`, mirrored by CI to:

`https://fryappstore.oss-cn-beijing.aliyuncs.com/jpai/native/v2/`

The v2.7.0 release workflow downloads and SHA-256 verifies these files before
building the installer, which bundles them in `<install>\native`:

| file | bytes | sha256 |
|---|---:|---|
| `jpai-native-runner.exe` | 7319040 | `176809fcb494c3bee6584c8a78e5017dc5d50056453445e4be5e6c22a8450b57` |
| `jpai-silero-helper.exe` | 24374272 | `7adcc2042b03ddabcee6813d38e076f624602d417c5ab7f64c688b90dc79cad7` |
| `frcrn_traced.pt` | 59939160 | `52d276ef13b7cd70f13445cf36a815290e13e17d56ffb9b53ea399ee7cbbbe1e` |

At runtime these payloads still use the reference SuperWhisper installation's
native LibTorch/CTranslate2/CUDA DLLs and large-v3-turbo weights. The
experimental native engine does not start the reference Python interpreter.

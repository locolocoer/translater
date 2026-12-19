# Third-party components and model notices

JpAi Studio's own source code is MIT licensed (see `LICENSE`). The release
workflows can fetch and mirror the following third-party assets to the
repository owner's OSS bucket; they are not committed to Git and are not part
of the Python package.

## faster-whisper-large-v3

- Project/model: <https://huggingface.co/Systran/faster-whisper-large-v3>
- Pinned revision: `edaa852ec7e145841d8ffdb056a99866b5f0a478`
- License declared by the model card: **MIT**
- Files mirrored: `config.json`, `preprocessor_config.json`, `model.bin`,
  `tokenizer.json`, `vocabulary.json` (exact sizes and SHA-256 values are in
  `assets/model.lock.json`).

## Faster-Whisper-XXL (Whisper standalone Windows build)

- Upstream: <https://github.com/Purfview/whisper-standalone-win/releases>
- Pinned release/tag: `Faster-Whisper-XXL r245.4`
- Asset: `Faster-Whisper-XXL_r245.4_windows.7z`
- Upstream repository does not declare a standard license file in its GitHub
  metadata. No license is granted by JpAi Studio. The asset is fetched from
  the upstream release only when the repository owner manually runs
  `Publish Whisper & Model Assets`; whoever publishes or redistributes it is
  responsible for complying with the upstream author's terms and any
  licenses of libraries included in that standalone build.

## Runtime dependencies

The standalone GUI bundles Python, `customtkinter` (MIT), Tk/Tcl, PyInstaller
bootloader (GPLv2-or-later with bootloader exception) and their transitive
runtime components. Their respective licenses apply to those components.

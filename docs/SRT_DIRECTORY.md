# SRT directory translation

JpAi Studio 2.8.0 adds a **目录翻译** page. Pick a directory; the Rust job
recursively visits every subdirectory and considers `.srt` files (extension
case-insensitive). The directory is saved in the regular config as
`srt_directory`.

## Output contract

- An already Chinese subtitle is left unchanged and counted as skipped.
- A non-Chinese subtitle is translated into Simplified Chinese with the
  configured DeepSeek model, glossary, quality mode, context and local cache.
- The result is written **in the same directory as the source**:
  `film.ja.srt` → `film.zh.srt`, `film.en-US.srt` → `film.zh.srt`,
  `film.srt` → `film.zh.srt`. The source is never edited.
- Cue numbers and timing lines come from the source SRT. Only subtitle text is
  translated. Comments/timing metadata outside parsed cues are not carried to
  the generated Chinese file.
- Existing generated output names such as `.zh.srt`, `.zh-ja.srt`, `.zh-CN.srt`,
  `.chs.srt` are skipped to prevent translation loops.

## Language check

Without a language-model call, subtitle text is counted by script: hiragana or
katakana or hangul present → non-Chinese; otherwise need at least two Han
characters and Han at least twice all other alphabetic characters → Chinese.
A `.ja`/`.jp` filename tag forces a kanji-only file to be treated as Japanese.
Mixed bilingual subtitles with Japanese kana are translated as non-Chinese
content.

## Input robustness and errors

UTF-8 with/without BOM and UTF-16 LE/BE with BOM are decoded. Malformed SRT and
legacy non-UTF-8/16 encodings (Shift_JIS, GBK, etc.) are reported per file and
do not stop other files; no lossy garbled output is written. Network/API/write
failures are recorded per file too. Cancel is checked between batches and
files, and completed files remain saved.

## Validation

An end-to-end run with the program's `--srt-dir-test` hook and a local mock
DeepSeek endpoint used ten files across three directory levels:
5 translated and saved in their own directories (Japanese, English, Korean,
kanji-only `.ja`, UTF-16 Japanese), 5 Chinese/skipped or invalid cases.
Every generated file kept the original three timing lines and cue numbers.
No real API credits were spent.

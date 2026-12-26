# JpAi Studio

Rust 原生 Windows 字幕工坊：本机 Whisper 识别 → DeepSeek 翻译 → 导出中文 / 双语 SRT。

[![CI](https://github.com/locolocoer/translater/actions/workflows/ci.yml/badge.svg)](https://github.com/locolocoer/translater/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/locolocoer/translater)](https://github.com/locolocoer/translater/releases/latest)

## 下载

- **安装向导（推荐）**：[JpAi-Studio-Setup-v2.5.1.exe](https://github.com/locolocoer/translater/releases/download/v2.5.1/JpAi-Studio-Setup-v2.5.1.exe)
- **便携 EXE**：[JpAi-Studio-v2.5.1.exe](https://github.com/locolocoer/translater/releases/download/v2.5.1/JpAi-Studio-v2.5.1.exe)

程序界面与后台全部是 Rust：`eframe/egui` 原生窗口，不携带 Python 运行时。安装后的 EXE 约 7.8 MB。

## 安装向导

1. 选择程序安装目录（默认 `%LOCALAPPDATA%\Programs\JpAi Studio`）。
2. 安装向导只选择程序安装目录，不再询问依赖位置。
3. 安装器写出 `paths.ini`；引擎与模型默认位于程序安装目录下：`<安装目录>\engine`、`<安装目录>\model`。
4. 需要自定义时，在软件“设置”页分别修改引擎目录、模型目录，或点“恢复默认目录”。

目录约定：

```text
JpAiStudio.exe
engine\faster-whisper-xxl.exe
engine\ffmpeg.exe
model\faster-whisper-large-v3\model.bin
  ...
```

安装后若缺少引擎/模型，主界面只显示一条简短提示和“安装”按钮。点击后从 OSS 下载所选模型；引擎 ZIP 与模型文件均支持断点续传和 SHA-256 校验。安装程序本身保持轻量，不会在安装阶段强制下载数 GB 依赖。

## 使用

- **生成字幕**：选择视频或字幕 → 输出“中文 / 双语 / 两者” → 选择识别模型 → 开始。已有同名 `.ja.srt` 时默认复用外部原稿；本程序新识别的日语原稿存入应用私有缓存，视频旁只生成所选的中文/双语目标文件。
- **原生实验引擎的模型选择**：默认 `large-v3-turbo`（SuperWhisper 参考目录），也可在原生引擎设置中选择已安装的 `large-v3`、`large-v2`、`large-v1`、`medium`、`small`、`base`、`tiny` 多语言模型；仅英文模型不用于日语原生流程。
- **目录翻译**：左侧新增“目录翻译”，给定文件夹后递归识别全部 `.srt`；中文跳过，其他语言用 DeepSeek 翻译，保留原时间轴在源文件同一目录写出 `.zh.srt`。支持进度、取消、逐文件错误隔离和本地缓存；不修改源字幕。
- **设置**：DeepSeek API Key、模型、接口、批量大小；Whisper 模型、CUDA/CPU、引擎目录、模型目录。
- API Key 用 Windows DPAPI 加密保存到 `%LOCALAPPDATA%\JpAiStudio\key.dpapi`；配置、翻译缓存在同一目录。
- **翻译质量**：默认温度 0.05，每批附带前 4 / 后 3 条原文只读上下文；设置支持术语表（每行 `原文=译文`）与“精细”模式（初译后审校）。上下文、术语表、模型或质量模式变化会使旧缓存失效。
- **识别速度**：默认高速模式直接解码原视频并用 `--batched --batch_size 4`；设置可切换“稳定优先”。识别时实时显示百分比与已处理/总时长。
- **AI 输出日志**：主界面实时显示每批原文、初译和精细模式审校定稿；记录实际使用的识别/翻译模型、重试与错误。日志只在本机界面显示。
- **模型映射**：下载清单只按完整 alias 精确匹配；`large-v2` 始终对应多语言 `faster-whisper-large-v2`，不会与英文专用 `distil-large-v2` 混淆。
- **字句切分**：识别启用 `--sentence --max_line_width 24 --max_line_count 1 --max_comma 24`，每句形成独立短 cue；平均超过 8 秒的旧粗粒度字幕不复用。
- **可选 SuperWhisper ASR 引擎**：设置中选择参考程序根目录后，完整调用其便携 Python 的 ClearVoice FRCRN 语音增强、Silero 双阈值 VAD、漏检回扫、large-v3-turbo float16、词间停顿切句、幻觉过滤去重；输出重定向到任务目录。Numba 缓存目录隔离到任务内可写路径。
- 不保存字幕内容到仓库或上传视频/音频；仅字幕文本发送给 DeepSeek。

## 模型

Rust 程序内嵌 `assets/models.catalog.json`。它固定了 Hugging Face [Systran/faster-whisper 集合](https://huggingface.co/collections/Systran/faster-whisper)全部 **15 个模型**（主界面和安装弹窗直接显示全部模型标签）的 revision、文件名、大小和校验值，总计 **16.69 GiB**。

| 适用范围 | 模型 |
| --- | --- |
| 日语/多语言（7） | large-v3、large-v2、large-v1、medium、small、base、tiny |
| 仅英文（8） | medium.en、small.en、base.en、tiny.en、distil-large-v3、distil-large-v2、distil-medium.en、distil-small.en |

所有模型都能在程序中选择。多语言模型用于日语视频；英文专用模型会标注“仅英文”并切换到英文识别，**不能**把 `.en`/distil 当作日语模型。16.69 GiB 是 15 个模型全部文件总量。

OSS 镜像（公开只读）：

- 组件清单：<https://fryappstore.oss-cn-beijing.aliyuncs.com/jpai/deps/dependencies.json>
- 模型：`oss://fryappstore/jpai/models/<模型仓库目录>/<revision>/<文件>`
- 引擎：`oss://fryappstore/jpai/deps/faster-whisper-xxl-r245.4-windows.zip`

## 自动更新

启动时读取 OSS `latest.json`，失败回退 GitHub Releases。发现新版本后由用户确认；下载完成后校验大小与 SHA-256，PowerShell 助手等待旧进程退出、备份旧 EXE、替换并重启。`engine`、`model` 与 `%LOCALAPPDATA%\JpAiStudio` 数据不会被覆盖。

发布：同步 `Cargo.toml` 版本与 `CHANGELOG.md`，推送 `vX.Y.Z` tag。`Release & Auto Update` 在 Windows runner 上执行 `cargo test --locked`、`cargo build --release --locked`、NSIS 打包，并生成 `latest.json`；配置了 OSS Secrets 时上传 EXE、安装包与更新清单。当前 `v2.5.1` 的 CI、资产发布、Release 均已成功。

## 模型镜像 CI

Actions → **Publish Whisper & Model Assets** → Run workflow：

- `tools/prepare_engine_asset.py` 下载固定 r245.4 上游包，重新打包为普通 ZIP；
- `tools/prepare_model_asset.py` 下载全部 15 个模型的全部推理文件，大文件核对 Hugging Face LFS SHA-256、小文件核对 Git blob SHA-1，再计算最终 SHA-256；
- `tools/make_dependency_manifest.py` 生成公开 `dependencies.json`；
- `ossutil` 上传并验证公网可达。

OSS 使用仓库 Secrets `OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET`，可选 Variables `OSS_BUCKET`（默认 `fryappstore`）、`OSS_ENDPOINT`（默认 `oss-cn-beijing.aliyuncs.com`）。需要当前仓库 Secrets 可写该桶并允许匿名读取。

## 开发

```powershell
cargo test --locked
cargo build --release --locked
```

NSIS 脚本：`installer/JpAiStudio.nsi`。本地构建安装向导：

```powershell
makensis /DVERSION=2.0.0 /DSOURCE_EXE=target\release\JpAiStudio.exe `
  "/DSOURCE_ICO=dist\SubtitleTranslate - JpAi.ico" /DOUT_FILE=JpAi-Studio-Setup-v2.5.1.exe installer\JpAiStudio.nsi
```

源码结构：`src/main.rs`（egui 界面与后台线程）、`src/config.rs`（配置/DPAPI/路径）、`src/core.rs`（Whisper、DeepSeek、SRT、缓存）、`src/updater.rs`（自更新、OSS 下载、解压/校验）。`tools/*.py` 仅为 CI 资产镜像脚本，不属于应用运行时。

许可：自有代码 MIT；第三方见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。Faster-Whisper-XXL 上游未声明标准许可证，公开再分发前请核对上游条款。

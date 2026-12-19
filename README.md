# JpAi Studio · Rust 原生版

> **v2.0.0**：桌面界面、识别调度、翻译、缓存、自动更新与依赖下载均为 Rust（`eframe/egui` + 标准库），发布物是 `JpAiStudio.exe` 与 NSIS 安装向导 `JpAi-Studio-Setup-vX.Y.Z.exe`。下方的 Python/PyInstaller 段落是 v1.x 历史说明。

```powershell
cargo test --locked
cargo build --release --locked
makensis /DVERSION=2.0.0 /DSOURCE_EXE=target\release\JpAiStudio.exe /DSOURCE_ICO=dist\SubtitleTranslate - JpAi.ico /DOUT_FILE=build\JpAi-Studio-Setup-v2.0.0.exe installer\JpAiStudio.nsi
```

安装向导可选择程序安装目录和依赖目录；默认依赖位于安装目录 `dependencies` 下，写入 `paths.ini`，设置页可继续修改。15 个模型目录与 OSS 下载支持见 CHANGELOG。

---

# JpAi 字幕工坊

把日语视频变成可离线观看的简体中文 / 中日双语字幕：**本机 Whisper 日语识别 → DeepSeek 翻译 → UTF-8 SRT 导出**，同时支持 PotPlayer 实时字幕扩展。

[![CI](https://github.com/locolocoer/translater/actions/workflows/ci.yml/badge.svg)](https://github.com/locolocoer/translater/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/locolocoer/translater)](https://github.com/locolocoer/translater/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

![JpAi 字幕工坊](docs/JpAi字幕工坊-成品.png)

## 下载与启动

- **推荐**：从 [GitHub Releases](https://github.com/locolocoer/translater/releases/latest) 下载 `JpAi-Studio-vX.Y.Z.exe`，改名为 `JpAi字幕工坊.exe` 后双击。
- 也可以在本仓库 Actions 的 CI artifact 中获取构建产物。
- 程序是自包含的单文件 Windows 应用，不需要手动安装 Python。首次启动会解压运行时到程序旁的 `runtime`（因此请从解压后的文件夹双击 EXE；安装目录需可写）。
- **所有本地数据都在程序所在文件夹**：

  ```text
  JpAi字幕工坊.exe
  data\                       加密 API Key、设置、翻译缓存、更新下载
  engines\Faster-Whisper-XXL\  下载到本机的 Whisper 引擎（约数 GB）
  models\faster-whisper-large-v3\  下载到本机的识别模型（约 2.9 GB）
  ```

`data` 中的密钥由 Windows DPAPI 加密，只有当前 Windows 用户可以解密。请不要把带 `data` 的发布目录发给别人或上传到公共网盘。

## 使用

1. **选择视频**：点击“浏览文件”。
   - 如果视频旁已经有同名的 `*.ja.srt`，会自动显示“可复用”，直接进入翻译。
   - 否则会调用 Whisper。此时若未检测到本地引擎/模型，工作台会显示缺少了哪些组件，并提供“下载组件”按钮。
2. **下载缺失组件（可选）**：弹窗会从 OSS 读取组件清单，列出需要下载的额外体积；确认后把引擎和模型安装到程序目录，支持断点续传、SHA-256 校验、取消与安装后重新检测。
   - 也可以安装 PotPlayer 使用其自带引擎，或在“设置 → Whisper 语音识别”手动填写路径。
   - 检测优先级：手动路径 → **程序目录** → PotPlayer 自带。
3. **选择输出格式**：简体中文、中日双语或两种都生成。
4. **开始生成字幕**：界面实时显示三个阶段、进度、日志和结果；完成后可搜索预览并打开字幕所在目录，历史记录保留最近 12 次。

完整操作见 [GUI 使用说明](JpAi字幕工坊-GUI说明.md) 和 [实时/命令行说明](JpAi使用说明.md)。

## 自动更新

### 用户视角

- 启动后自动检查一次；也可点击左下角“检查更新”。设置中可以关闭自动检查。
- 更新清单优先从 OSS 读取，OSS 不可达时回退到 GitHub Releases。
- **只有用户点击“立即更新并重启”才会下载**。下载完成后先核对文件大小与 SHA-256，再启动独立 PowerShell 助手：等待旧进程退出 → 备份旧 EXE 为 `.previous` → 替换当前位置的 EXE → 自动重启。
- `engines`、`models` 与 `data` 不随 EXE 更新，不会重新下载模型或丢失配置。
- 源码运行模式只提示、不执行替换；自动替换仅对打包后的 Windows EXE 生效。

### 发布者视角

1. 更新 `src/jpai_release.py` 的 `APP_VERSION` 与 `CHANGELOG.md`。
2. 提交并推送 tag：`git tag -a v1.1.0 -m "v1.1.0" && git push origin v1.1.0`。
3. `.github/workflows/release.yml` 在 `windows-latest` 测试并打包，生成 `JpAi-Studio-v1.1.0.exe` 与 `latest.json`，创建 GitHub Release。
4. 如果仓库配置了 OSS Secrets，同一工作流会把 EXE 和 `latest.json` 上传到 OSS，并验证公开可读。

OSS 默认地址（沿用本账号已有部署约定）：

- Bucket：`fryappstore`（可被仓库 Variables 的 `OSS_BUCKET` 覆盖）
- Endpoint：`oss-cn-beijing.aliyuncs.com`（可用 `OSS_ENDPOINT` 覆盖）
- Prefix：`jpai/`

```text
jpai/
├── latest.json
├── releases/v1.1.0/JpAi-Studio-v1.1.0.exe
└── deps/
    ├── dependencies.json
    ├── faster-whisper-xxl-r245.4-windows.zip
    └── faster-whisper-large-v3/<pinned-revision>/{model.bin,config.json,...}
```

> 修改 `OSS_BUCKET` / `OSS_ENDPOINT` 时，也要同步修改客户端的默认地址（`src/jpai_release.py` 或构建时环境变量），否则客户端找不到更新源。

## CI：把 Whisper 与模型发布到 OSS

入口：**GitHub → Actions → Publish Whisper & Model Assets → Run workflow**。

该工作流刻意与日常 EXE 发布分开：引擎/模型是固定版本的大文件，不应该在每个小版本重复下载和上传。首次启用或升级识别资产时手动运行一次即可。

1. **engine job（ubuntu-latest）**
   - 从 `assets/engine.lock.json` 固定的 [Purfview/whisper-standalone-win](https://github.com/Purfview/whisper-standalone-win/releases/tag/Faster-Whisper-XXL) 下载 `Faster-Whisper-XXL_r245.4_windows.7z`（1,424,256,246 字节）。
   - 校验大小、记录源文件 SHA-256，解压并检查 `faster-whisper-xxl.exe`、`ffmpeg.exe`、`_xxl_data`。
   - 重打包为客户端可流式安装的 `faster-whisper-xxl-r245.4-windows.zip`，上传到 `oss://<bucket>/jpai/deps/` 并匿名探活。
2. **model job（ubuntu-latest）**
   - 从 [Systran/faster-whisper-large-v3](https://huggingface.co/Systran/faster-whisper-large-v3/tree/main) 的固定 revision `edaa852e…` 下载 5 个文件。
   - 每个文件按 `assets/model.lock.json` 的字节数和 SHA-256 校验，包括约 2.875 GiB 的 `model.bin`。
   - 上传到 `oss://<bucket>/jpai/deps/faster-whisper-large-v3/<revision>/` 并匿名探活。
3. **manifest job**
   - 合并两个 job 的校验元数据，生成 `dependencies.json` 并上传到 `jpai/deps/dependencies.json`。
   - 客户端只根据这份清单和本地收到的文件计算 SHA-256，不信任网络传输的中间内容。

Assets are deliberately **not** stored in Git. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md): the model is MIT; Faster-Whisper-XXL is fetched from its upstream release and the publisher is responsible for complying with upstream terms.

### 一次性配置

在仓库 **Settings → Secrets and variables → Actions** 配置：

| 类型 | 名称 | 说明 |
| --- | --- | --- |
| Secret | `OSS_ACCESS_KEY_ID` | 阿里云 RAM 用户 AccessKey ID，只授予目标桶/前缀的写权限 |
| Secret | `OSS_ACCESS_KEY_SECRET` | 对应 AccessKey Secret |
| Variable（可选） | `OSS_BUCKET` | 默认 `fryappstore` |
| Variable（可选） | `OSS_ENDPOINT` | 默认 `oss-cn-beijing.aliyuncs.com` |

Secrets 只在 runner 进程中使用，不会写入仓库、客户端或构建产物。OSS 对象通过 `--acl public-read` 公开只读（下载器需要匿名 GET）。如果未配置 OSS Secrets：`Release` 仍然发布 GitHub Release（客户端自动回退）；`Publish Whisper & Model Assets` 会在下载大文件之前明确失败并提示缺少 Secrets。

> 更新源与模型文件是公开的；不要将 DeepSeek Key 或任何个人 `data` 目录上传到 OSS 或 Release。

## 开发者：本地运行与测试

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-build.txt
$env:PYTHONPATH = (Resolve-Path .\.venv\Lib\site-packages)
python src\jpai_gui.py
python -m unittest discover -s tests -t . -v
```

本地打包（Windows）：

```powershell
python -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name "JpAi字幕工坊" `
  --icon "dist/SubtitleTranslate - JpAi.ico" `
  --add-data "dist/SubtitleTranslate - JpAi.ico;." `
  --runtime-tmpdir "runtime" `
  --collect-all customtkinter `
  --distpath build/gui-dist --workpath build/pyinstaller `
  src/jpai_gui.py
```

测试无需联网或真实下载大模型：`tests/support.py` 启动支持 Range 的本地 HTTP 镜像，覆盖断点续传、OSS 回退、校验失败、损坏压缩包、缺组件提示、更新下载缓存和安装目录优先级。真实 OSS 上传与完整 7.5GB 资产转存由手动 `workflow_dispatch` 在 GitHub Actions 执行。

### 源码结构

| 路径 | 作用 |
| --- | --- |
| `src/jpai_gui.py` | CTk 桌面界面、更新对话框、组件下载对话框 |
| `src/jpai_worker.py` / `src/jpai_batch.py` | 识别、DeepSeek 翻译、缓存、SRT、配置 |
| `src/jpai_update.py` | 更新清单、Range 下载、SHA-256、Windows 安全替换 |
| `src/jpai_dependencies.py` | 引擎/模型安装、ZIP 安全解压、状态检测、断点续传 |
| `src/jpai_release.py` | 版本号、仓库和 OSS 默认地址 |
| `src/SubtitleTranslate - JpAi.as` | PotPlayer 实时扩展源码；`dist/` 是编译/安装用版本 |
| `tools/` | 版本一致性、Release 清单、引擎/模型 OSS 资产准备脚本 |
| `assets/*.lock.json` | 上游精确版本、大小、SHA-256 与所需文件 |
| `.github/workflows/` | CI、Release、Publish Whisper & Model Assets |
| `tests/` | 纯标准库 unittest 测试套件 |

## 许可

本项目自有代码采用 [MIT License](LICENSE)。第三方组件和模型的许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

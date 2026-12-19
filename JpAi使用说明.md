# JpAi 字幕工具使用说明

同一个工具支持两种用法，可以随时切换，也可以配合使用。

| 模式 | 怎么工作 | 什么时候消耗 DeepSeek API |
| --- | --- | --- |
| **A. 边播放边翻译（实时）** | PotPlayer 用 Whisper 识别日语，JpAi 扩展逐句翻译并显示在原文上方 | 实时调用；同一次 PotPlayer 运行内，相同句子命中内存缓存，不重复调用 |
| **B. 一次性生成中文字幕（离线）** | 读取已有日语 `.srt`，分批翻译，一次写成中文 `.srt` 文件 | 第一次生成时调用；结果同时保存在本地 SQLite 缓存，以后重跑或生成同一句不调用 API |

> 语音识别始终在本机进行。插件和批处理工具只把字幕文本发给 DeepSeek，不上传视频或音频。

## A. 边播放边翻译

这是此前已经配置好的模式。直接正常打开视频即可，不需要运行本工具。

当前配置：

- PotPlayer → 实时字幕翻译：使用条件「总是使用」，翻译位置「上面显示翻译」，引擎「AI 日语字幕翻译（DeepSeek）」，原始语言 `ja`，目标语言 `zh`。
- 声音生成字幕（实时）：引擎 Faster-Whisper-XXL，型号 large-v3，语言 japanese，播放开始时自动生成。
- 生成的日文字幕保存在视频旁，例如 `影片名.ja.srt`。

如果要暂时停止实时翻译，在实时字幕翻译设置里把使用条件改成「不使用」。

## B. 一次性生成中文字幕

### 最简单的用法：拖放

1. 确认视频旁边已经有同名的日语字幕，例如：

   ```text
   影片名.mp4
   影片名.ja.srt
   ```

   现在正在看的这个视频已经由 PotPlayer 生成了完整的日语字幕。

2. 把**视频文件本身**或那个 `.ja.srt` 文件拖到下面任一启动器上：

   - `一键生成中文字幕.cmd`：只生成简体中文 `影片名.zh.srt`
   - `一键生成中日双语字幕.cmd`：生成中日在同一条幕里的 `影片名.zh-ja.srt`

3. 窗口会显示进度、API 调用次数、token 数量。完成后，字幕文件生成在原来视频/日语字幕旁边。

也可以用「查看字幕工具状态.cmd」查看模型、密钥是否已保存、缓存条数。

### 在 PotPlayer 里使用生成的离线字幕

1. 播放视频后，右键 → 字幕 → 字幕选择/字幕浏览器，选择生成的 `.zh.srt` 或 `.zh-ja.srt`。
2. 为了确保**观看离线字幕时完全不再调用 API**，把实时字幕翻译的使用条件设为「不使用」。如果仍开着实时翻译并显示日语原轨，它仍会按实时模式调用 API。
3. 想回到实时模式时，重新把使用条件设为「总是使用」即可。已有的中文 SRT 不会丢失。

### 命令行与配置

Python 源文件是 `src\jpai_batch.py`。在本机可直接使用的 Python 是：

```text
C:\Users\14579\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe
```

常见命令：

```bat
python src\jpai_batch.py "D:\Movies\影片名.mp4"
python src\jpai_batch.py "D:\Movies\影片名.ja.srt" --format bilingual
python src\jpai_batch.py "D:\Movies\影片名.ja.srt" --format both
python src\jpai_batch.py "D:\Movies\影片名.ja.srt" --output "D:\Movies\自定义中文.srt"
python src\jpai_batch.py "D:\Movies\影片名.ja.srt" --dry-run
python src\jpai_batch.py "D:\Movies\影片名.ja.srt" --limit 10
python src\jpai_batch.py --overwrite --format zh "D:\Movies\影片名.ja.srt"
```

- 输入可以是视频文件（自动找同目录的 `.ja.srt`）或直接是 `.srt`。
- 默认输出：`原文件名.zh.srt`，UTF-8；每条时间轴与输入逐条对应。
- `--format bilingual`：中文在上，日语原文在下，同一条字幕内两行。
- `--format both`：同时写 `.zh.srt` 和 `.zh-ja.srt`，只在本地做两种排版，不额外调用 API。
- 如果输出文件已存在，默认拒绝覆盖，避免误删；确认要重写时加 `--overwrite`。
- `--dry-run` 只统计会使用多少已有缓存，不调用 API、不写文件。
- `--refresh` 忽略缓存强制重新翻译（会再次计费）。

设置保存在 `%LOCALAPPDATA%\JpAi\settings.json`，可改的键：

```json
{
  "model": "deepseek-chat",
  "endpoint": "https://api.deepseek.com/v1/chat/completions",
  "format": "zh",
  "chunk_size": 8,
  "temperature": 0.2,
  "max_retries": 4
}
```

`chunk_size` 是每次 API 请求发送的连续字幕条数：越大越快、请求越少，但单次响应过长时可能解析失败后自动退回逐条翻译。也可以临时用 `--model`、`--endpoint`、`--chunk-size` 覆盖。

### API Key

批处理工具的密钥和 PotPlayer 扩展各自保存一份：

- 实时扩展的密钥在 PotPlayer 插件账户设置里。
- 批处理工具使用 `%LOCALAPPDATA%\JpAi\deepseek.key.dpapi`，由 Windows DPAPI 加密，只有当前 Windows 用户能解开，不是明文。

更换密钥：

```bat
python src\jpai_batch.py --set-key
```

然后按提示输入新密钥；或者先设环境变量 `DEEPSEEK_API_KEY` 再运行。

### 缓存

缓存位置：`%LOCALAPPDATA%\JpAi\translations.sqlite3`。

- 缓存键包含提示词版本、模型、接口地址和字幕原文；换了模型/接口或原文变了会重新翻译。
- 翻译成功一条就立即写入缓存；中途断网或关闭窗口后，重新运行只补翻未完成的部分。
- 相同台词出现在别的视频里也能复用缓存。
- `--refresh` 才会忽略缓存重新请求。

本次在这台电脑上对当前视频的 152 条日语字幕做了完整实测：第一次生成调用 API 19 次（输入 5920 tokens、输出 899 tokens），生成了中文单语和中日双语两份字幕；随后完整重跑显示「API 翻译 0 条、缓存命中 152/152、请求 0 次」。

自动测试生成的两份字幕副本保存在项目的 `output` 目录，没有自动复制到视频目录，避免在实时模式和离线模式之间造成自动选轨混淆。

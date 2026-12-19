#!/usr/bin/env python3
"""JSON-lines backend for the JpAi Studio desktop GUI.

Subcommands:
  config-get | config-save | config-test | detect-whisper | job

The "job" command reads one JSON object from stdin and streams structured
events on stdout. No third-party Python packages are required.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jpai_batch as core  # noqa: E402
import jpai_dependencies as deps  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", newline="\n")
except Exception:
    pass
EVENT_OUT = sys.stdout
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STAGES = ("asr", "translate", "export")
_EVENT_CALLBACK = None
_CANCEL_EVENT = threading.Event()
_ACTIVE_CHILD = None


class CancelledError(Exception):
    pass


def _check_cancel() -> None:
    if _CANCEL_EVENT.is_set():
        raise CancelledError("cancelled")


def cancel_job() -> None:
    """Request cancellation and stop the active ffmpeg/whisper child tree."""
    global _ACTIVE_CHILD
    _CANCEL_EVENT.set()
    child = _ACTIVE_CHILD
    if child is not None:
        try:
            subprocess.run(
                ["taskkill.exe", "/PID", str(child.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW, timeout=10,
            )
        except Exception:
            try:
                child.kill()
            except Exception:
                pass


def emit(event_type: str | None = None, **fields) -> None:
    payload = {"type": event_type, **fields} if event_type is not None else fields
    if _EVENT_CALLBACK is not None:
        try:
            _EVENT_CALLBACK(payload)
        except Exception:
            pass
        return
    EVENT_OUT.write(json.dumps(payload, ensure_ascii=False) + "\n")
    EVENT_OUT.flush()


def log(message: str, level: str = "info") -> None:
    emit("log", level=level, message=message)


def stage(name: str, status: str, progress: float | None = None, detail: str = "", **extra) -> None:
    payload = {"type": "stage", "stage": name, "status": status, "detail": detail, **extra}
    if progress is not None:
        payload["progress"] = max(0.0, min(1.0, float(progress)))
    emit(**payload)


def progress(stage_name: str, ratio: float, detail: str) -> None:
    emit("progress", stage=stage_name, progress=max(0.0, min(1.0, float(ratio))), detail=detail)


# ---------------------------------------------------------------------------
# Environment / settings
# ---------------------------------------------------------------------------

def _registry_potplayer_paths() -> list[str]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    out: list[str] = []
    for hive, sub, value in [
        (winreg.HKEY_CURRENT_USER, r"Software\DAUM\PotPlayer64", "ProgramPath"),
        (winreg.HKEY_CURRENT_USER, r"Software\DAUM\PotPlayerMini64", "ProgramPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\PotPlayerMini64.exe", ""),
    ]:
        try:
            with winreg.OpenKey(hive, sub) as key:
                raw, _ = winreg.QueryValueEx(key, value)
                if isinstance(raw, str) and raw.strip():
                    p = Path(raw.strip().strip('"'))
                    out.append(str(p.parent if p.suffix.lower() == ".exe" else p))
        except OSError:
            pass
    return out


def detect_whisper(settings: dict) -> dict:
    roots: list[Path] = []
    if os.environ.get("POTPLAYER_DIR"):
        roots.append(Path(os.environ["POTPLAYER_DIR"]))
    roots.extend(Path(p) for p in _registry_potplayer_paths())
    roots.extend([
        Path(r"D:\Program Files\DAUM\PotPlayer"),
        Path(r"C:\Program Files\DAUM\PotPlayer"),
        Path(r"C:\Program Files (x86)\DAUM\PotPlayer"),
    ])
    seen: set[str] = set()
    roots = [p for p in roots if (str(p).lower() not in seen and not seen.add(str(p).lower()))]

    # Prefer the application's own portable folders. This is where the GUI
    # installs components downloaded from OSS; PotPlayer remains a legacy
    # fallback so existing users keep working without another download.
    install_root = deps.default_install_dir()
    app_engine = deps.engine_dir(install_root)
    app_models = install_root / "models"
    engine_dir = Path(settings.get("whisper_engine_dir") or "")
    engine_exe = engine_dir / "faster-whisper-xxl.exe"
    ffmpeg = engine_dir / "ffmpeg.exe"
    engine_source = "manual"
    if not (engine_dir not in (Path(), Path(".")) and engine_exe.exists() and ffmpeg.exists()):
        engine_source = ""
        candidates = [("application", app_engine)]
        candidates += [("PotPlayer", root / "Engine" / "Faster-Whisper-XXL") for root in roots]
        for source, candidate in candidates:
            if (candidate / "faster-whisper-xxl.exe").exists() and (candidate / "ffmpeg.exe").exists():
                engine_dir, engine_exe, ffmpeg = candidate, candidate / "faster-whisper-xxl.exe", candidate / "ffmpeg.exe"
                engine_source = source
                break

    manual_models = Path(settings.get("whisper_model_dir") or "")
    model_root = manual_models
    model_source = "manual"
    if not str(settings.get("whisper_model_dir") or "").strip() or not manual_models.exists():
        model_root = Path()
        model_source = ""
        candidates = [("application", app_models)]
        candidates += [("PotPlayer", root / "Model") for root in roots]
        for source, candidate in candidates:
            try:
                has_model = any(
                    child.is_dir() and child.name.startswith("faster-whisper-") and (child / "model.bin").exists()
                    for child in candidate.iterdir()
                )
            except OSError:
                has_model = False
            if has_model:
                model_root, model_source = candidate, source
                break
    available_models: list[str] = []
    if model_root.exists():
        for child in model_root.iterdir():
            if child.is_dir() and child.name.startswith("faster-whisper-") and (child / "model.bin").exists():
                available_models.append(child.name[len("faster-whisper-"):])
    available_models.sort()
    configured_model = str(settings.get("whisper_model") or "large-v3")

    gpu_name = ""
    nvidia = shutil.which("nvidia-smi")
    if nvidia:
        try:
            creation = CREATE_NO_WINDOW if os.name == "nt" else 0
            cp = subprocess.run(
                [nvidia, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                capture_output=True, creationflags=creation, timeout=5,
            )
            if cp.returncode == 0:
                gpu_name = cp.stdout.decode("utf-8", "replace").strip().splitlines()[0]
        except Exception:
            pass
    device = str(settings.get("device") or ("cuda" if gpu_name else "cpu"))
    return {
        "engine_exe": str(engine_exe) if engine_exe.exists() else "",
        "engine_dir": str(engine_dir) if engine_exe.exists() else "",
        "engine_source": engine_source,
        "app_install_dir": str(install_root),
        "app_engine_dir": str(app_engine),
        "app_models_dir": str(app_models),
        "model_source": model_source,
        "app_components": deps.state(install_root),
        "ffmpeg": str(ffmpeg) if ffmpeg.exists() else "",
        "model_root": str(model_root) if model_root.exists() else "",
        "available_models": available_models,
        "model": configured_model,
        "model_installed": configured_model in available_models,
        "device": device,
        "gpu": gpu_name,
        "ready": bool(engine_exe.exists() and ffmpeg.exists() and configured_model in available_models and device),
    }


def public_config() -> dict:
    s = core.load_settings()
    key = core.load_key(required=False)
    cache_count = 0
    cache_error = ""
    try:
        c = core.Cache()
        cache_count = c.count()
        c.close()
    except Exception as exc:
        cache_error = f"{type(exc).__name__}: {exc}"
    whisper = detect_whisper(s)
    key_hint = ""
    if key:
        key_hint = ("…" + key[-4:]) if len(key) > 4 else "已保存"
    return {
        "ok": True,
        "model": s["model"],
        "endpoint": s["endpoint"],
        "format": s["format"],
        "chunk_size": s["chunk_size"],
        "temperature": s["temperature"],
        "max_retries": s["max_retries"],
        "language": s.get("language", "ja"),
        "whisper_model": s.get("whisper_model", "large-v3"),
        "whisper_engine_dir": s.get("whisper_engine_dir", ""),
        "whisper_model_dir": s.get("whisper_model_dir", ""),
        "device": s.get("device", "cuda"),
        "auto_check_updates": bool(s.get("auto_check_updates", True)),
        "key_configured": bool(key),
        "key_hint": key_hint,
        "key_source": "environment" if os.environ.get("DEEPSEEK_API_KEY", "").strip() else ("dpapi" if key else ""),
        "cache_count": cache_count,
        "cache_error": cache_error,
        "whisper": whisper,
        "app_dir": str(core.APP_DIR),
    }


def save_config(data: dict) -> dict:
    s = core.load_settings()
    for k in (
        "model", "endpoint", "format", "chunk_size", "temperature", "max_retries",
        "language", "whisper_engine_dir", "whisper_model_dir", "whisper_model", "device",
        "auto_check_updates",
    ):
        if k in data and data[k] is not None:
            s[k] = data[k]
    if s["format"] not in ("zh", "bilingual", "both"):
        raise core.FatalError("输出格式无效")
    s["model"] = str(s["model"]).strip() or "deepseek-chat"
    s["endpoint"] = str(s["endpoint"]).strip() or core.DEFAULTS["endpoint"]
    if "chat/completions" not in s["endpoint"]:
        s["endpoint"] = s["endpoint"].rstrip("/") + "/chat/completions"
    s["chunk_size"] = max(1, min(32, int(s["chunk_size"])))
    s["max_retries"] = max(0, min(10, int(s["max_retries"])))
    s["temperature"] = max(0.0, min(2.0, float(s["temperature"])))
    if s.get("device") not in ("cuda", "cpu"):
        s["device"] = "cuda"
    s["auto_check_updates"] = bool(s.get("auto_check_updates", True))
    api_key = str(data.get("api_key") or "").strip()
    core.APP_DIR.mkdir(parents=True, exist_ok=True)
    core.SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if api_key:
        with contextlib.redirect_stdout(sys.stderr):
            core.store_key(api_key)
    return public_config()


def test_config() -> dict:
    s = core.load_settings()
    key = core.load_key(required=True)
    client = core.ChatClient(key, s["model"], s["endpoint"], float(s["temperature"]), max_retries=1)
    reply = client.translate_one("こんにちは。今日はとても良い天気ですね。")
    return {
        "ok": True, "reply": reply, "model": s["model"], "endpoint": s["endpoint"],
        "prompt_tokens": client.prompt_tokens, "completion_tokens": client.completion_tokens,
    }


# ---------------------------------------------------------------------------
# Whisper transcription
# ---------------------------------------------------------------------------

CLOCK_RE = re.compile(r"^(\d+):(\d+):(\d+(?:\.\d+)?)$")
SEGMENT_RE = re.compile(
    r"\[\s*(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)\s*-->\s*(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)\s*\]"
)


def _seconds(match: re.Match, hours_group: int) -> float:
    h = int(match.group(hours_group) or 0)
    m = int(match.group(hours_group + 1))
    s = float(match.group(hours_group + 2))
    return h * 3600 + m * 60 + s


def fmt_duration(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


def probe_duration(ffmpeg: str, video: Path) -> float:
    creation = CREATE_NO_WINDOW
    cp = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(video)],
        capture_output=True, creationflags=creation, timeout=40,
    )
    text = cp.stderr.decode("utf-8", "replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not m:
        raise core.FatalError("无法读取视频时长；请确认选择的是带音轨的视频文件。")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def extract_audio(ffmpeg: str, video: Path, wav: Path, work: Path, duration: float) -> None:
    global _ACTIVE_CHILD
    logpath = work / "ffmpeg.log"
    last_emit = [0.0]
    with logpath.open("wb") as errfile:
        cp = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                "-progress", "pipe:1", "-nostats", str(wav),
            ],
            stdout=subprocess.PIPE, stderr=errfile, creationflags=CREATE_NO_WINDOW,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        assert cp.stdout is not None
        _ACTIVE_CHILD = cp
        try:
            _check_cancel()
            for line in cp.stdout:
                if _CANCEL_EVENT.is_set():
                    _check_cancel()
                line = line.strip()
                if line.startswith("out_time_us="):
                    try:
                        ratio = int(line.split("=", 1)[1]) / 1_000_000.0 / max(duration, 0.01)
                    except ValueError:
                        continue
                    now = time.monotonic()
                    if now - last_emit[0] >= 0.35 or ratio >= 0.999:
                        progress("asr", 0.02 + 0.23 * ratio, f"提取音频 {int(min(1.0, ratio) * 100)}%")
                        last_emit[0] = now
            rc = cp.wait()
            _check_cancel()
        finally:
            _ACTIVE_CHILD = None
    if rc != 0 or not wav.exists() or wav.stat().st_size < 1000:
        tail = logpath.read_text(encoding="utf-8", errors="replace")[-1200:]
        raise core.FatalError(f"ffmpeg 提取音频失败（退出码 {rc}）：{tail.strip()}")


def transcribe_to_ja(video: Path, settings: dict, work: Path) -> Path:
    global _ACTIVE_CHILD
    ws = detect_whisper(settings)
    if not ws["ready"]:
        missing = []
        if not ws["engine_exe"]:
            missing.append("Faster-Whisper-XXL 引擎")
        if not ws["ffmpeg"]:
            missing.append("ffmpeg")
        if not ws["model_installed"]:
            missing.append(f"模型 faster-whisper-{ws['model']}")
        raise core.FatalError("Whisper 环境未就绪：缺少 " + "、".join(missing) + "。可在设置页填写路径或安装引擎。")
    engine_exe, ffmpeg = ws["engine_exe"], ws["ffmpeg"]
    duration = probe_duration(ffmpeg, video)
    log(f"视频时长 {fmt_duration(duration)}；引擎 Faster-Whisper-XXL；模型 {ws['model']}；设备 {ws['device']}")
    stage("asr", "running", 0.01, "提取音轨（16 kHz 单声道）")
    wav = work / "audio.wav"
    extract_audio(ffmpeg, video, wav, work, duration)
    if wav.stat().st_size < 3200:
        raise core.FatalError("视频里没有可用的音轨。")
    log(f"音频提取完成（{wav.stat().st_size / 1024 / 1024:.1f} MB），正在加载 Whisper 模型…")
    outdir = work / "out"
    outdir.mkdir(exist_ok=True)
    logpath = work / "whisper.log"
    last_progress = [0.0]
    last_segment_end = [0.0]
    tail: deque[str] = deque(maxlen=30)

    def handle_line(raw: str) -> None:
        line = raw.rstrip("\r\n")
        if not line.strip():
            return
        tail.append(line[:500])
        m = SEGMENT_RE.search(line)
        if m:
            end = _seconds(m, 4)
            last_segment_end[0] = max(last_segment_end[0], end)
            ratio = 0.26 + 0.72 * min(1.0, last_segment_end[0] / max(duration, 0.01))
            now = time.monotonic()
            if now - last_progress[0] > 0.3:
                progress("asr", ratio, f"识别日语 {fmt_duration(last_segment_end[0])} / {fmt_duration(duration)}")
                last_progress[0] = now
            return
        if any(key in line for key in ("Loaded model", "Using device", "Selected compute type", "Transcription speed", "Operation finished", "VAD filter kept", "Processing segment")):
            if "Loaded model" in line or "Selected compute type" in line or "Transcription speed" in line or "Operation finished" in line:
                log(line.strip())

    cmd = [
        engine_exe, "--model", str(ws["model"]), "--model_dir", ws["model_root"],
        "--language", str(settings.get("language") or "ja"), "--device", str(ws["device"]),
        "--output_format", "srt", "--output_dir", str(outdir), "--verbose", "True",
        "--vad_filter", "True", str(wav),
    ]
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    with logpath.open("wb") as logf:
        cp = subprocess.Popen(
            cmd, cwd=str(Path(engine_exe).parent), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW, env=env,
        )
        assert cp.stdout is not None
        _ACTIVE_CHILD = cp
        try:
            _check_cancel()
            for raw in iter(cp.stdout.readline, b""):
                if _CANCEL_EVENT.is_set():
                    break
                text = raw.decode("utf-8", "replace")
                logf.write(raw)
                logf.flush()
                handle_line(text)
            rc = cp.wait()
            _check_cancel()
        finally:
            _ACTIVE_CHILD = None
    out_srts = sorted(outdir.glob("*.srt"), key=lambda p: p.stat().st_mtime, reverse=True)
    valid = [p for p in out_srts if p.stat().st_size > 0]
    if not valid:
        detail = "\n".join(list(tail)[-12:])
        raise core.FatalError(f"Whisper 没有生成字幕文件（退出码 {rc}）。\n{detail}")
    if rc != 0:
        log(f"Whisper 进程退出码 {rc}，但字幕输出已完成，继续流程。", "warn")
    progress("asr", 0.99, "写入日语字幕文件")
    return valid[0]


# ---------------------------------------------------------------------------
# Job
# ---------------------------------------------------------------------------

def run_job(spec: dict, on_event=None) -> int:
    global _EVENT_CALLBACK
    previous_callback = _EVENT_CALLBACK
    _EVENT_CALLBACK = on_event
    _CANCEL_EVENT.clear()
    started = time.monotonic()
    (core.APP_DIR / "temp").mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="job-", dir=str(core.APP_DIR / "temp")))
    try:
        raw_input = str(spec.get("video") or "").strip().strip('"')
        if not raw_input:
            raise core.FatalError("请先选择视频文件。")
        target = Path(raw_input)
        if not target.exists():
            raise core.FatalError(f"找不到文件：{target}")
        fmt = str(spec.get("format") or core.load_settings()["format"])
        if fmt not in ("zh", "bilingual", "both"):
            raise core.FatalError("输出格式无效")
        reuse = bool(spec.get("reuse_existing", True))
        force = bool(spec.get("force_transcribe", False))
        settings = core.load_settings()

        existing = None
        if target.suffix.lower() == ".srt":
            jp_srt = target
            reused = True
            video = None
        else:
            video = target
            if not reuse:
                force = True
            if not force:
                for cand in core.japanese_srt_candidates(video):
                    if cand.exists() and cand.is_file() and cand.stat().st_size > 0:
                        peek = core.parse_srt(cand.read_text(encoding="utf-8-sig", errors="replace"))
                        if peek:
                            existing = cand
                            break
            if existing is not None:
                jp_srt = existing
                reused = True
            else:
                reused = False
                jp_srt = None

        emit("job-start", input=str(target), format=fmt)
        if reused and jp_srt is not None:
            cues_peek = core.parse_srt(jp_srt.read_text(encoding="utf-8-sig", errors="replace"))
            if not cues_peek:
                raise core.FatalError(f"已有日语字幕为空或格式无法解析：{jp_srt}")
            log(f"复用已有日语字幕：{jp_srt.name}（{len(cues_peek)} 条），跳过语音识别。")
            stage("asr", "done", 1.0, f"复用已有日语字幕 · {len(cues_peek)} 条", reused=True)
        else:
            if video is None or video.suffix.lower() == ".srt":
                raise core.FatalError("没有可用的视频文件来执行语音识别。")
            (core.APP_DIR / "temp").mkdir(parents=True, exist_ok=True)
            stage("asr", "running", 0.0, "准备语音识别")
            produced = transcribe_to_ja(video, settings, work)
            stage("asr", "done", 1.0, "日语字幕识别完成")
            # Copy the generated SRT next to the video so PotPlayer can reuse it.
            jp_srt = video.with_name(video.stem + ".ja.srt")
            if jp_srt.exists() and jp_srt.resolve() != produced.resolve():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                backup = jp_srt.with_name(jp_srt.name + f".bak-{stamp}")
                shutil.copy2(jp_srt, backup)
                log(f"已备份旧日语字幕：{backup.name}")
            shutil.copyfile(produced, jp_srt)
            log(f"日语字幕已保存：{jp_srt}")

        cues = core.parse_srt(jp_srt.read_text(encoding="utf-8-sig", errors="replace"))
        if not cues:
            raise core.FatalError(f"没有从 {jp_srt} 解析到字幕条目。")

        stage("translate", "running", 0.0, f"准备翻译 {len(cues)} 条字幕")
        _check_cancel()
        key = core.load_key(required=True)
        model, endpoint = settings["model"], settings["endpoint"]
        chunk_size = max(1, int(spec.get("chunk_size") or settings["chunk_size"]))
        refresh = bool(spec.get("refresh", False))
        cache = core.Cache()
        client = core.ChatClient(
            key, model, endpoint, float(settings["temperature"]), int(settings["max_retries"]),
        )

        def on_progress(done: int, total: int, api_lines: int, hits: int) -> None:
            _check_cancel()
            progress(
                "translate", done / max(total, 1),
                f"翻译字幕 {done}/{total} · 本次 API {api_lines} 条 · 缓存 {hits} 条",
            )

        try:
            with contextlib.redirect_stdout(sys.stderr):
                translations, cache_hits, api_lines = core.translate_cues(
                    cues, client, cache, chunk_size, refresh, on_progress,
                )
        finally:
            cache.close()
        log(
            f"翻译完成：{api_lines} 条走 API，{cache_hits} 条命中缓存；"
            f"请求 {client.calls} 次，输入 {client.prompt_tokens} tokens，输出 {client.completion_tokens} tokens。"
        )
        stage("translate", "done", 1.0, f"翻译完成 · API {api_lines} 条 · 缓存 {cache_hits} 条")

        stage("export", "running", 0.2, "写出字幕文件")
        outputs: list[dict] = []
        base = core.default_output_base(jp_srt)
        if target.suffix.lower() == ".srt" and jp_srt == target:
            base = core.default_output_base(jp_srt)
        out_parent = jp_srt.parent
        if fmt in ("zh", "both"):
            path = out_parent / (base + ".zh.srt")
            if path.resolve() == jp_srt.resolve():
                raise core.FatalError("输出路径与日语输入相同，已停止。")
            core.write_atomic(path, core.render_srt(cues, translations, "zh"))
            outputs.append({"kind": "zh", "label": "简体中文", "path": str(path)})
        if fmt in ("bilingual", "both"):
            path = out_parent / (base + ".zh-ja.srt")
            if path.resolve() == jp_srt.resolve():
                raise core.FatalError("输出路径与日语输入相同，已停止。")
            core.write_atomic(path, core.render_srt(cues, translations, "bilingual"))
            outputs.append({"kind": "bilingual", "label": "中日双语", "path": str(path)})
        stage("export", "done", 1.0, f"已生成 {len(outputs)} 份字幕")
        elapsed = time.monotonic() - started
        result = {
            "type": "result",
            "video": str(target) if video is not None else "",
            "japanese_srt": str(jp_srt),
            "reused_japanese": reused,
            "outputs": outputs,
            "preview": [
                {"index": i + 1, "timing": cue.timing, "source": cue.text, "translation": translations[i]}
                for i, cue in enumerate(cues)
            ],
            "stats": {
                "cues": len(cues),
                "api_lines": api_lines,
                "cache_hits": cache_hits,
                "requests": client.calls,
                "prompt_tokens": client.prompt_tokens,
                "completion_tokens": client.completion_tokens,
                "elapsed_sec": round(elapsed, 1),
                "model": model,
                "format": fmt,
            },
        }
        emit(**result)
        return 0
    except CancelledError:
        emit("cancelled")
        return 2
    except core.FatalError as exc:
        emit("error", message=str(exc))
        return 1
    except core.RetryableError as exc:
        emit("error", message=str(exc))
        return 1
    except Exception as exc:  # unexpected programming/runtime error
        traceback.print_exc(file=sys.stderr)
        emit("error", message=f"内部错误：{type(exc).__name__}: {exc}")
        return 1
    finally:
        _EVENT_CALLBACK = previous_callback
        try:
            shutil.rmtree(work, ignore_errors=True)
        except Exception:
            pass


def main() -> int:
    if len(sys.argv) < 2:
        emit("error", message="缺少 worker 子命令")
        return 2
    cmd = sys.argv[1]
    try:
        if cmd == "config-get":
            emit(type="config", **public_config())
            return 0
        if cmd == "config-save":
            data = json.loads(sys.stdin.read() or "{}")
            emit(type="config", **save_config(data))
            return 0
        if cmd == "config-test":
            emit(type="test", **test_config())
            return 0
        if cmd == "detect-whisper":
            emit(type="whisper", ok=True, whisper=detect_whisper(core.load_settings()))
            return 0
        if cmd == "job":
            spec = json.loads(sys.stdin.read() or "{}")
            (core.APP_DIR / "temp").mkdir(parents=True, exist_ok=True)
            return run_job(spec)
        emit(ok=False, type="error", message="未知 worker 子命令：" + cmd)
        return 2
    except core.FatalError as exc:
        emit(ok=False, type="error", message=str(exc))
        return 1
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        emit(ok=False, type="error", message=f"内部错误：{type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

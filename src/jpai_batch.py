#!/usr/bin/env python3
"""JpAi batch subtitle translator.

Two ways to watch Japanese video with Chinese subtitles:
  1. Live mode: the PotPlayer .as extension translates each subtitle as it appears.
  2. Batch mode (this tool): translate an existing Japanese SRT once, save a local
     Chinese SRT, and watch it later without calling the API again.

Only standard-library modules are used. The API key is encrypted with Windows
DPAPI for the current Windows user; it is never written to this project folder.
"""
from __future__ import annotations

import argparse
import ctypes
import getpass
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

APP_NAME = "JpAi"
APP_DIR = Path(os.environ.get("JPAI_DATA_DIR") or (Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / APP_NAME))
SECRET_FILE = APP_DIR / "deepseek.key.dpapi"
SETTINGS_FILE = APP_DIR / "settings.json"
CACHE_FILE = APP_DIR / "translations.sqlite3"

DEFAULTS = {
    "model": "deepseek-chat",
    "endpoint": "https://api.deepseek.com/v1/chat/completions",
    "format": "zh",
    "chunk_size": 8,
    "temperature": 0.2,
    "max_retries": 4,
    "language": "ja",
    "whisper_engine_dir": "",
    "whisper_model_dir": "",
    "whisper_model": "large-v3",
    "device": "cuda",
    "auto_check_updates": True,
}

PROMPT_VERSION = "jpai-batch-1"
SYSTEM_PROMPT = (
    "You are a professional subtitle translator. Translate Japanese dialogue into natural, concise "
    "Simplified Chinese for on-screen subtitles.\n"
    "Rules:\n"
    "1. Preserve meaning, tone, register, emotion and humour. Do not add, omit, sanitize or weaken information.\n"
    "2. Use idiomatic spoken Chinese, not literal word-for-word Japanese sentence structure.\n"
    "3. Keep names, honorifics, numbers and recurring terms consistent with the supplied context.\n"
    "4. Keep each line short enough to read while watching. Drop only meaningless verbal fillers.\n"
    "5. Output ONLY the translation(s), with no notes, explanations, romanization or added quotation marks."
)
BATCH_RULES = (
    "\n\nThe user message is a JSON array of subtitle lines. Return ONLY a valid JSON array of the same length. "
    "Each array element must be the Simplified Chinese translation of the corresponding input line. "
    "Keep the same order and do not merge or split lines. Do not wrap the array in a markdown fence."
)


class FatalError(RuntimeError):
    pass


class RetryableError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Windows DPAPI: protect the API key for the current Windows user
# ---------------------------------------------------------------------------

class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise FatalError("DPAPI key storage is Windows-only; use the DEEPSEEK_API_KEY environment variable instead.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob = _DataBlob()
    buf = ctypes.create_string_buffer(data, len(data))
    blob.cbData = len(data)
    blob.pbData = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
    out = _DataBlob()
    if protect:
        fn = crypt32.CryptProtectData
        fn.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.c_wchar_p, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_DataBlob),
        ]
        fn.restype = ctypes.c_int
        ok = fn(ctypes.byref(blob), "JpAi DeepSeek API key", None, None, None, 0, ctypes.byref(out))
    else:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [
            ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob),
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_DataBlob),
        ]
        fn.restype = ctypes.c_int
        ok = fn(ctypes.byref(blob), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(out.pbData)


def store_key(key: str) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    blob = _dpapi(key.encode("utf-8"), protect=True)
    tmp = SECRET_FILE.with_suffix(".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, SECRET_FILE)
    print(f"API key 已用当前 Windows 账户加密保存：{SECRET_FILE}")


def load_key(required: bool = True) -> str:
    env = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env:
        return env
    if SECRET_FILE.exists():
        try:
            return _dpapi(SECRET_FILE.read_bytes(), protect=False).decode("utf-8").strip()
        except Exception as exc:
            raise FatalError(f"读取本地 API key 失败：{exc}。请运行 --set-key 重新保存。") from exc
    if not required:
        return ""
    if not sys.stdin.isatty():
        raise FatalError("尚未配置 API key。请先运行：jpai_batch.py --set-key")
    key = getpass.getpass("DeepSeek API Key（输入不会显示）: ").strip()
    if not key:
        raise FatalError("API key 为空")
    return key


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def load_settings() -> dict:
    settings = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        try:
            user = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(user, dict):
                settings.update({k: v for k, v in user.items() if v is not None})
        except Exception as exc:
            print(f"警告：读取设置失败，将使用默认值（{exc}）", file=sys.stderr)
    return settings


def write_default_settings() -> None:
    if SETTINGS_FILE.exists():
        return
    APP_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# SRT parsing / writing
# ---------------------------------------------------------------------------

@dataclass
class Cue:
    number: str
    timing: str
    text_lines: list[str]

    @property
    def text(self) -> str:
        return " ".join(part.strip() for part in self.text_lines if part.strip()).strip()


TIME_RE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}")


def parse_srt(raw: str) -> list[Cue]:
    text = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n[ \t]*\n+", text.strip())
    cues: list[Cue] = []
    for block in blocks:
        lines = block.split("\n")
        # A cue may optionally omit its numeric index.
        if len(lines) >= 2 and lines[0].strip().lstrip("\ufeff").isdigit():
            number = lines[0].strip()
            timing_idx = 1
        else:
            number = str(len(cues) + 1)
            timing_idx = 0
        if timing_idx >= len(lines) or not TIME_RE.match(lines[timing_idx]):
            # Ignore leading junk such as a "WEBVTT" header rather than shifting cues.
            continue
        body = lines[timing_idx + 1:]
        cues.append(Cue(number=number, timing=lines[timing_idx].strip(), text_lines=body))
    return cues


def render_srt(cues: list[Cue], translations: list[str], fmt: str) -> str:
    blocks: list[str] = []
    for i, (cue, translated) in enumerate(zip(cues, translations), start=1):
        body = translated.strip()
        if fmt == "bilingual" and cue.text:
            body = body + "\n" + cue.text
        blocks.append(f"{i}\n{cue.timing}\n{body}\n")
    return "\n".join(blocks).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Source discovery / naming
# ---------------------------------------------------------------------------

def looks_translatable(text: str) -> bool:
    """Skip pure symbols/number lines; translate everything containing Japanese or CJK text."""
    return any(
        "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uff66" <= ch <= "\uff9f"
        for ch in text
    )


def japanese_srt_candidates(target: Path) -> list[Path]:
    if target.is_file() and target.suffix.lower() == ".srt":
        return [target]
    stem = target.stem
    parent = target.parent
    return [
        parent / f"{stem}.ja.srt",
        parent / f"{stem}.jp.srt",
        parent / f"{stem}.jpn.srt",
        parent / f"{stem}.ja-jp.srt",
        parent / f"{stem}.srt",
    ]


def default_output_base(source_srt: Path) -> str:
    name = source_srt.name
    low = name.lower()
    for suffix in (".ja-jp.srt", ".jpn.srt", ".jp.srt", ".ja.srt", ".japanese.srt", ".srt"):
        if low.endswith(suffix):
            return name[: -len(suffix)]
    return source_srt.stem


def output_paths(source_srt: Path, fmt: str, explicit_output: str | None) -> tuple[Path, Path | None]:
    base = default_output_base(source_srt)
    if explicit_output:
        zh = Path(explicit_output)
        bilingual = zh.with_name(zh.stem + ".bilingual" + zh.suffix) if fmt == "both" else (zh if fmt == "bilingual" else None)
    else:
        zh = source_srt.with_name(base + ".zh.srt")
        bilingual = source_srt.with_name(base + ".zh-ja.srt")
    return zh, bilingual


# ---------------------------------------------------------------------------
# Persistent cache
# ---------------------------------------------------------------------------

class Cache:
    def __init__(self, path: Path = CACHE_FILE):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(str(path), timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS translations ("
            "key TEXT PRIMARY KEY, source TEXT NOT NULL, translation TEXT NOT NULL, "
            "model TEXT NOT NULL, updated TEXT NOT NULL)"
        )
        self.db.commit()

    @staticmethod
    def key(source: str, model: str, endpoint: str) -> str:
        payload = "\x00".join((PROMPT_VERSION, model, endpoint, source))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, source: str, model: str, endpoint: str) -> str | None:
        row = self.db.execute(
            "SELECT translation FROM translations WHERE key=?", (self.key(source, model, endpoint),)
        ).fetchone()
        return row[0] if row else None

    def put(self, source: str, translation: str, model: str, endpoint: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO translations(key, source, translation, model, updated) VALUES(?,?,?,?,?)",
            (
                self.key(source, model, endpoint), source, translation, model,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        self.db.commit()

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM translations").fetchone()[0])

    def close(self) -> None:
        self.db.close()


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------

def _clean_model_text(text: str) -> str:
    s = text.strip().replace("\r\n", "\n").replace("\r", "\n")
    end_think = s.find("</think>")
    if end_think != -1:
        s = s[end_think + 8:].strip()
    if s.startswith("```"):
        s = re.sub(r"^```[^\n]*\n?", "", s)
        s = re.sub(r"\n?```\s*$", "", s)
    return s.strip()


def _extract_json_array(text: str):
    s = text.strip()
    end_think = s.find("</think>")
    if end_think != -1:
        s = s[end_think + 8:].strip()
    if s.startswith("```"):
        s = re.sub(r"^```[^\n]*\n?", "", s)
        s = re.sub(r"\n?```\s*$", "", s).strip()
    try:
        value = json.loads(s)
    except json.JSONDecodeError:
        left, right = s.find("["), s.rfind("]")
        if left == -1 or right <= left:
            raise
        value = json.loads(s[left:right + 1])
    if not isinstance(value, list):
        raise ValueError("model did not return an array")
    return value


class ChatClient:
    def __init__(self, key: str, model: str, endpoint: str, temperature: float = 0.2, max_retries: int = 4):
        self.key = key
        self.model = model
        self.endpoint = endpoint
        self.temperature = temperature
        self.max_retries = max(0, int(max_retries))
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def _post(self, messages: list[dict], max_tokens: int) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_error = ""
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                self.endpoint, data=data, method="POST",
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Authorization": "Bearer " + self.key,
                    "Accept": "application/json",
                    "User-Agent": "JpAi-Batch/1.0",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    self.calls += 1
                    body = json.loads(resp.read().decode("utf-8"))
                usage = body.get("usage") or {}
                self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
                self.completion_tokens += int(usage.get("completion_tokens") or 0)
                content = body["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise RetryableError("模型返回了空内容")
                return content
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", "replace")
                detail = raw[:400]
                try:
                    detail = json.loads(raw).get("error", {}).get("message") or detail
                except Exception:
                    pass
                last_error = f"HTTP {exc.code}: {detail}"
                if exc.code in (401, 403):
                    raise FatalError("DeepSeek 拒绝了这个 API Key（" + last_error + "）。请用 --set-key 更新。") from exc
                if exc.code == 402:
                    raise FatalError("DeepSeek 账户余额不足：" + last_error) from exc
                if exc.code in (400, 404, 422):
                    raise FatalError("API 请求被拒绝：" + last_error) from exc
                if exc.code == 429 and attempt < self.max_retries:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else 2.0 * (2 ** attempt)
                    time.sleep(min(delay, 30.0))
                    continue
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                last_error = f"响应格式异常：{type(exc).__name__}: {exc}"
            except RetryableError as exc:
                last_error = str(exc)
            if attempt < self.max_retries:
                time.sleep(min(1.0 * (2 ** attempt), 12.0))
        raise RetryableError("API 重试后仍失败：" + last_error)

    def translate_batch(self, sources: list[str], context_pairs: Iterable[tuple[str, str]] = ()) -> list[str]:
        context_text = ""
        pairs = list(context_pairs)
        if pairs:
            context_text = "\n\nEarlier subtitle pairs for terminology/tone consistency (do not translate again):\n"
            context_text += "\n".join(f"{src} => {dst}" for src, dst in pairs[-4:])
        system = SYSTEM_PROMPT + BATCH_RULES + context_text
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(sources, ensure_ascii=False)},
        ]
        content = self._post(messages, max_tokens=max(256, len(sources) * 180))
        try:
            values = _extract_json_array(content)
        except Exception as exc:
            raise RetryableError("模型没有返回合法 JSON 数组") from exc
        if len(values) != len(sources) or any(not isinstance(v, str) or not v.strip() for v in values):
            raise RetryableError(f"模型返回了 {len(values)} 条译文，但请求有 {len(sources)} 条")
        return [_clean_model_text(v).strip() for v in values]

    def translate_one(self, source: str, context_pairs: Iterable[tuple[str, str]] = ()) -> str:
        context_text = ""
        pairs = list(context_pairs)
        if pairs:
            context_text = "\n\nEarlier subtitle pairs for context only (do not translate them again):\n"
            context_text += "\n".join(f"{src} => {dst}" for src, dst in pairs[-4:])
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT + context_text},
            {"role": "user", "content": source},
        ]
        return _clean_model_text(self._post(messages, max_tokens=400)).strip()


# ---------------------------------------------------------------------------
# Translation workflow
# ---------------------------------------------------------------------------

def translate_cues(
    cues: list[Cue], client: ChatClient, cache: Cache, chunk_size: int, refresh: bool = False,
    on_progress=None,
) -> tuple[list[str], int, int]:
    sources = [cue.text for cue in cues]
    results: list[str | None] = [None] * len(sources)
    cache_hits = 0
    api_lines = 0
    for i, source in enumerate(sources):
        if not looks_translatable(source):
            results[i] = source
            cache_hits += 1
            continue
        if not refresh:
            cached = cache.get(source, client.model, client.endpoint)
            if cached is not None:
                results[i] = cached
                cache_hits += 1
    print(f"共 {len(sources)} 条字幕；本地缓存命中 {cache_hits} 条。", flush=True)
    chunk_size = max(1, int(chunk_size))
    last_context: list[tuple[str, str]] = []

    for start in range(0, len(sources), chunk_size):
        indexes = [i for i in range(start, min(start + chunk_size, len(sources))) if results[i] is None]
        if not indexes:
            for i in range(start, min(start + chunk_size, len(sources))):
                if results[i] is not None:
                    last_context.append((sources[i], results[i]))
            continue
        pending_sources = [sources[i] for i in indexes]
        values: list[str] | None = None
        try:
            values = client.translate_batch(pending_sources, last_context)
            api_lines += len(indexes)
        except RetryableError as batch_exc:
            print(f"  批量请求失败，改为逐条重试：{batch_exc}", file=sys.stderr)
            values = []
            for j, source in enumerate(pending_sources):
                try:
                    one = client.translate_one(source, last_context)
                except RetryableError as exc:
                    raise FatalError(
                        f"第 {indexes[j] + 1} 条字幕翻译失败：{exc}。已完成的译文在缓存中，可稍后重跑。"
                    ) from exc
                values.append(one)
                last_context.append((source, one))
                api_lines += 1
        for i, source, value in zip(indexes, pending_sources, values):
            value = value.strip()
            if not value:
                raise FatalError(f"第 {i + 1} 条字幕得到空译文，已停止。")
            results[i] = value
            cache.put(source, value, client.model, client.endpoint)
        for i in range(start, min(start + chunk_size, len(sources))):
            if results[i] is not None:
                last_context.append((sources[i], results[i]))
        done = sum(1 for x in results if x is not None)
        print(f"  进度 {done}/{len(results)}（本次 API 翻译 {api_lines} 条）", flush=True)
        if on_progress is not None:
            on_progress(done, len(results), api_lines, cache_hits)

    final = [r if r is not None else "" for r in results]
    if any(not r for r in final):
        raise FatalError("有字幕没有译文，未写入输出文件。")
    return final, cache_hits, api_lines


def resolve_source(target: Path) -> Path:
    candidates = japanese_srt_candidates(target)
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate
    if target.suffix.lower() == ".srt" and not target.exists():
        raise FatalError(f"字幕文件不存在：{target}")
    raise FatalError(
        "没有找到日语字幕文件。请先用 PotPlayer 的“声音生成字幕（实时）”生成同名的 .ja.srt，"
        "再运行本工具。查找过：" + "；".join(str(c) for c in candidates)
    )


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + str(os.getpid()))
    tmp.write_text(text, encoding="utf-8-sig", newline="\r\n")
    os.replace(tmp, path)


def show_status() -> int:
    settings = load_settings()
    key = load_key(required=False)
    print(f"配置文件：{SETTINGS_FILE}（{'存在' if SETTINGS_FILE.exists() else '使用默认值'}）")
    print(f"模型：{settings['model']}  接口：{settings['endpoint']}  输出格式：{settings['format']}  每批行数：{settings['chunk_size']}")
    print("API key：" + ("已配置（已加密保存）" if SECRET_FILE.exists() else ("已通过环境变量提供" if key else "未配置")))
    try:
        cache = Cache()
        print(f"已缓存译文：{cache.count()} 条")
        cache.close()
    except Exception as exc:
        print(f"缓存状态读取失败：{exc}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="JpAi 批量字幕翻译：把已有日语 SRT 一次性翻译成简体中文 SRT。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  jpai_batch.py --set-key                加密保存 DeepSeek API key\n"
            "  jpai_batch.py \"D:\\Movies\\video.mp4\"     自动寻找 video.ja.srt 并生成 video.zh.srt\n"
            "  jpai_batch.py video.ja.srt --format bilingual   生成中英双语 SRT\n"
            "  jpai_batch.py video.ja.srt --dry-run     只检查输入输出和缓存，不调用 API"
        ),
    )
    p.add_argument("input", nargs="?", help="视频文件，或已有日语 .srt 字幕")
    p.add_argument("--set-key", action="store_true", help="提示输入 DeepSeek API key 并用 Windows DPAPI 加密保存")
    p.add_argument("--status", action="store_true", help="显示配置、模型、缓存状态（不显示密钥）")
    p.add_argument("--model", help="覆盖配置中的模型名，例如 deepseek-chat")
    p.add_argument("--endpoint", help="覆盖配置中的 OpenAI 兼容接口地址")
    p.add_argument("--format", choices=("zh", "bilingual", "both"), help="zh=仅中文；bilingual=中英双语；both=同时生成两种")
    p.add_argument("--output", help="明确指定中文输出文件路径")
    p.add_argument("--chunk-size", type=int, help="每次 API 请求翻译的字幕条数（默认 8）")
    p.add_argument("--limit", type=int, help="只处理前 N 条字幕（测试用）")
    p.add_argument("--refresh", action="store_true", help="忽略既有缓存并重新翻译")
    p.add_argument("--dry-run", action="store_true", help="只显示找到的字幕和输出位置，不调用 API")
    p.add_argument("--overwrite", action="store_true", help="允许覆盖已经存在的输出字幕")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.set_key:
        key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not key and not sys.stdin.isatty():
            raise FatalError("非交互模式下请通过 DEEPSEEK_API_KEY 环境变量提供密钥。")
        if not key:
            key = getpass.getpass("DeepSeek API Key（输入不会显示）: ").strip()
        if not key:
            raise FatalError("API key 为空")
        store_key(key)
        write_default_settings()
        return 0
    if args.status:
        return show_status()
    if not args.input:
        parser.print_help()
        return 0

    settings = load_settings()
    if not SETTINGS_FILE.exists():
        write_default_settings()
    model = args.model or settings["model"]
    endpoint = args.endpoint or settings["endpoint"]
    fmt = args.format or settings["format"]
    chunk_size = args.chunk_size or int(settings["chunk_size"])
    temperature = float(settings.get("temperature", 0.2))
    max_retries = int(settings.get("max_retries", 4))
    input_path = Path(args.input).expanduser()

    source_srt = resolve_source(input_path)
    cues = parse_srt(source_srt.read_text(encoding="utf-8-sig", errors="replace"))
    if not cues:
        raise FatalError(f"在 {source_srt} 里没有解析到 SRT 字幕条目。")
    if args.limit is not None:
        if args.limit <= 0:
            raise FatalError("--limit 必须是正整数")
        cues = cues[: args.limit]

    zh_path, bilingual_path = output_paths(source_srt, fmt, args.output)
    targets: list[tuple[str, Path]] = []
    if fmt in ("zh", "both"):
        targets.append(("zh", zh_path))
    if fmt in ("bilingual", "both"):
        targets.append(("bilingual", bilingual_path or source_srt.with_name(default_output_base(source_srt) + ".zh-ja.srt")))
    for _, path in targets:
        if path.resolve() == source_srt.resolve():
            raise FatalError("输出文件不能与输入字幕相同，请换一个 --output 或 --format。")
        if path.exists() and not args.overwrite:
            raise FatalError(f"输出文件已存在：{path}。确认要覆盖时加 --overwrite。")

    print(f"日语字幕：{source_srt}")
    print(f"共 {len(cues)} 条字幕，输出格式：{fmt}")
    for kind, path in targets:
        print(f"  {kind}: {path}")
    print(f"模型：{model}；接口：{endpoint}；每批 {chunk_size} 条")
    cache = Cache()
    try:
        preview_hits = 0
        for cue in cues:
            if not looks_translatable(cue.text) or cache.get(cue.text, model, endpoint) is not None:
                preview_hits += 1
        print(f"缓存中已有（含无需翻译的符号行）：{preview_hits}/{len(cues)} 条")
        if args.dry_run:
            print("dry-run：未调用 API，未写输出文件。")
            return 0
        key = load_key()
        if key == "sk-":
            raise FatalError("API key 无效")
        client = ChatClient(key, model, endpoint, temperature, max_retries)
        translations, cache_hits, api_lines = translate_cues(cues, client, cache, chunk_size, args.refresh)
    finally:
        cache.close()

    for kind, path in targets:
        write_atomic(path, render_srt(cues, translations, kind))
        print(f"已生成：{path}")
    print(
        f"完成。本次请求 {client.calls} 次，API 翻译 {api_lines} 条，缓存命中 {cache_hits} 条；"
        f"tokens：输入 {client.prompt_tokens}，输出 {client.completion_tokens}。"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FatalError as exc:
        print("错误：" + str(exc), file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        print("\n已取消；已完成的译文保留在本地缓存中。", file=sys.stderr)
        raise SystemExit(130)

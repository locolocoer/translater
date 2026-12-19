"""Download and install optional Whisper engine / model into the app folder.

The GUI executable stays small. On a machine without PotPlayer's bundled engine
the user can fetch these immutable, checksum-verified assets from the project's
OSS mirror into:

    <install folder>/engines/Faster-Whisper-XXL/
    <install folder>/models/faster-whisper-large-v3/
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

from jpai_release import APP_VERSION, GITHUB_REPO, dependency_urls
from jpai_update import CHUNK, DownloadCancelled, UpdateError, download_file, fetch_json

ENGINE_SUBDIR = Path("engines") / "Faster-Whisper-XXL"
MODEL_DIRNAME = "faster-whisper-large-v3"
MODEL_SUBDIR = Path("models") / MODEL_DIRNAME
ENGINE_REQUIRED = ("faster-whisper-xxl.exe", "ffmpeg.exe")
MODEL_REQUIRED = ("model.bin", "config.json", "tokenizer.json", "vocabulary.json", "preprocessor_config.json")


class DependencyError(RuntimeError):
    pass


def default_install_dir() -> Path:
    override = os.environ.get("JPAI_INSTALL_DIR", "").strip()
    if override:
        return Path(override)
    if getattr(__import__("sys"), "frozen", False):
        return Path(__import__("sys").executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def engine_dir(install_dir: os.PathLike | str) -> Path:
    return Path(install_dir) / ENGINE_SUBDIR


def model_dir(install_dir: os.PathLike | str) -> Path:
    return Path(install_dir) / MODEL_SUBDIR


def state(install_dir: os.PathLike | str | None = None) -> dict:
    root = Path(install_dir) if install_dir is not None else default_install_dir()
    eng = engine_dir(root)
    mod = model_dir(root)
    engine_ok = all((eng / n).is_file() for n in ENGINE_REQUIRED) and (eng / "_xxl_data").is_dir()
    model_ok = all((mod / n).is_file() for n in MODEL_REQUIRED)
    return {
        "install_dir": str(root.resolve()),
        "engine_dir": str(eng),
        "model_dir": str(mod),
        "engine_installed": bool(engine_ok),
        "model_installed": bool(model_ok),
        "missing": [k for k, ok in (("engine", engine_ok), ("model", model_ok)) if not ok],
    }


def _urls(item: dict) -> list[str]:
    urls = item.get("urls")
    if isinstance(urls, list) and urls:
        return [str(u) for u in urls]
    url = item.get("url")
    return [str(url)] if isinstance(url, str) and url else []


def _valid_sha(value) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{64}", str(value or "").lower()))


def validate_dependency_manifest(data: dict) -> dict:
    if not isinstance(data, dict) or int(data.get("schema") or 0) != 1:
        raise DependencyError("组件清单格式不受支持")
    engine = data.get("engine")
    model = data.get("model")
    if not isinstance(engine, dict) or not _urls(engine):
        raise DependencyError("组件清单缺少 Whisper 引擎下载地址")
    if not _valid_sha(engine.get("sha256")) or int(engine.get("size") or 0) <= 0:
        raise DependencyError("组件清单缺少有效的引擎校验信息")
    if not isinstance(model, dict) or not isinstance(model.get("files"), list):
        raise DependencyError("组件清单缺少识别模型文件列表")
    names = set()
    for item in model["files"]:
        if not isinstance(item, dict) or not _urls(item):
            raise DependencyError("识别模型清单缺少下载地址")
        name = str(item.get("path") or item.get("name") or "")
        if name != Path(name).name or name in ("", ".", "..") or "\\" in name or "/" in name:
            raise DependencyError("识别模型清单包含非法文件名")
        if not _valid_sha(item.get("sha256")) or int(item.get("size") or 0) <= 0:
            raise DependencyError("识别模型文件缺少校验信息：" + name)
        names.add(name)
    missing = [n for n in MODEL_REQUIRED if n not in names]
    if missing:
        raise DependencyError("识别模型清单不完整：" + ", ".join(missing))
    return data


def fetch_dependency_manifest(urls=None, timeout: float = 10.0) -> dict:
    try:
        return validate_dependency_manifest(fetch_json(urls or dependency_urls(), timeout=timeout))
    except DependencyError:
        raise
    except UpdateError as exc:
        raise DependencyError(str(exc)) from exc


def human_size(num: int | float) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _event(cb, **kwargs) -> None:
    if cb is not None:
        try:
            cb(kwargs)
        except Exception:
            pass


def _safe_extract_zip(archive: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    resolved_target = target.resolve()
    with zipfile.ZipFile(archive) as zf:
        bad = zf.testzip()
        if bad:
            raise DependencyError("Whisper 压缩包损坏：" + bad)
        for info in zf.infolist():
            raw = info.filename.replace("\\", "/")
            name = PurePosixPath(raw)
            if not raw or name.is_absolute() or ".." in name.parts or ":" in raw or raw.startswith("/"):
                raise DependencyError("Whisper 压缩包包含不安全路径")
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise DependencyError("Whisper 压缩包不允许符号链接")
            dest = (target / Path(*name.parts)).resolve()
            if resolved_target != dest and resolved_target not in dest.parents:
                raise DependencyError("Whisper 压缩包路径越界")
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)


def install_engine(manifest: dict, install_dir: Path, work_dir: Path, event_cb=None, cancel=None, base_done=0, total=0) -> None:
    engine = manifest["engine"]
    size = int(engine["size"])
    archive = work_dir / "faster-whisper-xxl-windows.zip"
    _event(event_cb, phase="engine", status="downloading", detail="正在从 OSS 下载 Whisper 识别引擎…", percent=(base_done / total if total else 0))

    last_emit = [0.0]
    def on_chunk(done, expected):
        now = time.monotonic()
        if done != expected and done != size and now - last_emit[0] < 0.15:
            return
        last_emit[0] = now
        pct = ((base_done + done) / total) if total else 0.0
        _event(event_cb, phase="engine", status="downloading", detail=f"正在下载 Whisper 引擎  {human_size(done)} / {human_size(expected or size)}",
               bytes_done=base_done + done, bytes_total=total, percent=pct)

    download_file(_urls(engine), archive, expected_size=size, expected_sha256=str(engine["sha256"]).lower(), progress=on_chunk, cancel=cancel)
    stage = install_dir / "engines" / ".Faster-Whisper-XXL.installing"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    _event(event_cb, phase="engine", status="extracting", detail="下载完成，正在校验并解压 Whisper 引擎…", percent=((base_done + size) / total if total else 0))
    _safe_extract_zip(archive, stage)
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled()
    exe = next(stage.rglob("faster-whisper-xxl.exe"), None)
    if exe is None:
        raise DependencyError("Whisper 压缩包中找不到 faster-whisper-xxl.exe")
    root = exe.parent
    if not (root / "ffmpeg.exe").is_file() or not (root / "_xxl_data").is_dir():
        raise DependencyError("Whisper 引擎包结构不完整，缺少 ffmpeg.exe 或 _xxl_data")
    final = engine_dir(install_dir)
    final.parent.mkdir(parents=True, exist_ok=True)
    if root != stage:
        # Normalize archives whose files live in a single top-level folder.
        normalized = install_dir / "engines" / ".Faster-Whisper-XXL.normalized"
        if normalized.exists():
            shutil.rmtree(normalized)
        shutil.move(str(root), str(normalized))
        shutil.rmtree(stage, ignore_errors=True)
        stage = normalized
    if final.exists():
        shutil.rmtree(final)
    os.replace(stage, final)
    try:
        archive.unlink()
    except OSError:
        pass


def install_model(manifest: dict, install_dir: Path, work_dir: Path, event_cb=None, cancel=None, base_done=0, total=0) -> None:
    model = manifest["model"]
    stage = install_dir / "models" / f".{MODEL_DIRNAME}.installing"
    stage.mkdir(parents=True, exist_ok=True)
    completed = 0
    try:
        for item in model["files"]:
            name = str(item.get("path") or item.get("name"))
            size = int(item["size"])
            sha = str(item["sha256"]).lower()
            dest = stage / name
            if dest.exists():
                ok = False
                if dest.stat().st_size == size:
                    h = hashlib.sha256()
                    with dest.open("rb") as already:
                        for block in iter(lambda: already.read(CHUNK), b""):
                            h.update(block)
                    ok = h.hexdigest().lower() == sha
                if ok:
                    completed += size
                    continue
                dest.unlink()
            _event(event_cb, phase="model", status="downloading", detail=f"正在下载 large-v3 模型 · {name}",
                   percent=((base_done + completed) / total if total else 0))

            last_emit = [0.0]
            def on_chunk(done, expected, _name=name, _size=size, _completed=completed):
                now = time.monotonic()
                if done != expected and done != _size and now - last_emit[0] < 0.15:
                    return
                last_emit[0] = now
                pct = ((base_done + _completed + done) / total) if total else 0.0
                _event(event_cb, phase="model", status="downloading",
                       detail=f"正在下载 large-v3 模型 · {_name}  {human_size(done)} / {human_size(expected or _size)}",
                       bytes_done=base_done + _completed + done, bytes_total=total, percent=pct)

            download_file(_urls(item), dest, expected_size=size, expected_sha256=sha, progress=on_chunk, cancel=cancel)
            completed += size
    except Exception:
        # Keep already completed files and `.part` files for resume if possible;
        # the next call starts from a clean staging folder by design.
        raise
    final = model_dir(install_dir)
    final.parent.mkdir(parents=True, exist_ok=True)
    if final.exists():
        shutil.rmtree(final)
    os.replace(stage, final)


def install_dependencies(manifest: dict, install_dir: os.PathLike | str, components: list[str] | None = None,
                         event_cb: Callable[[dict], None] | None = None, cancel: threading.Event | None = None,
                         work_dir: os.PathLike | str | None = None) -> dict:
    manifest = validate_dependency_manifest(manifest)
    install_dir = Path(install_dir).resolve()
    install_dir.mkdir(parents=True, exist_ok=True)
    current = state(install_dir)
    if components is None:
        components = current["missing"]
    components = [c for c in ("engine", "model") if c in components and not current[f"{c}_installed"]]
    if not components:
        _event(event_cb, phase="done", status="done", detail="所需组件已经安装完成", percent=1.0)
        return state(install_dir)
    total = int(manifest["engine"]["size"]) if "engine" in components else 0
    if "model" in components:
        total += sum(int(x["size"]) for x in manifest["model"]["files"])
    work = Path(work_dir) if work_dir is not None else install_dir / "data" / "downloads"
    work.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(install_dir).free
    extracted = int(manifest["engine"].get("extracted_size") or 5 * 1024**3) if "engine" in components else 0
    needed = total + extracted + 300 * 1024**2
    if free < needed:
        raise DependencyError(f"磁盘空间不足：至少还需要约 {human_size(needed)}，当前可用 {human_size(free)}")
    done_so_far = 0
    _event(event_cb, phase="start", status="running", detail="准备下载语音识别组件…", percent=0.0, bytes_done=0, bytes_total=total)
    if "engine" in components:
        install_engine(manifest, install_dir, work, event_cb, cancel, done_so_far, total)
        done_so_far += int(manifest["engine"]["size"])
    if "model" in components:
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled()
        install_model(manifest, install_dir, work, event_cb, cancel, done_so_far, total)
    result = state(install_dir)
    not_ready = [c for c in components if not result[f"{c}_installed"]]
    if not_ready:
        raise DependencyError("安装完成但仍有组件未通过检查：" + ", ".join(not_ready))
    _event(event_cb, phase="done", status="done", detail="Whisper 引擎与 large-v3 模型安装完成", percent=1.0, bytes_done=total, bytes_total=total)
    return result

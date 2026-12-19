"""Self-update for JpAi Studio (standard library only).

The update manifest is a small JSON document published both to the public OSS
mirror and to the GitHub release. The executable is downloaded to a temporary
file, verified by size + SHA-256, then swapped in by a detached PowerShell
helper after the running process exits.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from jpai_release import APP_VERSION, GITHUB_REPO, update_urls

USER_AGENT = f"JpAi-Studio/{APP_VERSION} (+https://github.com/{GITHUB_REPO})"
CHUNK = 1024 * 1024


class UpdateError(RuntimeError):
    pass


class DownloadCancelled(Exception):
    pass


def _emit(callback, *args, **kwargs):
    if callback is not None:
        try:
            callback(*args, **kwargs)
        except Exception:
            pass


def parse_version(value: str) -> tuple[int, ...]:
    text = str(value or "").strip().lstrip("vV")
    m = re.match(r"^(\d+(?:\.\d+){0,3})", text)
    if not m:
        raise UpdateError(f"无效版本号：{value!r}")
    parts = [int(x) for x in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def sha256_file(path: os.PathLike | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def is_newer(latest: str, current: str = APP_VERSION) -> bool:
    try:
        return parse_version(latest) > parse_version(current)
    except UpdateError:
        return False


def _http_get(url: str, timeout: float, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*", **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_json(urls, timeout: float = 8.0) -> dict:
    if isinstance(urls, str):
        urls = [urls]
    errors: list[str] = []
    for url in urls:
        try:
            with _http_get(url, timeout) as resp:
                raw = resp.read(4 * 1024 * 1024)
            data = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                raise UpdateError("清单不是 JSON 对象")
            return data
        except Exception as exc:
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
    raise UpdateError("无法获取更新清单；" + " | ".join(errors[-2:]))


def validate_update_manifest(data: dict) -> dict:
    if not isinstance(data, dict) or not data.get("version"):
        raise UpdateError("更新清单缺少 version")
    parse_version(data["version"])
    asset = data.get("asset")
    if not isinstance(asset, dict):
        raise UpdateError("更新清单缺少 asset")
    urls = asset.get("urls")
    if not isinstance(urls, list) or not urls:
        url = asset.get("url")
        urls = [url] if isinstance(url, str) and url else []
    if not urls:
        raise UpdateError("更新清单缺少下载地址")
    digest = str(asset.get("sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateError("更新清单缺少有效 SHA-256")
    try:
        size = int(asset.get("size"))
    except Exception as exc:
        raise UpdateError("更新清单缺少有效文件大小") from exc
    if size <= 0:
        raise UpdateError("更新文件大小无效")
    out = dict(data)
    out["asset"] = dict(asset, urls=[str(u) for u in urls], sha256=digest, size=size)
    return out


def check_for_update(current: str = APP_VERSION, urls=None, timeout: float = 8.0) -> dict | None:
    data = validate_update_manifest(fetch_json(urls or update_urls(), timeout=timeout))
    if is_newer(data["version"], current):
        return data
    return None


def download_file(
    urls,
    destination: os.PathLike | str,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    progress: Callable[[int, int | None], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float = 30.0,
) -> Path:
    """Download with HTTP Range resume; verify size and optional SHA-256.

    A partial `.part` file is kept when interrupted so the next attempt resumes.
    Each URL is tried as a fallback mirror.
    """
    if isinstance(urls, str):
        urls = [urls]
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    errors: list[str] = []
    for url in urls:
        try:
            existing = part.stat().st_size if part.exists() else 0
            if expected_size is not None and existing > expected_size:
                part.unlink(missing_ok=True)
                existing = 0
            headers = {}
            if existing:
                headers["Range"] = f"bytes={existing}-"
            iterator = None
            try:
                resp = _http_get(str(url), timeout, headers)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and expected_size is not None and existing == expected_size:
                    iterator = None
                    resp = None
                else:
                    raise
            if resp is not None:
                with resp:
                    status = getattr(resp, "status", None) or resp.getcode()
                    if existing and status != 206:
                        # Mirror ignored Range: start again from zero.
                        existing = 0
                        mode = "wb"
                    else:
                        mode = "ab" if existing else "wb"
                    length = resp.headers.get("Content-Length")
                    total = expected_size
                    if total is None and length and str(length).isdigit():
                        total = existing + int(length)
                    hasher = hashlib.sha256()
                    if existing:
                        with part.open("rb") as old:
                            while True:
                                block = old.read(CHUNK)
                                if not block:
                                    break
                                hasher.update(block)
                    done = existing
                    with part.open(mode) as out:
                        while True:
                            if cancel is not None and cancel.is_set():
                                raise DownloadCancelled()
                            block = resp.read(CHUNK)
                            if not block:
                                break
                            out.write(block)
                            hasher.update(block)
                            done += len(block)
                            _emit(progress, done, total)
                if expected_size is not None and done != expected_size:
                    raise UpdateError(f"文件大小不符：应为 {expected_size}，实际 {done}")
                if expected_sha256:
                    actual = hasher.hexdigest()
                    if actual.lower() != expected_sha256.lower():
                        part.unlink(missing_ok=True)
                        raise UpdateError(f"文件校验失败（SHA-256 不匹配）：{actual}")
            else:
                # HTTP 416 means the partial file already spans the whole resource.
                if expected_sha256:
                    actual = sha256_file(part)
                    if actual.lower() != expected_sha256.lower():
                        part.unlink(missing_ok=True)
                        raise UpdateError(f"文件校验失败（SHA-256 不匹配）：{actual}")
            os.replace(part, destination)
            return destination
        except DownloadCancelled:
            raise
        except Exception as exc:
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
    raise UpdateError("下载失败；" + " | ".join(errors[-2:]))


def prepare_update(
    manifest: dict,
    updates_dir: os.PathLike | str,
    *,
    progress=None,
    cancel: threading.Event | None = None,
    timeout: float = 30.0,
) -> Path:
    manifest = validate_update_manifest(manifest)
    asset = manifest["asset"]
    safe_version = re.sub(r"[^0-9A-Za-z._-]", "_", str(manifest["version"]))
    target = Path(updates_dir) / f"JpAi-Studio-{safe_version}.exe"
    if target.exists():
        if target.stat().st_size == asset["size"] and sha256_file(target).lower() == asset["sha256"]:
            _emit(progress, asset["size"], asset["size"])
            return target
        target.unlink(missing_ok=True)
    return download_file(
        asset["urls"], target, expected_size=asset["size"], expected_sha256=asset["sha256"],
        progress=progress, cancel=cancel, timeout=timeout,
    )


def _ps_quote(value: os.PathLike | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def write_swap_script(target_exe: os.PathLike | str, new_exe: os.PathLike | str, pid: int, updates_dir: os.PathLike | str) -> Path:
    """Write a Unicode-safe PowerShell helper that swaps the EXE after exit."""
    target = Path(target_exe).resolve()
    new = Path(new_exe).resolve()
    updates = Path(updates_dir).resolve()
    updates.mkdir(parents=True, exist_ok=True)
    script = updates / f"apply-update-{pid}.ps1"
    log = updates / "update.log"
    backup = target.with_suffix(target.suffix + ".previous")
    lines = [
        "$ErrorActionPreference = 'Stop'",
        f"$log = {_ps_quote(log)}",
        "try {",
        f"    $target = {_ps_quote(target)}",
        f"    $new = {_ps_quote(new)}",
        f"    $backup = {_ps_quote(backup)}",
        "    for ($i = 0; $i -lt 180; $i++) {",
        f"        if (-not (Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue)) {{ break }}",
        "        Start-Sleep -Milliseconds 500",
        "    }",
        "    Start-Sleep -Milliseconds 500",
        "    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue }",
        "    if (Test-Path -LiteralPath $target) { Move-Item -LiteralPath $target -Destination $backup -Force }",
        "    try { Copy-Item -LiteralPath $new -Destination $target -Force }",
        "    catch {",
        "        if ((Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $target)) { Copy-Item -LiteralPath $backup -Destination $target -Force }",
        "        throw",
        "    }",
        "    $psi = New-Object System.Diagnostics.ProcessStartInfo",
        "    $psi.FileName = $target",
        "    $psi.WorkingDirectory = (Split-Path -Parent $target)",
        "    $psi.UseShellExecute = $false",
        "    [System.Diagnostics.Process]::Start($psi) | Out-Null",
        "    Add-Content -LiteralPath $log -Encoding UTF8 -Value ((Get-Date -Format o) + ' OK ' + $target)",
        "    Start-Sleep -Seconds 2",
        "    Remove-Item -LiteralPath $new -Force -ErrorAction SilentlyContinue",
        "    Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue",
        "} catch {",
        "    Add-Content -LiteralPath $log -Encoding UTF8 -Value ((Get-Date -Format o) + ' ERROR ' + $_.Exception.Message)",
        "    exit 1",
        "}",
    ]
    # Write bytes directly: write_text would translate "\n" to "\r\n" again on
    # Windows and produce blank lines between every generated statement.
    script.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8-sig"))
    return script


def launch_updater(target_exe: os.PathLike | str, new_exe: os.PathLike | str, pid: int | None = None, updates_dir: os.PathLike | str | None = None) -> Path:
    """Spawn the detached helper. The caller should close its window immediately."""
    if os.name != "nt":
        raise UpdateError("自动替换当前仅支持 Windows。")
    target = Path(target_exe)
    if not target.exists():
        raise UpdateError("找不到当前程序文件：" + str(target))
    updates = Path(updates_dir) if updates_dir is not None else target.parent / "data" / "updates"
    script = write_swap_script(target, new_exe, pid if pid is not None else os.getpid(), updates)
    # CREATE_NO_WINDOW gives the helper its own hidden console without tying it
    # to the GUI's console. Avoid DETACHED_PROCESS here: with redirected output
    # Windows PowerShell may exit before parsing the script in that mode.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    bootstrap_log = updates / "updater-bootstrap.log"
    with bootstrap_log.open("ab") as bootstrap:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NoLogo", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            stdin=subprocess.DEVNULL, stdout=bootstrap, stderr=subprocess.STDOUT,
            creationflags=flags, close_fds=True,
        )
    return script

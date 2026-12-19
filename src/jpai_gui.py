#!/usr/bin/env python3
"""JpAi 字幕工坊 — native desktop GUI for the Whisper + DeepSeek subtitle pipeline.

Light, calm card layout inspired by the reference nasdaq100-desktop project.
The GUI is a thin orchestration layer: a separate JSON-lines worker performs ASR,
translation, caching and SRT export. Requires only Python + customtkinter.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    import customtkinter as ctk
except Exception as exc:  # pragma: no cover
    raise SystemExit("缺少 customtkinter，无法启动界面：" + str(exc))
from tkinter import filedialog

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# The frozen GUI keeps its encrypted key/config/cache in a private data folder
# beside the executable, so the whole release folder is portable and does not
# depend on the host process having write access to AppData. Existing data from
# the command-line tool is migrated automatically on first launch.
if getattr(sys, "frozen", False) and not os.environ.get("JPAI_DATA_DIR"):
    _portable_data = Path(sys.executable).resolve().parent / "data"
    os.environ["JPAI_DATA_DIR"] = str(_portable_data)
    _legacy = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local")) / "JpAi"
    if not _portable_data.exists():
        try:
            _portable_data.mkdir(parents=True, exist_ok=True)
            import shutil
            for _name in ("deepseek.key.dpapi", "settings.json", "translations.sqlite3"):
                _src = _legacy / _name
                if _src.exists():
                    shutil.copy2(_src, _portable_data / _name)
        except Exception:
            pass
import jpai_worker as backend  # noqa: E402  (pure-stdlib backend bundled with the GUI)
import jpai_dependencies as components  # noqa: E402
import jpai_update as updater  # noqa: E402
from jpai_release import APP_VERSION  # noqa: E402

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")

# Palette closely following the reference desktop app's light tokens.
BG = "#f4f5f8"
CARD = "#ffffff"
SOFT = "#f8f8fb"
INPUT = "#f3f4f8"
BORDER = "#e7e8ef"
BORDER_SOFT = "#eef0f5"
TEXT = "#171923"
SECONDARY = "#4b5062"
MUTED = "#7a8095"
ACCENT = "#0069d9"
ACCENT_BRIGHT = "#0b82ef"
ACCENT_SOFT = "#eaf4ff"
ACCENT_BORDER = "#c7e0fb"
TEAL = "#0a9f98"
TEAL_SOFT = "#e8f7f6"
GREEN = "#16824b"
GREEN_SOFT = "#eaf6ef"
GREEN_BORDER = "#c7e7d4"
RED = "#d62b3f"
RED_SOFT = "#fdeef0"
AMBER = "#a85606"
AMBER_SOFT = "#fff5e5"
CONSOLE = "#10141d"
FONT = "Microsoft YaHei UI"
MONO = "Cascadia Code"
APP_DIR = Path(os.environ.get("JPAI_DATA_DIR") or ((Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local")) / "JpAi")))
HISTORY_FILE = APP_DIR / "studio_history.json"


def F(size: int, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


def basename(path: str) -> str:
    return Path(path).name


def fmt_duration(sec) -> str:
    sec = max(0.0, float(sec or 0))
    if sec < 60:
        return f"{round(sec)} 秒"
    m = int(sec // 60)
    s = int(round(sec % 60))
    return f"{m} 分 {s} 秒" if m < 60 else f"{m // 60} 小时 {m % 60} 分"


class Toast:
    """Tiny transient notification at lower-right of the main window."""
    def __init__(self, root):
        self.root = root
        self.label = None
        self.after_id = None

    def show(self, message: str, kind: str = "info"):
        colors = {"info": (ACCENT, "#f5f9ff", ACCENT_BORDER), "success": (GREEN, GREEN_SOFT, GREEN_BORDER),
                  "error": (RED, RED_SOFT, "#f3c6cc"), "warn": (AMBER, AMBER_SOFT, "#f0d4a8")}
        fg, bg, border = colors.get(kind, colors["info"])
        if self.label is not None:
            self.label.destroy()
        if self.after_id:
            self.root.after_cancel(self.after_id)
        self.label = ctk.CTkLabel(self.root, text=("●  " + str(message)), font=F(12, "bold"), text_color=fg,
                                  fg_color=bg, corner_radius=12, padx=16, pady=10, border_width=1, border_color=border)
        self.label.place(relx=1, x=-24, rely=1, y=-20, anchor="se")
        self.label.lift()
        self.after_id = self.root.after(3600, self._hide)

    def _hide(self):
        if self.label is not None:
            self.label.destroy()
            self.label = None


class StudioApp(ctk.CTk):
    def __init__(self):
        super().__init__(fg_color=BG)
        self.title("JpAi 字幕工坊 · 日语视频字幕助手")
        self.geometry("1400x900")
        self.minsize(1120, 720)
        self.configure(fg_color=BG)
        try:
            self.iconbitmap(str(self.asset_path("app.ico")))
        except Exception:
            pass

        self.queue = queue.Queue()
        self.toast = Toast(self)
        self.config_data = None
        self.runtime = {"version": APP_VERSION}
        self.page = "studio"
        self.input_path = ""
        self.info = None
        self.fmt = tk.StringVar(value="both")
        self.running = False
        self.job_cancelled = False
        self.worker_proc = None
        self.result = None
        self.job_error = ""
        self.current_stage = ""
        self.logs = []
        self.log_lines = []
        self.history = self.load_history()
        self.stages = self.blank_stages()
        self.preview_filter = tk.StringVar(value="")
        self.nav_buttons = {}
        self.pages = {}
        self.stage_widgets = {}
        self.config_poll_started = False
        self.update_info = None
        self.update_win = None
        self.update_checking = False
        self.update_downloading = False
        self.update_cancel = None
        self._auto_update_checked = False
        self.dep_win = None
        self.dep_manifest = None
        self.dep_installing = False
        self.dep_cancel = None
        self.dep_vars = {}
        self.dep_installed = {}
        self._dep_loading = False
        self._build_shell()
        self._build_studio_page()
        self._build_history_page()
        self._build_settings_page()
        self._build_help_page()
        self.navigate(self.page)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(80, self.poll_queue)
        self.after(120, self.load_config_async)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def asset_path(name: str) -> Path:
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            return Path(sys._MEIPASS) / name
        here = Path(__file__).resolve().parent
        for p in (here / name, ROOT / "studio" / "electron" / "ui" / name, ROOT / "dist" / "SubtitleTranslate - JpAi.ico"):
            if p.exists():
                return p
        return here / name

    def blank_stages(self):
        return {
            "asr": {"status": "idle", "progress": 0.0, "detail": "等待视频", "reused": False},
            "translate": {"status": "idle", "progress": 0.0, "detail": "等待日语字幕", "reused": False},
            "export": {"status": "idle", "progress": 0.0, "detail": "等待生成", "reused": False},
        }

    def load_history(self):
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def save_history(self):
        try:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            HISTORY_FILE.write_text(json.dumps(self.history[:12], ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def worker_launcher(self):
        env_exe = os.environ.get("JPAI_WORKER_EXE", "")
        candidates = []
        if env_exe:
            candidates.append(Path(env_exe))
        if getattr(sys, "frozen", False):
            here = Path(sys.executable).resolve().parent
            candidates += [here / "jpai-worker.exe", here / "worker" / "jpai-worker.exe"]
            base = getattr(sys, "_MEIPASS", None)
            if base:
                candidates.append(Path(base) / "jpai-worker.exe")
        candidates += [ROOT / "studio" / "worker-dist" / "jpai-worker.exe", ROOT / "studio" / "worker-dir" / "jpai-worker.exe"]
        for p in candidates:
            if p.exists() and p.is_file():
                return [str(p)]
        script = Path(__file__).with_name("jpai_worker.py")
        if script.exists():
            return [sys.executable, "-u", str(script)]
        raise RuntimeError("找不到后台处理程序 jpai-worker.exe")

    def worker_env(self):
        env = dict(os.environ)
        env.pop("ELECTRON_RUN_AS_NODE", None)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        # A folder next to the application is reliable even when the host's
        # AppData temp is restricted for native child processes. The PyInstaller
        # worker only needs this for its short-lived extraction directory.
        if os.environ.get("JPAI_WORKER_TEMP"):
            temp = Path(os.environ["JPAI_WORKER_TEMP"])
        elif getattr(sys, "frozen", False):
            temp = Path(sys.executable).resolve().parent / "worker-temp"
        else:
            temp = ROOT / "studio" / ".buildtmp" / "worker-runtime2"
        temp.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = str(temp)
        env["TMP"] = str(temp)
        return env

    def call_worker(self, args, stdin_text=None, timeout=90):
        cmd = self.worker_launcher() + list(args)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cp = subprocess.run(cmd, input=(stdin_text or "").encode("utf-8"), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=self.worker_env(), creationflags=flags, timeout=timeout)
        out = cp.stdout.decode("utf-8", "replace")
        for line in reversed(out.strip().splitlines()):
            try:
                return json.loads(line)
            except Exception:
                continue
        err = cp.stderr.decode("utf-8", "replace").strip().splitlines()[-5:]
        raise RuntimeError("后台处理程序没有返回有效结果。\n" + "\n".join(err))

    def load_config_async(self):
        def work():
            try:
                value = backend.public_config()
                self.queue.put(("config", value, None))
            except Exception as exc:
                self.queue.put(("config", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def on_close(self):
        if self.update_cancel is not None:
            self.update_cancel.set()
        if self.dep_cancel is not None:
            self.dep_cancel.set()
        if self.running:
            try:
                backend.cancel_job()
            except Exception:
                pass
        self.destroy()

    # -------------------------------------------------------------------- shell
    def _build_shell(self):
        self.grid_columnconfigure(0, minsize=232, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkFrame(self, width=232, corner_radius=0, fg_color="#fbfbfd", border_width=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_rowconfigure(12, weight=1)

        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=18, pady=(22, 24))
        mark = ctk.CTkLabel(brand, text="译", width=38, height=38, corner_radius=12, fg_color=ACCENT_BRIGHT,
                            text_color="#ffffff", font=F(18, "bold"))
        mark.pack(side="left")
        bc = ctk.CTkFrame(brand, fg_color="transparent")
        bc.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(bc, text="JpAi 字幕工坊", font=F(15, "bold"), text_color=TEXT, anchor="w", height=20).pack(anchor="w")
        ctk.CTkLabel(bc, text="日语视频字幕助手", font=F(11), text_color=MUTED, anchor="w", height=17).pack(anchor="w")

        def section(row, text):
            ctk.CTkLabel(self.sidebar, text=text, font=F(10, "bold"), text_color=MUTED, anchor="w").grid(
                row=row, column=0, sticky="w", padx=25, pady=(0, 5))

        section(1, "工作区")
        self._nav_button(2, "studio", "▦   生成字幕")
        self._nav_button(3, "history", "◷   任务记录")
        section(4, "偏好")
        self._nav_button(5, "settings", "⚙   设置")
        self._nav_button(6, "help", "？  使用帮助")

        self.side_engine = ctk.CTkFrame(self.sidebar, corner_radius=14, fg_color=CARD, border_width=1, border_color=BORDER)
        self.side_engine.grid(row=13, column=0, sticky="ew", padx=15, pady=(0, 10))
        self.side_dot = ctk.CTkLabel(self.side_engine, text="●", width=14, text_color=MUTED, font=F(13))
        self.side_dot.pack(side="left", padx=(11, 5), pady=11)
        sc = ctk.CTkFrame(self.side_engine, fg_color="transparent")
        sc.pack(side="left", pady=8)
        self.engine_title = ctk.CTkLabel(sc, text="正在检测环境…", font=F(12, "bold"), text_color=TEXT, anchor="w", height=18)
        self.engine_title.pack(anchor="w")
        self.engine_sub = ctk.CTkLabel(sc, text="Whisper · DeepSeek", font=F(10), text_color=MUTED, anchor="w", height=16)
        self.engine_sub.pack(anchor="w")
        foot = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        foot.grid(row=14, column=0, sticky="ew", padx=18, pady=(0, 12))
        ctk.CTkLabel(foot, text=f"JpAi Studio · v{APP_VERSION}", font=F(10), text_color=MUTED, anchor="w").pack(side="left")
        self.update_btn = ctk.CTkButton(foot, text="检查更新", width=64, height=24, corner_radius=8, font=F(10, "bold"),
                                        fg_color="transparent", hover_color=ACCENT_SOFT, text_color=ACCENT,
                                        command=lambda: self.check_updates(manual=True))
        self.update_btn.pack(side="right")

        self.main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_rowconfigure(0, weight=1)
        self.main.grid_columnconfigure(0, weight=1)

    def _nav_button(self, row, key, text):
        btn = ctk.CTkButton(self.sidebar, text=text, height=38, corner_radius=10, anchor="w", font=F(13),
                            fg_color="transparent", hover_color="#eff1f6", text_color=SECONDARY, border_width=0,
                            command=lambda k=key: self.navigate(k))
        btn.grid(row=row, column=0, sticky="ew", padx=12, pady=2)
        self.nav_buttons[key] = btn

    def navigate(self, page):
        self.page = page
        for name, frame in self.pages.items():
            if name == page:
                frame.grid(row=0, column=0, sticky="nsew", padx=32, pady=(26, 10))
            else:
                frame.grid_forget()
        for key, btn in self.nav_buttons.items():
            if key == page:
                btn.configure(fg_color=ACCENT_SOFT, text_color=ACCENT, font=F(13, "bold"))
            else:
                btn.configure(fg_color="transparent", text_color=SECONDARY, font=F(13))
        if page == "history":
            self.render_history()
        if page == "settings" and self.config_data:
            self.fill_settings()

    def page_header(self, parent, eyebrow, title, subtitle):
        header = ctk.CTkFrame(parent, fg_color="transparent")
        header.pack(fill="x", pady=(0, 20))
        ctk.CTkLabel(header, text=eyebrow, font=F(10, "bold"), text_color=ACCENT, anchor="w", height=15).pack(anchor="w")
        ctk.CTkLabel(header, text=title, font=F(30, "bold"), text_color=TEXT, anchor="w", height=44).pack(anchor="w", pady=(1, 0))
        ctk.CTkLabel(header, text=subtitle, font=F(13), text_color=SECONDARY, anchor="w", height=22).pack(anchor="w")
        return header

    # ------------------------------------------------------------------ studio
    def _card(self, parent, **kw):
        return ctk.CTkFrame(parent, corner_radius=18, fg_color=CARD, border_width=1, border_color=BORDER, **kw)

    def _build_studio_page(self):
        page = ctk.CTkScrollableFrame(self.main, fg_color=BG, corner_radius=0, scrollbar_button_color="#d9dce6",
                                      scrollbar_button_hover_color="#bfc5d4")
        page.grid_columnconfigure(0, weight=1)
        self.pages["studio"] = page

        head = ctk.CTkFrame(page, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=6, pady=(4, 0))
        left = ctk.CTkFrame(head, fg_color="transparent")
        left.pack(side="left", anchor="w")
        ctk.CTkLabel(left, text="JAPANESE → SIMPLIFIED CHINESE · SUBTITLE STUDIO", font=F(10, "bold"), text_color=ACCENT,
                     anchor="w", height=15).pack(anchor="w")
        ctk.CTkLabel(left, text="把日语视频，变成中文字幕", font=F(30, "bold"), text_color=TEXT, anchor="w", height=43).pack(anchor="w")
        ctk.CTkLabel(left, text="本机 Whisper 听写日语，DeepSeek 翻译为中文，一次生成可直接用于 PotPlayer 的字幕文件。",
                     font=F(13), text_color=SECONDARY, anchor="w", height=22).pack(anchor="w")
        badges = ctk.CTkFrame(head, fg_color="transparent")
        badges.pack(side="right", anchor="s", pady=(0, 6))
        self.badge_whisper = ctk.CTkLabel(badges, text="● Whisper 检测中", font=F(11, "bold"), text_color=MUTED, fg_color=CARD,
                                          corner_radius=14, height=28, padx=11, border_width=1, border_color=BORDER)
        self.badge_whisper.pack(side="left", padx=4)
        self.badge_api = ctk.CTkLabel(badges, text="● DeepSeek 检测中", font=F(11, "bold"), text_color=MUTED, fg_color=CARD,
                                      corner_radius=14, height=28, padx=11, border_width=1, border_color=BORDER)
        self.badge_api.pack(side="left", padx=4)

        body = ctk.CTkFrame(page, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=6, pady=(20, 24))
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0, minsize=350)
        leftcol = ctk.CTkFrame(body, fg_color="transparent")
        leftcol.grid(row=0, column=0, sticky="nsew", padx=(0, 20))
        rightcol = ctk.CTkFrame(body, fg_color="transparent", width=350)
        rightcol.grid(row=0, column=1, sticky="new")
        rightcol.grid_propagate(False)
        self._build_missing_banner(leftcol)
        self._build_source_card(leftcol)
        self._build_result_panel(leftcol)
        self._build_pipeline(leftcol)
        self._build_preview(leftcol)
        self._build_action_card(rightcol)
        self._build_log_card(rightcol)

    def _build_missing_banner(self, parent):
        self.missing_banner = ctk.CTkFrame(parent, fg_color=AMBER_SOFT, corner_radius=16, border_width=1, border_color="#f0d4a8")
        row = ctk.CTkFrame(self.missing_banner, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=12)
        ctk.CTkLabel(row, text="↓", width=36, height=36, corner_radius=11, fg_color="#ffe7c2", text_color=AMBER,
                     font=F(17, "bold")).pack(side="left")
        text = ctk.CTkFrame(row, fg_color="transparent")
        text.pack(side="left", padx=(11, 8), fill="x", expand=True)
        self.missing_title = ctk.CTkLabel(text, text="缺少语音识别组件", font=F(12, "bold"), text_color=AMBER, anchor="w", height=20)
        self.missing_title.pack(anchor="w")
        self.missing_detail = ctk.CTkLabel(text, text="可以从 OSS 下载到程序目录，无需手动寻找文件。", font=F(10), text_color=SECONDARY,
                                            anchor="w", height=18, justify="left", wraplength=390)
        self.missing_detail.pack(anchor="w")
        ctk.CTkButton(row, text="下载组件", width=88, height=32, corner_radius=9, font=F(11, "bold"), fg_color=ACCENT_BRIGHT,
                      hover_color="#0068d4", text_color="#ffffff", command=self.open_dependency_dialog).pack(side="right", padx=(4, 0))

    def _build_source_card(self, parent):
        card = self._card(parent)
        self.source_card = card
        card.pack(fill="x", pady=(0, 18))
        heading = ctk.CTkFrame(card, fg_color="transparent")
        heading.pack(fill="x", padx=22, pady=(18, 0))
        ctk.CTkLabel(heading, text="01", font=F(10, "bold"), fg_color=ACCENT_SOFT, text_color=ACCENT, corner_radius=8,
                     width=32, height=24).pack(side="left", anchor="n", pady=(2, 0))
        hc = ctk.CTkFrame(heading, fg_color="transparent")
        hc.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(hc, text="选择日语视频", font=F(15, "bold"), text_color=TEXT, anchor="w", height=22).pack(anchor="w")
        ctk.CTkLabel(hc, text="自动查找同目录已有的日语字幕；没有时再调用 Whisper 识别。", font=F(11), text_color=MUTED,
                     anchor="w", height=19).pack(anchor="w")
        ctk.CTkLabel(heading, text="MP4 · MKV · MOV · AVI · TS", font=F(10), text_color=MUTED, anchor="e").pack(side="right", anchor="n", pady=(5, 0))

        self.drop_area = ctk.CTkFrame(card, fg_color=SOFT, corner_radius=15, border_width=1, border_color=ACCENT_BORDER)
        self.drop_area.pack(fill="x", padx=22, pady=(15, 0))
        self.drop_icon = ctk.CTkLabel(self.drop_area, text="▶", width=58, height=58, corner_radius=17, fg_color=CARD,
                                      text_color=ACCENT, font=F(24, "bold"), border_width=1, border_color=BORDER)
        self.drop_icon.pack(side="left", padx=(16, 12), pady=15)
        drop_text = ctk.CTkFrame(self.drop_area, fg_color="transparent")
        drop_text.pack(side="left", fill="x", expand=True, pady=15)
        self.drop_title = ctk.CTkLabel(drop_text, text="点击选择视频文件", font=F(14, "bold"), text_color=TEXT, anchor="w", height=23)
        self.drop_title.pack(anchor="w")
        self.drop_sub = ctk.CTkLabel(drop_text, text="视频只在本机处理，上传给 DeepSeek 的只有字幕文本", font=F(11), text_color=MUTED,
                                     anchor="w", height=20)
        self.drop_sub.pack(anchor="w")
        self.drop_btn = ctk.CTkButton(self.drop_area, text="▣  浏览文件", width=118, height=34, corner_radius=10, font=F(12, "bold"),
                                      fg_color=CARD, hover_color="#eef2f8", text_color=TEXT, border_width=1, border_color="#d6d8e2",
                                      command=self.choose_video)
        self.drop_btn.pack(side="right", padx=16)
        for widget in (self.drop_area, self.drop_icon, drop_text, self.drop_title, self.drop_sub):
            widget.bind("<Button-1>", lambda _e: self.choose_video())
            widget.configure(cursor="hand2")

        self.selected_row = ctk.CTkFrame(card, fg_color="transparent")
        # created only when a file is selected; packed below drop area
        self.detail_label = ctk.CTkLabel(card, text="", font=F(11), text_color=MUTED, anchor="w", justify="left", wraplength=660)
        self.detail_label.pack(fill="x", padx=25, pady=(9, 0))
        sep = ctk.CTkFrame(card, height=1, fg_color=BORDER_SOFT)
        sep.pack(fill="x", padx=22, pady=(13, 0))
        self.reuse_var = tk.BooleanVar(value=True)
        self.reuse_cb = ctk.CTkCheckBox(card, text="复用同目录已有的日语字幕    ·    找到完整 .ja.srt 时跳过 Whisper，直接翻译",
                                        variable=self.reuse_var, font=F(12, "bold"), text_color=TEXT, fg_color=ACCENT_BRIGHT,
                                        hover_color=ACCENT, checkbox_width=20, checkbox_height=20, corner_radius=6, border_width=2,
                                        command=self.on_reuse_change)
        self.reuse_cb.pack(anchor="w", padx=23, pady=(12, 8))
        self.sidecar_frame = ctk.CTkFrame(card, fg_color=SOFT, corner_radius=10, border_width=1, border_color=BORDER)
        self.sidecar_frame.pack(fill="x", padx=22, pady=(0, 18))
        self.sidecar_label = ctk.CTkLabel(self.sidecar_frame, text="●  选择视频后，会在这里显示是否已有日语字幕", font=F(11), text_color=MUTED,
                                           anchor="w", height=34)
        self.sidecar_label.pack(fill="x", padx=11)

    def _build_result_panel(self, parent):
        self.result_panel = ctk.CTkFrame(parent, fg_color=GREEN_SOFT, corner_radius=16, border_width=1, border_color=GREEN_BORDER)
        # packed only when result exists, before pipeline card
        top = ctk.CTkFrame(self.result_panel, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(13, 6))
        self.result_title = ctk.CTkLabel(top, text="✓  字幕生成完成", font=F(14, "bold"), text_color=GREEN, anchor="w")
        self.result_title.pack(side="left")
        self.result_summary = ctk.CTkLabel(top, text="", font=F(11), text_color=SECONDARY, anchor="w")
        self.result_summary.pack(side="left", padx=(12, 0))
        self.result_outputs = ctk.CTkFrame(self.result_panel, fg_color="transparent")
        self.result_outputs.pack(fill="x", padx=15, pady=(0, 12))

    def _build_pipeline(self, parent):
        card = self._card(parent)
        self.pipeline_card = card
        card.pack(fill="x", pady=(0, 18))
        heading = ctk.CTkFrame(card, fg_color="transparent")
        heading.pack(fill="x", padx=22, pady=(18, 0))
        ctk.CTkLabel(heading, text="02", font=F(10, "bold"), fg_color=ACCENT_SOFT, text_color=ACCENT, corner_radius=8, width=32, height=24).pack(side="left", anchor="n", pady=(2, 0))
        hc = ctk.CTkFrame(heading, fg_color="transparent")
        hc.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(hc, text="处理流程", font=F(15, "bold"), text_color=TEXT, anchor="w", height=22).pack(anchor="w")
        ctk.CTkLabel(hc, text="三个阶段自动串联，实时反馈进度与日志。", font=F(11), text_color=MUTED, anchor="w", height=19).pack(anchor="w")
        self.pipeline_hint = ctk.CTkLabel(heading, text="等待开始", font=F(11), text_color=MUTED)
        self.pipeline_hint.pack(side="right", anchor="n", pady=(4, 0))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=(16, 20))
        for i in range(3):
            row.grid_columnconfigure(i, weight=1, uniform="pipe")
        sample = [("asr", "≋", "语音识别", "Whisper · 日语", "等待视频"),
                  ("translate", "文A", "AI 翻译", "DeepSeek · 中日对照", "等待日语字幕"),
                  ("export", "⇩", "导出字幕", "UTF-8 · PotPlayer", "等待生成")]
        for col, (key, glyph, title, desc, detail) in enumerate(sample):
            step = ctk.CTkFrame(row, fg_color=SOFT, corner_radius=14, border_width=1, border_color=BORDER)
            step.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 6, 0 if col == 2 else 6))
            top = ctk.CTkFrame(step, fg_color="transparent")
            top.pack(fill="x", padx=11, pady=(10, 4))
            icon = ctk.CTkLabel(top, text=glyph, width=34, height=34, corner_radius=10, fg_color="#eceef4", text_color=MUTED, font=F(13, "bold"))
            icon.pack(side="left")
            state_badge = ctk.CTkLabel(top, text="等待", font=F(10, "bold"), text_color=MUTED, fg_color="#eceef4", corner_radius=9, padx=8, height=20)
            state_badge.pack(side="right")
            ctk.CTkLabel(step, text=title, font=F(13, "bold"), text_color=TEXT, anchor="w", height=22).pack(anchor="w", padx=12)
            ctk.CTkLabel(step, text=desc, font=F(10), text_color=MUTED, anchor="w", height=17).pack(anchor="w", padx=12)
            bar = ctk.CTkProgressBar(step, height=4, corner_radius=4, progress_color=ACCENT, fg_color="#e4e7ef")
            bar.set(0)
            bar.pack(fill="x", padx=12, pady=(8, 0))
            detail_lbl = ctk.CTkLabel(step, text=detail, font=F(10), text_color=MUTED, anchor="w", height=19)
            detail_lbl.pack(fill="x", padx=12, pady=(4, 9))
            self.stage_widgets[key] = {"frame": step, "icon": icon, "badge": state_badge, "bar": bar, "detail": detail_lbl}

    def _build_preview(self, parent):
        card = self._card(parent)
        card.pack(fill="x", pady=(0, 6))
        heading = ctk.CTkFrame(card, fg_color="transparent")
        heading.pack(fill="x", padx=22, pady=(18, 0))
        ctk.CTkLabel(heading, text="03", font=F(10, "bold"), fg_color=ACCENT_SOFT, text_color=ACCENT, corner_radius=8, width=32, height=24).pack(side="left", anchor="n", pady=(2, 0))
        hc = ctk.CTkFrame(heading, fg_color="transparent")
        hc.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(hc, text="字幕预览", font=F(15, "bold"), text_color=TEXT, anchor="w", height=22).pack(anchor="w")
        ctk.CTkLabel(hc, text="生成后可在这里逐条核对日语原文与中文译文。", font=F(11), text_color=MUTED, anchor="w", height=19).pack(anchor="w")
        self.preview_badge = ctk.CTkLabel(heading, text="等待生成", font=F(10, "bold"), text_color=SECONDARY, fg_color="#eef0f5", corner_radius=8, padx=9, height=23)
        self.preview_badge.pack(side="right", anchor="n", pady=(4, 0))
        self.preview_empty = ctk.CTkFrame(card, fg_color="transparent")
        self.preview_empty.pack(pady=(25, 30))
        ctk.CTkLabel(self.preview_empty, text="あ   →   译", font=F(23, "bold"), text_color=ACCENT, height=42).pack()
        ctk.CTkLabel(self.preview_empty, text="还没有生成字幕", font=F(13, "bold"), text_color=TEXT, height=21).pack(pady=(5, 0))
        ctk.CTkLabel(self.preview_empty, text="选择上方视频并点击“开始生成字幕”，完成后即可在这里预览。", font=F(11), text_color=MUTED).pack(pady=(2, 0))
        self.preview_wrap = ctk.CTkFrame(card, fg_color="transparent")
        toolbar = ctk.CTkFrame(self.preview_wrap, fg_color="transparent")
        toolbar.pack(fill="x", padx=22, pady=(14, 9))
        self.search_entry = ctk.CTkEntry(toolbar, placeholder_text="⌕  搜索原文或译文…", width=230, height=31, corner_radius=9,
                                         fg_color=INPUT, border_color=BORDER, border_width=1, text_color=TEXT, font=F(11),
                                         placeholder_text_color=MUTED)
        self.search_entry.pack(side="left")
        self.search_entry.bind("<KeyRelease>", lambda _e: self.render_preview())
        self.preview_shown = ctk.CTkLabel(toolbar, text="", font=F(10), text_color=MUTED)
        self.preview_shown.pack(side="right")
        self.preview_scroll = ctk.CTkScrollableFrame(self.preview_wrap, fg_color=SOFT, corner_radius=12, height=310,
                                                     scrollbar_button_color="#d6dbe6", border_width=1, border_color=BORDER)
        self.preview_scroll.pack(fill="x", padx=22, pady=(0, 18))
        for i, w in enumerate((42, 94, 0, 0)):
            self.preview_scroll.grid_columnconfigure(i, weight=(1 if i >= 2 else 0), minsize=w)
        self.preview_rows_holder = None

    def _build_action_card(self, parent):
        card = self._card(parent)
        card.pack(fill="x", pady=(0, 16))
        ctk.CTkLabel(card, text="READY TO GENERATE", font=F(9, "bold"), text_color=ACCENT, anchor="w", height=16).pack(anchor="w", padx=20, pady=(18, 0))
        ctk.CTkLabel(card, text="生成设置", font=F(18, "bold"), text_color=TEXT, anchor="w", height=28).pack(anchor="w", padx=20, pady=(0, 0))
        ctk.CTkLabel(card, text="选择输出格式，然后开始处理。", font=F(11), text_color=MUTED, anchor="w", height=19).pack(anchor="w", padx=20, pady=(0, 10))
        self.progress_box = ctk.CTkFrame(card, fg_color=ACCENT_SOFT, corner_radius=12, border_width=1, border_color=ACCENT_BORDER)
        self.overall_pct = ctk.CTkLabel(self.progress_box, text="0%", font=F(16, "bold"), text_color=ACCENT, width=52)
        self.overall_pct.pack(side="left", padx=(8, 6), pady=10)
        pc = ctk.CTkFrame(self.progress_box, fg_color="transparent")
        pc.pack(side="left", fill="x", expand=True, pady=8)
        self.overall_title = ctk.CTkLabel(pc, text="正在处理…", font=F(11, "bold"), text_color=TEXT, anchor="w", height=18)
        self.overall_title.pack(anchor="w")
        self.overall_sub = ctk.CTkLabel(pc, text="", font=F(10), text_color=MUTED, anchor="w", height=16)
        self.overall_sub.pack(anchor="w")
        ctk.CTkLabel(card, text="输出格式", font=F(11, "bold"), text_color=SECONDARY, anchor="w").pack(anchor="w", padx=20, pady=(2, 4))
        for value, title, sub in [
            ("zh", "简体中文", "影片名.zh.srt · 仅中文译文"),
            ("bilingual", "中日双语", "影片名.zh-ja.srt · 中文在上，日语在下"),
            ("both", "两种都生成", "同时写出中文与双语字幕"),
        ]:
            rb = ctk.CTkRadioButton(card, text=f"{title}    ·    {sub}", variable=self.fmt, value=value, font=F(11),
                                    text_color=TEXT, fg_color=ACCENT_BRIGHT, hover_color=ACCENT, radiobutton_width=17,
                                    radiobutton_height=17, border_width_unchecked=1, border_color="#cfd3df", command=self.render_action)
            rb.pack(anchor="w", padx=20, pady=3)
        direction = ctk.CTkFrame(card, fg_color=SOFT, corner_radius=12, border_width=1, border_color=BORDER)
        direction.pack(fill="x", padx=20, pady=(11, 8))
        self._lang_chip(direction, "日", "#e45863", "原始语言", "日语").pack(side="left", padx=8, pady=8)
        ctk.CTkLabel(direction, text="→", font=F(16, "bold"), text_color=MUTED).pack(side="left", expand=True)
        self._lang_chip(direction, "中", "#de3340", "目标语言", "简体中文").pack(side="right", padx=8, pady=8)
        meta = ctk.CTkFrame(card, fg_color="transparent")
        meta.pack(fill="x", padx=21, pady=(3, 8))
        self.meta_model = self._meta_row(meta, "翻译模型", "—")
        self.meta_whisper = self._meta_row(meta, "语音识别", "—")
        self.meta_cache = self._meta_row(meta, "本地翻译缓存", "—")
        self.job_error_label = ctk.CTkLabel(card, text="", font=F(11), text_color=RED, fg_color=RED_SOFT, corner_radius=9,
                                            wraplength=300, justify="left", padx=10, pady=8)
        self.start_btn = ctk.CTkButton(card, text="✦  开始生成字幕", height=44, corner_radius=12, font=F(13, "bold"),
                                       fg_color=ACCENT_BRIGHT, hover_color="#0068d4", text_color="#ffffff", command=self.start_job)
        self.start_btn.pack(fill="x", padx=20, pady=(4, 8))
        self.cancel_btn = ctk.CTkButton(card, text="取消任务", height=40, corner_radius=12, font=F(12, "bold"),
                                        fg_color=RED_SOFT, hover_color="#f9dce0", text_color=RED, border_width=1, border_color="#f1c5cc",
                                        command=self.cancel_job)
        self.footnote = ctk.CTkLabel(card, text="语音识别在本机显卡运行；仅字幕文本发送给 DeepSeek。\n第一次识别长视频可能需要几分钟。",
                                     font=F(10), text_color=MUTED, justify="center", height=32)
        self.footnote.pack(padx=18, pady=(0, 13))

    def _lang_chip(self, parent, glyph, color, small, strong):
        f = ctk.CTkFrame(parent, fg_color="transparent")
        ctk.CTkLabel(f, text=glyph, width=26, height=26, corner_radius=8, fg_color=color, text_color="#ffffff", font=F(11, "bold")).pack(side="left")
        c = ctk.CTkFrame(f, fg_color="transparent")
        c.pack(side="left", padx=(6, 0))
        ctk.CTkLabel(c, text=small, font=F(9), text_color=MUTED, height=13, anchor="w").pack(anchor="w")
        ctk.CTkLabel(c, text=strong, font=F(11, "bold"), text_color=TEXT, height=17, anchor="w").pack(anchor="w")
        return f

    def _meta_row(self, parent, label, value):
        row = ctk.CTkFrame(parent, fg_color="transparent", height=28)
        row.pack(fill="x")
        ctk.CTkLabel(row, text=label, font=F(11), text_color=MUTED, anchor="w", height=26).pack(side="left")
        val = ctk.CTkLabel(row, text=value, font=F(11, "bold"), text_color=SECONDARY, anchor="e", height=26)
        val.pack(side="right")
        return val

    def _build_log_card(self, parent):
        card = self._card(parent)
        card.pack(fill="x", pady=(0, 14))
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=15, pady=(13, 8))
        ctk.CTkLabel(top, text="运行日志", font=F(12, "bold"), text_color=TEXT).pack(side="left")
        self.log_count = ctk.CTkLabel(top, text="0 条", font=F(10), text_color=MUTED)
        self.log_count.pack(side="left", padx=(7, 0))
        ctk.CTkButton(top, text="清空", font=F(11), height=22, width=44, fg_color="transparent", hover_color=ACCENT_SOFT,
                      text_color=ACCENT, command=self.clear_logs).pack(side="right")
        self.log_box = ctk.CTkTextbox(card, height=166, corner_radius=11, fg_color=CONSOLE, text_color="#b7c2d6",
                                      font=ctk.CTkFont(family=MONO, size=10), border_width=1, border_color="#232a39",
                                      wrap="word", activate_scrollbars=True)
        self.log_box.pack(fill="x", padx=15, pady=(0, 12))
        self.log_box.insert("end", "›  等待任务开始…")
        self.log_box.configure(state="disabled")
        tip = ctk.CTkFrame(parent, fg_color=TEAL_SOFT, corner_radius=14, border_width=1, border_color="#c2e8e5")
        tip.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(tip, text="●", font=F(11), text_color=TEAL).pack(side="left", anchor="n", padx=(13, 8), pady=(11, 0))
        ctk.CTkLabel(tip, text="第二次生成同一视频？\n已翻译过的字幕会命中本地缓存，不再消耗 API。", font=F(10), text_color=SECONDARY,
                     justify="left", anchor="w", wraplength=270).pack(side="left", fill="x", padx=(0, 10), pady=10)

    # ------------------------------------------------------------------ render studio
    def render_status(self):
        c = self.config_data
        if not c:
            return
        w = c.get("whisper", {})
        ready = bool(w.get("ready")); auth = bool(c.get("key_configured"))
        self.badge_whisper.configure(text="● Whisper 已就绪" if ready else "● Whisper 未就绪",
                                     text_color=GREEN if ready else RED, fg_color=GREEN_SOFT if ready else RED_SOFT,
                                     border_color=GREEN_BORDER if ready else "#f1c5cc")
        hint = c.get("key_hint", "")
        self.badge_api.configure(text=("● DeepSeek 已配置 " + hint) if auth else "● DeepSeek 未配置",
                                 text_color=GREEN if auth else RED, fg_color=GREEN_SOFT if auth else RED_SOFT,
                                 border_color=GREEN_BORDER if auth else "#f1c5cc")
        self.side_dot.configure(text_color=GREEN if (ready and auth) else AMBER)
        if ready and auth:
            self.engine_title.configure(text="环境已就绪")
            self.engine_sub.configure(text=f"{w.get('model', 'large-v3')} · {str(w.get('device', 'cuda')).upper()} · DeepSeek")
        elif not auth:
            self.engine_title.configure(text="等待配置 API Key")
            self.engine_sub.configure(text="Whisper 可用 · 前往设置" if ready else "前往设置完成配置")
        else:
            self.engine_title.configure(text="Whisper 未就绪")
            self.engine_sub.configure(text="前往设置检查引擎路径")
        if hasattr(self, "meta_model"):
            self.meta_model.configure(text=c.get("model", "deepseek-chat"))
            self.meta_whisper.configure(text=f"{w.get('model', 'large-v3')} · {str(w.get('device', 'cuda')).upper()}")
            self.meta_cache.configure(text=f"{int(c.get('cache_count', 0)):,} 条")
        self.render_missing_banner()
        self.render_action()

    def render_missing_banner(self):
        if not self.config_data or not hasattr(self, "missing_banner"):
            return
        w = self.config_data.get("whisper", {})
        if w.get("ready"):
            self.missing_banner.pack_forget()
            return
        missing: list[str] = []
        if not w.get("engine_exe") or not w.get("ffmpeg"):
            missing.append("Whisper 引擎")
        if not w.get("model_installed"):
            missing.append(f"{w.get('model', 'large-v3')} 识别模型")
        if not missing:
            return
        self.missing_title.configure(text="缺少语音识别组件 · " + "、".join(missing))
        self.missing_detail.configure(text="可以从 OSS 下载并安装到程序目录，也可在设置中手动填写已有路径。"
                                           "若视频旁已有日语字幕，不安装也能直接翻译。")
        if self.missing_banner.winfo_manager() != "pack":
            self.missing_banner.pack(fill="x", pady=(0, 16), before=self.source_card)

    def render_action(self):
        if not hasattr(self, "start_btn"):
            return
        if self.running:
            if self.progress_box.winfo_manager() != "pack":
                self.progress_box.pack(fill="x", padx=18, pady=(0, 8), before=self.start_btn)
            self.start_btn.pack_forget()
            if self.footnote.winfo_manager() == "pack":
                self.footnote.pack_forget()
            if self.cancel_btn.winfo_manager() != "pack":
                self.cancel_btn.pack(fill="x", padx=20, pady=(3, 8))
            self.update_overall()
        else:
            if self.progress_box.winfo_manager() == "pack":
                self.progress_box.pack_forget()
            if self.cancel_btn.winfo_manager() == "pack":
                self.cancel_btn.pack_forget()
            if self.footnote.winfo_manager() != "pack":
                self.footnote.pack(padx=18, pady=(0, 13))
            if self.start_btn.winfo_manager() != "pack":
                self.start_btn.pack(fill="x", padx=20, pady=(4, 8), before=self.footnote)
            self.start_btn.configure(state="normal" if self.input_path else "disabled",
                                     text="✦  重新生成字幕" if self.result else ("✦  开始生成字幕" if self.input_path else "请先选择视频"))
        if self.job_error:
            self.job_error_label.configure(text=self.job_error)
            self.job_error_label.pack(fill="x", padx=20, pady=(0, 8), before=self.start_btn if self.start_btn.winfo_manager() == "pack" else self.cancel_btn)
        else:
            self.job_error_label.pack_forget()

    def update_overall(self):
        if not self.running:
            return
        p = sum(self.stages[k]["progress"] for k in ("asr", "translate", "export")) / 3
        self.overall_pct.configure(text=f"{int(round(p * 100))}%")
        cur = self.stages.get(self.current_stage, {})
        self.overall_title.configure(text={"asr": "正在识别日语语音…", "translate": "正在翻译为简体中文…", "export": "正在写出字幕文件…"}.get(self.current_stage, "正在处理…"))
        self.overall_sub.configure(text=(cur.get("detail") or "请稍候")[:34])

    def render_pipeline(self):
        palettes = {
            "idle": (SOFT, BORDER, "#eceef4", MUTED, "#eceef4", MUTED),
            "running": (ACCENT_SOFT, ACCENT_BORDER, ACCENT_BRIGHT, "#ffffff", "#d8eafd", ACCENT),
            "done": (GREEN_SOFT, GREEN_BORDER, GREEN, "#ffffff", "#d7f0e1", GREEN),
            "error": (RED_SOFT, "#f1c5cc", RED, "#ffffff", "#f9dce0", RED),
        }
        labels = {"idle": "等待", "running": "进行中", "done": "完成", "error": "失败"}
        for key, sw in self.stage_widgets.items():
            s = self.stages[key]
            st = s["status"]
            bg, bc, iconbg, iconfg, badgebg, badgecolor = palettes.get(st, palettes["idle"])
            sw["frame"].configure(fg_color=bg, border_color=bc)
            sw["icon"].configure(fg_color=iconbg, text_color=iconfg)
            label = "已复用" if (key == "asr" and st == "done" and s.get("reused")) else labels.get(st, "等待")
            sw["badge"].configure(text=label, fg_color=badgebg, text_color=badgecolor)
            sw["bar"].configure(progress_color=GREEN if st == "done" else (RED if st == "error" else ACCENT))
            sw["bar"].set(max(0.0, min(1.0, s.get("progress", 0.0))))
            sw["detail"].configure(text=s.get("detail", ""), text_color=GREEN if st == "done" else (RED if st == "error" else MUTED))
        if not hasattr(self, "pipeline_hint"):
            return
        if self.running and self.current_stage:
            self.pipeline_hint.configure(text={"asr": "语音识别中…", "translate": "AI 翻译中…", "export": "正在导出…"}.get(self.current_stage, "处理中…"), text_color=ACCENT)
        elif self.result:
            self.pipeline_hint.configure(text="全部完成", text_color=GREEN)
        elif self.job_error:
            self.pipeline_hint.configure(text="任务中断", text_color=RED)
        else:
            self.pipeline_hint.configure(text="准备就绪" if self.input_path else "等待开始", text_color=MUTED)

    def render_source(self):
        info = self.info
        if not self.input_path:
            self.drop_title.configure(text="点击选择视频文件")
            self.drop_sub.configure(text="视频只在本机处理，上传给 DeepSeek 的只有字幕文本")
            self.drop_icon.configure(text="▶")
            self.drop_btn.configure(text="▣  浏览文件")
            self.detail_label.configure(text="", text_color=MUTED)
            self.sidecar_label.configure(text="●  选择视频后，会在这里显示是否已有日语字幕", text_color=MUTED)
            self.sidecar_frame.configure(fg_color=SOFT, border_color=BORDER)
            self.reuse_cb.configure(state="normal")
            return
        name = (info or {}).get("name") or basename(self.input_path)
        self.drop_icon.configure(text="✓" if self.fully_reusable() else "▶", text_color=GREEN if self.fully_reusable() else ACCENT)
        self.drop_title.configure(text=name)
        size = (info or {}).get("size_mb", 0)
        self.drop_sub.configure(text=f"{self.input_path}   ·   {size:,} MB")
        self.drop_btn.configure(text="更换")
        if not info:
            self.detail_label.configure(text="正在检查文件…", text_color=MUTED)
            return
        if info.get("is_srt"):
            text = f"将直接使用这个日语字幕文件（{info.get('japanese_cues', 0)} 条）进行翻译。"
            kind = "good"
        elif self.reuse_var.get() and info.get("japanese_srt") and info.get("japanese_cues", 0) > 0:
            text = f"已找到日语字幕：{info.get('japanese_name')} · {info.get('japanese_cues')} 条。点击开始后直接进入翻译，无需重新识别。"
            kind = "good"
        elif self.reuse_var.get() and info.get("japanese_srt"):
            text = f"找到 {info.get('japanese_name')}，但其中没有可解析的字幕条目，将忽略并重新识别。"
            kind = "warn"
        elif self.reuse_var.get():
            text = "同目录没有找到日语字幕。开始后将先提取音轨，再调用 Whisper 识别日语，最后翻译成中文。"
            kind = "accent"
        else:
            text = "已关闭复用：开始后将运行 Whisper 重新识别日语。" + (f"旧字幕 {info.get('japanese_name')} 会自动备份。" if info.get("japanese_srt") else "")
            kind = "warn"
        color = {"good": GREEN, "warn": AMBER, "accent": ACCENT}[kind]
        self.detail_label.configure(text=text, text_color=color)
        self.reuse_cb.configure(state="disabled" if info.get("is_srt") else "normal")
        if info.get("is_srt"):
            s_text = f"已选择日语字幕 · {info.get('japanese_cues', 0)} 条可翻译"; s_kind = "good"
        elif self.fully_reusable():
            s_text = f"检测到已有日语字幕，将跳过 Whisper（{info.get('japanese_cues', 0)} 条）"; s_kind = "good"
        elif self.reuse_var.get():
            s_text = "未找到日语字幕 · 将用 Whisper 识别（本机）" if not info.get("japanese_srt") else "已有字幕文件为空或格式异常，将运行 Whisper"; s_kind = "accent" if not info.get("japanese_srt") else "warn"
        else:
            s_text = "复用已关闭 · 将使用 Whisper 重新识别"; s_kind = "warn"
        pal = {"good": (GREEN_SOFT, GREEN_BORDER, GREEN), "accent": (ACCENT_SOFT, ACCENT_BORDER, ACCENT), "warn": (AMBER_SOFT, "#efd5b0", AMBER)}
        bg, bc, fg = pal[s_kind]
        self.sidecar_frame.configure(fg_color=bg, border_color=bc)
        self.sidecar_label.configure(text="●  " + s_text, text_color=fg)

    def fully_reusable(self):
        if not self.info:
            return False
        return bool(self.info.get("is_srt") or (self.reuse_var.get() and self.info.get("japanese_srt") and self.info.get("japanese_cues", 0) > 0))

    def render_result(self):
        if not self.result:
            self.result_panel.pack_forget()
            return
        r = self.result; st = r.get("stats", {})
        self.result_summary.configure(text=f"{st.get('cues', 0)} 条字幕 · 用时 {fmt_duration(st.get('elapsed_sec'))} · 本次 API {st.get('api_lines', 0)} 条 · 缓存命中 {st.get('cache_hits', 0)} 条")
        for ch in self.result_outputs.winfo_children():
            ch.destroy()
        for out in r.get("outputs", []):
            chip = ctk.CTkFrame(self.result_outputs, fg_color=CARD, corner_radius=10, border_width=1, border_color=BORDER)
            chip.pack(side="left", padx=(0, 8))
            cc = ctk.CTkFrame(chip, fg_color="transparent")
            cc.pack(side="left", padx=(10, 4), pady=6)
            ctk.CTkLabel(cc, text=out.get("label", ""), font=F(11, "bold"), text_color=TEXT, height=17).pack(anchor="w")
            ctk.CTkLabel(cc, text=basename(out.get("path", "")), font=F(9), text_color=MUTED, height=14).pack(anchor="w")
            path = out.get("path", "")
            ctk.CTkButton(chip, text="打开位置", width=67, height=26, corner_radius=7, font=F(10, "bold"), fg_color=ACCENT_SOFT,
                          hover_color=ACCENT_BORDER, text_color=ACCENT, command=lambda p=path: self.reveal(p)).pack(side="right", padx=6)
        if self.result_panel.winfo_manager() != "pack":
            self.result_panel.pack(fill="x", pady=(0, 18), before=self.pipeline_card)

    def render_preview(self):
        r = self.result
        rows = (r or {}).get("preview") or []
        if not rows:
            self.preview_wrap.pack_forget()
            self.preview_empty.pack(pady=(25, 30))
            self.preview_badge.configure(text="等待生成")
            return
        self.preview_empty.pack_forget()
        if self.preview_wrap.winfo_manager() != "pack":
            self.preview_wrap.pack(fill="x")
        q = self.search_entry.get().strip().lower()
        visible = [x for x in rows if not q or q in str(x.get("source", "")).lower() or q in str(x.get("translation", "")).lower()]
        self.preview_badge.configure(text=f"共 {len(rows)} 条")
        self.preview_shown.configure(text=(f"匹配 {len(visible)} / {len(rows)} 条" if q else f"{len(rows)} 条 · " + ("复用已有日语字幕" if r.get("reused_japanese") else "Whisper 识别")))
        for ch in self.preview_scroll.winfo_children():
            ch.destroy()
        if not visible:
            ctk.CTkLabel(self.preview_scroll, text="没有匹配的字幕", font=F(11), text_color=MUTED, height=60).grid(row=0, column=0, columnspan=4, padx=20, pady=20)
            return
        for idx, x in enumerate(visible):
            bg = CARD if idx % 2 == 0 else SOFT
            time_text = str(x.get("timing", "")).split("-->")[0].strip().replace(",", ".")
            for col, (text, fnt, color) in enumerate([
                (str(x.get("index", idx + 1)), F(10), MUTED),
                (time_text, ctk.CTkFont(family=MONO, size=10), SECONDARY),
                (str(x.get("source", "")), F(11), SECONDARY),
                (str(x.get("translation", "")), F(12, "bold"), TEXT),
            ]):
                lbl = ctk.CTkLabel(self.preview_scroll, text=text, font=fnt, text_color=color, anchor="w", justify="left", fg_color=bg,
                                   wraplength=(300 if col >= 2 else 90), padx=10, pady=7)
                lbl.grid(row=idx, column=col, sticky="nsew")

    def render_logs(self):
        self.log_count.configure(text=f"{len(self.logs)} 条")
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        if not self.logs:
            self.log_box.insert("end", "›  等待任务开始…")
        else:
            for l in self.logs[-250:]:
                self.log_box.insert("end", f"{l['time']}  {l['message']}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def add_log(self, message, level="info"):
        self.logs.append({"time": datetime.now().strftime("%H:%M:%S"), "level": level, "message": str(message)})
        if len(self.logs) > 400:
            self.logs = self.logs[-400:]
        self.render_logs()

    def clear_logs(self):
        self.logs = []
        self.render_logs()

    # ------------------------------------------------------------------ actions
    def choose_video(self):
        if self.running:
            self.toast.show("任务正在运行，完成或取消后再更换视频。", "warn"); return
        path = filedialog.askopenfilename(title="选择日语视频", filetypes=[
            ("视频与字幕", "*.mp4 *.mkv *.avi *.mov *.m4v *.wmv *.ts *.m2ts *.webm *.flv *.srt"),
            ("所有文件", "*.*")])
        if not path:
            return
        self.input_path = os.path.normpath(path)
        self.info = None; self.result = None; self.job_error = ""; self.logs = []
        self.stages = self.blank_stages()
        self.render_all()
        def work():
            try:
                info = self.call_worker(["inspect-input", "--json", self.input_path], timeout=15) if False else None
            except Exception:
                info = None
            # inspect_input is implemented directly against the filesystem here
            try:
                info = self.inspect_input(self.input_path)
                self.queue.put(("inspect", info, None))
            except Exception as exc:
                self.queue.put(("inspect", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def inspect_input(self, path):
        p = Path(path)
        if not p.exists() or not p.is_file():
            raise RuntimeError("找不到文件：" + str(p))
        is_srt = p.suffix.lower() == ".srt"
        stem = p.stem
        jp = p if is_srt else None
        if not is_srt:
            for suffix in (".ja.srt", ".jp.srt", ".jpn.srt", ".ja-jp.srt", ".srt"):
                cand = p.with_name(stem + suffix)
                if cand.exists() and cand.is_file():
                    jp = cand; break
        cues = 0; jp_bytes = 0
        if jp is not None:
            try:
                raw = jp.read_bytes(); jp_bytes = len(raw)
                cues = sum(1 for line in raw.decode("utf-8", "replace").splitlines() if "-->" in line)
            except Exception:
                pass
        return {"exists": True, "name": p.name, "stem": stem, "dir": str(p.parent), "ext": p.suffix.lstrip(".").lower(),
                "is_srt": is_srt, "size_mb": round(p.stat().st_size / 1048576, 1), "japanese_srt": str(jp) if jp else None,
                "japanese_name": jp.name if jp else None, "japanese_cues": cues, "japanese_bytes": jp_bytes,
                "existing_zh": (p.parent / (stem + ".zh.srt")).exists(), "existing_bilingual": (p.parent / (stem + ".zh-ja.srt")).exists()}

    def on_reuse_change(self):
        if not self.running:
            self.reset_stages()
            self.render_source(); self.render_pipeline(); self.render_action()

    def reset_stages(self):
        self.stages = self.blank_stages()
        self.current_stage = ""
        info = self.info
        if info and info.get("is_srt"):
            self.stages["asr"]["detail"] = "直接使用已有 SRT，无需识别"
        elif info and self.fully_reusable():
            self.stages["asr"]["detail"] = f"将复用 {info.get('japanese_name')}（{info.get('japanese_cues')} 条）"
        elif info and self.reuse_var.get():
            self.stages["asr"]["detail"] = "未找到日语字幕，将运行 Whisper"
        elif info:
            self.stages["asr"]["detail"] = "复用已关闭 · 将运行 Whisper"

    def _toast(self, message, kind="info"):
        self.toast.show(message, kind)

    def save_settings(self, silent=False):
        c = self.config_data or {}
        data = {
            "api_key": self.f_key.get().strip(), "model": self.f_model.get().strip(), "endpoint": self.f_endpoint.get().strip(),
            "format": self.f_format.get(), "chunk_size": int(self.f_chunk.get() or 8), "temperature": float(self.f_temp.get() or 0.2),
            "max_retries": c.get("max_retries", 4), "language": "ja", "whisper_model": self.f_wmodel.get(),
            "device": self.f_device.get(), "whisper_engine_dir": self.f_wengine.get().strip(), "whisper_model_dir": self.f_wmodeldir.get().strip(),
            "auto_check_updates": bool(self.auto_update_var.get()),
        }
        if not data["api_key"]:
            data.pop("api_key")
        self.settings_message.configure(text="正在保存…", text_color=MUTED)
        self.update_idletasks()
        def work():
            try:
                val = backend.save_config(data)
                self.queue.put(("saved", val, None))
            except Exception as exc:
                self.queue.put(("saved", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def test_api(self):
        self.btn_test.configure(state="disabled", text="测试中…")
        self.api_result.configure(text="正在连接 DeepSeek 并发送一句测试翻译…", text_color=ACCENT, fg_color=ACCENT_SOFT)
        self.api_result.pack(fill="x", pady=(10, 0))
        self.update_idletasks()
        def work():
            try:
                val = backend.test_config()
                self.queue.put(("test_result", val, None))
            except Exception as exc:
                self.queue.put(("test_result", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def start_job(self):
        if self.running:
            return
        if not self.input_path:
            self.toast.show("请先选择要处理的视频或日语字幕。", "warn"); return
        c = self.config_data or {}
        if not c.get("key_configured"):
            self.navigate("settings"); self.toast.show("请先配置 DeepSeek API Key。", "warn"); return
        if not self.fully_reusable() and not c.get("whisper", {}).get("ready"):
            self.navigate("settings"); self.toast.show("当前视频没有可复用的日语字幕，且 Whisper 环境未就绪，请检查设置。", "warn"); return
        self.running = True; self.job_error = ""; self.result = None; self.logs = []; self.job_cancelled = False
        self.stages = self.blank_stages(); self.current_stage = ""
        self.render_all()
        spec = {"video": self.input_path, "format": self.fmt.get(), "reuse_existing": bool(self.reuse_var.get()), "force_transcribe": not bool(self.reuse_var.get())}
        def work():
            try:
                backend.run_job(spec, on_event=lambda ev: self.queue.put(("job", ev, None)))
            except Exception as exc:
                self.queue.put(("job_exit", {"code": -1, "stderr": str(exc)}, None))
        threading.Thread(target=work, daemon=True).start()

    def cancel_job(self):
        if not self.running:
            return
        self.job_cancelled = True
        try:
            backend.cancel_job()
        except Exception:
            pass
        self.toast.show("正在取消任务…", "warn")

    def reveal(self, path):
        try:
            subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(path)])
        except Exception as exc:
            self.toast.show("无法打开资源管理器：" + str(exc), "error")

    # ------------------------------------------------------------------ updates
    def maybe_auto_check_updates(self):
        if self._auto_update_checked or os.environ.get("JPAI_DISABLE_UPDATE_CHECK"):
            return
        self._auto_update_checked = True
        if self.config_data and self.config_data.get("auto_check_updates", True):
            self.after(500, lambda: self.check_updates(manual=False))

    def check_updates(self, manual=True):
        if self.update_checking or self.update_downloading:
            return
        if manual and self.update_info:
            self.show_update_dialog(self.update_info)
            return
        self.update_checking = True
        self.update_btn.configure(state="disabled", text="检查中…")
        def work():
            try:
                info = updater.check_for_update(APP_VERSION, timeout=7)
                self.queue.put(("update_check", {"info": info, "manual": manual}, None))
            except Exception as exc:
                self.queue.put(("update_check", {"info": None, "manual": manual}, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def reset_update_button(self):
        if self.update_downloading:
            return
        if self.update_info:
            self.update_btn.configure(state="normal", text=f"更新 v{self.update_info['version']}", text_color=ACCENT_BRIGHT)
        else:
            self.update_btn.configure(state="normal", text="检查更新", text_color=ACCENT)

    def show_update_dialog(self, info):
        info = updater.validate_update_manifest(info)
        if self.update_win is not None and self.update_win.winfo_exists():
            self.update_win.lift()
            return
        win = ctk.CTkToplevel(self, fg_color=BG)
        self.update_win = win
        win.title("发现新版本 · JpAi 字幕工坊")
        win.geometry("570x520")
        win.resizable(False, False)
        try:
            win.transient(self)
            win.after(80, win.focus_force)
        except Exception:
            pass
        win.protocol("WM_DELETE_WINDOW", self.close_update_dialog)
        card = ctk.CTkFrame(win, corner_radius=18, fg_color=CARD, border_width=1, border_color=BORDER)
        card.pack(fill="both", expand=True, padx=20, pady=20)
        hero = ctk.CTkFrame(card, fg_color=ACCENT_SOFT, corner_radius=14)
        hero.pack(fill="x", padx=18, pady=(18, 0))
        ctk.CTkLabel(hero, text="↑", width=46, height=46, corner_radius=13, fg_color=ACCENT_BRIGHT, text_color="#ffffff",
                     font=F(23, "bold")).pack(side="left", padx=12, pady=12)
        hv = ctk.CTkFrame(hero, fg_color="transparent")
        hv.pack(side="left", padx=(2, 10), pady=9)
        ctk.CTkLabel(hv, text="发现新版本", font=F(11, "bold"), text_color=ACCENT, height=17).pack(anchor="w")
        ctk.CTkLabel(hv, text=f"v{info['version']}", font=F(23, "bold"), text_color=TEXT, height=36).pack(anchor="w")
        ctk.CTkLabel(card, text=f"当前 v{APP_VERSION}   →   最新 v{info['version']}    ·    {components.human_size(info['asset']['size'])}",
                     font=F(12, "bold"), text_color=SECONDARY, anchor="w").pack(fill="x", padx=22, pady=(14, 8))
        ctk.CTkLabel(card, text="更新内容", font=F(11, "bold"), text_color=TEXT, anchor="w").pack(fill="x", padx=22)
        notes_box = ctk.CTkTextbox(card, height=120, corner_radius=11, fg_color=SOFT, text_color=SECONDARY, border_width=1,
                                   border_color=BORDER, font=F(11), wrap="word")
        notes_box.pack(fill="x", padx=22, pady=(5, 5))
        notes_box.insert("1.0", str(info.get("notes") or "常规修复与改进。"))
        notes_box.configure(state="disabled")
        self.update_status = ctk.CTkLabel(card, text="新版本已通过 SHA-256 校验后才会替换当前程序。", font=F(11), text_color=MUTED,
                                          anchor="w", justify="left", wraplength=490)
        self.update_status.pack(fill="x", padx=22, pady=(5, 4))
        self.update_progress = ctk.CTkProgressBar(card, height=5, corner_radius=4, progress_color=ACCENT_BRIGHT, fg_color="#e1e8f2")
        self.update_progress.set(0)
        self.update_progress.pack(fill="x", padx=22, pady=(0, 8))
        self.update_progress.pack_forget()
        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=22, pady=(5, 20))
        self.update_later_btn = ctk.CTkButton(btns, text="稍后再说", width=100, height=36, corner_radius=10, font=F(12, "bold"),
                                              fg_color=CARD, hover_color="#eef2f8", text_color=SECONDARY, border_width=1,
                                              border_color=BORDER, command=self.close_update_dialog)
        self.update_later_btn.pack(side="left")
        self.update_now_btn = ctk.CTkButton(btns, text="立即更新并重启", width=180, height=36, corner_radius=10, font=F(12, "bold"),
                                            fg_color=ACCENT_BRIGHT, hover_color="#0068d4", text_color="#ffffff",
                                            command=self.start_update_download)
        self.update_now_btn.pack(side="right")

    def close_update_dialog(self):
        if self.update_downloading:
            if self.update_cancel is not None:
                self.update_cancel.set()
            self.update_status.configure(text="正在取消下载…", text_color=AMBER)
            return
        if self.update_win is not None:
            try:
                self.update_win.destroy()
            except Exception:
                pass
        self.update_win = None

    def start_update_download(self):
        if self.update_downloading or not self.update_info:
            return
        if self.running:
            self.update_status.configure(text="字幕任务正在运行，请等待完成或取消后再更新。", text_color=RED)
            return
        self.update_downloading = True
        cancel = threading.Event()
        self.update_cancel = cancel
        self.update_now_btn.configure(state="disabled", text="正在下载…")
        self.update_later_btn.configure(text="取消下载")
        self.update_progress.pack(fill="x", padx=22, pady=(0, 8), before=self.update_now_btn.master)
        self.update_progress.set(0)
        self.update_status.configure(text="正在连接下载源…", text_color=ACCENT)
        info = self.update_info
        def on_progress(done, total):
            self.queue.put(("update_progress", (done, total), None))
        def work():
            try:
                path = updater.prepare_update(info, APP_DIR / "updates", progress=on_progress, cancel=cancel)
                self.queue.put(("update_ready", path, None))
            except updater.DownloadCancelled:
                self.queue.put(("update_cancelled", None, None))
            except Exception as exc:
                self.queue.put(("update_error", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def handle_update_event(self, kind, payload, error):
        if kind == "update_check":
            self.update_checking = False
            manual = bool(payload.get("manual"))
            info = payload.get("info")
            if info:
                self.update_info = info
                self.reset_update_button()
                self.show_update_dialog(info)
            else:
                self.reset_update_button()
                if manual:
                    if error:
                        self._toast("检查更新失败，请稍后重试或检查网络连接。", "warn")
                    else:
                        self._toast(f"当前 v{APP_VERSION} 已是最新版本。", "success")
                        self.update_btn.configure(text="已是最新")
                        self.after(3500, self.reset_update_button)
        elif kind == "update_progress":
            if self.update_win is not None and self.update_win.winfo_exists():
                done, total = payload
                ratio = (done / total) if total else 0.0
                self.update_progress.set(max(0.0, min(1.0, ratio)))
                self.update_status.configure(text=f"正在下载更新  {components.human_size(done)} / {components.human_size(total or 0)}  ·  {int(ratio * 100)}%", text_color=ACCENT)
        elif kind == "update_ready":
            self.update_downloading = False
            self.update_cancel = None
            if self.update_win is not None and self.update_win.winfo_exists():
                self.update_progress.set(1.0)
                if not getattr(sys, "frozen", False):
                    self.update_status.configure(text="更新包已下载并通过 SHA-256 校验（源码模式下不会替换文件）。", text_color=GREEN)
                    self.update_later_btn.configure(text="关闭", command=self.close_update_dialog)
                    self.update_now_btn.configure(state="disabled", text="校验完成")
                    return
                self.update_status.configure(text="校验完成，正在关闭并安装新版本…", text_color=GREEN)
            try:
                updater.launch_updater(sys.executable, payload, os.getpid(), APP_DIR / "updates")
            except Exception as exc:
                self.update_downloading = False
                if self.update_win is not None and self.update_win.winfo_exists():
                    self.update_status.configure(text="无法启动更新助手：" + str(exc), text_color=RED)
                    self.update_now_btn.configure(state="normal", text="重试更新")
                return
            self.after(150, self.destroy)
        elif kind == "update_error":
            self.update_downloading = False
            self.update_cancel = None
            if self.update_win is not None and self.update_win.winfo_exists():
                self.update_status.configure(text="更新下载失败：" + str(error), text_color=RED)
                self.update_now_btn.configure(state="normal", text="重试更新")
                self.update_later_btn.configure(text="稍后再说", command=self.close_update_dialog)
            self.reset_update_button()
        elif kind == "update_cancelled":
            self.update_downloading = False
            self.update_cancel = None
            if self.update_win is not None and self.update_win.winfo_exists():
                self.update_status.configure(text="已取消更新下载，当前版本未改变。", text_color=AMBER)
                self.update_now_btn.configure(state="normal", text="立即更新并重启")
                self.update_later_btn.configure(text="稍后再说", command=self.close_update_dialog)
            self.reset_update_button()

    # ------------------------------------------------------------ dependencies
    def open_dependency_dialog(self):
        if self.dep_win is not None and self.dep_win.winfo_exists():
            self.dep_win.lift()
            self.dep_win.focus_force()
            return
        if self.running:
            self.toast.show("字幕任务正在运行，请先等待完成或取消。", "warn")
            return
        self.dep_manifest = None
        self.dep_cancel = None
        self.dep_installing = False
        win = ctk.CTkToplevel(self, fg_color=BG)
        self.dep_win = win
        win.title("语音识别组件 · JpAi 字幕工坊")
        win.geometry("640x620")
        win.resizable(False, False)
        try:
            win.transient(self)
            win.after(80, win.focus_force)
        except Exception:
            pass
        win.protocol("WM_DELETE_WINDOW", self.close_dependency_dialog)
        card = ctk.CTkFrame(win, corner_radius=18, fg_color=CARD, border_width=1, border_color=BORDER)
        card.pack(fill="both", expand=True, padx=20, pady=20)
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=22, pady=(20, 10))
        ctk.CTkLabel(top, text="↓", width=44, height=44, corner_radius=13, fg_color=ACCENT_SOFT, text_color=ACCENT,
                     font=F(20, "bold")).pack(side="left")
        ht = ctk.CTkFrame(top, fg_color="transparent")
        ht.pack(side="left", padx=(11, 0), fill="x", expand=True)
        ctk.CTkLabel(ht, text="安装语音识别组件", font=F(19, "bold"), text_color=TEXT, anchor="w", height=29).pack(anchor="w")
        ctk.CTkLabel(ht, text="从 OSS 下载到程序安装目录，校验通过后自动启用。", font=F(11), text_color=MUTED, anchor="w").pack(anchor="w")
        ctk.CTkLabel(card, text="安装位置", font=F(10, "bold"), text_color=MUTED, anchor="w").pack(anchor="w", padx=24, pady=(8, 3))
        self.dep_location = ctk.CTkLabel(card, text=str(components.default_install_dir().resolve()), font=ctk.CTkFont(family=MONO, size=11),
                                         text_color=SECONDARY, fg_color=SOFT, corner_radius=9, anchor="w", justify="left",
                                         padx=11, pady=8, wraplength=540, border_width=1, border_color=BORDER)
        self.dep_location.pack(fill="x", padx=22, pady=(0, 8))
        ctk.CTkLabel(card, text="选择要下载的组件（已安装的会自动跳过）", font=F(11, "bold"), text_color=TEXT, anchor="w").pack(anchor="w", padx=24, pady=(7, 3))
        self.dep_vars = {"engine": tk.BooleanVar(value=False), "model": tk.BooleanVar(value=False)}
        self.dep_cbs = {}
        self.dep_desc = {}
        self.dep_installed = {}
        for key, text in (("engine", "Whisper 引擎  ·  Faster-Whisper-XXL"), ("model", "识别模型  ·  faster-whisper-large-v3")):
            box = ctk.CTkFrame(card, fg_color=SOFT, corner_radius=12, border_width=1, border_color=BORDER)
            box.pack(fill="x", padx=22, pady=4)
            cb = ctk.CTkCheckBox(box, text=text, variable=self.dep_vars[key], state="disabled", font=F(12, "bold"),
                                 text_color=TEXT, fg_color=ACCENT_BRIGHT, hover_color=ACCENT, border_width=2,
                                 checkbox_width=20, checkbox_height=20, corner_radius=6)
            cb.pack(anchor="w", padx=13, pady=(10, 1))
            desc = ctk.CTkLabel(box, text="正在读取组件清单…", font=F(10), text_color=MUTED, anchor="w", justify="left",
                                wraplength=535, padx=34, pady=6)
            desc.pack(fill="x")
            self.dep_cbs[key] = cb
            self.dep_desc[key] = desc
        ctk.CTkLabel(card, text="下载进度", font=F(10, "bold"), text_color=MUTED, anchor="w").pack(anchor="w", padx=24, pady=(13, 4))
        self.dep_progress = ctk.CTkProgressBar(card, height=7, corner_radius=4, progress_color=TEAL, fg_color="#e1e8f2")
        self.dep_progress.set(0)
        self.dep_progress.pack(fill="x", padx=22)
        self.dep_status = ctk.CTkLabel(card, text="正在从 OSS 读取组件清单…", font=F(11), text_color=ACCENT, anchor="w",
                                       justify="left", wraplength=540)
        self.dep_status.pack(fill="x", padx=22, pady=(8, 7))
        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=22, pady=(4, 5))
        self.dep_close_btn = ctk.CTkButton(btns, text="关闭", width=100, height=36, corner_radius=10, font=F(12, "bold"),
                                           fg_color=CARD, hover_color="#eef2f8", text_color=SECONDARY, border_width=1,
                                           border_color=BORDER, command=self.close_dependency_dialog)
        self.dep_close_btn.pack(side="left")
        self.dep_install_btn = ctk.CTkButton(btns, text="等待组件清单…", width=190, height=36, corner_radius=10, font=F(12, "bold"),
                                             fg_color=ACCENT_BRIGHT, hover_color="#0068d4", text_color="#ffffff",
                                             state="disabled", command=self.start_dependency_install)
        self.dep_install_btn.pack(side="right")
        ctk.CTkLabel(card, text="提示：也可以把已有的 Faster-Whisper-XXL 与 faster-whisper-large-v3 放入上述目录；\n或在“设置”中指定 PotPlayer 自带引擎的路径。",
                     font=F(10), text_color=MUTED, justify="left", anchor="w").pack(fill="x", padx=22, pady=(8, 3))
        if self._dep_loading:
            return
        self._dep_loading = True
        def work():
            try:
                manifest = components.fetch_dependency_manifest()
                self.queue.put(("dep_manifest", manifest, None))
            except Exception as exc:
                self.queue.put(("dep_manifest", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def handle_dep_event(self, kind, payload, error):
        if kind == "dep_manifest":
            self._dep_loading = False
            if self.dep_win is None or not self.dep_win.winfo_exists():
                return
            if error or not payload:
                self.dep_status.configure(text="无法读取 OSS 组件清单：" + str(error or "空响应") + "\n请确认网络可用，且 OSS 已发布组件清单。", text_color=RED)
                self.dep_install_btn.configure(text="无法下载", state="disabled")
                return
            self.dep_manifest = payload
            current = components.state()
            self.dep_installed = {"engine": current["engine_installed"], "model": current["model_installed"]}
            eng = payload["engine"]
            model = payload["model"]
            eng_size = int(eng["size"])
            model_size = sum(int(x["size"]) for x in model["files"])
            labels = {
                "engine": f"Whisper 引擎 · Faster-Whisper-XXL {eng.get('release', '')}  ·  {components.human_size(eng_size)}",
                "model": f"识别模型 · {payload['model'].get('id', 'faster-whisper-large-v3')}  ·  {components.human_size(model_size)}",
            }
            descriptions = {
                "engine": f"下载并解压到 {components.engine_dir(current['install_dir'])}  （含 ffmpeg 与 CUDA 运行库）",
                "model": f"从 Hugging Face 固定版本镜像下载 {len(model['files'])} 个文件到 {components.model_dir(current['install_dir'])}",
            }
            for key in ("engine", "model"):
                installed = bool(self.dep_installed[key])
                self.dep_vars[key].set(not installed)
                self.dep_cbs[key].configure(text=labels[key] + ("   ✓ 已安装" if installed else ""), state="disabled" if installed else "normal",
                                              text_color=MUTED if installed else TEXT)
                self.dep_desc[key].configure(text=descriptions[key], text_color=MUTED)
            missing = current["missing"]
            if not missing:
                self.dep_status.configure(text="✓ 语音识别组件已完整安装在程序目录中，无需下载。", text_color=GREEN)
                self.dep_install_btn.configure(text="已安装", state="disabled")
                self.dep_progress.set(1.0)
                return
            size_total = (eng_size if "engine" in missing else 0) + (model_size if "model" in missing else 0)
            self.dep_status.configure(text=f"将从 OSS 下载约 {components.human_size(size_total)} 并安装到程序目录。\n大文件支持断点续传与 SHA-256 校验，请保持网络连接。", text_color=ACCENT)
            self.dep_install_btn.configure(text="开始下载并安装", state="normal")
        elif kind == "dep_progress":
            if self.dep_win is None or not self.dep_win.winfo_exists():
                return
            percent = float(payload.get("percent") or 0.0)
            self.dep_progress.set(max(0.0, min(1.0, percent)))
            self.dep_status.configure(text=f"{str(payload.get('detail', '正在处理…'))}    {int(percent * 100)}%", text_color=ACCENT)
        elif kind == "dep_done":
            self.dep_installing = False
            self.dep_cancel = None
            if self.dep_win is None or not self.dep_win.winfo_exists():
                self.load_config_async()
                return
            self.dep_progress.set(1.0)
            self.dep_status.configure(text="✓ 安装完成：Whisper 引擎与 large-v3 模型已放在程序目录中，环境正在刷新。", text_color=GREEN)
            self.dep_install_btn.configure(text="安装完成", state="disabled")
            self.dep_close_btn.configure(text="关闭", state="normal")
            self.dep_installed = {"engine": True, "model": True}
            for key in ("engine", "model"):
                self.dep_vars[key].set(False)
                text = self.dep_cbs[key].cget("text").replace("   ✓ 已安装", "")
                # Keep the descriptive text without duplicating the installed marker on retry.
                if self.dep_manifest:
                    pass
                self.dep_cbs[key].configure(text=text + "   ✓ 已安装", state="disabled", text_color=MUTED)
            self._toast("语音识别组件安装完成，已启用。", "success")
            self.load_config_async()
        elif kind == "dep_cancelled":
            self.dep_installing = False
            self.dep_cancel = None
            if self.dep_win is not None and self.dep_win.winfo_exists():
                self.dep_status.configure(text="下载已取消；已下载的临时文件会保留，可重新点击继续。", text_color=AMBER)
                self.dep_install_btn.configure(state="normal", text="继续下载")
                self.dep_close_btn.configure(text="关闭", state="normal")
        elif kind == "dep_error":
            self.dep_installing = False
            self.dep_cancel = None
            if self.dep_win is not None and self.dep_win.winfo_exists():
                self.dep_status.configure(text="下载/安装失败：" + str(error), text_color=RED)
                self.dep_install_btn.configure(state="normal", text="重试下载")
                self.dep_close_btn.configure(text="关闭", state="normal")
            self._toast("组件下载或安装失败，请查看弹窗中的错误。", "error")

    def start_dependency_install(self):
        if self.dep_installing or not self.dep_manifest:
            return
        selected = [k for k in ("engine", "model") if self.dep_vars[k].get() and not self.dep_installed.get(k)]
        if not selected:
            self._toast("请勾选至少一个尚未安装的组件。", "warn")
            return
        self.dep_installing = True
        cancel = threading.Event()
        self.dep_cancel = cancel
        manifest = self.dep_manifest
        self.dep_install_btn.configure(state="disabled", text="正在下载并安装…")
        self.dep_close_btn.configure(text="取消下载", state="normal")
        self.dep_progress.set(0)
        self.dep_status.configure(text="正在连接 OSS，准备下载…", text_color=ACCENT)
        def work():
            try:
                result = components.install_dependencies(manifest, components.default_install_dir(), selected,
                                                         event_cb=lambda ev: self.queue.put(("dep_progress", ev, None)), cancel=cancel)
                self.queue.put(("dep_done", result, None))
            except components.DownloadCancelled:
                self.queue.put(("dep_cancelled", None, None))
            except Exception as exc:
                self.queue.put(("dep_error", None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def close_dependency_dialog(self):
        if self.dep_installing:
            if self.dep_cancel is not None:
                self.dep_cancel.set()
            self.dep_status.configure(text="正在取消下载，保留已下载的临时文件…", text_color=AMBER)
            self.dep_close_btn.configure(state="disabled")
            return
        if self.dep_win is not None:
            try:
                self.dep_win.destroy()
            except Exception:
                pass
        self.dep_win = None

    # ------------------------------------------------------------------ queue events
    def poll_queue(self):
        terminal = False
        try:
            while True:
                kind, payload, error = self.queue.get_nowait()
                if kind == "config":
                    if error:
                        self._toast("读取配置失败：" + error, "error")
                    else:
                        self.config_data = payload
                        self.render_status(); self.fill_settings()
                        self.maybe_auto_check_updates()
                elif kind == "inspect":
                    if error:
                        self.input_path = ""; self.info = None; self.job_error = error; self.render_all(); self._toast(error, "error")
                    else:
                        self.info = payload; self.reset_stages(); self.render_source(); self.render_pipeline(); self.render_action()
                elif kind == "saved":
                    if error or not payload or not payload.get("ok"):
                        msg = error or (payload or {}).get("message", "保存失败")
                        self.settings_message.configure(text=msg, text_color=RED)
                        self._toast(msg, "error")
                    else:
                        self.config_data = payload
                        self.fill_settings(); self.render_status(); self.render_action()
                        self.settings_message.configure(text="已保存并生效", text_color=GREEN)
                        self.settings_badge.configure(text="已保存 · " + datetime.now().strftime("%H:%M"))
                        self._toast("配置已保存。", "success")
                elif kind == "test_result":
                    self.btn_test.configure(state="normal", text="测试连接")
                    if error or not payload or not payload.get("ok"):
                        msg = error or (payload or {}).get("message", "连接测试失败")
                        self.api_result.configure(text="✕  " + msg, text_color=RED, fg_color=RED_SOFT); self._toast(msg, "error")
                    else:
                        msg = f"✓  连接成功 · 模型 {payload.get('model')} · 译文“{payload.get('reply')}” · {payload.get('prompt_tokens', 0)} 输入 / {payload.get('completion_tokens', 0)} 输出 tokens"
                        self.api_result.configure(text=msg, text_color=GREEN, fg_color=GREEN_SOFT); self._toast("DeepSeek API 连接测试通过。", "success")
                elif kind == "job":
                    terminal = self.handle_job_event(payload)
                elif kind == "update_check":
                    self.handle_update_event(kind, payload, error)
                elif kind in ("update_progress", "update_ready", "update_error", "update_cancelled"):
                    self.handle_update_event(kind, payload, error)
                elif kind in ("dep_manifest", "dep_progress", "dep_done", "dep_cancelled", "dep_error"):
                    self.handle_dep_event(kind, payload, error)
                elif kind == "job_exit":
                    if self.running:
                        if self.job_cancelled:
                            self.finish_cancel()
                        elif not terminal:
                            self.running = False; self.worker_proc = None
                            msg = payload.get("stderr") or ("后台任务异常退出（" + str(payload.get("code")) + "）。")
                            tail = "\n".join(msg.strip().splitlines()[-4:])
                            self.job_error = tail if tail else "任务已结束，但没有返回结果。"
                            self.mark_stage_error(); self.current_stage = ""; self.add_log(self.job_error, "error")
                            self.render_all(); self._toast("字幕生成失败，请查看界面错误信息。", "error")
                        self.worker_proc = None
        except queue.Empty:
            pass
        self.after(80, self.poll_queue)

    def mark_stage_error(self):
        if self.current_stage and self.current_stage in self.stages:
            self.stages[self.current_stage]["status"] = "error"
            self.stages[self.current_stage]["detail"] = "执行失败，查看错误信息"

    def finish_cancel(self):
        if not self.running:
            return
        self.running = False
        for s in self.stages.values():
            if s["status"] == "running":
                s["status"] = "idle"; s["detail"] = "已取消"
        self.current_stage = ""
        self.worker_proc = None
        self.add_log("任务已取消；已经翻译完成的字幕仍保留在本地缓存中。", "warn")
        self.render_all(); self._toast("任务已取消。", "warn")

    def handle_job_event(self, ev):
        typ = ev.get("type")
        if typ == "stage":
            key = ev.get("stage")
            if key not in self.stages: return False
            prev = self.stages[key]
            self.stages[key] = {"status": ev.get("status", prev["status"]), "progress": ev.get("progress", prev["progress"]),
                                "detail": ev.get("detail") or prev["detail"], "reused": bool(ev.get("reused"))}
            if ev.get("status") == "running":
                self.current_stage = key
            self.render_pipeline(); self.update_overall()
            return False
        if typ == "progress":
            key = ev.get("stage")
            if key in self.stages:
                self.stages[key]["status"] = "running"; self.stages[key]["progress"] = ev.get("progress", 0)
                self.stages[key]["detail"] = ev.get("detail") or self.stages[key]["detail"]; self.current_stage = key
                self.render_pipeline(); self.update_overall()
            return False
        if typ == "log":
            self.add_log(ev.get("message", ""), ev.get("level", "info")); return False
        if typ == "result":
            self.running = False; self.job_cancelled = False; self.worker_proc = None
            self.job_error = ""; self.current_stage = ""; self.result = ev
            for key in self.stages:
                self.stages[key]["status"] = "done"; self.stages[key]["progress"] = 1.0
            self.stages["asr"]["reused"] = bool(ev.get("reused_japanese"))
            if ev.get("reused_japanese"):
                self.stages["asr"]["detail"] = f"复用已有日语字幕 · {ev.get('stats', {}).get('cues', 0)} 条"
            self.add_log(f"完成！已生成 {len(ev.get('outputs', []))} 份字幕，用时 {fmt_duration(ev.get('stats', {}).get('elapsed_sec'))}。", "success")
            entry = dict(ev); entry["time"] = datetime.now().isoformat(timespec="seconds"); entry["id"] = str(int(time.time() * 1000))
            self.history.insert(0, entry); self.history = self.history[:12]; self.save_history()
            if self.config_data:
                self.config_data["cache_count"] = max(self.config_data.get("cache_count", 0), ev.get("stats", {}).get("cues", 0))
            self.render_all(); self._toast("字幕生成完成，已保存到视频所在文件夹。", "success")
            return True
        if typ == "error":
            self.running = False; self.worker_proc = None
            self.job_error = ev.get("message", "任务失败"); self.mark_stage_error(); self.current_stage = ""
            self.add_log(self.job_error, "error"); self.render_all(); self._toast("字幕生成失败，请查看界面错误信息。", "error")
            return True
        if typ == "cancelled":
            self.finish_cancel(); return True
        return False

    def render_all(self):
        self.render_status(); self.render_source(); self.render_pipeline(); self.render_result(); self.render_preview(); self.render_action()
        if self.page == "history":
            self.render_history()

    # ------------------------------------------------------------------ history
    def _build_history_page(self):
        page = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0)
        self.pages["history"] = page
        self.page_header(page, "LOCAL ACTIVITY", "任务记录", "最近完成的字幕生成任务保存在这台电脑上，可快速定位成品。")
        self.history_badge = ctk.CTkLabel(page, text="0 个任务", font=F(11, "bold"), text_color=SECONDARY, fg_color="#e9ecf3", corner_radius=8, padx=10, height=25)
        self.history_badge.pack(anchor="w", pady=(0, 12))
        self.history_scroll = ctk.CTkScrollableFrame(page, fg_color=BG, corner_radius=0, scrollbar_button_color="#d9dce6")
        self.history_scroll.pack(fill="both", expand=True)
        self.history_empty = ctk.CTkLabel(self.history_scroll, text="还没有任务记录\n\n完成一次字幕生成后，结果会出现在这里。", font=F(12), text_color=MUTED, justify="center", height=140)
        self.history_empty.pack(pady=30)

    def render_history(self):
        if not hasattr(self, "history_scroll"):
            return
        for ch in self.history_scroll.winfo_children():
            ch.destroy()
        items = self.history or []
        self.history_badge.configure(text=f"{len(items)} 个任务")
        if not items:
            ctk.CTkLabel(self.history_scroll, text="还没有任务记录\n\n完成一次字幕生成后，结果会出现在这里。", font=F(12), text_color=MUTED, justify="center", height=140).pack(pady=30)
            return
        for item in items:
            st = item.get("stats", {})
            card = self._card(self.history_scroll)
            card.pack(fill="x", pady=(0, 10), padx=4)
            top = ctk.CTkFrame(card, fg_color="transparent"); top.pack(fill="x", padx=15, pady=12)
            av = ctk.CTkLabel(top, text="文", width=36, height=36, corner_radius=10, fg_color=ACCENT_SOFT, text_color=ACCENT, font=F(13, "bold")); av.pack(side="left")
            info = ctk.CTkFrame(top, fg_color="transparent"); info.pack(side="left", padx=(11, 0), fill="x", expand=True)
            ctk.CTkLabel(info, text=basename(item.get("video") or item.get("input") or "字幕任务"), font=F(12, "bold"), text_color=TEXT, anchor="w").pack(anchor="w")
            when = str(item.get("time", ""))[:16].replace("T", " ")
            ctk.CTkLabel(info, text=f"{when} · {'复用日语字幕' if item.get('reused_japanese') else 'Whisper 日语识别'} · {st.get('model', 'deepseek-chat')}", font=F(10), text_color=MUTED, anchor="w").pack(anchor="w")
            stats = ctk.CTkFrame(top, fg_color="transparent"); stats.pack(side="right")
            for lab, val in [("字幕", f"{st.get('cues', 0)} 条"), ("本次 API", f"{st.get('api_lines', 0)} 条"), ("缓存", f"{st.get('cache_hits', 0)} 条"), ("用时", fmt_duration(st.get("elapsed_sec")))]:
                cell = ctk.CTkFrame(stats, fg_color="transparent"); cell.pack(side="left", padx=5)
                ctk.CTkLabel(cell, text=lab, font=F(9), text_color=MUTED, height=13).pack()
                ctk.CTkLabel(cell, text=val, font=F(10, "bold"), text_color=SECONDARY, height=16).pack()
            row = ctk.CTkFrame(card, fg_color="transparent"); row.pack(fill="x", padx=62, pady=(0, 10))
            if item.get("preview"):
                ctk.CTkButton(row, text="查看字幕预览", width=105, height=26, corner_radius=7, font=F(10, "bold"), fg_color=ACCENT_SOFT,
                              hover_color=ACCENT_BORDER, text_color=ACCENT, command=lambda it=item: self.view_history(it)).pack(side="left", padx=(0, 6))
            for out in item.get("outputs", []):
                ctk.CTkButton(row, text=out.get("label", "字幕") + "  ↗", width=90, height=26, corner_radius=7, font=F(10, "bold"), fg_color=CARD,
                              hover_color="#eef2f8", text_color=SECONDARY, border_width=1, border_color=BORDER,
                              command=lambda p=out.get("path", ""): self.reveal(p)).pack(side="left", padx=(0, 6))

    def view_history(self, item):
        self.result = item
        self.navigate("studio")
        self.render_result(); self.render_preview(); self.render_action()

    # ------------------------------------------------------------------ settings
    def _field(self, parent, label, placeholder="", width=None, show=None, value=""):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", pady=(0, 11))
        ctk.CTkLabel(box, text=label, font=F(11, "bold"), text_color=SECONDARY, anchor="w", height=19).pack(anchor="w")
        entry = ctk.CTkEntry(box, height=36, corner_radius=9, fg_color=INPUT, border_color=BORDER, border_width=1, text_color=TEXT,
                             placeholder_text=placeholder, placeholder_text_color=MUTED, font=F(12), show=show)
        if value:
            entry.insert(0, value)
        entry.pack(fill="x", pady=(4, 0))
        return entry

    def _build_settings_page(self):
        page = ctk.CTkScrollableFrame(self.main, fg_color=BG, corner_radius=0, scrollbar_button_color="#d9dce6")
        self.pages["settings"] = page
        head = ctk.CTkFrame(page, fg_color="transparent"); head.pack(fill="x", padx=6)
        left = ctk.CTkFrame(head, fg_color="transparent"); left.pack(side="left", anchor="w")
        ctk.CTkLabel(left, text="ENGINES & CREDENTIALS", font=F(10, "bold"), text_color=ACCENT, anchor="w", height=15).pack(anchor="w")
        ctk.CTkLabel(left, text="设置", font=F(30, "bold"), text_color=TEXT, anchor="w", height=43).pack(anchor="w")
        ctk.CTkLabel(left, text="配置翻译接口、Whisper 识别引擎与默认输出偏好。密钥仅保存在这台电脑。", font=F(13), text_color=SECONDARY, anchor="w", height=22).pack(anchor="w")
        self.settings_badge = ctk.CTkLabel(head, text="已加载配置", font=F(11, "bold"), text_color=SECONDARY, fg_color="#e9ecf3", corner_radius=8, padx=10, height=25)
        self.settings_badge.pack(side="right", anchor="s", pady=(0, 6))
        wrap = ctk.CTkFrame(page, fg_color="transparent"); wrap.pack(fill="both", expand=True, padx=6, pady=(18, 20))
        wrap.grid_columnconfigure(0, weight=1, uniform="settings"); wrap.grid_columnconfigure(1, weight=1, uniform="settings")

        # API card
        api_card = self._card(wrap); api_card.grid(row=0, column=0, sticky="nsew", padx=(0, 9), pady=(0, 16))
        ah = ctk.CTkFrame(api_card, fg_color="transparent"); ah.pack(fill="x", padx=22, pady=(20, 10))
        ctk.CTkLabel(ah, text="✦", width=38, height=38, corner_radius=12, fg_color=ACCENT_SOFT, text_color=ACCENT, font=F(17, "bold")).pack(side="left")
        at = ctk.CTkFrame(ah, fg_color="transparent"); at.pack(side="left", padx=(11, 0), fill="x", expand=True)
        ctk.CTkLabel(at, text="DeepSeek 翻译", font=F(15, "bold"), text_color=TEXT, anchor="w", height=22).pack(anchor="w")
        ctk.CTkLabel(at, text="通过 OpenAI 兼容的 Chat Completions 接口翻译字幕。", font=F(11), text_color=MUTED, anchor="w").pack(anchor="w")
        self.settings_key_pill = ctk.CTkLabel(ah, text="● 检测中", font=F(10, "bold"), text_color=MUTED, fg_color="#eef0f5", corner_radius=10, padx=9, height=24); self.settings_key_pill.pack(side="right")
        form = ctk.CTkFrame(api_card, fg_color="transparent"); form.pack(fill="x", padx=22)
        ctk.CTkLabel(form, text="API Key  （Windows DPAPI 加密保存）", font=F(11, "bold"), text_color=SECONDARY, anchor="w").pack(anchor="w")
        keyrow = ctk.CTkFrame(form, fg_color="transparent"); keyrow.pack(fill="x", pady=(4, 3))
        self.f_key = ctk.CTkEntry(keyrow, height=36, corner_radius=9, fg_color=INPUT, border_color=BORDER, border_width=1, show="•", font=F(12))
        self.f_key.pack(side="left", fill="x", expand=True)
        self.key_toggle = ctk.CTkButton(keyrow, text="显示", width=50, height=34, corner_radius=8, fg_color="transparent", hover_color=ACCENT_SOFT, text_color=ACCENT, font=F(11, "bold"), command=self.toggle_key)
        self.key_toggle.pack(side="left", padx=(5, 0))
        self.key_state = ctk.CTkLabel(form, text="", font=F(10), text_color=MUTED, anchor="w", justify="left", wraplength=510, height=20); self.key_state.pack(anchor="w")
        form2 = ctk.CTkFrame(api_card, fg_color="transparent"); form2.pack(fill="x", padx=22, pady=(9, 0))
        row = ctk.CTkFrame(form2, fg_color="transparent"); row.pack(fill="x")
        l = ctk.CTkFrame(row, fg_color="transparent"); l.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.f_model = self._field(l, "模型", "deepseek-chat")
        r = ctk.CTkFrame(row, fg_color="transparent"); r.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.f_chunk = self._field(r, "每次翻译字幕条数", "8")
        self.f_endpoint = self._field(form2, "接口地址", "https://api.deepseek.com/v1/chat/completions")
        row2 = ctk.CTkFrame(form2, fg_color="transparent"); row2.pack(fill="x")
        l2 = ctk.CTkFrame(row2, fg_color="transparent"); l2.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkLabel(l2, text="默认输出格式", font=F(11, "bold"), text_color=SECONDARY, anchor="w", height=19).pack(anchor="w")
        self.f_format = ctk.CTkOptionMenu(l2, values=["zh", "bilingual", "both"], height=36, corner_radius=9, fg_color=INPUT, button_color="#e6eaf3",
                                          button_hover_color="#dce2ee", text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT,
                                          dropdown_hover_color=ACCENT_SOFT, font=F(12), dropdown_font=F(12))
        self.f_format.pack(fill="x", pady=(4, 0))
        r2 = ctk.CTkFrame(row2, fg_color="transparent"); r2.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.f_temp = self._field(r2, "采样温度", "0.2")
        btns = ctk.CTkFrame(api_card, fg_color="transparent"); btns.pack(fill="x", padx=22, pady=(15, 20))
        ctk.CTkButton(btns, text="保存设置", height=36, corner_radius=10, font=F(12, "bold"), fg_color=ACCENT_BRIGHT, hover_color="#0068d4", command=lambda: self.save_settings()).pack(side="left")
        self.btn_test = ctk.CTkButton(btns, text="测试连接", height=36, corner_radius=10, font=F(12, "bold"), fg_color=CARD, hover_color="#eef2f8", text_color=TEXT, border_width=1, border_color="#d6d8e2", command=self.test_api)
        self.btn_test.pack(side="left", padx=(8, 12))
        self.settings_message = ctk.CTkLabel(btns, text="", font=F(11), text_color=MUTED)
        self.settings_message.pack(side="left")
        self.api_result = ctk.CTkLabel(api_card, text="", font=F(11), text_color=GREEN, fg_color=GREEN_SOFT, corner_radius=10, justify="left", wraplength=520, padx=11, pady=9)

        # Whisper card
        wcard = self._card(wrap); wcard.grid(row=0, column=1, sticky="nsew", padx=(9, 0), pady=(0, 16))
        wh = ctk.CTkFrame(wcard, fg_color="transparent"); wh.pack(fill="x", padx=22, pady=(20, 10))
        ctk.CTkLabel(wh, text="≋", width=38, height=38, corner_radius=12, fg_color=TEAL_SOFT, text_color=TEAL, font=F(18, "bold")).pack(side="left")
        wt = ctk.CTkFrame(wh, fg_color="transparent"); wt.pack(side="left", padx=(11, 0), fill="x", expand=True)
        ctk.CTkLabel(wt, text="Whisper 语音识别", font=F(15, "bold"), text_color=TEXT, anchor="w", height=22).pack(anchor="w")
        ctk.CTkLabel(wt, text="本机将视频音轨转写为带时间轴的日语字幕。", font=F(11), text_color=MUTED, anchor="w").pack(anchor="w")
        self.settings_whisper_pill = ctk.CTkLabel(wh, text="● 检测中", font=F(10, "bold"), text_color=MUTED, fg_color="#eef0f5", corner_radius=10, padx=9, height=24); self.settings_whisper_pill.pack(side="right")
        self.whisper_summary = ctk.CTkFrame(wcard, fg_color="transparent"); self.whisper_summary.pack(fill="x", padx=22)
        wform = ctk.CTkFrame(wcard, fg_color="transparent"); wform.pack(fill="x", padx=22, pady=(4, 0))
        wr = ctk.CTkFrame(wform, fg_color="transparent"); wr.pack(fill="x")
        wl = ctk.CTkFrame(wr, fg_color="transparent"); wl.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkLabel(wl, text="识别模型", font=F(11, "bold"), text_color=SECONDARY, anchor="w", height=19).pack(anchor="w")
        self.f_wmodel = ctk.CTkOptionMenu(wl, values=["large-v3"], height=36, corner_radius=9, fg_color=INPUT, button_color="#e6eaf3", button_hover_color="#dce2ee",
                                          text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, font=F(12), dropdown_font=F(12))
        self.f_wmodel.pack(fill="x", pady=(4, 0))
        wd = ctk.CTkFrame(wr, fg_color="transparent"); wd.pack(side="left", fill="x", expand=True, padx=(6, 0))
        ctk.CTkLabel(wd, text="运行设备", font=F(11, "bold"), text_color=SECONDARY, anchor="w", height=19).pack(anchor="w")
        self.f_device = ctk.CTkOptionMenu(wd, values=["cuda", "cpu"], height=36, corner_radius=9, fg_color=INPUT, button_color="#e6eaf3", button_hover_color="#dce2ee",
                                          text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT, font=F(12), dropdown_font=F(12))
        self.f_device.pack(fill="x", pady=(4, 0))
        self.f_wengine = self._field(wform, "引擎目录（留空自动检测）", "Faster-Whisper-XXL 所在目录")
        self.f_wmodeldir = self._field(wform, "模型目录（留空自动检测）", "包含 faster-whisper-large-v3 的 Model 目录")
        wbtns = ctk.CTkFrame(wcard, fg_color="transparent"); wbtns.pack(fill="x", padx=22, pady=(15, 20))
        ctk.CTkButton(wbtns, text="保存并重新检测", height=36, corner_radius=10, font=F(12, "bold"), fg_color=CARD, hover_color="#eef2f8", text_color=TEXT, border_width=1, border_color="#d6d8e2", command=lambda: self.save_settings()).pack(side="left")
        self.btn_install_deps = ctk.CTkButton(wbtns, text="从 OSS 下载识别组件", height=36, corner_radius=10, font=F(12, "bold"),
                                               fg_color=TEAL_SOFT, hover_color="#d4efee", text_color=TEAL, command=self.open_dependency_dialog)
        self.btn_install_deps.pack(side="right")

        # local data note card
        note = self._card(wrap); note.grid(row=1, column=0, columnspan=2, sticky="ew")
        ctk.CTkLabel(note, text="ⓘ   本地数据与兼容性", font=F(14, "bold"), text_color=TEXT, anchor="w").pack(anchor="w", padx=22, pady=(17, 4))
        ctk.CTkLabel(note, text="发布版把加密 API Key、设置、缓存和下载的识别组件放在程序目录：data、engines、models。API Key 通过 Windows DPAPI 加密，只保存在当前 Windows 用户下。生成的 .zh.srt / .zh-ja.srt 可直接由 PotPlayer 加载。",
                     font=F(11), text_color=SECONDARY, anchor="w", justify="left", wraplength=950).pack(anchor="w", padx=22, pady=(0, 8))
        self.auto_update_var = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(note, text="启动时自动检查 JpAi 新版本    ·    从 OSS 更新源检查，GitHub Releases 作为备用源；下载后 SHA-256 校验",
                         variable=self.auto_update_var, font=F(11, "bold"), text_color=TEXT, fg_color=ACCENT_BRIGHT,
                         hover_color=ACCENT, checkbox_width=19, checkbox_height=19, corner_radius=6, border_width=2).pack(anchor="w", padx=22, pady=(0, 16))

    def toggle_key(self):
        if self.f_key.cget("show"):
            self.f_key.configure(show="")
            self.key_toggle.configure(text="隐藏")
        else:
            self.f_key.configure(show="•")
            self.key_toggle.configure(text="显示")

    def fill_settings(self):
        if not self.config_data or not hasattr(self, "f_model"):
            return
        c = self.config_data; w = c.get("whisper", {})
        self.f_key.delete(0, "end")
        self.f_key.configure(placeholder_text=(f"已保存（末尾 {c.get('key_hint', '••••')}），输入新 Key 可替换" if c.get("key_configured") else "输入 DeepSeek API Key"))
        self.key_state.configure(text=(f"当前已配置 {c.get('key_hint', '')} · 来自 " + ("环境变量" if c.get("key_source") == "environment" else "Windows DPAPI 加密存储") + "；留空不会清除原 Key。") if c.get("key_configured") else "尚未配置 API Key。输入后点击“保存设置”，会用 Windows DPAPI 加密保存。")
        for entry, value in ((self.f_model, c.get("model")), (self.f_endpoint, c.get("endpoint")), (self.f_chunk, c.get("chunk_size")),
                             (self.f_temp, c.get("temperature")), (self.f_wengine, c.get("whisper_engine_dir")), (self.f_wmodeldir, c.get("whisper_model_dir"))):
            entry.delete(0, "end"); entry.insert(0, "" if value is None else str(value))
        self.f_format.set(c.get("format") or "zh")
        models = list(w.get("available_models") or []) or [c.get("whisper_model") or "large-v3"]
        if c.get("whisper_model") and c["whisper_model"] not in models: models.append(c["whisper_model"])
        self.f_wmodel.configure(values=models); self.f_wmodel.set(c.get("whisper_model") or models[0])
        self.f_device.set(c.get("device") or "cuda")
        self.auto_update_var.set(bool(c.get("auto_check_updates", True)))
        auth = bool(c.get("key_configured")); ready = bool(w.get("ready"))
        self.settings_key_pill.configure(text=("● 已配置 " + c.get("key_hint", "")) if auth else "● 未配置", text_color=GREEN if auth else RED, fg_color=GREEN_SOFT if auth else RED_SOFT)
        self.settings_whisper_pill.configure(text="● 已就绪" if ready else "● 未就绪", text_color=GREEN if ready else RED, fg_color=GREEN_SOFT if ready else RED_SOFT)
        for ch in self.whisper_summary.winfo_children(): ch.destroy()
        cells = [
            ("引擎", "Faster-Whisper-XXL ✓" if w.get("engine_exe") else "未找到", bool(w.get("engine_exe")), {"application": "程序目录 engines", "PotPlayer": "PotPlayer 自带", "manual": "手动指定路径"}.get(w.get("engine_source"), "请填写引擎目录")),
            ("Whisper 模型", f"{w.get('model', 'large-v3')} ✓" if w.get("model_installed") else f"{w.get('model', '')} 未安装", bool(w.get("model_installed")), ", ".join(w.get("available_models") or []) or "查看 Model 目录"),
            ("推理设备", f"{str(w.get('device', 'cuda')).upper()} ✓" if w.get("gpu") else str(w.get("device", "cpu")).upper(), bool(w.get("gpu")), w.get("gpu") or "未检测到 NVIDIA GPU"),
        ]
        for title, value, ok, sub in cells:
            cell = ctk.CTkFrame(self.whisper_summary, fg_color=SOFT if ok else RED_SOFT, corner_radius=10, border_width=1, border_color=BORDER if ok else "#f1c5cc")
            cell.pack(side="left", fill="x", expand=True, padx=(0, 6))
            ctk.CTkLabel(cell, text=title, font=F(9), text_color=MUTED, anchor="w", height=15).pack(anchor="w", padx=9, pady=(5, 0))
            ctk.CTkLabel(cell, text=value, font=F(11, "bold"), text_color=GREEN if ok else RED, anchor="w", height=18).pack(anchor="w", padx=9)
            ctk.CTkLabel(cell, text=str(sub)[:36], font=F(8), text_color=MUTED, anchor="w", height=17).pack(anchor="w", padx=9, pady=(0, 4))
        local_missing = (w.get("app_components") or {}).get("missing") or []
        self.btn_install_deps.configure(text=("从 OSS 下载识别组件" if local_missing else "管理程序目录组件"))

    # ------------------------------------------------------------------ help
    def _build_help_page(self):
        page = ctk.CTkScrollableFrame(self.main, fg_color=BG, corner_radius=0, scrollbar_button_color="#d9dce6")
        self.pages["help"] = page
        h = ctk.CTkFrame(page, fg_color="transparent"); h.pack(fill="x", padx=6)
        ctk.CTkLabel(h, text="QUICK START GUIDE", font=F(10, "bold"), text_color=ACCENT, anchor="w", height=15).pack(anchor="w")
        ctk.CTkLabel(h, text="使用帮助", font=F(30, "bold"), text_color=TEXT, anchor="w", height=43).pack(anchor="w")
        ctk.CTkLabel(h, text="三步把没有字幕的日语视频变成中文；生成后的离线字幕观看不再调用 API。", font=F(13), text_color=SECONDARY, anchor="w", height=22).pack(anchor="w")
        steps = [
            ("1", "选择日语视频", "点击“浏览文件”选择要处理的日语视频。如果视频旁已有 影片名.ja.srt，程序会显示“可复用”并跳过语音识别；也可以关闭复用开关强制重新识别。", "支持 MP4、MKV、MOV、AVI、TS、WMV 等常见格式。"),
            ("2", "确认格式并开始", "在右侧选择“简体中文”“中日双语”或“两种都生成”，点击“开始生成字幕”。界面会依次显示语音识别、AI 翻译、导出字幕的进度。", "第一次用 large-v3 识别较长视频可能需要几分钟；之后重看可直接复用已生成的日语字幕。"),
            ("3", "在 PotPlayer 中使用", "完成后点击“打开位置”。把生成的 .zh.srt 或 .zh-ja.srt 与视频放在同一文件夹，在 PotPlayer 的“字幕 → 字幕浏览器”里选择它。", "使用离线中文字幕时，建议把实时字幕翻译改成“不使用”，这样观看过程完全不调用 API。"),
        ]
        row = ctk.CTkFrame(page, fg_color="transparent"); row.pack(fill="x", padx=6, pady=(18, 16))
        for i, (num, title, body, note) in enumerate(steps):
            card = self._card(row); card.pack(side="left", fill="both", expand=True, padx=(0 if i == 0 else 7, 0 if i == 2 else 7))
            ctk.CTkLabel(card, text=num, font=F(13, "bold"), width=30, height=30, corner_radius=10, fg_color=(ACCENT_SOFT, TEAL_SOFT, "#f0ecff")[i],
                         text_color=(ACCENT, TEAL, "#7054e8")[i]).pack(anchor="w", padx=18, pady=(18, 9))
            ctk.CTkLabel(card, text=title, font=F(15, "bold"), text_color=TEXT, anchor="w").pack(anchor="w", padx=18)
            ctk.CTkLabel(card, text=body, font=F(12), text_color=SECONDARY, justify="left", anchor="w", wraplength=315, height=105).pack(anchor="w", padx=18, pady=(6, 4))
            ctk.CTkLabel(card, text=note, font=F(10), text_color=MUTED, justify="left", anchor="w", wraplength=300, fg_color=SOFT, corner_radius=8, padx=9, pady=7).pack(fill="x", padx=18, pady=(0, 18))
        faq = self._card(page); faq.pack(fill="x", padx=6, pady=(0, 10))
        ctk.CTkLabel(faq, text="常见问题", font=F(15, "bold"), text_color=TEXT, anchor="w").pack(anchor="w", padx=22, pady=(17, 5))
        qa = [
            ("为什么之后重看不再消耗 API？", "发布版把翻译缓存写在程序旁的 data\\translations.sqlite3。相同模型、接口和原文命中缓存后直接读取，API 请求为 0。界面会显示本次 API 条数与缓存条数。"),
            ("为什么已经有日语字幕，却还要看到语音识别？", "选择视频时程序会自动检查同目录的 .ja.srt。找到后第一步会显示“复用已有日语字幕”并直接进入翻译。若关闭复用开关，则会从头运行 Whisper，并将旧日语字幕备份。"),
            ("API Key 安全吗？", "GUI 用 Windows DPAPI 加密保存 data\\deepseek.key.dpapi，只有当前 Windows 账户能解密。PotPlayer 扩展使用它自己的账户设置，密钥需要分别更新。"),
            ("缺少 Whisper 引擎或识别模型怎么办？", "没有检测到可用引擎/模型时，工作台会提示缺少组件。点击“下载组件”，程序会从 OSS 拉取 Faster-Whisper-XXL 与 faster-whisper-large-v3 到程序目录的 engines、models，下载支持断点续传和 SHA-256 校验。也可安装 PotPlayer 或在设置里手动指定已有路径。"),
            ("程序如何自动更新？", "启动时会检查 OSS 上的最新版本清单并回退 GitHub Releases。发现新版本后由你确认才下载；校验大小与 SHA-256 后，关闭旧程序、替换可执行文件并自动重启。也可点击左下角“检查更新”。如果不需要自动检查，可在设置中取消勾选。"),
            ("两种观看模式怎么选？", "实时模式：PotPlayer 扩展逐句调用 DeepSeek，中文显示在上方。离线模式：用本软件一次性生成 SRT，之后加载字幕并关闭实时翻译，不调用 API、不依赖网络。"),
        ]
        for q, a in qa:
            ctk.CTkLabel(faq, text="Q  " + q, font=F(12, "bold"), text_color=TEXT, anchor="w", justify="left").pack(anchor="w", padx=22, pady=(8, 0))
            ctk.CTkLabel(faq, text=a, font=F(11), text_color=SECONDARY, anchor="w", justify="left", wraplength=1000).pack(anchor="w", padx=22, pady=(2, 4))
        ctk.CTkLabel(faq, text="", height=5).pack()


if __name__ == "__main__":
    if os.environ.get("JPAI_GUI_SELFTEST"):
        try:
            data = backend.public_config()
            Path(os.environ["JPAI_GUI_SELFTEST"]).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            import traceback
            Path(os.environ["JPAI_GUI_SELFTEST"]).write_text(traceback.format_exc(), encoding="utf-8")
        raise SystemExit(0)
    app = StudioApp()
    app.mainloop()

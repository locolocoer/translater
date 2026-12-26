#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
mod config;
mod core;
mod updater;

use config::{Config, VERSION};
use core::{JobResult, JobUpdate};
use eframe::egui::{self, Color32, FontData, FontDefinitions, FontFamily, FontId, RichText, Stroke, Vec2};
use std::path::{Path, PathBuf};
use std::os::windows::process::CommandExt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;
use updater::{CatalogModel, UpdateOffer};

const BG: Color32 = Color32::from_rgb(245, 246, 248);
const CARD: Color32 = Color32::from_rgb(255, 255, 255);
const BORDER: Color32 = Color32::from_rgb(228, 231, 238);
const TEXT: Color32 = Color32::from_rgb(24, 27, 36);
const SUB: Color32 = Color32::from_rgb(100, 108, 125);
const ACCENT: Color32 = Color32::from_rgb(13, 122, 232);
const ACCENT_SOFT: Color32 = Color32::from_rgb(232, 243, 254);
const GREEN: Color32 = Color32::from_rgb(22, 130, 75);
const GREEN_SOFT: Color32 = Color32::from_rgb(233, 247, 239);
const RED: Color32 = Color32::from_rgb(205, 45, 61);
const RED_SOFT: Color32 = Color32::from_rgb(253, 237, 239);
const AMBER: Color32 = Color32::from_rgb(166, 100, 12);
const AMBER_SOFT: Color32 = Color32::from_rgb(255, 246, 229);

#[derive(Clone, Copy, PartialEq)]
enum Page { Studio, SrtBatch, Settings }

enum Bg {
    JobDone(Result<JobResult, String>), FilePicked(PathBuf),
    SwDirPicked(PathBuf),
    UpdateCheck(Result<Option<UpdateOffer>, String>),
    UpdateProgress(u64, u64, String), UpdateReady(Result<PathBuf, String>),
    DepsLoaded(Result<serde_json::Value, String>), DepsProgress(String, f32), DepsDone(Result<(), String>),
    NativeProgress(String, f32), NativeDone(Result<(), String>),
    SrtDirPicked(PathBuf), SrtDone(Result<core::SrtBatchSummary, String>),
}

struct Studio {
    draft: Config, api_key: String, input: Option<PathBuf>, reuse: bool,
    page: Page, running: bool, progress: f32, status: String, error: Option<String>, result: Option<JobResult>,
    cancel: Arc<AtomicBool>, child_pid: Arc<Mutex<Option<u32>>>,
    tx: Sender<Bg>, rx: Receiver<Bg>, job_rx: Option<Receiver<JobUpdate>>, ctx: Option<egui::Context>,
    update_checking: bool, update_note: String, offer: Option<UpdateOffer>, show_update: bool,
    update_busy: bool, update_progress: f32, update_status: String, update_cancel: Option<Arc<AtomicBool>>, auto_checked: bool,
    show_deps: bool, deps_manifest: Option<serde_json::Value>, deps_busy: bool, deps_loading: bool,
    deps_status: String, deps_progress: f32, deps_cancel: Option<Arc<AtomicBool>>, saved_note: String,
    job_log: String, native_dl_busy: bool, native_dl_attempted: bool, native_dl_status: String, native_dl_progress: f32, native_dl_cancel: Option<Arc<AtomicBool>>,
    srt_busy: bool, srt_progress: f32, srt_status: String, srt_log: String, srt_summary: Option<core::SrtBatchSummary>, srt_error: Option<String>, srt_cancel: Option<Arc<AtomicBool>>, srt_rx: Option<Receiver<JobUpdate>>,
}

fn font_setup(ctx: &egui::Context) {
    let mut defs = FontDefinitions::default();
    for path in ["C:\\Windows\\Fonts\\msyh.ttc", "C:\\Windows\\Fonts\\msyh.ttf", "C:\\Windows\\Fonts\\simhei.ttf"] {
        if let Ok(bytes) = std::fs::read(path) {
            defs.font_data.insert("cjk".into(), Arc::new(FontData::from_owned(bytes)));
            defs.families.entry(FontFamily::Proportional).or_default().insert(0, "cjk".into());
            defs.families.entry(FontFamily::Monospace).or_default().push("cjk".into());
            break;
        }
    }
    ctx.set_fonts(defs);
    ctx.all_styles_mut(|s| {
        s.spacing.item_spacing = Vec2::new(10.0, 10.0);
        s.spacing.button_padding = Vec2::new(14.0, 8.0);
        s.spacing.interact_size = Vec2::new(44.0, 34.0);
        s.visuals = egui::Visuals::light();
        s.visuals.panel_fill = BG;
        s.visuals.window_fill = CARD;
        s.visuals.extreme_bg_color = Color32::from_rgb(243, 244, 248);
        s.visuals.widgets.inactive.bg_fill = Color32::from_rgb(244, 245, 248);
        s.visuals.widgets.inactive.weak_bg_fill = Color32::from_rgb(244, 245, 248);
        s.visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, BORDER);
        s.visuals.widgets.hovered.bg_stroke = Stroke::new(1.0, Color32::from_rgb(170, 195, 225));
        s.visuals.widgets.active.bg_stroke = Stroke::new(1.0, ACCENT);
        s.visuals.selection.bg_fill = ACCENT_SOFT;
        s.visuals.selection.stroke = Stroke::new(1.0, ACCENT);
        s.visuals.override_text_color = Some(TEXT);
    });
}
fn card_frame() -> egui::Frame { egui::Frame::new().fill(CARD).corner_radius(14).inner_margin(18).stroke(Stroke::new(1.0, BORDER)) }
fn title(t: &str) -> RichText { RichText::new(t).size(25.0).strong().color(TEXT) }
fn label(t: &str) -> RichText { RichText::new(t).size(13.0).color(SUB) }
fn primary(t: &str) -> egui::Button<'static> { egui::Button::new(RichText::new(t.to_string()).size(14.0).strong().color(Color32::WHITE)).fill(ACCENT).stroke(Stroke::NONE).corner_radius(8).min_size(Vec2::new(126.0, 38.0)) }
fn secondary(t: &str) -> egui::Button<'static> { egui::Button::new(RichText::new(t.to_string()).size(13.0).color(TEXT)).fill(CARD).stroke(Stroke::new(1.0, BORDER)).corner_radius(8).min_size(Vec2::new(72.0, 34.0)) }

impl Studio {
    fn new(cc: &eframe::CreationContext<'_>) -> Self {
        font_setup(&cc.egui_ctx);
        let draft = Config::load();
        let api_key = config::load_key();
        let (tx, rx) = mpsc::channel();
        Self { draft, api_key, input: None, reuse: true, page: Page::Studio, running: false, progress: 0.0, status: String::new(), error: None,
            result: None, cancel: Arc::new(AtomicBool::new(false)), child_pid: Arc::new(Mutex::new(None)), tx, rx, job_rx: None, ctx: Some(cc.egui_ctx.clone()),
            update_checking: false, update_note: String::new(), offer: None, show_update: false, update_busy: false, update_progress: 0.0,
            update_status: String::new(), update_cancel: None, auto_checked: false, show_deps: false, deps_manifest: None, deps_busy: false,
            deps_loading: false, deps_status: String::new(), deps_progress: 0.0, deps_cancel: None, saved_note: String::new(), job_log: String::new(),
            native_dl_busy: false, native_dl_attempted: false, native_dl_status: String::new(), native_dl_progress: 0.0, native_dl_cancel: None,
            srt_busy: false, srt_progress: 0.0, srt_status: String::new(), srt_log: String::new(), srt_summary: None, srt_error: None, srt_cancel: None, srt_rx: None }
    }
    fn model_alias(&self) -> String { if self.using_native() && self.draft.native_model_alias() != "large-v3-turbo" { self.draft.native_model_alias().to_string() } else { self.draft.whisper_model.clone() } }
    fn selected_model(&self) -> Option<CatalogModel> { updater::catalog().into_iter().find(|m| m.alias() == self.draft.whisper_model) }
    fn using_superwhisper(&self) -> bool { matches!(self.draft.recognition_engine.as_str(), "superwhisper" | "superwhisper-native") }
    fn using_native(&self) -> bool { self.draft.recognition_engine == "superwhisper-native" }
    fn recognition_ready(&self) -> bool { if self.using_native() { self.draft.superwhisper_native_ready() } else if self.using_superwhisper() { self.draft.superwhisper_ready() } else { self.draft.engine_ready() && self.draft.model_ready() } }
    fn needs_deps(&self) -> bool { if self.using_native() { !self.draft.engine_ready() || (self.draft.native_model_alias() != "large-v3-turbo" && !self.draft.native_model_ready()) } else if self.using_superwhisper() { false } else { !self.draft.engine_ready() || !self.draft.model_ready() } }
    fn save_config(&mut self) {
        self.draft.language = self.selected_model().map(|m| if m.supports_japanese { "ja".into() } else { "en".into() }).unwrap_or_else(|| "ja".into());
        if let Err(e) = self.draft.save() { self.error = Some(e); }
        if let Err(e) = config::save_key(&self.api_key) { self.error = Some(e); }
    }
    fn schedule_repaint(&self, ctx: &egui::Context) { ctx.request_repaint_after(Duration::from_millis(120)); }
    fn start_check(&mut self, manual: bool) {
        if self.update_checking || self.update_busy { return; }
        self.update_checking = true; if manual { self.update_note = "正在检查…".into(); }
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || { let r = updater::check_update().map(|v| v.as_ref().and_then(updater::update_offer_from)); let _ = tx.send(Bg::UpdateCheck(r)); ctx.request_repaint(); });
    }
    fn start_update(&mut self) {
        let Some(offer) = self.offer.clone() else { return; };
        if self.update_busy { return; }
        self.update_busy = true; self.update_progress = 0.0; self.update_status = "正在连接…".into();
        let cancel = Arc::new(AtomicBool::new(false)); self.update_cancel = Some(cancel.clone());
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let r = updater::download_update(&offer, &cancel, |done, total, msg| { let _ = tx.send(Bg::UpdateProgress(done, total, msg)); ctx.request_repaint(); });
            let _ = tx.send(Bg::UpdateReady(r)); ctx.request_repaint();
        });
    }
    fn load_deps(&mut self) {
        if self.deps_loading { return; }
        self.deps_loading = true; self.deps_status = "正在读取组件清单…".into(); self.show_deps = true;
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || { let r = updater::dependencies_manifest(); let _ = tx.send(Bg::DepsLoaded(r)); ctx.request_repaint(); });
    }
    fn start_deps(&mut self) {
        if self.deps_busy { return; }
        let Some(manifest) = self.deps_manifest.clone() else { return; };
        self.deps_busy = true; self.deps_progress = 0.0; self.deps_status = "准备下载…".into();
        let cancel = Arc::new(AtomicBool::new(false)); self.deps_cancel = Some(cancel.clone());
        let cfg = self.draft.clone(); let alias = self.model_alias(); let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let r = updater::install_dependencies(&cfg, &alias, &manifest, &cancel, |msg, p| { let _ = tx.send(Bg::DepsProgress(msg, p)); ctx.request_repaint(); });
            let _ = tx.send(Bg::DepsDone(r)); ctx.request_repaint();
        });
    }
    fn start_native_runtime_download(&mut self) {
        if self.native_dl_busy || self.draft.native_runtime_assets_ready() { return; }
        let dest = self.draft.native_runtime_dir();
        if let Err(e) = std::fs::create_dir_all(&dest) { self.native_dl_status = format!("无法创建原生运行时目录 {}：{e}", dest.display()); return; }
        self.native_dl_busy = true; self.native_dl_attempted = true; self.native_dl_progress = 0.0; self.native_dl_status = "正在获取原生运行时（runner、Silero、FRCRN 权重）…".into();
        let cancel = Arc::new(AtomicBool::new(false)); self.native_dl_cancel = Some(cancel.clone());
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let r = updater::install_native_runtime(&dest, &cancel, |msg, p| { let _ = tx.send(Bg::NativeProgress(msg, p)); ctx.request_repaint(); });
            let _ = tx.send(Bg::NativeDone(r)); ctx.request_repaint();
        });
    }
    fn pick_video(&self) {
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let script = "Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.OpenFileDialog; $d.Filter='视频或字幕|*.mp4;*.mkv;*.mov;*.avi;*.wmv;*.ts;*.m2ts;*.webm;*.srt|所有文件|*.*'; if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); [Console]::Out.Write($d.FileName)}";
            let out = std::process::Command::new("powershell.exe").args(["-NoProfile", "-STA", "-Command", script])
                .creation_flags(0x08000000).stderr(std::process::Stdio::null()).output();
            if let Ok(o) = out { let s = String::from_utf8_lossy(&o.stdout).trim().trim_matches('\u{feff}').to_string(); if !s.is_empty() { let _ = tx.send(Bg::FilePicked(PathBuf::from(s))); } }
            ctx.request_repaint();
        });
    }
    fn pick_superwhisper_dir(&self) {
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let script = "Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description='选择 SuperWhisper 根目录（包含 app、runtime、models）'; if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); [Console]::Out.Write($d.SelectedPath)}";
            let out = std::process::Command::new("powershell.exe").args(["-NoProfile", "-STA", "-Command", script]).creation_flags(0x08000000).stderr(std::process::Stdio::null()).output();
            if let Ok(o) = out { let s = String::from_utf8_lossy(&o.stdout).trim().trim_matches('\u{feff}').to_string(); if !s.is_empty() { let _ = tx.send(Bg::SwDirPicked(PathBuf::from(s))); } }
            ctx.request_repaint();
        });
    }
    fn pick_srt_directory(&self) {
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let script = "Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description='选择包含 SRT 字幕的目录（会递归处理所有子目录）'; if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); [Console]::Out.Write($d.SelectedPath)}";
            let out = std::process::Command::new("powershell.exe").args(["-NoProfile", "-STA", "-Command", script]).creation_flags(0x08000000).stderr(std::process::Stdio::null()).output();
            if let Ok(o) = out { let s = String::from_utf8_lossy(&o.stdout).trim().trim_matches('\u{feff}').to_string(); if !s.is_empty() { let _ = tx.send(Bg::SrtDirPicked(PathBuf::from(s))); } }
            ctx.request_repaint();
        });
    }
    fn start_srt_batch(&mut self) {
        if self.srt_busy { return; }
        if self.running { self.srt_error = Some("主任务仍在运行，请先取消或等待完成。".into()); return; }
        let root = PathBuf::from(self.draft.srt_directory.trim());
        if self.draft.srt_directory.trim().is_empty() || !root.is_dir() { self.srt_error = Some("请选择存在且可读取的 SRT 目录".into()); return; }
        if self.api_key.trim().is_empty() { self.srt_error = Some("请先在设置中配置 DeepSeek API Key".into()); return; }
        self.save_config();
        self.srt_busy = true; self.srt_progress = 0.0; self.srt_status = "准备递归扫描…".into(); self.srt_log.clear(); self.srt_summary = None; self.srt_error = None;
        let cancel = Arc::new(AtomicBool::new(false)); self.srt_cancel = Some(cancel.clone());
        let cfg = self.draft.clone(); let key = self.api_key.trim().to_string();
        let (jtx, jrx) = mpsc::channel::<JobUpdate>(); self.srt_rx = Some(jrx);
        let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        thread::spawn(move || {
            let result = core::run_srt_directory_job(&root, &cfg, &key, &cancel, &jtx);
            let _ = tx.send(Bg::SrtDone(result)); ctx.request_repaint();
        });
    }
    fn start_job(&mut self) {
        if self.running { return; }
        if self.srt_busy { self.error = Some("目录字幕翻译正在运行；请先等待完成或取消。".into()); return; }
        if self.using_native() && !self.draft.native_runtime_assets_ready() {
            self.native_dl_attempted = false;
            self.start_native_runtime_download();
            self.error = Some("正在自动下载并校验原生运行时，完成后请再次开始；若失败请查看设置页提示。".into());
            return;
        }
        let Some(input) = self.input.clone() else { self.error = Some("请选择视频或字幕".into()); return; };
        if self.needs_deps() { self.error = Some("请先安装缺少的识别组件".into()); self.load_deps(); return; }
        if self.api_key.trim().is_empty() { self.error = Some("请先在设置中填写 DeepSeek API Key".into()); return; }
        self.save_config(); if self.error.is_some() { return; }
        self.running = true; self.progress = 0.0; self.error = None; self.result = None; self.status = "准备中".into(); self.job_log.clear();
        self.cancel.store(false, Ordering::Relaxed);
        let cfg = self.draft.clone(); let key = self.api_key.trim().to_string(); let reuse = self.reuse;
        let cancel = self.cancel.clone(); let child_pid = self.child_pid.clone(); let tx = self.tx.clone(); let ctx = self.ctx.clone().unwrap();
        let (jtx, jrx) = mpsc::channel::<JobUpdate>(); self.job_rx = Some(jrx);
        thread::spawn(move || {
            let result = core::run_job(input, cfg, key, reuse, cancel, child_pid, jtx);
            let _ = tx.send(Bg::JobDone(result)); ctx.request_repaint();
        });
    }
    fn cancel_job(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
        if let Some(pid) = *self.child_pid.lock().unwrap() { let _ = std::process::Command::new("taskkill.exe").args(["/PID", &pid.to_string(), "/T", "/F"]).creation_flags(0x08000000).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).status(); }
        self.status = "正在取消…".into();
    }
    fn handle_bg(&mut self, ctx: &egui::Context) {
        let updates: Vec<JobUpdate> = self.job_rx.as_ref().map(|rx| rx.try_iter().collect()).unwrap_or_default();
        for JobUpdate { kind, message, progress } in updates {
            if kind == "stage" { self.status = message; self.progress = progress; } else if kind == "log" { self.push_job_log(&message); }
        }
        let srt_updates: Vec<JobUpdate> = self.srt_rx.as_ref().map(|rx| rx.try_iter().collect()).unwrap_or_default();
        for JobUpdate { kind, message, progress } in srt_updates {
            if kind == "stage" { self.srt_status = message; self.srt_progress = progress; }
            else if kind == "log" { self.push_srt_log(&message); }
        }
        while let Ok(msg) = self.rx.try_recv() {
            match msg {
                Bg::FilePicked(p) => {
                    // A new input starts a fresh visible job state. Keeping the previous
                    // file's log here made it look as if the selection had not switched.
                    self.input = Some(p); self.error = None; self.result = None;
                    self.job_log.clear(); self.status.clear(); self.progress = 0.0;
                }
                Bg::SwDirPicked(p) => { self.draft.superwhisper_dir = p.to_string_lossy().into(); }
                Bg::SrtDirPicked(p) => { self.draft.srt_directory = p.to_string_lossy().into(); self.srt_error = None; self.srt_summary = None; self.srt_log.clear(); self.srt_progress = 0.0; self.srt_status.clear(); }
                Bg::SrtDone(result) => {
                    self.srt_rx = None; self.srt_busy = false; self.srt_cancel = None;
                    match result {
                        Ok(s) => { self.srt_progress = 1.0; self.srt_status = format!("完成 · 新翻译 {} · 已是中文 {} · 失败 {}", s.translated, s.already_chinese, s.failed); self.srt_summary = Some(s); }
                        Err(e) if e == "已取消" => { self.srt_status = "目录翻译已取消".into(); self.srt_error = Some("已取消；已写完的文件会保留。".into()); }
                        Err(e) => { self.srt_status = "目录翻译失败".into(); self.srt_error = Some(e); }
                    }
                }
                Bg::JobDone(result) => {
                    self.job_rx = None;
                    self.running = false; self.progress = 1.0;
                    match result { Ok(r) => { self.status = format!("完成 · {} 条 · {:.1} 秒", r.cues, r.seconds); self.push_job_log(&format!("任务完成：{} 条字幕，用时 {:.1} 秒。", r.cues, r.seconds)); self.result = Some(r); },
                        Err(e) if e == "已取消" => { self.status = "已取消".into(); self.progress = 0.0; self.push_job_log("任务已取消。"); },
                        Err(e) => { self.push_job_log(&format!("任务失败：{e}")); self.error = Some(e); self.status = String::new(); self.progress = 0.0; } }
                }
                Bg::UpdateCheck(r) => {
                    self.update_checking = false;
                    match r { Ok(Some(o)) => { self.offer = Some(o); self.update_note = "发现新版本".into(); self.show_update = true; },
                        Ok(None) => { self.update_note = "已是最新".into(); }, Err(e) => { self.update_note = if self.show_update { format!("检查失败：{e}") } else { "检查失败".into() }; } }
                }
                Bg::UpdateProgress(done, total, msg) => { self.update_progress = if total > 0 { done as f32 / total as f32 } else { 0.0 }; self.update_status = format!("{msg}  {} / {}", updater::human_size(done), updater::human_size(total)); }
                Bg::UpdateReady(r) => {
                    self.update_busy = false;
                    match r { Ok(path) => match updater::launch_updater(&std::env::current_exe().unwrap_or_default(), &path) {
                            Ok(_) => { ctx.send_viewport_cmd(egui::ViewportCommand::Close); },
                            Err(e) => self.update_status = format!("无法启动更新：{e}"), },
                        Err(e) => self.update_status = e }
                }
                Bg::DepsLoaded(r) => {
                    self.deps_loading = false;
                    match r { Ok(v) => { self.deps_manifest = Some(v); self.deps_status = String::new(); }, Err(e) => self.deps_status = format!("读取失败：{e}") }
                }
                Bg::DepsProgress(msg, p) => { self.deps_status = msg; self.deps_progress = p; }
                Bg::DepsDone(r) => {
                    self.deps_busy = false;
                    match r { Ok(()) => { self.deps_progress = 1.0; self.deps_status = "安装完成".into(); self.deps_manifest = None; self.show_deps = false; self.draft = Config { engine_dir: self.draft.engine_dir.clone(), models_dir: self.draft.models_dir.clone(), ..self.draft.clone() }; self.save_config(); },
                        Err(e) if e == "已取消" => self.deps_status = "已取消".into(), Err(e) => self.deps_status = format!("安装失败：{e}") }
                }
                Bg::NativeProgress(msg, p) => { self.native_dl_progress = p.clamp(0.0, 1.0); self.native_dl_status = msg; }
                Bg::NativeDone(r) => {
                    self.native_dl_busy = false; self.native_dl_cancel = None;
                    match r {
                        Ok(()) => { self.native_dl_progress = 1.0; self.native_dl_status = if self.draft.superwhisper_native_ready() { "原生运行时、权重与参考原生库已就绪".into() } else { "原生运行时与 FRCRN 权重已下载校验；仍需设置中的 SuperWhisper 参考目录提供 CUDA 原生库和 large-v3-turbo 权重".into() }; }
                        Err(e) if e == "已取消" => self.native_dl_status = "原生运行时下载已取消".into(),
                        Err(e) => self.native_dl_status = format!("原生运行时自动下载失败：{e}"),
                    }
                }
            }
        }
    }
    fn push_job_log(&mut self, message: &str) {
        let message = message.trim();
        if message.is_empty() { return; }
        if !self.job_log.is_empty() { self.job_log.push('\n'); }
        self.job_log.push_str(message);
        self.job_log.push_str("\n\n");
        // Keep the live view bounded; translations for a very long video can be
        // large. The exported subtitle files always contain the complete result.
        const MAX: usize = 160_000;
        if self.job_log.len() > MAX {
            let mut cut = self.job_log.len() - MAX;
            while cut < self.job_log.len() && !self.job_log.is_char_boundary(cut) { cut += 1; }
            self.job_log.drain(..cut);
        }
    }
    fn push_srt_log(&mut self, message: &str) {
        let message = message.trim(); if message.is_empty() { return; }
        if !self.srt_log.is_empty() { self.srt_log.push('\n'); }
        self.srt_log.push_str(message); self.srt_log.push_str("\n\n");
        const MAX: usize = 140_000;
        if self.srt_log.len() > MAX {
            let mut cut = self.srt_log.len() - MAX; while cut < self.srt_log.len() && !self.srt_log.is_char_boundary(cut) { cut += 1; }
            self.srt_log.drain(..cut);
        }
    }
    fn sidebar(&mut self, root: &mut egui::Ui) {
        egui::Panel::left("sidebar").exact_size(168.0).frame(egui::Frame::new().fill(Color32::from_rgb(251, 251, 253)).inner_margin(egui::Margin::symmetric(14, 18))).show(root, |ui| {
            ui.horizontal(|ui| {
                egui::Frame::new().fill(ACCENT).corner_radius(10).inner_margin(egui::Margin::symmetric(10, 6)).show(ui, |ui| { ui.label(RichText::new("译").size(18.0).strong().color(Color32::WHITE)); });
            ui.vertical(|ui| { ui.label(RichText::new("JpAi").size(17.0).strong()); ui.label(RichText::new("字幕工坊").size(11.0).color(SUB)); });
            });
            ui.add_space(26.0);
            for (page, text) in [(Page::Studio, "生成字幕"), (Page::SrtBatch, "目录翻译"), (Page::Settings, "设置")] {
                let selected = self.page == page;
                let b = egui::Button::new(RichText::new(text).size(14.0).color(if selected { ACCENT } else { SUB })).fill(if selected { ACCENT_SOFT } else { Color32::TRANSPARENT }).stroke(Stroke::NONE).corner_radius(8).min_size(Vec2::new(140.0, 36.0));
                if ui.add(b).clicked() { self.page = page; self.saved_note.clear(); }
            }
            ui.with_layout(egui::Layout::bottom_up(egui::Align::LEFT), |ui| {
                ui.add_space(2.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new(format!("v{VERSION}")).size(11.0).color(SUB));
                    if ui.add(egui::Button::new(RichText::new("检查更新").size(11.0).color(ACCENT)).fill(Color32::TRANSPARENT).stroke(Stroke::NONE)).clicked() { self.start_check(true); }
                });
                ui.label(RichText::new(&self.update_note).size(11.0).color(ACCENT));
                ui.add_space(8.0);
                let (ready, text) = if self.recognition_ready() { (GREEN, if self.using_native() { "原生实验引擎已就绪" } else if self.using_superwhisper() { "SuperWhisper 已就绪" } else { "识别环境已就绪" }) } else { (AMBER, "识别环境未就绪") };
                ui.label(RichText::new(format!("●  {text}")).size(11.0).color(ready));
                ui.add_space(4.0);
                ui.label(RichText::new("15 个模型可选").size(11.0).color(SUB));
                if let Some(o) = &self.offer {
                    if ui.add(egui::Button::new(RichText::new(format!("更新 v{}", o.version)).size(12.0).color(GREEN)).fill(GREEN_SOFT).stroke(Stroke::NONE).corner_radius(7)).clicked() { self.show_update = true; }
                }
            });
        });
    }
    /// All 15 models stay visible as chips; there is no hidden dropdown or
    /// "installed models only" filter. Selecting a missing model is allowed and
    /// the install dialog then downloads that exact model from OSS.
    fn model_selector(&mut self, ui: &mut egui::Ui) {
        let models = updater::catalog();
        let mut chosen: Option<CatalogModel> = None;
        for (heading, japanese) in [("日语 / 多语言", true), ("仅英文", false)] {
            if self.using_native() && !japanese { continue; }
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(heading).size(11.0).color(SUB));
                for m in models.iter().filter(|m| m.supports_japanese == japanese) {
                    let alias = m.alias();
                    let active = if self.using_native() { self.draft.native_model_alias() == alias } else { self.draft.whisper_model == alias };
                    let button = egui::Button::new(RichText::new(&alias).size(12.0).color(if active { ACCENT } else { SUB }))
                        .fill(if active { ACCENT_SOFT } else { Color32::from_rgb(246, 247, 250) })
                        .stroke(if active { Stroke::new(1.0, ACCENT) } else { Stroke::NONE })
                        .corner_radius(7).min_size(Vec2::new(44.0, 26.0));
            let hover = if self.running { "正在执行任务；完成后才能切换识别模型".to_string() } else if self.using_native() { format!("{}  ·  {}  ·  原生引擎使用多语言 CTranslate2 模型", m.id, updater::human_size(m.total_size)) } else if self.using_superwhisper() { "当前由 SuperWhisper 外部引擎识别；内置模型仅切回内置引擎时生效".to_string() } else { format!("{}  ·  {}", m.id, updater::human_size(m.total_size)) };
            if ui.add_enabled(!self.running && (!self.using_superwhisper() || self.using_native()), button).on_hover_text(hover).clicked() {
                        chosen = Some(m.clone());
                    }
                }
            });
            ui.add_space(2.0);
        }
        if let Some(m) = chosen {
            if self.using_native() { self.draft.native_model = m.alias(); }
            else { self.draft.whisper_model = m.alias(); }
            self.draft.language = if m.supports_japanese { "ja".into() } else { "en".into() };
            self.save_config();
        }
    }
    fn studio_page(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.vertical(|ui| { ui.label(title("生成字幕")); ui.label(RichText::new("本机语音识别  ·  DeepSeek 中文翻译  ·  离线字幕导出").size(12.0).color(SUB)); });
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                let key_ok = !self.api_key.trim().is_empty();
                ui.label(RichText::new(if key_ok { "● DeepSeek 已配置" } else { "● DeepSeek 未配置" }).size(11.0).color(if key_ok { GREEN } else { RED }));
                ui.add_space(6.0);
                ui.label(RichText::new(if self.recognition_ready() { if self.using_native() { "● 原生实验引擎已就绪" } else if self.using_superwhisper() { "● SuperWhisper 已就绪" } else { "● Whisper 已就绪" } } else { if self.using_native() { "● 原生实验引擎未就绪" } else if self.using_superwhisper() { "● SuperWhisper 未就绪" } else { "● Whisper 未就绪" } }).size(11.0).color(if self.recognition_ready() { GREEN } else { AMBER }));
            });
        });
        ui.add_space(12.0);
        if self.needs_deps() {
            let (missing_engine, missing_model) = (!self.draft.engine_ready(), !self.draft.model_ready());
            let msg = match (missing_engine, missing_model) { (true, true) => "缺少 Whisper 和识别模型", (true, false) => "缺少 Whisper", _ => "缺少识别模型" };
            egui::Frame::new().fill(AMBER_SOFT).corner_radius(10).inner_margin(egui::Margin::symmetric(14, 10)).show(ui, |ui| {
                ui.horizontal(|ui| { ui.label(RichText::new(msg).color(AMBER).size(13.0).strong()); ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| { if ui.add(primary("安装")).clicked() { self.load_deps(); } }); });
            });
            ui.add_space(4.0);
        }
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| { ui.label(RichText::new("01").size(11.0).strong().color(ACCENT)); ui.label(RichText::new("选择视频").size(15.0).strong()); });
            ui.add_space(2.0);
            if let Some(p) = &self.input {
                ui.horizontal(|ui| {
                    ui.vertical(|ui| { ui.label(RichText::new(p.file_name().unwrap_or_default().to_string_lossy()).size(15.0).strong()); ui.label(RichText::new(p.to_string_lossy()).size(11.0).color(SUB)); });
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        let change = ui.add_enabled(!self.running, secondary("更换"));
                        if !self.running && change.clicked() { self.pick_video(); }
                        if self.running { change.on_disabled_hover_text("当前任务仍在运行；请先取消或等待完成，再更换输入文件"); }
                    });
                });
                let p = self.input.as_ref().unwrap();
                if p.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) {
                    ui.label(RichText::new("使用所选字幕文件").size(12.0).color(GREEN));
                } else if let Some(side) = sidecar(p) {
                    ui.label(RichText::new(format!("已找到 {}", side.file_name().unwrap_or_default().to_string_lossy())).size(12.0).color(GREEN));
                    ui.checkbox(&mut self.reuse, RichText::new("复用已有字幕").size(12.0));
                }
            } else {
                ui.horizontal(|ui| {
                    ui.vertical(|ui| { ui.label(RichText::new("选择日语视频或字幕").size(14.0).color(SUB)); ui.label(RichText::new("MP4 · MKV · MOV · TS · SRT").size(10.0).color(SUB)); });
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| { if ui.add(primary("浏览")).clicked() { self.pick_video(); } });
                });
            }
        });
        ui.add_space(10.0);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| { ui.label(RichText::new("02").size(11.0).strong().color(ACCENT)); ui.label(RichText::new("输出与识别").size(15.0).strong()); });
            ui.add_space(2.0);
            ui.label(label("输出格式"));
            ui.horizontal(|ui| {
                for (v, t) in [("zh", "中文"), ("bilingual", "双语"), ("both", "两者")] {
                    if ui.selectable_value(&mut self.draft.format, v.to_string(), t).changed() { self.save_config(); }
                }
            });
            ui.add_space(6.0);
            ui.label(label("识别模型"));
            self.model_selector(ui);
            if self.using_superwhisper() {
                    ui.label(RichText::new(if self.using_native() { "当前识别引擎：SuperWhisper 原生实验版 · 不启动 Python · 字幕分段/置信度尚未等价，建议先保留默认内置引擎" } else { "当前识别引擎：SuperWhisper（上方内置模型与速度仅切回内置引擎时生效）" }).size(11.0).color(ACCENT));
            } else if let Some(m) = self.selected_model() {
                let status = if self.draft.model_ready() { RichText::new("已安装").color(GREEN) } else { RichText::new("尚未下载，点击“安装”获取").color(AMBER) };
                ui.horizontal(|ui| { ui.label(RichText::new(format!("{}  ·  {}  ·  {}", m.id, if m.supports_japanese { "多语言" } else { "仅英文" }, updater::human_size(m.total_size))).size(11.0).color(SUB)); ui.label(status.size(11.0)); });
                if !m.supports_japanese { ui.label(RichText::new("仅英文模型，只适合英语视频；日语视频请选择上方“日语 / 多语言”中的模型（如 large-v3）。").size(11.0).color(AMBER)); }
            }
        });
        ui.add_space(12.0);
        if self.running {
            ui.add(egui::ProgressBar::new(self.progress.clamp(0.0, 1.0)).desired_width(ui.available_width()).fill(ACCENT).text(format!("{}   {}%", self.status, (self.progress * 100.0) as u32)));
            ui.add_space(4.0);
            if ui.add(secondary("取消")).clicked() { self.cancel_job(); }
        } else if ui.add(primary(if self.result.is_some() { "重新生成字幕" } else { "开始生成字幕" })).clicked() { self.start_job(); }
        if let Some(err) = &self.error { ui.add_space(6.0); ui.label(RichText::new(err).size(13.0).color(RED)); }
        if !self.job_log.is_empty() {
            ui.add_space(12.0);
            card_frame().show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.horizontal(|ui| {
                    ui.label(RichText::new("AI 输出日志").size(15.0).strong());
                    if self.running { ui.spinner(); ui.label(RichText::new("实时输出 · 仅在本机显示").size(11.0).color(ACCENT)); }
                    else { ui.label(RichText::new(format!("本次日志 · {} 字符", self.job_log.chars().count())).size(11.0).color(SUB)); }
                });
                egui::ScrollArea::vertical().id_salt("job-output-log").max_height(300.0).auto_shrink([false, false]).stick_to_bottom(self.running).show(ui, |ui| {
                    ui.set_width(ui.available_width());
                    ui.add(egui::Label::new(RichText::new(&self.job_log).size(12.0).color(TEXT)).wrap());
                });
            });
        }
        if let Some(r) = &self.result {
            ui.add_space(10.0);
            egui::Frame::new().fill(if r.warning.is_some() { AMBER_SOFT } else { GREEN_SOFT }).corner_radius(12).inner_margin(14).show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.horizontal(|ui| {
                    ui.label(RichText::new(format!("已生成 {} 条 · {:.1}s", r.cues, r.seconds)).size(13.0).color(GREEN).strong());
                    if r.cache_hits > 0 { ui.label(RichText::new(format!("缓存 {}", r.cache_hits)).size(12.0).color(SUB)); }
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        for o in r.outputs.iter().rev() { if ui.add(secondary(&o.label)).clicked() { reveal(&o.path); } }
                    });
                });
                if let Some(warning) = &r.warning { ui.add_space(4.0); ui.label(RichText::new(format!("⚠ {warning}")).size(12.0).color(AMBER)); }
            });
        }
        if self.page == Page::Studio && self.auto_checked == false { self.auto_checked = true; if self.draft.auto_check_updates { self.start_check(false); } }
    }
    fn srt_batch_page(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.vertical(|ui| { ui.label(title("字幕目录翻译")); ui.label(RichText::new("递归扫描 SRT  ·  自动识别语言  ·  保留时间轴写回原目录").size(12.0).color(SUB)); });
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                let ok = !self.api_key.trim().is_empty();
                ui.label(RichText::new(if ok { "● DeepSeek 已配置" } else { "● DeepSeek 未配置" }).size(11.0).color(if ok { GREEN } else { RED }));
            });
        });
        ui.add_space(12.0);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(RichText::new("给定目录（包含全部子目录）").size(14.0).strong());
            ui.horizontal(|ui| {
                ui.add_enabled(!self.srt_busy, egui::TextEdit::singleline(&mut self.draft.srt_directory).desired_width(500.0).hint_text("选择存放 SRT 字幕的文件夹，例如 D:\\Subtitles"));
                if ui.add_enabled(!self.srt_busy, secondary("浏览目录")).clicked() { self.pick_srt_directory(); }
            });
            ui.label(RichText::new("会递归查找所有 .srt：已是中文的文件跳过；其他语言交给上方 DeepSeek 配置翻译为简体中文，并在原文件旁写入同名 .zh.srt，保留原字幕的时间轴且不修改源文件。已是 .zh / .zh-ja 等中文输出的文件跳过，避免重复翻译。").size(11.0).color(SUB));
            ui.add_space(5.0);
            if self.srt_busy {
                ui.add(egui::ProgressBar::new(self.srt_progress.clamp(0.0, 1.0)).fill(ACCENT).text(format!("{}   {}%", self.srt_status, (self.srt_progress * 100.0) as u32)));
                if ui.add(secondary("取消")).clicked() { if let Some(c) = &self.srt_cancel { c.store(true, Ordering::Relaxed); } }
            } else {
                ui.horizontal(|ui| {
                    if ui.add(primary("开始扫描并翻译")).clicked() { self.start_srt_batch(); }
                    ui.label(RichText::new("每个文件使用现有 DeepSeek 模型、上下文、术语表、质量模式与缓存；单文件失败不会中断其他文件。").size(11.0).color(SUB));
                });
            }
            if let Some(e) = &self.srt_error { ui.add_space(5.0); ui.label(RichText::new(e).size(13.0).color(RED)); }
        });
        if let Some(s) = &self.srt_summary {
            ui.add_space(10.0);
            egui::Frame::new().fill(if s.failed > 0 { AMBER_SOFT } else { GREEN_SOFT }).corner_radius(12).inner_margin(14).show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.label(RichText::new(format!("扫描 {} 个 SRT · 新翻译 {} · 已是中文 {} · 跳过中文输出 {} · 失败 {}", s.found, s.translated, s.already_chinese, s.generated_skipped, s.failed)).size(13.0).color(if s.failed > 0 { AMBER } else { GREEN }).strong());
                if !s.outputs.is_empty() {
                    ui.add_space(3.0);
                    ui.label(RichText::new(format!("已写回原目录 {} 份中文字幕：", s.outputs.len())).size(12.0).color(SUB));
                    for p in s.outputs.iter().take(6) { ui.label(RichText::new(p.display().to_string()).size(11.0).color(SUB)); }
                    if s.outputs.len() > 6 { ui.label(RichText::new(format!("… 另有 {} 份，详见下方日志", s.outputs.len() - 6)).size(11.0).color(SUB)); }
                }
                for f in s.failures.iter().take(4) { ui.label(RichText::new(format!("失败：{f}")).size(11.0).color(RED)); }
            });
        }
        if !self.srt_log.is_empty() || self.srt_busy {
            ui.add_space(10.0);
            card_frame().show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.horizontal(|ui| { ui.label(RichText::new("目录翻译日志").size(15.0).strong()); if self.srt_busy { ui.spinner(); ui.label(RichText::new(&self.srt_status).size(11.0).color(ACCENT)); } });
                egui::ScrollArea::vertical().id_salt("srt-batch-log").max_height(290.0).auto_shrink([false, false]).stick_to_bottom(self.srt_busy).show(ui, |ui| {
                    ui.add(egui::Label::new(RichText::new(&self.srt_log).size(12.0)).wrap());
                });
            });
        }
    }
    fn settings_page(&mut self, ui: &mut egui::Ui) {
        ui.label(title("设置"));
        ui.add_space(6.0);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(RichText::new("DeepSeek").size(15.0).strong());
            egui::Grid::new("api-grid").num_columns(2).spacing([18.0, 10.0]).show(ui, |ui| {
                ui.label(label("API Key")); ui.add(egui::TextEdit::singleline(&mut self.api_key).password(true).hint_text("sk-…").desired_width(430.0)); ui.end_row();
                ui.label(label("模型")); ui.add(egui::TextEdit::singleline(&mut self.draft.model).desired_width(430.0)); ui.end_row();
                ui.label(label("接口")); ui.add(egui::TextEdit::singleline(&mut self.draft.endpoint).desired_width(430.0)); ui.end_row();
                ui.label(label("每批条数")); ui.add(egui::DragValue::new(&mut self.draft.chunk_size).range(1..=24)); ui.end_row();
                ui.label(label("翻译质量")); egui::ComboBox::from_id_salt("quality").selected_text(if self.draft.quality_mode == "precise" { "精细 · 初译 + 审校" } else { "标准 · 上下文 + 术语表" }).show_ui(ui, |ui| {
                    ui.selectable_value(&mut self.draft.quality_mode, "standard".into(), "标准 · 上下文 + 术语表");
                    ui.selectable_value(&mut self.draft.quality_mode, "precise".into(), "精细 · 初译 + 审校");
                }); ui.end_row();
                ui.label(label("审校模型")); ui.add(egui::TextEdit::singleline(&mut self.draft.review_model).desired_width(430.0)); ui.end_row();
            });
            ui.add_space(4.0);
            ui.label(label("术语表  ·  每行一个：原文=译文"));
            ui.add(egui::TextEdit::multiline(&mut self.draft.glossary).desired_rows(4).desired_width(f32::INFINITY).hint_text("美咲=美咲\nお兄ちゃん=哥哥"));
            ui.label(RichText::new("默认前后各取相邻字幕作上下文，温度 0.05；精细模式只对风险句建议修改，不增加剧情。").size(11.0).color(SUB));
        });
        ui.add_space(10.0);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(RichText::new("Whisper").size(15.0).strong());
            egui::Grid::new("whisper-grid").num_columns(2).spacing([18.0, 10.0]).show(ui, |ui| {
                ui.label(label("识别引擎")); let mut chose_native = false;
                egui::ComboBox::from_id_salt("recognition-engine").selected_text(if self.using_native() { "SuperWhisper 原生实验 · 无 Python" } else if self.using_superwhisper() { "SuperWhisper · 完整增强 + turbo" } else { "内置 · Faster-Whisper-XXL" }).show_ui(ui, |ui| {
                    ui.selectable_value(&mut self.draft.recognition_engine, "builtin".into(), "内置 · Faster-Whisper-XXL");
                    ui.selectable_value(&mut self.draft.recognition_engine, "superwhisper".into(), "SuperWhisper · 完整增强 + turbo");
                    if ui.selectable_value(&mut self.draft.recognition_engine, "superwhisper-native".into(), "SuperWhisper 原生实验 · 无 Python（分段未等价）").clicked() { chose_native = true; }
                }); ui.end_row();
                if chose_native { self.native_dl_attempted = false; self.start_native_runtime_download(); }
                if self.using_superwhisper() {
                    ui.label(label("参考程序目录")); ui.add(egui::TextEdit::singleline(&mut self.draft.superwhisper_dir).desired_width(340.0).hint_text("SuperWhisper 根目录")); ui.end_row();
                    if self.using_native() { ui.label(label("原生运行时目录")); ui.add(egui::TextEdit::singleline(&mut self.draft.native_runtime_dir).desired_width(430.0).hint_text("留空使用 <程序目录>\\native")); ui.end_row(); }
                } else {
                    ui.label(label("设备")); egui::ComboBox::from_id_salt("device").selected_text(if self.draft.device == "cuda" { "CUDA" } else { "CPU" }).show_ui(ui, |ui| { ui.selectable_value(&mut self.draft.device, "cuda".into(), "CUDA"); ui.selectable_value(&mut self.draft.device, "cpu".into(), "CPU"); }); ui.end_row();
                    ui.label(label("识别速度")); egui::ComboBox::from_id_salt("recognition-mode").selected_text(if self.draft.recognition_mode == "quality" { "稳定优先" } else { "高速（批处理）" }).show_ui(ui, |ui| {
                        ui.selectable_value(&mut self.draft.recognition_mode, "fast".into(), "高速（批处理）");
                        ui.selectable_value(&mut self.draft.recognition_mode, "quality".into(), "稳定优先");
                    }); ui.end_row();
                    ui.label(label("引擎目录")); ui.add(egui::TextEdit::singleline(&mut self.draft.engine_dir).desired_width(430.0)); ui.end_row();
                    ui.label(label("模型目录")); ui.add(egui::TextEdit::singleline(&mut self.draft.models_dir).desired_width(430.0)); ui.end_row();
                }
            });
            if self.using_superwhisper() {
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    ui.label(RichText::new(if self.using_native() { if self.draft.superwhisper_native_ready() { "● 原生 runner、Silero helper、FRCRN 模型与参考 CUDA 原生库已就绪（不检查/不启动 Python）" } else { "● 未找到原生 runner 或参考原生库/权重；请检查原生运行时目录与参考程序目录" } } else if self.draft.superwhisper_ready() { "● 已检测到 SuperWhisper 便携 Python、CUDA、ClearVoice 与 large-v3-turbo" } else { "● 未找到完整 SuperWhisper 目录，请选择包含 app、runtime、models、checkpoints 的根目录" }).size(12.0).color(if self.recognition_ready() { GREEN } else { RED }));
                    if !self.running { if ui.add(secondary("浏览目录")).clicked() { self.pick_superwhisper_dir(); } }
                });
                if self.using_native() {
                    if self.native_dl_busy {
                        ui.add(egui::ProgressBar::new(self.native_dl_progress).fill(ACCENT));
                        ui.label(RichText::new(&self.native_dl_status).size(11.0).color(ACCENT));
                        if ui.add(secondary("取消下载")).clicked() { if let Some(c) = &self.native_dl_cancel { c.store(true, Ordering::Relaxed); } }
                    } else if !self.draft.native_runtime_assets_ready() {
                        ui.horizontal(|ui| {
                            ui.label(RichText::new("缺少原生运行时或 FRCRN 权重，可自动下载并校验（约 92 MB）").size(11.0).color(AMBER));
                            if ui.add(secondary("立即下载")).clicked() { self.native_dl_attempted = true; self.start_native_runtime_download(); }
                        });
                    }
                    if !self.native_dl_status.is_empty() && !self.native_dl_busy { ui.label(RichText::new(&self.native_dl_status).size(11.0).color(if self.draft.native_runtime_assets_ready() { GREEN } else { RED })); }
                }
                ui.label(RichText::new(if self.using_native() { format!("实验原生后端：Rust 调度 ClearVoice → Silero/VAD → {} CUDA → 切句/过滤 → SRT，不启动 Python。当前分段数量/词对齐未与参考完全等价；翻译仍由 DeepSeek 完成，不启动 Qwen。", self.draft.native_model_alias()) } else { "完整使用参考程序自带组件：ClearVoice 语音增强 → Silero 双阈值 VAD → 漏检回扫 → large-v3-turbo/CUDA float16 逐区识别 → 词间停顿切句 → 幻觉过滤与去重。翻译仍由上方 DeepSeek 完成，不启动 Qwen 翻译服务。".into() }).size(11.0).color(SUB));
                if self.using_native() {
                    ui.add_space(6.0);
                    ui.label(label("原生识别模型"));
                    self.model_selector(ui);
                    ui.label(RichText::new("默认 large-v3-turbo 来自 SuperWhisper 参考目录；也可选上方任何已下载的日语/多语言模型，缺失时会沿用组件安装流程下载。仅英文模型不适用于日语原生流程。各模型准确度、速度和分段结果可能不同。").size(11.0).color(SUB));
                }
            } else {
                ui.add_space(4.0);
                ui.label(label("模型"));
                self.model_selector(ui);
                ui.label(RichText::new("高速模式直接读取视频并批量识别，通常比逐段快约 2–4 倍，准确度可能略降；需要最高准确度可切换“稳定优先”。").size(11.0).color(SUB));
            }
            ui.add_space(2.0);
            ui.horizontal(|ui| {
                if !self.using_superwhisper() { if ui.add(secondary("恢复默认目录")).clicked() { self.draft.engine_dir = config::default_engine_dir().to_string_lossy().into(); self.draft.models_dir = config::default_models_dir().to_string_lossy().into(); } }
                if ui.add(primary("保存")).clicked() { self.save_config(); self.saved_note = if self.error.is_none() { "已保存".into() } else { String::new() }; }
                ui.checkbox(&mut self.draft.auto_check_updates, RichText::new("自动检查更新").size(12.0).color(SUB));
                if !self.saved_note.is_empty() { ui.label(RichText::new(&self.saved_note).size(12.0).color(GREEN)); }
            });
        });
    }
    fn modals(&mut self, ctx: &egui::Context) {
        if self.show_update {
            if let Some(offer) = self.offer.clone() {
                let mut open = true;
                let mut close = false;
                egui::Window::new("软件更新").open(&mut open).resizable(false).collapsible(false).default_width(480.0).anchor(egui::Align2::CENTER_CENTER, Vec2::ZERO).show(ctx, |ui| {
                    ui.label(RichText::new(format!("v{}  →  v{}", VERSION, offer.version)).size(16.0).strong());
                    ui.label(RichText::new(format!("{}", updater::human_size(offer.size))).size(12.0).color(SUB));
                    ui.add_space(4.0);
                    egui::ScrollArea::vertical().max_height(150.0).show(ui, |ui| { ui.label(RichText::new(&offer.notes).size(13.0).color(SUB)); });
                    if self.update_busy { ui.add_space(6.0); ui.add(egui::ProgressBar::new(self.update_progress).fill(ACCENT)); ui.label(RichText::new(&self.update_status).size(11.0).color(SUB)); }
                    else if !self.update_status.is_empty() { ui.label(RichText::new(&self.update_status).size(11.0).color(RED)); }
                    ui.add_space(6.0);
                    ui.horizontal(|ui| {
                        if !self.update_busy && ui.add(primary("下载并更新")).clicked() { self.start_update(); }
                        if self.update_busy && ui.add(secondary("取消")).clicked() { if let Some(c) = &self.update_cancel { c.store(true, Ordering::Relaxed); } }
                        if ui.add(secondary("关闭")).clicked() { close = true; }
                    });
                });
                if !open || close { self.show_update = false; }
            } else { self.show_update = false; }
        }
        if self.show_deps {
            let mut open = true;
            egui::Window::new("安装识别组件").open(&mut open).resizable(false).collapsible(false).default_width(520.0).anchor(egui::Align2::CENTER_CENTER, Vec2::ZERO).show(ctx, |ui| {
                if !self.deps_busy { self.model_selector(ui); ui.add_space(4.0); }
                let alias = self.model_alias();
                let size_note = self.selected_model().map(|m| updater::human_size(m.total_size)).unwrap_or_default();
                ui.label(RichText::new(format!("将安装 {alias}  ·  {size_note}")).size(15.0).strong());
                ui.label(RichText::new(format!("引擎  {}", self.draft.engine_dir)).size(11.0).color(SUB));
                ui.label(RichText::new(format!("模型  {}", self.draft.model_dir().to_string_lossy())).size(11.0).color(SUB));
                ui.add_space(6.0);
                if self.deps_busy { ui.add(egui::ProgressBar::new(self.deps_progress).fill(ACCENT)); ui.label(RichText::new(&self.deps_status).size(11.0).color(SUB)); }
                else if !self.deps_status.is_empty() { ui.label(RichText::new(&self.deps_status).size(12.0).color(if self.deps_status.contains("失败") { RED } else { AMBER })); }
                if !self.deps_busy && self.deps_manifest.is_some() { ui.add_space(6.0); if ui.add(primary("下载并安装")).clicked() { self.start_deps(); } }
                if self.deps_loading { ui.horizontal(|ui| { ui.spinner(); ui.label(RichText::new("正在读取组件清单").size(12.0).color(SUB)); }); }
                if self.deps_busy { if ui.add(secondary("取消")).clicked() { if let Some(c) = &self.deps_cancel { c.store(true, Ordering::Relaxed); } } }
            });
            if !open && !self.deps_busy { self.show_deps = false; }
        }
    }
}

fn sidecar(input: &Path) -> Option<PathBuf> {
    if input.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) { return None; }
    let p = input.parent()?.join(format!("{}.ja.srt", input.file_stem()?.to_string_lossy()));
    if p.is_file() { Some(p) } else { None }
}
fn reveal(path: &Path) {
    let _ = std::process::Command::new("explorer.exe").arg(format!("/select,{}", path.to_string_lossy())).spawn();
}
impl eframe::App for Studio {
    fn ui(&mut self, root: &mut egui::Ui, _frame: &mut eframe::Frame) {
        let ctx = root.ctx().clone();
        self.handle_bg(&ctx);
        if self.using_native() && !self.draft.native_runtime_assets_ready() && !self.native_dl_busy && !self.native_dl_attempted {
            self.start_native_runtime_download();
        }
        self.sidebar(root);
        egui::CentralPanel::default().frame(egui::Frame::new().fill(BG).inner_margin(egui::Margin::symmetric(30, 24))).show(root, |ui| {
            egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
                ui.set_max_width(760.0);
                ui.vertical_centered(|ui| {
                    ui.allocate_ui_with_layout(Vec2::new(720.0, ui.available_height()), egui::Layout::top_down(egui::Align::LEFT), |ui| {
                        match self.page { Page::Studio => self.studio_page(ui), Page::SrtBatch => self.srt_batch_page(ui), Page::Settings => self.settings_page(ui) }
                    });
                });
            });
        });
        self.modals(&ctx);
        if self.running || self.srt_busy || self.deps_busy || self.update_busy || self.update_checking || self.deps_loading || self.native_dl_busy { self.schedule_repaint(&ctx); }
    }
}

fn main() -> eframe::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if let Some(pos) = args.iter().position(|a| a == "--selftest") {
        let cfg = Config::load();
        let out = args.get(pos + 1).cloned().unwrap_or_else(|| "jpai-rust-selftest.json".into());
        let v = serde_json::json!({"version":VERSION,"engine_dir":cfg.engine_dir,"models_dir":cfg.models_dir,"engine_ready":cfg.engine_ready(),"model":cfg.whisper_model,"model_ready":cfg.model_ready(),"exe":std::env::current_exe().unwrap_or_default(),"config":config::config_path(),"key_set":!config::load_key().is_empty(),"models":updater::catalog().len()});
        let _ = std::fs::write(out, serde_json::to_string_pretty(&v).unwrap_or_default()); return Ok(());
    }
    if let Some(pos) = args.iter().position(|a| a == "--install-deps-test") {
        let log_path = args.get(pos + 1).cloned().unwrap_or_else(|| "jpai-install-log.txt".into());
        let cfg = Config::load();
        let alias = cfg.whisper_model.clone();
        let result = updater::dependencies_manifest().and_then(|manifest| {
            updater::install_dependencies(&cfg, &alias, &manifest, &AtomicBool::new(false), |msg, p| {
                use std::io::Write;
                if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&log_path) {
                    let _ = writeln!(f, "{:3}% {}", (p * 100.0) as u32, msg);
                }
            })
        });
        use std::io::Write;
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&log_path) {
            let _ = writeln!(f, "RESULT {:?}", result);
        }
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    if let Some(pos) = args.iter().position(|a| a == "--extract-test") {
        let input = args.get(pos + 1).cloned().unwrap_or_default();
        let log_path = args.get(pos + 2).cloned().unwrap_or_else(|| "jpai-extract-log.txt".into());
        let cfg = Config::load();
        let work = std::env::var_os("JPAI_EXTRACT_TEST_WORK").map(PathBuf::from).unwrap_or_else(|| config::app_dir().join("extract-test")); let _ = std::fs::create_dir_all(&work);
        let (tx, rx) = mpsc::channel::<JobUpdate>();
        let result = core::extract_audio(&cfg, Path::new(&input), &work, &AtomicBool::new(false), &Mutex::new(None), &tx);
        let mut lines: Vec<String> = rx.try_iter().map(|u| format!("{:.3} {}", u.progress, u.message)).collect();
        lines.push(format!("RESULT {:?}", result));
        let _ = std::fs::write(log_path, lines.join("\n"));
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    if let Some(pos) = args.iter().position(|a| a == "--superwhisper-test") {
        let input = args.get(pos + 1).cloned().unwrap_or_default();
        let log_path = args.get(pos + 2).cloned().unwrap_or_else(|| "jpai-superwhisper-log.txt".into());
        let cfg = Config::load();
        let work = config::app_dir().join("superwhisper-test"); let _ = std::fs::create_dir_all(&work);
        let (tx, rx) = mpsc::channel::<JobUpdate>();
        let result = core::transcribe_superwhisper(&cfg, Path::new(&input), &work, &AtomicBool::new(false), &Mutex::new(None), &tx);
        let mut lines: Vec<String> = rx.try_iter().map(|u| format!("{:5.3} [{}] {}", u.progress, u.kind, u.message)).collect();
        lines.push(format!("RESULT {:?}", result));
        let _ = std::fs::write(log_path, lines.join("\n"));
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    if let Some(pos) = args.iter().position(|a| a == "--native-test") {
        let input = args.get(pos + 1).cloned().unwrap_or_default();
        let log_path = args.get(pos + 2).cloned().unwrap_or_else(|| "jpai-native-log.txt".into());
        let cfg = Config::load();
        let work = std::env::var_os("JPAI_NATIVE_TEST_WORK").map(PathBuf::from).unwrap_or_else(|| config::app_dir().join("native-test")); let _ = std::fs::remove_dir_all(&work); let _ = std::fs::create_dir_all(&work);
        let (tx, rx) = mpsc::channel::<JobUpdate>();
        let result = core::transcribe_superwhisper_native(&cfg, Path::new(&input), &work, &AtomicBool::new(false), &Mutex::new(None), &tx);
        let mut lines: Vec<String> = rx.try_iter().map(|u| format!("{:5.3} [{}] {}", u.progress, u.kind, u.message)).collect();
        lines.push(format!("RESULT {:?}", result));
        let _ = std::fs::write(log_path, lines.join("\n"));
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    if let Some(pos) = args.iter().position(|a| a == "--native-provision-test") {
        let dest = PathBuf::from(args.get(pos + 1).cloned().unwrap_or_default());
        let log_path = args.get(pos + 2).cloned().unwrap_or_else(|| "jpai-native-provision.txt".into());
        let lines = std::sync::Mutex::new(Vec::<String>::new());
        let result = updater::install_native_runtime(&dest, &AtomicBool::new(false), |msg, p| { lines.lock().unwrap().push(format!("{p:.3} {msg}")); });
        lines.lock().unwrap().push(format!("RESULT {:?}", result));
        let _ = std::fs::write(log_path, lines.lock().unwrap().join("\n"));
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    if let Some(pos) = args.iter().position(|a| a == "--output-test") {
        let input = args.get(pos + 1).cloned().unwrap_or_default();
        let format = args.get(pos + 2).cloned().unwrap_or_else(|| "zh".into());
        let log_path = args.get(pos + 3).cloned().unwrap_or_else(|| "jpai-output-test.txt".into());
        let mut cfg = Config::load(); cfg.format = format; cfg.model = "mock-model".into(); cfg.quality_mode = "standard".into(); cfg.chunk_size = 4;
        if let Ok(endpoint) = std::env::var("JPAI_TEST_ENDPOINT") { cfg.endpoint = endpoint; }
        let key = std::env::var("JPAI_TEST_KEY").unwrap_or_else(|_| "mock-key".into());
        let work = std::env::var_os("JPAI_OUTPUT_TEST_WORK").map(PathBuf::from).unwrap_or_else(|| config::app_dir().join("output-test"));
        let _ = std::fs::create_dir_all(&work);
        let (tx, rx) = mpsc::channel::<JobUpdate>();
        let result = core::run_job(PathBuf::from(input), cfg, key, true, Arc::new(AtomicBool::new(false)), Arc::new(Mutex::new(None)), tx);
        let lines: Vec<String> = rx.try_iter().map(|u| format!("[{}] {}", u.kind, u.message)).collect();
        let text = format!("{}\nRESULT {:?}", lines.join("\n"), result);
        let _ = std::fs::write(log_path, text);
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    if let Some(pos) = args.iter().position(|a| a == "--srt-dir-test") {
        let root = PathBuf::from(args.get(pos + 1).cloned().unwrap_or_default());
        let log_path = args.get(pos + 2).cloned().unwrap_or_else(|| "jpai-srt-dir-test.txt".into());
        let mut cfg = Config::load(); cfg.model = "mock-model".into(); cfg.quality_mode = "standard".into(); cfg.chunk_size = 4;
        if let Ok(endpoint) = std::env::var("JPAI_TEST_ENDPOINT") { cfg.endpoint = endpoint; }
        let key = std::env::var("JPAI_TEST_KEY").unwrap_or_else(|_| "mock-key".into());
        let (tx, rx) = mpsc::channel::<JobUpdate>();
        let result = core::run_srt_directory_job(&root, &cfg, &key, &AtomicBool::new(false), &tx);
        let mut lines: Vec<String> = rx.try_iter().map(|u| format!("[{}] {}", u.kind, u.message)).collect();
        lines.push(format!("RESULT {:?}", result));
        let _ = std::fs::write(log_path, lines.join("\n"));
        std::process::exit(if result.is_ok() { 0 } else { 1 });
    }
    let options = eframe::NativeOptions { viewport: egui::ViewportBuilder::default().with_inner_size([980.0, 760.0]).with_min_inner_size([860.0, 620.0]).with_title("JpAi 字幕工坊"), ..Default::default() };
    eframe::run_native("JpAi Studio", options, Box::new(|cc| Ok(Box::new(Studio::new(cc)))))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn srt_roundtrip_and_outputs() {
        let src = "1\r\n00:00:01,000 --> 00:00:02,000\r\nこんにちは\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nありがとう\r\n";
        let cues = core::parse_srt(src); assert_eq!(cues.len(), 2);
        let zh = core::render_zh(&cues, &["你好".into(), "谢谢".into()]); assert!(zh.contains("你好")); assert!(!zh.contains("こんにちは"));
        let bi = core::render_bilingual(&cues, &["你好".into(), "谢谢".into()]); assert!(bi.contains("你好\nこんにちは")); assert!(bi.contains("谢谢\nありがとう"));
    }
    #[test]
    fn catalog_has_all_collection_models_and_aliases() {
        let c = updater::catalog(); assert_eq!(c.len(), 15); assert_eq!(c.iter().filter(|m| m.supports_japanese).count(), 7);
        let l = c.iter().find(|m| m.short == "whisper-large-v3").unwrap(); assert_eq!(l.alias(), "large-v3"); assert_eq!(l.folder(), "faster-whisper-large-v3");
        let d = c.iter().find(|m| m.short == "distil-whisper-large-v3").unwrap(); assert_eq!(d.alias(), "distil-large-v3"); assert_eq!(d.folder(), "faster-distil-whisper-large-v3"); assert!(!d.supports_japanese);
    }
    #[test]
    fn version_and_hashes() {
        assert_eq!(config::VERSION, "2.8.0"); assert_eq!(core::sha256(b"abc").len(), 64); assert!(updater::human_size(1073741824).contains("GB"));
    }
}

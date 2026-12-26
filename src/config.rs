use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use windows_sys::Win32::Foundation::{LocalFree, HLOCAL};
use windows_sys::Win32::Security::Cryptography::{CryptProtectData, CryptUnprotectData, CRYPT_INTEGER_BLOB};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const REPO: &str = "locolocoer/translater";
pub const OSS_BASE: &str = "https://fryappstore.oss-cn-beijing.aliyuncs.com/jpai";

pub fn app_dir() -> PathBuf {
    let base = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_else(std::env::temp_dir);
    base.join("JpAiStudio")
}
pub fn config_path() -> PathBuf { app_dir().join("config.json") }
pub fn key_path() -> PathBuf { app_dir().join("key.dpapi") }
pub fn cache_path() -> PathBuf { app_dir().join("cache.json") }
pub fn install_root() -> PathBuf {
    std::env::current_exe().ok().and_then(|p| p.parent().map(Path::to_path_buf)).unwrap_or_else(|| PathBuf::from("."))
}
pub fn dependency_root() -> PathBuf {
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;
    if let Ok(key) = RegKey::predef(HKEY_CURRENT_USER).open_subkey("Software\\JpAiStudio") {
        if let Ok(s) = key.get_value::<String, _>("DependenciesDir") {
            if !s.trim().is_empty() { return PathBuf::from(s); }
        }
    }
    install_root().join("dependencies")
}
/// Defaults live directly inside the application installation folder. Users can
/// override both directories in the app's Settings page.
pub fn default_engine_dir() -> PathBuf { install_root().join("engine") }
pub fn default_models_dir() -> PathBuf { install_root().join("model") }

#[derive(Clone, Serialize, Deserialize, Debug)]
#[serde(default)]
pub struct Config {
    pub model: String,
    pub endpoint: String,
    pub format: String,
    pub chunk_size: usize,
    pub temperature: f32,
    pub whisper_model: String,
    pub language: String,
    pub device: String,
    pub engine_dir: String,
    pub models_dir: String,
    pub auto_check_updates: bool,
    pub quality_mode: String,
    pub review_model: String,
    pub glossary: String,
    pub recognition_mode: String,
    pub recognition_engine: String,
    pub superwhisper_dir: String,
    pub native_runtime_dir: String,
    pub native_model: String,
    pub srt_directory: String,
}
impl Default for Config {
    fn default() -> Self {
        Self {
            model: "deepseek-chat".into(),
            endpoint: "https://api.deepseek.com/v1/chat/completions".into(),
            format: "both".into(), chunk_size: 8, temperature: 0.05,
            whisper_model: "large-v3".into(), language: "ja".into(), device: "cuda".into(),
            engine_dir: default_engine_dir().to_string_lossy().into(),
            models_dir: default_models_dir().to_string_lossy().into(),
            auto_check_updates: true,
            quality_mode: "standard".into(),
            review_model: "deepseek-reasoner".into(),
            glossary: String::new(),
            recognition_mode: "fast".into(),
            recognition_engine: "builtin".into(),
            superwhisper_dir: r"D:\baidudown\AI视频中文字幕生成工具\SuperWhisper\SuperWhisper".into(),
            native_runtime_dir: String::new(),
            native_model: "large-v3-turbo".into(),
            srt_directory: String::new(),
        }
    }
}
impl Config {
    pub fn load() -> Self {
        let mut c: Config = if let Some(c) = fs::read_to_string(config_path()).ok().and_then(|s| serde_json::from_str(&s).ok()) { c } else {
            let mut c = Config::default();
            if let Ok(bytes) = fs::read(install_root().join("paths.ini")) {
                let text = if bytes.starts_with(&[0xff, 0xfe]) {
                    let units: Vec<u16> = bytes[2..].chunks_exact(2).map(|b| u16::from_le_bytes([b[0], b[1]])).collect();
                    String::from_utf16_lossy(&units)
                } else { String::from_utf8_lossy(&bytes).into_owned() };
                for line in text.lines() {
                    if let Some(v) = line.strip_prefix("engine_dir=") { c.engine_dir = v.trim().to_string(); }
                    if let Some(v) = line.strip_prefix("models_dir=") { c.models_dir = v.trim().to_string(); }
                }
            }
            c
        };
        if c.engine_dir.trim().is_empty() { c.engine_dir = default_engine_dir().to_string_lossy().into(); }
        if c.models_dir.trim().is_empty() { c.models_dir = default_models_dir().to_string_lossy().into(); }
        // Earlier versions shipped temperature 0.2. Subtitle translation is
        // more consistent at a low fixed temperature; existing configs migrate
        // on load. The new prompt strategy also invalidates old cache entries.
        if c.temperature > 0.1 { c.temperature = 0.05; }
        if c.quality_mode != "precise" { c.quality_mode = "standard".into(); }
        if c.review_model.trim().is_empty() { c.review_model = "deepseek-reasoner".into(); }
        if c.recognition_mode != "quality" { c.recognition_mode = "fast".into(); }
        if !matches!(c.recognition_engine.as_str(), "superwhisper" | "superwhisper-native") { c.recognition_engine = "builtin".into(); }
        if c.superwhisper_dir.trim().is_empty() { c.superwhisper_dir = Config::default().superwhisper_dir; }
        if c.native_model.trim().is_empty() { c.native_model = "large-v3-turbo".into(); }
        c
    }
    pub fn save(&self) -> Result<(), String> {
        fs::create_dir_all(app_dir()).map_err(|e| e.to_string())?;
        let s = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        fs::write(config_path(), s).map_err(|e| e.to_string())
    }
    pub fn engine_exe(&self) -> PathBuf { PathBuf::from(&self.engine_dir).join("faster-whisper-xxl.exe") }
    pub fn ffmpeg(&self) -> PathBuf { PathBuf::from(&self.engine_dir).join("ffmpeg.exe") }
    pub fn engine_ready(&self) -> bool {
        self.engine_exe().is_file() && self.ffmpeg().is_file() && PathBuf::from(&self.engine_dir).join("_xxl_data").is_dir()
    }
    pub fn model_dir(&self) -> PathBuf {
        self.model_dir_for_alias(&self.whisper_model)
    }
    pub fn model_dir_for_alias(&self, alias: &str) -> PathBuf {
        let folder = if let Some(rest) = alias.strip_prefix("distil-") {
            format!("faster-distil-whisper-{rest}")
        } else { format!("faster-whisper-{alias}") };
        PathBuf::from(&self.models_dir).join(folder)
    }
    pub fn model_ready(&self) -> bool {
        let d = self.model_dir();
        d.join("model.bin").is_file() && d.join("config.json").is_file()
            && (d.join("tokenizer.json").is_file() || d.join("vocabulary.json").is_file())
    }
    pub fn superwhisper_root(&self) -> PathBuf { PathBuf::from(&self.superwhisper_dir) }
    pub fn superwhisper_ready(&self) -> bool {
        let r = self.superwhisper_root();
        r.join("runtime").join("python").join("python.exe").is_file()
            && r.join("app").join("transcribe_video.py").is_file()
            && r.join("models").join("whisper").join("large-v3-turbo").join("model.bin").is_file()
            && r.join("checkpoints").join("FRCRN_SE_16K").join("last_best_checkpoint").is_file()
            && r.join("runtime").join("cuda").is_dir()
    }
    pub fn native_runtime_dir(&self) -> PathBuf {
        if !self.native_runtime_dir.trim().is_empty() { return PathBuf::from(self.native_runtime_dir.trim()); }
        let bundled = install_root().join("native");
        // v2.6.0 installers already carry the payloads here. Older auto-updated
        // single EXEs do not, so use a writable per-user cache for on-demand download.
        let runner_ok = fs::metadata(bundled.join("jpai-native-runner.exe")).map(|m| m.len() == 7_319_040).unwrap_or(false);
        if runner_ok && bundled.join("jpai-silero-helper.exe").is_file() && bundled.join("frcrn_traced.pt").is_file() { bundled } else { app_dir().join("native-runtime").join("v2") }
    }
    pub fn native_runner(&self) -> PathBuf { self.native_runtime_dir().join("jpai-native-runner.exe") }
    pub fn native_silero_helper(&self) -> PathBuf { self.native_runtime_dir().join("jpai-silero-helper.exe") }
    pub fn native_frcrn_model(&self) -> PathBuf { self.native_runtime_dir().join("frcrn_traced.pt") }
    pub fn native_runtime_assets_ready(&self) -> bool { fs::metadata(self.native_runner()).map(|m| m.len() == 7_319_040).unwrap_or(false) && self.native_silero_helper().is_file() && self.native_frcrn_model().is_file() }
    /// Native engine follows its own model selection; turbo remains the default from the reference root.
    pub fn native_model_alias(&self) -> &str { if self.native_model.trim().is_empty() { "large-v3-turbo" } else { self.native_model.trim() } }
    pub fn native_model_dir(&self) -> Option<PathBuf> {
        match self.native_model_alias() {
            "large-v3-turbo" => Some(self.superwhisper_root().join("models").join("whisper").join("large-v3-turbo")),
            alias @ ("large-v3" | "large-v2" | "large-v1" | "medium" | "small" | "base" | "tiny") => Some(self.model_dir_for_alias(alias)),
            _ => None,
        }
    }
    pub fn native_model_ready(&self) -> bool {
        let Some(d) = self.native_model_dir() else { return false; };
        d.join("model.bin").is_file() && d.join("config.json").is_file() && d.join("tokenizer.json").is_file() && (d.join("preprocessor_config.json").is_file() || d.join("vocabulary.json").is_file() || d.join("vocabulary.txt").is_file())
    }
    /// Native engine uses only DLL weights/assets from the reference; no Python executable or bridge script.
    pub fn superwhisper_native_ready(&self) -> bool {
        let r = self.superwhisper_root();
        let torch = r.join("runtime").join("python").join("Lib").join("site-packages").join("torch");
        let ct2 = r.join("runtime").join("python").join("Lib").join("site-packages").join("ctranslate2");
        self.native_runtime_assets_ready()
            && torch.join("lib").join("torch_cuda.dll").is_file() && ct2.join("ctranslate2.dll").is_file()
            && r.join("runtime").join("cuda").is_dir()
            && r.join("runtime").join("python").join("Lib").join("site-packages").join("faster_whisper").join("assets").join("silero_vad_v6.onnx").is_file()
            && self.native_model_ready()
    }
}

pub fn save_key(key: &str) -> Result<(), String> {
    if key.trim().is_empty() { return Ok(()); }
    fs::create_dir_all(app_dir()).map_err(|e| e.to_string())?;
    let data = key.as_bytes();
    let input = CRYPT_INTEGER_BLOB { cbData: data.len() as u32, pbData: data.as_ptr() as *mut u8 };
    let mut out = CRYPT_INTEGER_BLOB { cbData: 0, pbData: std::ptr::null_mut() };
    let ok = unsafe { CryptProtectData(&input, std::ptr::null(), std::ptr::null(), std::ptr::null(), std::ptr::null(), 0, &mut out) };
    if ok == 0 { return Err(format!("DPAPI 加密失败：{}", std::io::Error::last_os_error())); }
    let blob = unsafe { std::slice::from_raw_parts(out.pbData, out.cbData as usize).to_vec() };
    unsafe { LocalFree(out.pbData as HLOCAL); }
    fs::write(key_path(), blob).map_err(|e| e.to_string())
}
pub fn load_key() -> String {
    if let Ok(k) = std::env::var("DEEPSEEK_API_KEY") { if !k.trim().is_empty() { return k; } }
    let Ok(blob) = fs::read(key_path()) else { return String::new() };
    if blob.is_empty() { return String::new(); }
    let input = CRYPT_INTEGER_BLOB { cbData: blob.len() as u32, pbData: blob.as_ptr() as *mut u8 };
    let mut out = CRYPT_INTEGER_BLOB { cbData: 0, pbData: std::ptr::null_mut() };
    let ok = unsafe { CryptUnprotectData(&input, std::ptr::null_mut(), std::ptr::null(), std::ptr::null(), std::ptr::null(), 0, &mut out) };
    if ok == 0 { return String::new(); }
    let val = unsafe { std::slice::from_raw_parts(out.pbData, out.cbData as usize) }.to_vec();
    unsafe { LocalFree(out.pbData as HLOCAL); }
    String::from_utf8_lossy(&val).into_owned()
}

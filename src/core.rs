use crate::config::{app_dir, cache_path, Config};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::os::windows::process::CommandExt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};

#[derive(Clone, Debug)]
pub struct JobUpdate { pub kind: String, pub message: String, pub progress: f32 }
impl JobUpdate {
    pub fn stage(&self, message: impl Into<String>, progress: f32) -> Self { Self { kind: "stage".into(), message: message.into(), progress } }
    pub fn log(message: impl Into<String>) -> Self { Self { kind: "log".into(), message: message.into(), progress: 0.0 } }
}

#[derive(Clone, Debug)]
pub struct OutputFile { pub label: String, pub path: PathBuf }
#[derive(Clone, Debug, Default)]
pub struct JobResult { pub cues: usize, pub api_lines: usize, pub cache_hits: usize, pub reused: bool, pub seconds: f32, pub outputs: Vec<OutputFile> }
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Cue { pub number: String, pub timing: String, pub lines: Vec<String> }

pub fn hex(bytes: &[u8]) -> String { bytes.iter().map(|b| format!("{:02x}", b)).collect() }
pub fn sha256(data: &[u8]) -> String { hex(&Sha256::digest(data)) }

pub fn parse_srt(raw: &str) -> Vec<Cue> {
    let text = raw.trim_start_matches('\u{feff}').replace("\r\n", "\n").replace('\r', "\n");
    let mut cues = Vec::new();
    for block in text.split("\n\n") {
        let lines: Vec<&str> = block.lines().collect();
        if lines.len() < 3 { continue; }
        let idx = lines.iter().position(|l| l.contains("-->"));
        let Some(pos) = idx else { continue; };
        if pos < 1 { continue; }
        let number = lines[..pos].last().unwrap_or(&"").trim().to_string();
        let timing = lines[pos].trim().to_string();
        let body: Vec<String> = lines[pos + 1..].iter().map(|s| s.trim_end().to_string()).filter(|s| !s.is_empty()).collect();
        if !number.is_empty() && !body.is_empty() { cues.push(Cue { number, timing, lines: body }); }
    }
    cues
}
pub fn cue_source(c: &Cue) -> String { c.lines.join("\n") }
fn srt_block(c: &Cue, lines: &[String]) -> String { format!("{}\n{}\n{}\n", c.number, c.timing, lines.join("\n")) }
pub fn render_zh(cues: &[Cue], out: &[String]) -> String {
    cues.iter().zip(out).map(|(c, t)| srt_block(c, &[t.replace('\n', " ").trim().to_string()])).collect::<Vec<_>>().join("\n")
}
pub fn render_bilingual(cues: &[Cue], out: &[String]) -> String {
    let mut blocks = Vec::new();
    for (c, t) in cues.iter().zip(out) {
        let mut lines = vec![t.replace('\n', " ").trim().to_string()];
        lines.extend(c.lines.iter().cloned());
        blocks.push(srt_block(c, &lines));
    }
    blocks.join("\n")
}

#[derive(Serialize, Deserialize, Default)]
struct CacheFile { entries: HashMap<String, String> }
fn cache_key(cfg: &Config, text: &str) -> String { sha256(format!("jpai-rust-1\n{}\n{}\n{}", cfg.model, cfg.endpoint, text).as_bytes()) }
fn load_cache() -> HashMap<String, String> {
    fs::read(cache_path()).ok().and_then(|b| serde_json::from_slice::<CacheFile>(&b).ok()).map(|c| c.entries).unwrap_or_default()
}
fn save_cache(map: &HashMap<String, String>) {
    let _ = fs::create_dir_all(app_dir());
    if let Ok(b) = serde_json::to_vec(&CacheFile { entries: map.clone() }) { let _ = fs::write(cache_path(), b); }
}

fn send(tx: &Sender<JobUpdate>, u: JobUpdate) { let _ = tx.send(u); }
fn stage(tx: &Sender<JobUpdate>, message: impl Into<String>, progress: f32) { send(tx, JobUpdate { kind: "stage".into(), message: message.into(), progress }); }
fn log(tx: &Sender<JobUpdate>, message: impl Into<String>) { send(tx, JobUpdate::log(message)); }

fn translate_request(cfg: &Config, key: &str, chunk: &[String]) -> Result<Vec<String>, String> {
    let user = serde_json::to_string(chunk).map_err(|e| e.to_string())?;
    let body = serde_json::json!({
        "model": cfg.model, "temperature": cfg.temperature,
        "messages": [
            {"role":"system","content":"You translate subtitles into concise natural Simplified Chinese. The user sends a JSON array of strings. Reply ONLY with a valid JSON array of the same length, one translation per item. Preserve names, tone and meaning. Do not add notes or markdown fences."},
            {"role":"user","content":user}
        ]
    });
    let client = reqwest::blocking::Client::builder().timeout(Duration::from_secs(120)).build().map_err(|e| e.to_string())?;
    let resp = client.post(&cfg.endpoint).bearer_auth(key).json(&body).send().map_err(|e| format!("DeepSeek 请求失败：{e}"))?;
    let status = resp.status();
    let text = resp.text().map_err(|e| e.to_string())?;
    if !status.is_success() { return Err(format!("DeepSeek HTTP {}：{}", status.as_u16(), text.chars().take(240).collect::<String>())); }
    let value: serde_json::Value = serde_json::from_str(&text).map_err(|e| format!("DeepSeek 响应解析失败：{e}"))?;
    let content = value["choices"][0]["message"]["content"].as_str().ok_or_else(|| "DeepSeek 响应缺少 content".to_string())?;
    let clean = content.trim().trim_start_matches("```json").trim_start_matches("```").trim_end_matches("```").trim();
    let arr: Vec<String> = serde_json::from_str::<Vec<serde_json::Value>>(clean).map_err(|e| format!("DeepSeek 译文数组解析失败：{e}"))?
        .into_iter().map(|v| v.as_str().map(str::to_string).unwrap_or_else(|| v.to_string())).collect();
    if arr.len() != chunk.len() { return Err(format!("DeepSeek 返回 {} 条，应为 {} 条", arr.len(), chunk.len())); }
    Ok(arr)
}

fn translate(cues: &[Cue], cfg: &Config, key: &str, cancel: &AtomicBool, tx: &Sender<JobUpdate>) -> Result<(Vec<String>, usize, usize), String> {
    let mut cache = load_cache();
    let mut out: Vec<Option<String>> = vec![None; cues.len()];
    let mut api_lines = 0usize;
    let mut hits = 0usize;
    let mut todo: Vec<(usize, String, String)> = Vec::new();
    for (i, c) in cues.iter().enumerate() {
        let src = cue_source(c);
        let k = cache_key(cfg, &src);
        if let Some(v) = cache.get(&k) { out[i] = Some(v.clone()); hits += 1; } else { todo.push((i, src, k)); }
    }
    let chunk_size = cfg.chunk_size.clamp(1, 24);
    let total = todo.len();
    let mut pos = 0usize;
    while pos < total {
        if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
        let end = (pos + chunk_size).min(total);
        let part = &todo[pos..end];
        let texts: Vec<String> = part.iter().map(|(_, s, _)| s.clone()).collect();
        let mut last_err = String::new();
        let mut translated: Option<Vec<String>> = None;
        for attempt in 0..3 {
            if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
            match translate_request(cfg, key, &texts) {
                Ok(v) => { translated = Some(v); break; }
                Err(e) => { last_err = e; if attempt < 2 { std::thread::sleep(Duration::from_millis(900 * (attempt as u64 + 1))); } }
            }
        }
        let vals = match translated {
            Some(v) => v,
            None if texts.len() > 1 => {
                // If a batch response is malformed, fall back to individual lines.
                let mut singles = Vec::new();
                for t in &texts {
                    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
                    let v = translate_request(cfg, key, &[t.clone()]).map_err(|_| last_err.clone())?;
                    singles.push(v.into_iter().next().unwrap_or_default());
                }
                singles
            }
            None => return Err(last_err),
        };
        for ((idx, src, k), translated) in part.iter().zip(vals) {
            cache.insert(k.clone(), translated.clone());
            out[*idx] = Some(translated);
            api_lines += 1; let _ = src;
        }
        save_cache(&cache);
        pos = end;
        stage(tx, format!("翻译 {pos} / {total}"), 0.42 + 0.53 * (pos as f32 / total.max(1) as f32));
    }
    if total == 0 { stage(tx, "已命中本地缓存", 0.95); }
    Ok((out.into_iter().map(|v| v.unwrap_or_default()).collect(), api_lines, hits))
}

fn kill_tree(pid: u32) {
    let _ = Command::new("taskkill.exe").args(["/PID", &pid.to_string(), "/T", "/F"]).stdout(Stdio::null()).stderr(Stdio::null()).status();
}

fn extract_audio(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>) -> Result<PathBuf, String> {
    let wav = work.join("audio.wav");
    let mut child = Command::new(cfg.ffmpeg()).args(["-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i"])
        .arg(input).args(["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le"]).arg(&wav)
        .stdout(Stdio::null()).stderr(Stdio::piped()).creation_flags(0x08000000).spawn().map_err(|e| format!("无法启动 ffmpeg：{e}"))?;
    *child_pid.lock().unwrap() = Some(child.id());
    let status = child.wait().map_err(|e| e.to_string())?;
    *child_pid.lock().unwrap() = None;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    if !status.success() || !wav.is_file() || fs::metadata(&wav).map(|m| m.len()).unwrap_or(0) < 3200 {
        return Err("提取音轨失败".into());
    }
    Ok(wav)
}

fn transcribe(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    if !cfg.engine_ready() { return Err("Whisper 引擎未安装".into()); }
    if !cfg.model_ready() { return Err(format!("模型 {} 未安装", cfg.whisper_model)); }
    stage(tx, "提取音轨", 0.05);
    let wav = extract_audio(cfg, input, work, cancel, child_pid)?;
    let outdir = work.join("out"); fs::create_dir_all(&outdir).map_err(|e| e.to_string())?;
    stage(tx, "识别语音", 0.15);
    let mut cmd = Command::new(cfg.engine_exe());
    cmd.current_dir(&cfg.engine_dir).args(["--model", &cfg.whisper_model, "--model_dir", &cfg.models_dir, "--language", &cfg.language, "--device", &cfg.device, "--output_format", "srt", "--output_dir"])
        .arg(&outdir).args(["--verbose", "True", "--vad_filter", "True"]).arg(&wav)
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).creation_flags(0x08000000);
    let mut child = cmd.spawn().map_err(|e| format!("无法启动 Whisper：{e}"))?;
    *child_pid.lock().unwrap() = Some(child.id());
    if let Some(stdout) = child.stdout.take() {
        let reader = BufReader::new(stdout);
        for line in reader.split(b'\n').flatten() {
            if cancel.load(Ordering::Relaxed) { break; }
            let s = String::from_utf8_lossy(&line);
            if s.contains("Processing segment") || s.contains("Operation finished") { log(tx, s.trim().chars().take(120).collect::<String>()); }
        }
    }
    let status = child.wait().map_err(|e| e.to_string())?;
    *child_pid.lock().unwrap() = None;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    let mut found: Vec<PathBuf> = fs::read_dir(&outdir).map_err(|e| e.to_string())?.flatten().map(|e| e.path()).filter(|p| p.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false)).collect();
    found.retain(|p| fs::metadata(p).map(|m| m.len()).unwrap_or(0) > 0);
    found.into_iter().next().ok_or_else(|| format!("Whisper 未生成字幕（退出码 {}）", status.code().unwrap_or(-1)))
}

fn sidecar_for(input: &Path) -> Option<PathBuf> {
    if input.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) { return None; }
    let stem = input.file_stem()?.to_string_lossy();
    let p = input.parent()?.join(format!("{}.ja.srt", stem));
    if p.is_file() { Some(p) } else { None }
}

pub fn run_job(input: PathBuf, cfg: Config, key: String, reuse: bool, cancel: Arc<AtomicBool>, child_pid: Arc<Mutex<Option<u32>>>, tx: Sender<JobUpdate>) -> Result<JobResult, String> {
    let started = Instant::now();
    if !input.is_file() { return Err("找不到输入文件".into()); }
    let work = app_dir().join("temp").join(format!("job-{}", std::process::id()));
    let _ = fs::remove_dir_all(&work); fs::create_dir_all(&work).map_err(|e| e.to_string())?;
    let direct_srt = input.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false);
    let mut reused = false;
    let srt_path: PathBuf;
    if direct_srt {
        srt_path = input.clone(); reused = true;
        stage(&tx, "读取字幕", 0.20);
    } else if reuse && sidecar_for(&input).is_some() {
        let p = sidecar_for(&input).unwrap();
        if !parse_srt(&String::from_utf8_lossy(&fs::read(&p).map_err(|e| e.to_string())?)).is_empty() { srt_path = p; reused = true; stage(&tx, "复用日语字幕", 0.22); }
        else { srt_path = transcribe(&cfg, &input, &work, &cancel, &child_pid, &tx)?; }
    } else {
        srt_path = transcribe(&cfg, &input, &work, &cancel, &child_pid, &tx)?;
    }
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    let raw = fs::read(&srt_path).map_err(|e| e.to_string())?;
    let raw_text = String::from_utf8_lossy(&raw).into_owned();
    let cues = parse_srt(&raw_text);
    if cues.is_empty() { return Err("字幕文件为空或格式无效".into()); }
    // Save ASR output beside the video, backing up an older sidecar.
    if !direct_srt {
        let target = sidecar_for(&input).unwrap_or_else(|| input.parent().unwrap().join(format!("{}.ja.srt", input.file_stem().unwrap().to_string_lossy())));
        if srt_path != target {
            if target.exists() { let _ = fs::rename(&target, target.with_extension(format!("srt.bak-{}", chrono_stamp()))); }
            fs::copy(&srt_path, &target).map_err(|e| format!("保存日语字幕失败：{e}"))?;
        }
    }
    stage(&tx, "翻译字幕", 0.38);
    let (translations, api_lines, hits) = translate(&cues, &cfg, &key, &cancel, &tx)?;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    stage(&tx, "导出字幕", 0.96);
    let base_path = if direct_srt {
        let stem = input.file_stem().unwrap_or_default().to_string_lossy().to_string();
        input.with_file_name(stem.strip_suffix(".ja").unwrap_or(&stem).to_string())
    } else { input.clone() };
    let stem = base_path.file_stem().unwrap_or_default().to_string_lossy().to_string();
    let parent = base_path.parent().unwrap_or(Path::new("."));
    let zh_path = parent.join(format!("{}.zh.srt", stem));
    let bi_path = parent.join(format!("{}.zh-ja.srt", stem));
    let mut outputs = Vec::new();
    if cfg.format == "zh" || cfg.format == "both" {
        fs::write(&zh_path, render_zh(&cues, &translations)).map_err(|e| format!("写入中文字幕失败：{e}"))?;
        outputs.push(OutputFile { label: "中文".into(), path: zh_path });
    }
    if cfg.format == "bilingual" || cfg.format == "both" {
        fs::write(&bi_path, render_bilingual(&cues, &translations)).map_err(|e| format!("写入双语字幕失败：{e}"))?;
        outputs.push(OutputFile { label: "双语".into(), path: bi_path });
    }
    let _ = fs::remove_dir_all(&work);
    stage(&tx, "完成", 1.0);
    Ok(JobResult { cues: cues.len(), api_lines, cache_hits: hits, reused, seconds: started.elapsed().as_secs_f32(), outputs })
}

fn chrono_stamp() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs();
    format!("{secs}")
}

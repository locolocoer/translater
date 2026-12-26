use crate::config::{app_dir, cache_path, Config};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write, Seek, SeekFrom};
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
pub struct JobResult { pub cues: usize, pub api_lines: usize, pub cache_hits: usize, pub reused: bool, pub seconds: f32, pub outputs: Vec<OutputFile>, pub warning: Option<String> }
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
const TRANSLATION_PROMPT_VERSION: &str = "jpai-rust-2-context-glossary";
fn normalized_glossary(cfg: &Config) -> String {
    cfg.glossary.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).collect::<Vec<_>>().join("\n")
}
fn cache_key(cfg: &Config, text: &str, batch_context: &str, pass: &str) -> String {
    sha256(format!("{}\n{}\n{}\n{}\n{:.2}\n{}\n{}\n{}\n{}\n{}", TRANSLATION_PROMPT_VERSION, cfg.endpoint, cfg.model, cfg.quality_mode,
        cfg.temperature, cfg.review_model, normalized_glossary(cfg), pass, batch_context, text).as_bytes())
}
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

fn request_array(cfg: &Config, key: &str, model: &str, system: &str, user: &str) -> Result<Vec<String>, String> {
    let mut body = serde_json::json!({"model": model, "messages": [{"role":"system","content":system},{"role":"user","content":user}]});
    // DeepSeek reasoner models use their own fixed decoding; chat models use a
    // low temperature for consistent terminology across subtitle batches.
    if !model.to_ascii_lowercase().contains("reasoner") { body["temperature"] = serde_json::json!(cfg.temperature); }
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
    let expected: serde_json::Value = serde_json::from_str(user).map_err(|e| e.to_string())?;
    let count = expected["lines"].as_array().map(|a| a.len()).unwrap_or(0);
    if arr.len() != count { return Err(format!("DeepSeek 返回 {} 条，应为 {} 条", arr.len(), count)); }
    Ok(arr)
}

fn translate_user(cfg: &Config, texts: &[String], before: &[String], after: &[String]) -> Result<String, String> {
    let glossary = normalized_glossary(cfg);
    serde_json::to_string_pretty(&serde_json::json!({"glossary": glossary, "context_before": before, "lines": texts, "context_after": after})).map_err(|e| e.to_string())
}
const TRANSLATE_SYSTEM: &str = "You are a professional Japanese-to-Simplified-Chinese subtitle translator. The user sends a JSON object: glossary (optional names/honorifics mappings), context_before and context_after (read-only neighboring Japanese lines for understanding), and lines (the target subtitle lines in order). Translate ONLY every string in lines. context_before/context_after must never appear in the output. Reply ONLY with a valid JSON array of strings, exactly one natural concise subtitle translation per target line, same order and count; no notes, no markdown, no romanization. Preserve meaning, tone, register, relationships, humor, profanity and ambiguity; do not sanitize, add plot or weaken the original. Avoid literal Japanese word order in Chinese. Keep character names and honorifics consistent using glossary and surrounding dialogue. If a line is ambiguous, choose the most likely reading from context without adding explanation.";
const REVIEW_SYSTEM: &str = "You are a senior subtitle translation reviewer. The user sends a JSON object with read-only neighboring Japanese lines, the target Japanese lines, and a draft Chinese translation array. Check every draft against its source and context for mistranslation, omissions, added information, wrong speaker or subject, honorifics, names, tone, unnatural or overly literal Chinese, and terminology consistency. Make only justified edits; when uncertain prefer the faithful draft over inventing details. Preserve every joke, register, profanity or ambiguity; do not sanitize. Return ONLY a JSON array of strings with one final Simplified Chinese subtitle per target line, same order and count, no notes or markdown.";
const AUTO_TRANSLATE_SYSTEM: &str = "You are a professional subtitle translator. Translate every subtitle line into natural, concise Simplified Chinese. The source may be Japanese, English, Korean or another non-Chinese language; detect it from the source and context. The user sends a JSON object: glossary (optional terminology mappings), read-only context_before/context_after neighboring lines, and target lines in order. Translate ONLY every string in lines; context must never appear in the output. Reply ONLY with a valid JSON array of exactly one translation per target line, same order and count, no notes or markdown. Preserve meaning, tone, names, numbers, register and ambiguity; do not add plot or omit facts. Use idiomatic Simplified Chinese rather than literal word order.";
const AUTO_REVIEW_SYSTEM: &str = "You are a senior subtitle translation reviewer for translations into Simplified Chinese from any source language. The user sends read-only neighboring source lines, target source lines and a draft Chinese translation array. Check every draft against its source and context for mistranslation, omissions, additions, wrong speaker, names, numbers, tone and terminology consistency. Make only justified corrections; when uncertain keep the faithful draft. Reply ONLY with a valid JSON array of final Simplified Chinese subtitles, exactly one per target line, same order and count, no notes or markdown.";
fn review_user(cfg: &Config, texts: &[String], before: &[String], after: &[String], draft: &[String]) -> Result<String, String> {
    let glossary = normalized_glossary(cfg);
    serde_json::to_string_pretty(&serde_json::json!({"glossary": glossary, "context_before": before, "context_after": after, "lines": texts, "draft": draft})).map_err(|e| e.to_string())
}

/// Translate one fixed-size batch. Context is read-only; if a structured batch
/// response fails, retry each target with the other target lines as context.
fn translate_batch_with_prompt(cfg: &Config, key: &str, texts: &[String], before: &[String], after: &[String], tx: &Sender<JobUpdate>, system_prompt: &str) -> Result<Vec<String>, String> {
    let user = translate_user(cfg, texts, before, after)?;
    let mut last_err = String::new();
    for attempt in 0..3 {
        match request_array(cfg, key, &cfg.model, system_prompt, &user) {
            Ok(v) => return Ok(v),
            Err(e) => { last_err = e; log(tx, format!("翻译请求失败（第 {} 次）：{}", attempt + 1, last_err)); if attempt < 2 { std::thread::sleep(Duration::from_millis(700 * (attempt as u64 + 1))); } }
        }
    }
    if texts.len() > 1 {
        log(tx, "整批返回格式异常，改为逐条翻译".to_string());
        let mut singles = Vec::new();
        for i in 0..texts.len() {
            let mut ctx_before = before.to_vec(); ctx_before.extend(texts[..i].iter().cloned());
            let mut ctx_after = texts[i + 1..].to_vec(); ctx_after.extend(after.iter().cloned());
            let u = translate_user(cfg, std::slice::from_ref(&texts[i]), &ctx_before, &ctx_after)?;
            let mut one = request_array(cfg, key, &cfg.model, system_prompt, &u)?;
            if one.len() != 1 { return Err(last_err); }
            singles.extend(one.drain(..));
        }
        return Ok(singles);
    }
    log(tx, format!("翻译失败，已重试：{}", last_err));
    Err(last_err)
}
fn translate_batch(cfg: &Config, key: &str, texts: &[String], before: &[String], after: &[String], tx: &Sender<JobUpdate>) -> Result<Vec<String>, String> {
    translate_batch_with_prompt(cfg, key, texts, before, after, tx, TRANSLATE_SYSTEM)
}
fn review_batch_with_prompt(cfg: &Config, key: &str, texts: &[String], before: &[String], after: &[String], draft: &[String], system_prompt: &str) -> Result<Vec<String>, String> {
    let user = review_user(cfg, texts, before, after, draft)?;
    request_array(cfg, key, &cfg.review_model, system_prompt, &user)
}
fn review_batch(cfg: &Config, key: &str, texts: &[String], before: &[String], after: &[String], draft: &[String]) -> Result<Vec<String>, String> {
    review_batch_with_prompt(cfg, key, texts, before, after, draft, REVIEW_SYSTEM)
}

fn translate_with_mode(cues: &[Cue], cfg: &Config, key: &str, cancel: &AtomicBool, tx: &Sender<JobUpdate>, system_prompt: &str, review_prompt: &str, cache_pass: &str, progress_base: f32, progress_span: f32) -> Result<(Vec<String>, usize, usize), String> {
    let mut cache = load_cache();
    let mut out: Vec<String> = vec![String::new(); cues.len()];
    let mut api_lines = 0usize;
    let mut hits = 0usize;
    let chunk_size = cfg.chunk_size.clamp(1, 24);
    let total = cues.len();
    let total_batches = (total + chunk_size - 1) / chunk_size.max(1);
    let sources: Vec<String> = cues.iter().map(cue_source).collect();
    let mut start = 0usize;
    while start < total {
        if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
        let end = (start + chunk_size).min(total);
        let texts = sources[start..end].to_vec();
        // Four preceding and three following subtitle lines are supplied as
        // read-only context. Chunk boundaries are fixed so caching is stable.
        let before = sources[start.saturating_sub(4)..start].to_vec();
        let after = sources[end..(end + 3).min(total)].to_vec();
        let batch_context = serde_json::to_string(&(&before, &texts, &after)).unwrap_or_default();
        let keys: Vec<String> = texts.iter().map(|t| cache_key(cfg, t, &batch_context, cache_pass)).collect();
        let batch_no = start / chunk_size + 1;
        if keys.iter().all(|k| cache.contains_key(k)) {
            for (offset, k) in keys.iter().enumerate() { out[start + offset] = cache.get(k).cloned().unwrap_or_default(); hits += 1; }
            log(tx, format!("第 {batch_no}/{total_batches} 批 · 命中本地缓存（{} 条）", texts.len()));
            start = end;
            continue;
        }
        log(tx, format!("━━ 第 {batch_no}/{total_batches} 批 · {}–{} 条 · 模型 {} ━━", start + 1, end, cfg.model));
        let draft = translate_batch_with_prompt(cfg, key, &texts, &before, &after, tx, system_prompt)?;
        api_lines += texts.len();
        let mut shown = String::from("【初译】\n");
        for (offset, (src, dst)) in texts.iter().zip(draft.iter()).enumerate() {
            shown.push_str(&format!("{:04}  原文：{}\n     初译：{}\n", start + offset + 1, src.trim(), dst.trim()));
        }
        log(tx, shown);
        let final_texts = if cfg.quality_mode == "precise" {
            stage(tx, format!("审校 {end} / {total}"), progress_base + progress_span * (end as f32 / total.max(1) as f32));
            log(tx, format!("正在审校第 {batch_no} 批 · 模型 {}", cfg.review_model));
            match review_batch_with_prompt(cfg, key, &texts, &before, &after, &draft, review_prompt) {
                Ok(reviewed) => { api_lines += texts.len(); reviewed }
                Err(e) => {
                    log(tx, format!("审校模型不可用：{e}"));
                    // A reasoner model may be unavailable on a compatible endpoint.
                    // Retry once with the normal chat model, otherwise keep drafts.
                    match review_batch_with_prompt(&Config { review_model: cfg.model.clone(), ..cfg.clone() }, key, &texts, &before, &after, &draft, review_prompt) {
                        Ok(reviewed) => { log(tx, format!("已改用 {} 审校", cfg.model)); api_lines += texts.len(); reviewed }
                        Err(e) => { log(tx, format!("审校失败，保留初译：{e}")); draft.clone() },
                    }
                }
            }
        } else { draft.clone() };
        if cfg.quality_mode == "precise" {
            let mut changes = String::from("【审校定稿】\n");
            let mut changed = 0usize;
            for (offset, (src, (old, new))) in texts.iter().zip(draft.iter().zip(final_texts.iter())).enumerate() {
                if old.trim() != new.trim() {
                    changed += 1;
                    changes.push_str(&format!("{:04}  原文：{}\n     初译：{}\n     定稿：{}\n", start + offset + 1, src.trim(), old.trim(), new.trim()));
                }
            }
            if changed == 0 { changes.push_str("本批审校未修改初译。\n"); }
            log(tx, changes);
        }
        for (offset, k) in keys.iter().enumerate() {
            let translated = final_texts[offset].replace('\n', " ").trim().to_string();
            cache.insert(k.clone(), translated.clone());
            out[start + offset] = translated;
        }
        save_cache(&cache);
        start = end;
        stage(tx, format!("翻译 {start} / {total}"), progress_base + progress_span * (start as f32 / total.max(1) as f32));
    }
    if hits == total && total > 0 { stage(tx, "已命中本地缓存", progress_base + progress_span * 0.95); }
    log(tx, format!("翻译完成：{} 条，模型输出 {} 条次，缓存命中 {} 条。", total, api_lines, hits));
    Ok((out, api_lines, hits))
}

fn translate(cues: &[Cue], cfg: &Config, key: &str, cancel: &AtomicBool, tx: &Sender<JobUpdate>) -> Result<(Vec<String>, usize, usize), String> {
    translate_with_mode(cues, cfg, key, cancel, tx, TRANSLATE_SYSTEM, REVIEW_SYSTEM, "final", 0.42, 0.53)
}

fn translate_directory_cues(cues: &[Cue], cfg: &Config, key: &str, cancel: &AtomicBool, tx: &Sender<JobUpdate>, progress_base: f32, progress_span: f32) -> Result<(Vec<String>, usize, usize), String> {
    translate_with_mode(cues, cfg, key, cancel, tx, AUTO_TRANSLATE_SYSTEM, AUTO_REVIEW_SYSTEM, "srt-directory-auto-v1", progress_base, progress_span)
}

fn kill_tree(pid: u32) {
    let _ = Command::new("taskkill.exe").args(["/PID", &pid.to_string(), "/T", "/F"]).creation_flags(0x08000000).stdout(Stdio::null()).stderr(Stdio::null()).status();
}

fn clock(seconds: f64) -> String {
    let s = seconds.max(0.0) as u64;
    if s >= 3600 { format!("{:02}:{:02}:{:02}", s / 3600, (s % 3600) / 60, s % 60) }
    else { format!("{:02}:{:02}", s / 60, s % 60) }
}
fn parse_duration(text: &str) -> Option<f64> {
    let at = text.find("Duration:")?;
    let stamp = text[at + 9..].trim_start().split(',').next()?.trim();
    let mut p = stamp.split(':');
    let h: f64 = p.next()?.parse().ok()?; let m: f64 = p.next()?.parse().ok()?; let s: f64 = p.next()?.parse().ok()?;
    Some(h * 3600.0 + m * 60.0 + s)
}
fn probe_duration(ffmpeg: &Path, input: &Path) -> Option<f64> {
    let out = Command::new(ffmpeg).args(["-hide_banner", "-nostdin", "-i"]).arg(input).stdout(Stdio::null()).stderr(Stdio::piped())
        .creation_flags(0x08000000).output().ok()?;
    parse_duration(&String::from_utf8_lossy(&out.stderr))
}
pub(crate) fn extract_audio(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    let wav = work.join("audio.wav");
    let logpath = work.join("ffmpeg.log");
    let total = probe_duration(&cfg.ffmpeg(), input).unwrap_or(0.0);
    let logfile = fs::File::create(&logpath).map_err(|e| format!("无法创建 ffmpeg 日志：{e}"))?;
    let mut child = Command::new(cfg.ffmpeg()).args(["-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i"])
        .arg(input).args(["-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-progress", "pipe:1", "-nostats"]).arg(&wav)
        .stdout(Stdio::piped()).stderr(Stdio::from(logfile)).creation_flags(0x08000000).spawn().map_err(|e| format!("无法启动 ffmpeg：{e}"))?;
    *child_pid.lock().unwrap() = Some(child.id());
    if let Some(stdout) = child.stdout.take() {
        let mut reader = BufReader::new(stdout);
        let mut line = Vec::new();
        loop {
            line.clear();
            match reader.read_until(b'\n', &mut line) {
                Ok(0) | Err(_) => break,
                Ok(_) => {
                    if cancel.load(Ordering::Relaxed) { break; }
                    let s = String::from_utf8_lossy(&line);
                    if let Some(v) = s.trim().strip_prefix("out_time_us=") {
                        if let Ok(us) = v.parse::<i64>() {
                            let done = (us.max(0) as f64) / 1_000_000.0;
                            if total > 0.0 {
                                let ratio = (done / total).clamp(0.0, 1.0);
                                stage(tx, format!("提取音轨 {}%  ·  {} / {}", (ratio * 100.0) as u32, clock(done), clock(total)), 0.05 + 0.10 * ratio as f32);
                            } else {
                                stage(tx, format!("提取音轨  ·  已处理 {}", clock(done)), 0.08);
                            }
                        }
                    }
                }
            }
        }
    }
    let status = child.wait().map_err(|e| e.to_string())?;
    *child_pid.lock().unwrap() = None;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    let decoded = wav_decoded_seconds(&wav);
    if !status.success() {
        // Damaged AAC frames can be decoded as an impossible channel layout;
        // keep valid PCM written before the fault, but mark the task visibly.
        if let Some(seconds) = decoded.filter(|s| *s >= 1.0) {
            let message = format!("音轨只成功解码了 {} / {}（源音频流中途损坏，ffmpeg 退出码 {}）。本次识别与字幕仅覆盖前 {}，之后没有音频；建议修复或更换源文件后重跑。", clock(seconds), if total > 0.0 { clock(total) } else { "未知总时长".into() }, status.code().unwrap_or(-1), clock(seconds));
            let _ = fs::write(work.join("audio.warning.txt"), &message);
            log(tx, format!("警告：{message}"));
            stage(tx, format!("音轨部分可用 · 已解码 {}", clock(seconds)), 0.16);
            return Ok(wav);
        }
    }
    if !status.success() || !wav.is_file() || decoded.unwrap_or(0.0) <= 0.0 {
        let detail = fs::read_to_string(&logpath).unwrap_or_default();
        let tail: String = detail.chars().rev().take(240).collect::<String>().chars().rev().collect();
        return Err(format!("提取音轨失败：{}", tail.trim()));
    }
    stage(tx, "音轨提取完成", 0.16);
    Ok(wav)
}

fn wav_decoded_seconds(path: &Path) -> Option<f64> {
    let mut bytes = vec![0u8; 4096]; let mut file = fs::File::open(path).ok()?; let n = file.read(&mut bytes).ok()?; let bytes = &bytes[..n];
    if bytes.len() < 44 || &bytes[0..4] != b"RIFF" || &bytes[8..12] != b"WAVE" { return None; }
    let data = bytes.windows(4).position(|b| b == b"data")?; if data + 8 > bytes.len() { return None; }
    let declared = u32::from_le_bytes([bytes[data + 4], bytes[data + 5], bytes[data + 6], bytes[data + 7]]) as u64;
    let available = fs::metadata(path).ok()?.len().saturating_sub((data + 8) as u64);
    let pcm_bytes = declared.min(available);
    // ffmpeg writes mono 16kHz signed 16-bit PCM (32,000 bytes/second).
    Some((pcm_bytes / 2) as f64 / 16000.0)
}

fn timestamp_seconds(v: &str) -> Option<f64> {
    let mut p = v.trim().split(':');
    let first: f64 = p.next()?.parse().ok()?;
    let second: f64 = p.next()?.parse().ok()?;
    if let Some(third) = p.next() {
        let s: f64 = third.parse().ok()?; Some(first * 3600.0 + second * 60.0 + s)
    } else { Some(first * 60.0 + second) }
}
fn cue_duration(c: &Cue) -> Option<f64> {
    let (a, b) = c.timing.split_once("-->")?;
    let start = timestamp_seconds(a.trim().replace(',', ".").as_str())?;
    let end = timestamp_seconds(b.trim().split_whitespace().next()?.replace(',', ".").as_str())?;
    Some((end - start).max(0.0))
}
fn coarse_subtitles(cues: &[Cue]) -> bool {
    let d: Vec<f64> = cues.iter().filter_map(cue_duration).collect();
    !d.is_empty() && d.iter().sum::<f64>() / d.len() as f64 > 8.0
}
fn segment_end(line: &str) -> Option<f64> {
    let arrow = line.find("-->")?;
    let tail = &line[arrow + 3..];
    let end = tail.find(']').map(|i| &tail[..i]).unwrap_or_else(|| tail.split_whitespace().next().unwrap_or(tail));
    timestamp_seconds(end)
}
fn progress_percent(line: &str) -> Option<f32> {
    let before = line.split('%').next()?;
    if before.len() == line.len() { return None; }
    let digits = before.trim_end().rsplit(|c: char| !c.is_ascii_digit()).next()?;
    digits.parse::<u32>().ok().filter(|v| *v <= 100).map(|v| v as f32 / 100.0)
}
fn report_whisper_progress(line: &str, total: f64, base: f32, span: f32, tx: &Sender<JobUpdate>) {
    if let Some(done) = segment_end(line) {
        if total > 0.0 {
            let ratio = (done / total).clamp(0.0, 1.0);
            stage(tx, format!("识别语音 {}%  ·  {} / {}", (ratio * 100.0) as u32, clock(done), clock(total)), base + span * ratio as f32);
        }
    } else if let Some(ratio) = progress_percent(line) {
        stage(tx, format!("高速识别 {}%  ·  正在读取、解码并转写", (ratio * 100.0) as u32), base + span * ratio);
    } else if line.contains("Operation finished") {
        log(tx, line.trim().chars().take(120).collect::<String>());
    }
}
/// Run Whisper on a media file or WAV. Faster-Whisper-XXL uses PyAV and can
/// decode the original video directly, avoiding a separate full WAV pass.
fn run_whisper(cfg: &Config, media: &Path, outdir: &Path, total: f64, base: f32, span: f32, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    fs::create_dir_all(outdir).map_err(|e| e.to_string())?;
    if let Ok(olds) = fs::read_dir(outdir) { for old in olds.flatten() { if old.path().extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) { let _ = fs::remove_file(old.path()); } } }
    let mut args: Vec<String> = vec!["--model".into(), cfg.whisper_model.clone(), "--model_dir".into(), cfg.models_dir.clone(), "--language".into(), cfg.language.clone(), "--device".into(), cfg.device.clone(), "--output_format".into(), "srt".into(), "--output_dir".into(), outdir.to_string_lossy().into(), "--verbose".into(), "True".into(), "--vad_filter".into(), "True".into()];
    if cfg.recognition_mode == "fast" { args.extend(["--batched".into(), "--batch_size".into(), "4".into()]); }
    // Batched inference otherwise emits one cue per VAD chunk (often 15–30 s).
    // Split at sentence boundaries and punctuation into readable subtitle cues.
    args.extend(["--sentence".into(), "--max_line_width".into(), "24".into(), "--max_line_count".into(), "1".into(), "--max_comma".into(), "24".into()]);
    args.push(media.to_string_lossy().into());
    stage(tx, if cfg.recognition_mode == "fast" { "高速模式：正在读取并解码媒体，随后批量识别…" } else { "加载模型并识别语音…" }, base);
    let logpath = outdir.join("whisper.log");
    let logfile = fs::File::create(&logpath).map_err(|e| format!("无法创建 Whisper 日志：{e}"))?;
    let mut child = Command::new(cfg.engine_exe()).current_dir(&cfg.engine_dir).args(&args).env("PYTHONUNBUFFERED", "1").stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::from(logfile)).creation_flags(0x08000000).spawn().map_err(|e| format!("无法启动 Whisper：{e}"))?;
    *child_pid.lock().unwrap() = Some(child.id());
    if let Some(stdout) = child.stdout.take() {
        // Batched mode uses carriage-return progress bars; treat both CR and LF
        // as delimiters and drain raw bytes so the pipe can never block.
        let mut reader = BufReader::new(stdout);
        let mut rawlog = fs::File::create(outdir.join("whisper-stdout.log")).ok();
        let mut pending: Vec<u8> = Vec::new();
        let mut buf = [0u8; 2048];
        loop {
            if cancel.load(Ordering::Relaxed) { break; }
            let n = match reader.read(&mut buf) { Ok(0) | Err(_) => break, Ok(n) => n };
            if let Some(f) = rawlog.as_mut() { let _ = f.write_all(&buf[..n]); let _ = f.flush(); }
            pending.extend_from_slice(&buf[..n]);
            while let Some(pos) = pending.iter().position(|b| *b == b'\n' || *b == b'\r') {
                let line: Vec<u8> = pending.drain(..=pos).collect();
                let s = String::from_utf8_lossy(&line[..line.len().saturating_sub(1)]);
                report_whisper_progress(&s, total, base, span, tx);
            }
            if pending.len() > 16384 { let cut = pending.len() - 8192; pending.drain(..cut); }
        }
        if !pending.is_empty() { report_whisper_progress(&String::from_utf8_lossy(&pending), total, base, span, tx); }
    }
    let status = child.wait().map_err(|e| e.to_string())?;
    *child_pid.lock().unwrap() = None;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    let mut found: Vec<PathBuf> = fs::read_dir(outdir).map_err(|e| e.to_string())?.flatten().map(|e| e.path()).filter(|p| p.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false)).collect();
    found.retain(|p| fs::metadata(p).map(|m| m.len()).unwrap_or(0) > 0);
    found.into_iter().next().ok_or_else(|| {
        let detail = fs::read_to_string(&logpath).unwrap_or_default();
        let tail: String = detail.chars().rev().take(400).collect::<String>().chars().rev().collect();
        format!("Whisper 未生成字幕（退出码 {}）：{}", status.code().unwrap_or(-1), tail.trim())
    })
}
fn transcribe(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    if !cfg.engine_ready() { return Err("Whisper 引擎未安装".into()); }
    if !cfg.model_ready() { return Err(format!("模型 {} 未安装", cfg.whisper_model)); }
    let total = probe_duration(&cfg.ffmpeg(), input).unwrap_or(0.0);
    let dir_direct = work.join("out_direct");
    match run_whisper(cfg, input, &dir_direct, total, 0.04, 0.36, cancel, child_pid, tx) {
        Ok(p) => return Ok(p),
        Err(e) if e == "已取消" => return Err(e),
        Err(e) => { log(tx, format!("直接解码不可用（{e}），回退到音轨提取")); }
    }
    stage(tx, "提取音轨", 0.05);
    let wav = extract_audio(cfg, input, work, cancel, child_pid, tx)?;
    run_whisper(cfg, &wav, &work.join("out"), total, 0.17, 0.23, cancel, child_pid, tx)
}

/// Optional complete ASR pipeline from the user-supplied SuperWhisper reference.
/// It runs in its own bundled portable Python environment; we only invoke it as
/// a child process and consume its SRT. Translation and the GUI remain Rust.
fn handle_super_line(s: &str, total: &mut f64, tx: &Sender<JobUpdate>) {
    let s = s.trim_end_matches('\r').trim();
    if s.is_empty() { return; }
    if let Some(v) = s.strip_prefix("Audio duration:") { *total = v.trim().trim_end_matches('s').trim().parse::<f64>().unwrap_or(0.0); }
    if s.contains("ClearVoice enhancement") { stage(tx, "SuperWhisper · ClearVoice 语音增强…", 0.04); }
    else if let Some(v) = s.strip_prefix("[ClearVoice] ") {
        if let Some((a, b)) = v.split_once('/') {
            if let (Ok(a), Ok(b)) = (a.trim().parse::<u32>(), b.trim().parse::<u32>()) {
                if b > 0 { stage(tx, format!("SuperWhisper · ClearVoice 增强 {a}/{b}"), 0.04 + 0.05 * a as f32 / b as f32); }
            }
        } else if v.starts_with("Done in") { log(tx, format!("SuperWhisper · ClearVoice {v}")); }
    } else if s.contains("Silero dual-pass VAD") { stage(tx, "SuperWhisper · Silero 双阈值 VAD 与漏检回扫…", 0.09); }
    else if s.contains("Loading Whisper") { stage(tx, "SuperWhisper · 加载 large-v3-turbo（CUDA float16）…", 0.11); log(tx, "SuperWhisper：加载 large-v3-turbo / CUDA float16".to_string()); }
    else if let Some((idx, n, end)) = parse_super_region(s, "[VAD ") {
        let ratio = if *total > 0.0 { (end / *total).clamp(0.0, 1.0) } else { idx as f64 / n.max(1) as f64 };
        stage(tx, format!("SuperWhisper · VAD 识别 {idx}/{n} · {} / {}", clock(end), clock(*total)), 0.12f32 + 0.24 * ratio as f32);
        if idx == 1 || idx == n || idx % 25 == 0 { log(tx, format!("SuperWhisper VAD {idx}/{n} · 位置 {}", clock(end))); }
    } else if let Some((idx, _n, end)) = parse_super_region(s, "[GAP ") {
        let ratio = if *total > 0.0 { (end / *total).clamp(0.0, 1.0) } else { 0.0 };
        stage(tx, format!("SuperWhisper · 漏检回扫 #{idx} · {} / {}", clock(end), clock(*total)), 0.36f32 + 0.03 * ratio as f32);
    } else if s.contains("Filtering candidates") { stage(tx, "SuperWhisper · 过滤幻觉并去重…", 0.395); }
    else if s.starts_with("Detected language") || s.starts_with("Final subtitle entries") || s.starts_with("Overall speed") || s.contains("[ClearVoice] Done in") { log(tx, format!("SuperWhisper · {s}")); }
}
fn poll_super_output(path: &Path, offset: &mut u64, pending: &mut Vec<u8>, total: &mut f64, tx: &Sender<JobUpdate>) {
    let Ok(mut reader) = fs::File::open(path) else { return; };
    let Ok(meta) = reader.metadata() else { return; };
    if meta.len() <= *offset { return; }
    if reader.seek(SeekFrom::Start(*offset)).is_err() { return; }
    let mut chunk = Vec::new();
    if reader.read_to_end(&mut chunk).is_err() { return; }
    *offset += chunk.len() as u64;
    pending.extend_from_slice(&chunk);
    while let Some(pos) = pending.iter().position(|b| *b == b'\n') {
        let line: Vec<u8> = pending.drain(..=pos).collect();
        handle_super_line(&String::from_utf8_lossy(&line[..line.len().saturating_sub(1)]), total, tx);
    }
}
pub(crate) fn transcribe_superwhisper(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    if !cfg.superwhisper_ready() {
        return Err("SuperWhisper 目录不完整。请在设置中确认目录包含 runtime、app、models/whisper/large-v3-turbo 和 checkpoints/FRCRN_SE_16K。".into());
    }
    let root = cfg.superwhisper_root();
    let python = root.join("runtime").join("python").join("python.exe");
    let script = root.join("app").join("transcribe_video.py");
    let runtime = root.join("runtime");
    let cuda_dir = runtime.join("cuda");
    let python_dir = runtime.join("python");
    let system_root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    // Match the reference launcher's isolated PATH exactly. Appending the
    // system PATH can load a conflicting native library during ClearVoice init.
    let path_parts: Vec<PathBuf> = vec![cuda_dir.clone(), python_dir.clone(), PathBuf::from(&system_root).join("System32"), PathBuf::from(&system_root)];
    let path = std::env::join_paths(path_parts).map_err(|e| e.to_string())?;
    let hf_home = runtime.join("hf_home");
    let log_path = work.join("superwhisper.stderr.log");
    let stdout_path = work.join("superwhisper.stdout.log");
    let _ = fs::File::create(&log_path); let _ = fs::File::create(&stdout_path);
    // A hidden PowerShell launcher starts a tiny Python shim which receives
    // Unicode paths through JSON and redirects real stdout/stderr to files for
    // live Rust polling. This avoids PowerShell 5 non-ASCII argument mangling.
    let wrapper = work.join("superwhisper_bridge.py");
    let paths_file = work.join("superwhisper_paths.json");
    let paths_json = serde_json::json!({"stdout":stdout_path,"stderr":log_path,"script":script,"input":input,"root":root,"app":root.join("app")});
    fs::write(&paths_file, serde_json::to_vec(&paths_json).map_err(|e| e.to_string())?).map_err(|e| format!("无法写入 SuperWhisper 路径配置：{e}"))?;
    let wrapper_text = r#"import os, sys, runpy, json
here = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(here, 'superwhisper_paths.json'), encoding='utf-8'))
out = open(cfg['stdout'], 'w', encoding='utf-8', buffering=1)
err = open(cfg['stderr'], 'w', encoding='utf-8', buffering=1)
os.dup2(out.fileno(), 1)
os.dup2(err.fileno(), 2)
sys.stdout, sys.stderr = out, err
os.environ.pop('CUDA_MODULE_LOADING', None)
script, input_path, work_dir = cfg['script'], cfg['input'], cfg['root']
os.chdir(work_dir)
sys.path.insert(0, os.path.dirname(script))
sys.path.insert(0, cfg['app'])
import jvt_asr.pipeline as sw_pipeline
import jvt_asr.subtitle as sw_subtitle
from pathlib import Path
sw_out = Path(here) / 'sw_out'
sw_out.mkdir(exist_ok=True)
sw_pipeline.OUTPUT_DIR = sw_out
sw_subtitle.OUTPUT_DIR = sw_out
sys.argv = [script, input_path]
runpy.run_path(script, run_name='__main__')
"#;
    fs::write(&wrapper, wrapper_text).map_err(|e| format!("无法写入 SuperWhisper 桥接脚本：{e}"))?;
    let launcher = work.join("superwhisper_launch.ps1");
    let numba_cache = work.join("numba-cache");
    let _ = fs::create_dir_all(&numba_cache);
    // PowerShell 5 mangles non-ASCII -File arguments. Keep the .ps1 itself
    // UTF-8 BOM and hard-code paths there; Python reads Unicode paths from JSON.
    let psq = |p: &Path| p.to_string_lossy().replace('\'', "''");
    let launcher_text = format!("\u{feff}& '{}' '{}'\r\nexit $LASTEXITCODE\r\n", psq(&python), psq(&wrapper));
    fs::write(&launcher, launcher_text).map_err(|e| format!("无法写入 SuperWhisper 启动脚本：{e}"))?;
    let mut cmd = Command::new("powershell.exe");
    cmd.current_dir(&root).args(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]).arg(&launcher)
        .env("PATH", path).env("CUDA_PATH", &cuda_dir).env("HF_HOME", &hf_home)
        .env("HF_HUB_CACHE", hf_home.join("hub")).env("HF_HUB_OFFLINE", "1").env("TRANSFORMERS_OFFLINE", "1")
        .env("HF_HUB_DISABLE_XET", "1").env("PYTHONUNBUFFERED", "1").env("PYTHONIOENCODING", "utf-8").env("PYTHONFAULTHANDLER", "1")
        .env("NUMBA_CACHE_DIR", &numba_cache)
        .env_remove("CUDA_MODULE_LOADING").env_remove("CARGO_HOME").env_remove("CARGO_TARGET_DIR").env_remove("RUSTUP_HOME")
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).creation_flags(0x08000000);
    log(tx, "识别引擎：SuperWhisper（ClearVoice 增强 · Silero 双阈值 VAD · 漏检回扫 · large-v3-turbo）".to_string());
    stage(tx, "SuperWhisper · 正在启动并解码音频…", 0.03);
    let mut child = cmd.spawn().map_err(|e| format!("无法启动 SuperWhisper Python：{e}"))?;
    *child_pid.lock().unwrap() = Some(child.id());
    let mut total = 0.0f64;
    // Redirect to a real file and tail it, so long Torch/ClearVoice startup
    // cannot block on an unread stdout pipe.
    let mut offset = 0u64;
    let mut pending = Vec::new();
    let status = loop {
        poll_super_output(&stdout_path, &mut offset, &mut pending, &mut total, tx);
        if let Some(st) = child.try_wait().map_err(|e| e.to_string())? {
            std::thread::sleep(Duration::from_millis(30));
            poll_super_output(&stdout_path, &mut offset, &mut pending, &mut total, tx);
            if !pending.is_empty() { handle_super_line(&String::from_utf8_lossy(&pending), &mut total, tx); }
            break st;
        }
        if cancel.load(Ordering::Relaxed) {
            let _ = child.kill();
            eprintln!("SuperWhisper child kill requested during cancellation");
        }
        std::thread::sleep(Duration::from_millis(120));
    };
    *child_pid.lock().unwrap() = None;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    if !status.success() {
        let detail = fs::read_to_string(&log_path).unwrap_or_default();
        let tail: String = detail.chars().rev().take(1400).collect::<String>().chars().rev().collect();
        return Err(format!("SuperWhisper 识别失败（退出码 {}）：{}", status.code().unwrap_or(-1), tail.trim()));
    }
    let stem = input.file_stem().unwrap_or_default().to_string_lossy();
    let srt = work.join("sw_out").join(format!("{stem}.ja.srt"));
    if !srt.is_file() { return Err(format!("SuperWhisper 未生成字幕：{}", srt.to_string_lossy())); }
    stage(tx, "SuperWhisper · 识别与清理完成", 0.40);
    log(tx, format!("SuperWhisper 已生成 {} 字节日语字幕。", fs::metadata(&srt).map(|m| m.len()).unwrap_or(0)));
    Ok(srt)
}

fn parse_super_region(line: &str, prefix: &str) -> Option<(usize, usize, f64)> {
    let rest = line.strip_prefix(prefix)?;
    let (tag, tail) = rest.split_once(']')?;
    let (idx, n) = if let Some((a, b)) = tag.trim().split_once('/') {
        (a.trim().parse().ok()?, b.trim().parse().ok()?)
    } else {
        let idx: usize = tag.trim().parse().ok()?;
        (idx, 0)
    };
    let end_text = tail.split_once("-->")?.1.trim().split_whitespace().next()?.trim_end_matches('s');
    Some((idx, n, end_text.parse().ok()?))
}

fn wav_pcm16_to_raw_f32(wav: &Path, raw: &Path) -> Result<(), String> {
    let bytes = fs::read(wav).map_err(|e| format!("读取解码后音频失败：{e}"))?;
    if bytes.len() < 44 || &bytes[0..4] != b"RIFF" || &bytes[8..12] != b"WAVE" { return Err("解码后的 WAV 格式无效".into()); }
    let data = bytes.windows(4).position(|b| b == b"data").ok_or("WAV 缺少 data 块")?;
    if data + 8 > bytes.len() { return Err("WAV data 块不完整".into()); }
    let declared = u32::from_le_bytes([bytes[data + 4], bytes[data + 5], bytes[data + 6], bytes[data + 7]]) as usize;
    let start = data + 8; let end = bytes.len().min(start.saturating_add(declared));
    if end <= start { return Err("解码后的音频为空".into()); }
    let mut out = Vec::with_capacity((end - start) / 2 * 4);
    for c in bytes[start..end].chunks_exact(2) { let sample = i16::from_le_bytes([c[0], c[1]]) as f32 / 32768.0; out.extend_from_slice(&sample.to_le_bytes()); }
    fs::write(raw, out).map_err(|e| format!("写入原生 PCM 失败：{e}"))
}

/// Optional native Rust SuperWhisper pipeline. No Python executable is started.
pub(crate) fn transcribe_superwhisper_native(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    if !cfg.ffmpeg().is_file() { return Err("原生实验引擎需要可用的 ffmpeg.exe 解码音轨（仍未启动 Python）。".into()); }
    if !cfg.superwhisper_native_ready() { return Err("原生实验引擎未就绪：请确认设置中的参考原生库/模型目录及原生运行时目录，并确保 runner、Silero helper、FRCRN 模型文件存在。".into()); }
    let native_model = cfg.native_model_alias().to_string();
    let native_model_dir = cfg.native_model_dir().ok_or_else(|| format!("原生引擎不支持该识别模型：{native_model}。请选择支持日语的多语言模型（large-v3-turbo、large-v3/v2/v1、medium、small、base、tiny）。"))?;
    if !cfg.native_model_ready() { return Err(format!("原生引擎所选识别模型 {native_model} 未下载或不完整。请在上方模型列表选择并安装该多语言模型。")); }
    log(tx, format!("识别引擎：SuperWhisper 原生实验版（Rust；不启动 Python；识别模型 {native_model}。当前字幕分段/置信度未与参考等价，不替代默认内置引擎）"));
    stage(tx, "原生实验 · 解码音频…", 0.03);
    let wav = extract_audio(cfg, input, work, cancel, child_pid, tx)?;
    let raw = work.join("native-input.f32");
    wav_pcm16_to_raw_f32(&wav, &raw)?;
    let _ = fs::remove_file(&wav);
    let srt = work.join("native-runner.srt");
    let _ = fs::remove_file(&srt);
    let log_path = work.join("native-runner.stderr.log");
    let logfile = fs::File::create(&log_path).map_err(|e| format!("无法创建 ffmpeg 日志 {}：{}", log_path.display(), e))?;
    let root = cfg.superwhisper_root();
    let site = root.join("runtime").join("python").join("Lib").join("site-packages");
    let torch = site.join("torch");
    let path = format!("{};{};{};{};{}", site.join("ctranslate2").display(), torch.join("lib").display(), torch.join("bin").display(), root.join("runtime").join("cuda").display(), std::env::var("PATH").unwrap_or_default());
    let mut cmd = Command::new(cfg.native_runner());
    cmd.arg(&raw).arg(&root).arg(cfg.native_frcrn_model()).arg(&srt).arg(cfg.native_silero_helper()).arg(&native_model_dir)
        .current_dir(cfg.native_runtime_dir()).env("PATH", path).env("RUST_BACKTRACE", "0")
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::from(logfile)).creation_flags(0x08000000);
    log(tx, format!("原生实验 · 启动 Rust runner：ClearVoice → Silero → {native_model} → 切句/过滤/SRT"));
    let mut child = cmd.spawn().map_err(|e| format!("无法启动原生 runner：{e}"))?;
    let pid = child.id(); *child_pid.lock().unwrap() = Some(pid);
    if let Some(stdout) = child.stdout.take() {
        let mut reader = BufReader::new(stdout); let mut line = Vec::new();
        loop {
            line.clear();
            match reader.read_until(b'\n', &mut line) {
                Ok(0) | Err(_) => break,
                Ok(_) => {
                    if cancel.load(Ordering::Relaxed) {
                        let _ = Command::new("taskkill.exe").args(["/PID", &pid.to_string(), "/T", "/F"]).creation_flags(0x08000000).stdout(Stdio::null()).stderr(Stdio::null()).status();
                        break;
                    }
                    let s = String::from_utf8_lossy(&line).trim().to_string(); if s.is_empty() { continue; }
                    if s.starts_with("native_turbo") { stage(tx, "原生实验 · CUDA turbo 识别…", 0.30); }
                    else if s.starts_with("native_enhance") { stage(tx, "原生实验 · ClearVoice 增强…", 0.09); }
                    else if s.starts_with("native_silero") || s.starts_with("native_vad") { stage(tx, "原生实验 · Silero / 双阈值 VAD…", 0.14); }
                    else if s.starts_with("native_model turbo") { stage(tx, "原生实验 · 加载 CUDA turbo…", 0.18); }
                    else if s.starts_with("native_done") { stage(tx, "原生实验 · 过滤并输出去重字幕…", 0.38); }
                    log(tx, format!("原生 · {s}"));
                }
            }
        }
    }
    let status = child.wait().map_err(|e| e.to_string())?; *child_pid.lock().unwrap() = None;
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    if !status.success() || !srt.is_file() {
        let detail = fs::read_to_string(&log_path).unwrap_or_default();
        let tail: String = detail.chars().rev().take(360).collect::<String>().chars().rev().collect();
        return Err(format!("原生实验识别失败（退出码 {}）：{}", status.code().unwrap_or(-1), tail.trim()));
    }
    let bytes = fs::metadata(&srt).map(|m| m.len()).unwrap_or(0);
    stage(tx, "原生实验 · 字幕生成完成", 0.40);
    log(tx, format!("原生实验已生成 {} 字节日语字幕。注意：这是实验引擎，分段与参考可能不同。", bytes));
    Ok(srt)
}

fn transcribe_selected(cfg: &Config, input: &Path, work: &Path, cancel: &AtomicBool, child_pid: &Mutex<Option<u32>>, tx: &Sender<JobUpdate>) -> Result<PathBuf, String> {
    if cfg.recognition_engine == "superwhisper" { transcribe_superwhisper(cfg, input, work, cancel, child_pid, tx) }
    else if cfg.recognition_engine == "superwhisper-native" { transcribe_superwhisper_native(cfg, input, work, cancel, child_pid, tx) }
    else { transcribe(cfg, input, work, cancel, child_pid, tx) }
}

fn sidecar_for(input: &Path) -> Option<PathBuf> {
    if input.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) { return None; }
    let stem = input.file_stem()?.to_string_lossy();
    let p = input.parent()?.join(format!("{}.ja.srt", stem));
    if p.is_file() { Some(p) } else { None }
}
fn source_cache_for(input: &Path) -> Option<PathBuf> {
    if input.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) { return None; }
    let meta = fs::metadata(input).ok()?;
    let modified = meta.modified().ok()?.duration_since(std::time::UNIX_EPOCH).ok()?.as_nanos();
    let key = format!("{}\0{}\0{}", input.to_string_lossy(), meta.len(), modified);
    Some(app_dir().join("source-cache").join(format!("{}.ja.srt", sha256(key.as_bytes()))))
}

pub fn run_job(input: PathBuf, cfg: Config, key: String, reuse: bool, cancel: Arc<AtomicBool>, child_pid: Arc<Mutex<Option<u32>>>, tx: Sender<JobUpdate>) -> Result<JobResult, String> {
    let started = Instant::now();
    if !input.is_file() { return Err("找不到输入文件".into()); }
    let reference_engine = matches!(cfg.recognition_engine.as_str(), "superwhisper" | "superwhisper-native");
    let task_model = if cfg.recognition_engine == "superwhisper-native" { format!("{}（SuperWhisper 原生实验）", cfg.native_model_alias()) } else if cfg.recognition_engine == "superwhisper" { "large-v3-turbo（SuperWhisper）".into() } else { cfg.whisper_model.clone() };
    log(&tx, format!("任务配置 · 识别引擎 {} · 模型 {} · 语言 {} · 设备 {} · 识别模式 {} · 翻译模型 {} · 质量模式 {}", cfg.recognition_engine, task_model, if reference_engine { "ja" } else { &cfg.language }, cfg.device, if cfg.recognition_engine == "superwhisper" { "增强+VAD+逐区" } else if cfg.recognition_engine == "superwhisper-native" { "原生增强+VAD+CUDA（实验）" } else { &cfg.recognition_mode }, cfg.model, cfg.quality_mode));
    let temp_root = app_dir().join("temp");
    if let Ok(items) = fs::read_dir(&temp_root) {
        for item in items.flatten() {
            if !item.file_name().to_string_lossy().starts_with("job-") { continue; }
            let path = item.path();
            let newest = fs::read_dir(&path).ok().and_then(|r| r.flatten().filter_map(|f| f.metadata().ok()?.modified().ok()).max());
            if let Some(t) = newest {
                if t.elapsed().map(|d| d.as_secs() > 600).unwrap_or(false) { let _ = fs::remove_dir_all(&path); }
            }
        }
    }
    let work = temp_root.join(format!("job-{}", std::process::id()));
    let _ = fs::remove_dir_all(&work); fs::create_dir_all(&work).map_err(|e| e.to_string())?;
    let direct_srt = input.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false);
    let legacy_sidecar = if direct_srt { None } else { sidecar_for(&input) };
    let source_cache = if direct_srt { None } else { source_cache_for(&input) };
    let reusable_source = legacy_sidecar.clone().or_else(|| source_cache.clone().filter(|p| p.is_file()));
    let mut reused = false;
    let srt_path: PathBuf;
    if direct_srt {
        srt_path = input.clone(); reused = true;
        stage(&tx, "读取字幕", 0.20);
    } else if reuse && reusable_source.is_some() {
        let p = reusable_source.unwrap();
        let old = parse_srt(&String::from_utf8_lossy(&fs::read(&p).map_err(|e| e.to_string())?));
        if !old.is_empty() && !coarse_subtitles(&old) { srt_path = p; reused = true; stage(&tx, "复用日语字幕", 0.22); log(&tx, "已有日语字幕分句足够短，直接复用。"); }
        else {
            if coarse_subtitles(&old) { log(&tx, "检测到旧字幕平均时长超过 8 秒，未重新分句；本次将重新识别。"); }
            srt_path = transcribe_selected(&cfg, &input, &work, &cancel, &child_pid, &tx)?;
        }
    } else {
        srt_path = transcribe_selected(&cfg, &input, &work, &cancel, &child_pid, &tx)?;
    }
    if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
    let raw = fs::read(&srt_path).map_err(|e| e.to_string())?;
    let raw_text = String::from_utf8_lossy(&raw).into_owned();
    let cues = parse_srt(&raw_text);
    if cues.is_empty() { return Err("字幕文件为空或格式无效".into()); }
    log(&tx, format!("字幕解析完成：共 {} 条。", cues.len()));
    // Keep the recognized Japanese source in a private, reusable application cache.
    // Never add a visible .ja.srt beside the video: the user only chose zh/bilingual output.
    if let Some(cache) = &source_cache {
        if srt_path != *cache {
            if let Some(parent) = cache.parent() { fs::create_dir_all(parent).map_err(|e| format!("创建日语原稿缓存目录失败：{e}"))?; }
            fs::copy(&srt_path, cache).map_err(|e| format!("保存日语原稿缓存失败：{e}"))?;
        }
        log(&tx, "日语识别原稿已存入应用缓存（可供下次复用），不会作为视频旁的字幕文件输出。".to_string());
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
    // Migrate the visible intermediate created by versions <=2.6.1 only after
    // requested outputs have been written successfully. Never touch arbitrary .srt files.
    if let (Some(old), Some(cache)) = (legacy_sidecar, source_cache) {
        if old.is_file() && cache.is_file() && fs::read(&old).ok() == fs::read(&cache).ok() {
            if fs::remove_file(&old).is_ok() { log(&tx, "旧版遗留在视频旁的日语中间字幕已移入应用缓存。".to_string()); }
        }
    }
    let warning = fs::read_to_string(work.join("audio.warning.txt")).ok().map(|s| s.trim().to_string()).filter(|s| !s.is_empty());
    let _ = fs::remove_dir_all(&work);
    stage(&tx, "完成", 1.0);
    Ok(JobResult { cues: cues.len(), api_lines, cache_hits: hits, reused, seconds: started.elapsed().as_secs_f32(), outputs, warning })
}

#[derive(Clone, Debug, Default)]
pub struct SrtBatchSummary {
    pub found: usize, pub already_chinese: usize, pub generated_skipped: usize,
    pub translated: usize, pub failed: usize, pub outputs: Vec<PathBuf>, pub failures: Vec<String>,
}

fn srt_name_tag(path: &Path) -> String {
    path.file_stem().and_then(|s| s.to_str()).unwrap_or("").to_ascii_lowercase().rsplit('.').next().unwrap_or("").to_string()
}

fn protected_chinese_output(path: &Path) -> bool {
    let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("").to_ascii_lowercase();
    let tag = stem.rsplit('.').next().unwrap_or("");
    tag == "zh" || tag.starts_with("zh-") || tag.starts_with("zh_") || matches!(tag, "chs" | "cht" | "zho" | "chi")
}

/// Chinese target in the source directory. Replace a trailing language tag
/// such as `.ja` / `.en-US` with `.zh`; otherwise append `.zh`.
pub fn chinese_srt_target(source: &Path) -> Option<PathBuf> {
    let stem = source.file_stem()?.to_str()?;
    let parent = source.parent()?;
    let lower = stem.to_ascii_lowercase();
    let new_stem = match lower.rsplit_once('.') {
        Some((base, tag)) if !base.is_empty() && (2..=12).contains(&tag.len())
            && tag.chars().all(|c| c.is_ascii_alphabetic() || c == '-')
            && tag.chars().any(|c| c.is_ascii_alphabetic()) => format!("{base}.zh"),
        _ => format!("{stem}.zh"),
    };
    Some(parent.join(format!("{new_stem}.srt")))
}

fn decode_srt_bytes(bytes: &[u8]) -> Result<(String, &'static str), String> {
    if bytes.starts_with(&[0xff, 0xfe]) {
        let units: Vec<u16> = bytes[2..].chunks_exact(2).map(|b| u16::from_le_bytes([b[0], b[1]])).collect();
        return String::from_utf16(&units).map(|s| (s, "UTF-16 LE")).map_err(|e| format!("UTF-16解码失败：{e}"));
    }
    if bytes.starts_with(&[0xfe, 0xff]) {
        let units: Vec<u16> = bytes[2..].chunks_exact(2).map(|b| u16::from_be_bytes([b[0], b[1]])).collect();
        return String::from_utf16(&units).map(|s| (s, "UTF-16 BE")).map_err(|e| format!("UTF-16解码失败：{e}"));
    }
    let without_bom = bytes.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(bytes);
    if let Ok(s) = std::str::from_utf8(without_bom) { return Ok((s.to_string(), "UTF-8")); }
    Err("不是有效的 UTF-8 / UTF-16 文本（可能是 Shift_JIS/GBK 等旧编码）；请先转换为 UTF-8，未写入乱码字幕".into())
}

/// Conservative script-based check used to avoid paying to translate files
/// that are already Chinese. Any kana/hangul or non-Han alphabetic text makes
/// the subtitle non-Chinese. A `.ja`/`.jp` filename tag also marks kanji-only
/// Japanese subtitles as non-Chinese.
pub fn subtitle_looks_chinese(path: &Path, text: &str) -> bool {
    let tag = srt_name_tag(path);
    if matches!(tag.as_str(), "ja" | "jp" | "ja-jp") { return false; }
    let (mut han, mut kana, mut hangul, mut other) = (0usize, 0usize, 0usize, 0usize);
    let mut in_tag = false;
    for c in text.chars() {
        if c == '<' || c == '{' { in_tag = true; continue; }
        if c == '>' || c == '}' { in_tag = false; continue; }
        if in_tag { continue; }
        if ('\u{3040}'..='\u{30ff}').contains(&c) { kana += 1; }
        else if ('\u{ac00}'..='\u{d7af}').contains(&c) { hangul += 1; }
        else if ('\u{4e00}'..='\u{9fff}').contains(&c) { han += 1; }
        else if c.is_alphabetic() { other += 1; }
    }
    kana == 0 && hangul == 0 && han >= 2 && han >= other * 2
}

fn collect_srt_files(root: &Path) -> Result<Vec<PathBuf>, String> {
    let mut result = Vec::new(); let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let entries = fs::read_dir(&dir).map_err(|e| format!("读取目录 {} 失败：{e}", dir.display()))?;
        for entry in entries {
            let entry = match entry { Ok(e) => e, Err(e) => return Err(format!("读取目录项失败：{e}")) };
            let path = entry.path(); let ft = match entry.file_type() { Ok(t) => t, Err(_) => continue };
            if ft.is_dir() { stack.push(path); }
            else if ft.is_file() && path.extension().map(|x| x.eq_ignore_ascii_case("srt")).unwrap_or(false) { result.push(path); }
        }
    }
    result.sort_by(|a, b| a.to_string_lossy().to_ascii_lowercase().cmp(&b.to_string_lossy().to_ascii_lowercase()));
    Ok(result)
}

/// Recursively find .srt files, skip generated/Chinese ones, translate all
/// other languages to Simplified Chinese and write `<name>.zh.srt` beside the
/// original. One bad file is recorded and does not abort the directory.
pub fn run_srt_directory_job(root: &Path, cfg: &Config, key: &str, cancel: &AtomicBool, tx: &Sender<JobUpdate>) -> Result<SrtBatchSummary, String> {
    if !root.is_dir() { return Err(format!("字幕目录不存在或不是文件夹：{}", root.display())); }
    if key.trim().is_empty() { return Err("请先配置 DeepSeek API Key".into()); }
    stage(tx, "递归扫描 SRT 文件…", 0.02);
    let files = collect_srt_files(root)?;
    let mut summary = SrtBatchSummary { found: files.len(), ..Default::default() };
    log(tx, format!("扫描目录：{}；递归发现 {} 个 .srt 文件。", root.display(), files.len()));
    if files.is_empty() { stage(tx, "没有发现 SRT 文件", 1.0); return Ok(summary); }
    let total = files.len();
    for (i, path) in files.iter().enumerate() {
        if cancel.load(Ordering::Relaxed) { return Err("已取消".into()); }
        let base = 0.04 + 0.94 * i as f32 / total as f32; let span = 0.94 / total as f32;
        let rel = path.strip_prefix(root).unwrap_or(path);
        if protected_chinese_output(path) { summary.generated_skipped += 1; log(tx, format!("跳过〔中文输出/双语文件〕{rel:?}")); continue; }
        stage(tx, format!("检查 {}/{} · {}", i + 1, total, rel.display()), base);
        let bytes = match fs::read(path) { Ok(b) => b, Err(e) => { summary.failed += 1; let m = format!("读取失败：{e}"); log(tx, format!("失败 {rel:?}：{m}")); summary.failures.push(format!("{}：{m}", path.display())); continue; } };
        let (text, encoding) = match decode_srt_bytes(&bytes) { Ok(x) => x, Err(e) => { summary.failed += 1; log(tx, format!("失败 {rel:?}：{e}")); summary.failures.push(format!("{}：{e}", path.display())); continue; } };
        let cues = parse_srt(&text);
        if cues.is_empty() { summary.failed += 1; let m = "不是有效 SRT 或字幕为空"; log(tx, format!("失败 {rel:?}：{m}")); summary.failures.push(format!("{}：{m}", path.display())); continue; }
        if subtitle_looks_chinese(path, &text) {
            summary.already_chinese += 1; log(tx, format!("跳过〔已是中文〕{rel:?} · {} 条 · {encoding}", cues.len())); continue;
        }
        let Some(target) = chinese_srt_target(path) else { summary.failed += 1; summary.failures.push(format!("{}：无法生成目标文件名", path.display())); continue; };
        if target.as_path() == path.as_path() { summary.failed += 1; summary.failures.push(format!("{}：目标路径与源文件冲突", path.display())); continue; }
        log(tx, format!("开始翻译 {rel:?} · {} 条 · {encoding} → {}", cues.len(), target.file_name().unwrap_or_default().to_string_lossy()));
        match translate_directory_cues(&cues, cfg, key, cancel, tx, base, span) {
            Ok((translations, _, _)) => {
                let rendered = render_zh(&cues, &translations);
                match fs::write(&target, rendered) {
                    Ok(()) => { summary.translated += 1; summary.outputs.push(target.clone()); log(tx, format!("已保存 {}", target.display())); }
                    Err(e) => { summary.failed += 1; let m = format!("写入失败：{e}"); log(tx, format!("失败 {rel:?}：{m}")); summary.failures.push(format!("{}：{m}", path.display())); }
                }
            }
            Err(e) if e == "已取消" => return Err(e),
            Err(e) => { summary.failed += 1; log(tx, format!("翻译失败 {rel:?}：{e}")); summary.failures.push(format!("{}：{e}", path.display())); }
        }
    }
    stage(tx, format!("目录处理完成 · 翻译 {} · 已有中文 {} · 失败 {}", summary.translated, summary.already_chinese, summary.failed), 1.0);
    log(tx, format!("目录完成：发现 {}，新翻译并保存 {}，已是中文 {}，跳过中文命名 {}，失败 {}。", summary.found, summary.translated, summary.already_chinese, summary.generated_skipped, summary.failed));
    Ok(summary)
}

fn chrono_stamp() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs();
    format!("{secs}")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cache_policy_changes_invalidate_translation() {
        let base = Config::default();
        let k = cache_key(&base, "こんにちは", "ctx", "final");
        let mut c = base.clone(); c.glossary = "先輩=前辈".into(); assert_ne!(k, cache_key(&c, "こんにちは", "ctx", "final"));
        let mut c = base.clone(); c.quality_mode = "precise".into(); assert_ne!(k, cache_key(&c, "こんにちは", "ctx", "final"));
        let mut c = base.clone(); c.temperature = 0.3; assert_ne!(k, cache_key(&c, "こんにちは", "ctx", "final"));
        assert_eq!(normalized_glossary(&Config { glossary: "# 注释\n\n 先輩 = 前辈 \n美咲=美咲".into(), ..base }), "先輩 = 前辈\n美咲=美咲");
    }
    #[test]
    fn translation_payload_has_readonly_context_and_targets() {
        let c = Config::default();
        let u = translate_user(&c, &["B".into()], &["A".into()], &["C".into()]).unwrap();
        let v: serde_json::Value = serde_json::from_str(&u).unwrap();
        assert_eq!(v["lines"][0], "B"); assert_eq!(v["context_before"][0], "A"); assert_eq!(v["context_after"][0], "C");
    }
    #[test]
    fn parses_ffmpeg_duration_and_clock() {
        assert_eq!(parse_duration("  Duration: 01:59:11.61, start: 0.000000, bitrate: 123 kb/s").map(|x| x.round()), Some(7152.0));
        assert_eq!(clock(0.0), "00:00"); assert_eq!(clock(3599.0), "59:59"); assert_eq!(clock(7151.6), "01:59:11");
    }
    #[test]
    fn parses_whisper_segment_progress() {
        assert_eq!(segment_end("[00:00:00.000 --> 00:01:30.500]  こんにちは"), Some(90.5));
        assert_eq!(segment_end("[01:02:03.000 --> 01:05:06.250] text"), Some(3906.25));
        assert_eq!(segment_end("not a segment"), None);
        assert_eq!(progress_percent(" 47%|####      | 47/100 [00:10<00:11]"), Some(0.47));
        assert_eq!(progress_percent("no percent"), None);
    }
    #[test]
    fn detects_coarse_subtitles_for_new_sentence_split() {
        let long = Cue { number: "1".into(), timing: "00:00:01,000 --> 00:00:21,000".into(), lines: vec!["a".into()] };
        let short = Cue { number: "2".into(), timing: "00:00:21,000 --> 00:00:24,000".into(), lines: vec!["b".into()] };
        assert_eq!(cue_duration(&long), Some(20.0));
        assert!(coarse_subtitles(&[long.clone()]));
        assert!(!coarse_subtitles(&[long.clone(), short.clone(), short.clone(), short]));
    }
    #[test]
    fn parses_superwhisper_region_progress() {
        assert_eq!(parse_super_region("[VAD 0003/0123] 30.00s --> 45.50s", "[VAD "), Some((3, 123, 45.5)));
        assert_eq!(parse_super_region("[GAP 0002] 60.00s --> 68.00s", "[GAP "), Some((2, 0, 68.0)));
        assert_eq!(parse_super_region("unrelated", "[VAD "), None);
    }
    #[test]
    fn srt_directory_language_detection_and_target_names() {
        assert!(subtitle_looks_chinese(Path::new("movie.srt"), "1\n00:00:01,000 --> 00:00:02,000\n你好，今天过得怎么样？"));
        assert!(!subtitle_looks_chinese(Path::new("movie.srt"), "1\n00:00:01,000 --> 00:00:02,000\nこんにちは、元気ですか？"));
        assert!(!subtitle_looks_chinese(Path::new("movie.srt"), "1\n00:00:01,000 --> 00:00:02,000\nHello, how are you?"));
        // A kanji-only Japanese cue can rely on its truthful language filename tag.
        assert!(!subtitle_looks_chinese(Path::new("movie.ja.srt"), "1\n00:00:01,000 --> 00:00:02,000\n了解"));
        assert!(subtitle_looks_chinese(Path::new("movie.srt"), "1\n00:00:01,000 --> 00:00:02,000\n了解"));
        assert_eq!(chinese_srt_target(Path::new("D:/sub/a.ja.srt")).unwrap(), PathBuf::from("D:/sub/a.zh.srt"));
        assert_eq!(chinese_srt_target(Path::new("D:/sub/a.en-US.srt")).unwrap(), PathBuf::from("D:/sub/a.zh.srt"));
        assert_eq!(chinese_srt_target(Path::new("D:/sub/a.srt")).unwrap(), PathBuf::from("D:/sub/a.zh.srt"));
        assert_eq!(chinese_srt_target(Path::new("D:/sub/a.v2.srt")).unwrap(), PathBuf::from("D:/sub/a.v2.zh.srt"));
        assert!(protected_chinese_output(Path::new("D:/sub/a.zh.srt")));
        assert!(protected_chinese_output(Path::new("D:/sub/a.zh-ja.srt")));
        assert!(!protected_chinese_output(Path::new("D:/sub/a.ja.srt")));
    }
}

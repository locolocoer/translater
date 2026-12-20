use anyhow::{anyhow, Result};
use ct2rs::{ComputeType, Config as Ct2Config, Device as Ct2Device, Whisper, WhisperOptions};
use jpai_postprocess_core::{deduplicate_records, filter_candidates, Record};
use jpai_segment_core::{split_segment_by_word_gaps, write_subtitles, RawRecord};
use jpai_vad_core::*;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;
use tch::{CModule, Device as TchDevice, Tensor};

fn read_f32(path: &Path) -> Result<Vec<f32>> {
    let mut bytes = Vec::new();
    std::fs::File::open(path)?.read_to_end(&mut bytes)?;
    Ok(bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect())
}
fn build_initial_prompt(root: &Path) -> String {
    const BASE: &str = "気持ちいい、イく、イっちゃう、もっと、 やめて、やめないで、欲しい、入れて、 挿入、射精、絶頂、愛撫、舐める、 咥える、喘ぐ、濡れる、果てる";
    let candidates = [root.join("app/jvt_asr/config/ja_adult_vocab.txt"), root.join("app/config/ja_adult_vocab.txt"), root.join("config/ja_adult_vocab.txt")];
    let Some(path) = candidates.iter().find(|p| p.is_file()) else { return BASE.to_string(); };
    let Ok(raw) = std::fs::read_to_string(path) else { return BASE.to_string(); };
    let mut words: Vec<String> = Vec::new();
    for line in raw.trim_start_matches('\u{feff}').lines() {
        let word = line.trim(); if word.is_empty() || word.starts_with('#') || words.iter().any(|w| w == word) { continue; }
        words.push(word.to_string());
    }
    if words.is_empty() { return BASE.to_string(); }
    let mut text = words.join("、");
    if text.chars().count() > 180 {
        let mut kept: Vec<&str> = Vec::new(); let mut length = 0usize;
        for word in &words { let extra = word.chars().count() + usize::from(!kept.is_empty()); if length + extra > 180 { break; } kept.push(word); length += extra; }
        text = kept.join("、");
    }
    format!("{BASE}語彙候補：{text}。")
}
fn decoder_padded_len(t: usize, window: usize, stride: usize) -> usize {
    if t < window { window } else if t < window + stride { window + stride }
    else if (t - window) % stride != 0 { t + (t - ((t - window) / stride) * stride) } else { t }
}
fn enhance_reference(model: &CModule, audio: &[f32], device: TchDevice) -> Result<Vec<f32>> {
    let total = audio.len(); let core = 30 * 16000usize; let context = 16000usize;
    let mut output = vec![0f32; total];
    let chunks = (total + core - 1) / core.max(1);
    for index in 0..chunks {
        let core_start = index * core; let core_end = total.min(core_start + core);
        let ext_start = core_start.saturating_sub(context); let ext_end = total.min(core_end + context);
        let input_len = ext_end - ext_start; let padded_len = decoder_padded_len(input_len, 16000, 12000);
        let mut padded = Vec::with_capacity(padded_len); padded.extend_from_slice(&audio[ext_start..ext_end]); padded.resize(padded_len, 0.0);
        let input = Tensor::from_slice(&padded).to_device(device).reshape([1, padded_len as i64]);
        let started = Instant::now();
        let enhanced = tch::no_grad(|| model.forward_ts(&[input]))?;
        let cpu = enhanced.to_device(TchDevice::Cpu).contiguous();
        let mut values = vec![0f32; cpu.numel()]; cpu.copy_data(&mut values, cpu.numel());
        let crop = core_start - ext_start; let expected = core_end - core_start;
        for i in 0..expected { output[core_start + i] = values.get(crop + i).copied().unwrap_or(0.0); }
        println!("native_clearvoice chunk={}/{} elapsed_ms={}", index + 1, chunks, started.elapsed().as_millis());
    }
    Ok(output)
}
fn silero_probs(path: &Path, enhanced: &[f32], helper: &Path, out: &Path) -> Result<Vec<f32>> {
    let frames = (enhanced.len() + 511) / 512;
    let mut padded = enhanced.to_vec(); padded.resize(frames * 512, 0.0);
    let started = Instant::now();
    let padded_file = out.join("native-vad-input.f32"); let probs = out.join("native-vad-probs.f32");
    { let mut f = std::fs::File::create(&padded_file)?; for v in &padded { f.write_all(&v.to_le_bytes())?; } }
    let status = std::process::Command::new(helper).arg("vad").arg(path).arg(&padded_file).arg(&probs).stdout(std::process::Stdio::null()).status()?;
    if !status.success() { return Err(anyhow!("native Silero helper failed: {status}")); }
    let bytes = std::fs::read(&probs)?;
    let values: Vec<f32> = bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    let _ = std::fs::remove_file(&padded_file); let _ = std::fs::remove_file(&probs);
    println!("native_silero frames={} elapsed_ms={}", frames, started.elapsed().as_millis());
    Ok(values)
}

fn transcribe_region(whisper: &Whisper, audio: &[f32], region: Region, source: &str, prompt: &str) -> Result<Vec<Record>> {
    let start = region.start.max(0) as usize; let end = region.end.min(audio.len() as i64) as usize;
    if end <= start { return Ok(Vec::new()); }
    let sample = &audio[start..end]; let duration = sample.len() as f64 / SAMPLE_RATE as f64; let offset = start as f64 / SAMPLE_RATE as f64;
    let started = Instant::now();
    let segments = whisper.generate_segments_with_prompt(sample, Some("ja"), &WhisperOptions { beam_size: 5, ..Default::default() }, Some(prompt))?;
    println!("native_turbo region={}..{} segments={} elapsed_ms={}", start, end, segments.len(), started.elapsed().as_millis());
    let mut records = Vec::new();
    for seg in &segments {
        let words = seg.words.as_deref().unwrap_or(&[]);
        let avg_logprob = if words.is_empty() { -10.0 } else { words.iter().map(|w| (w.probability.max(1e-6) as f64).ln()).sum::<f64>() / words.len() as f64 };
        let native_seg = jpai_segment_core::Segment { start: seg.start as f64, end: seg.end as f64, text: seg.text.clone(), words: words.iter().map(|w| jpai_segment_core::Word { start: w.start as f64, end: w.end as f64, word: w.word.clone() }).collect() };
        let raw: Vec<RawRecord> = split_segment_by_word_gaps(&native_seg, offset, duration, source);
        for r in raw {
            records.push(Record { avg_logprob, no_speech_prob: 0.0, compression_ratio: 0.0, source: source.into(), start: r.start, end: r.end, text: r.text });
        }
    }
    Ok(records)
}

fn run() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 { return Err(anyhow!("usage: jpai-native-runner <audio.f32> <superwhisper-root> <frcrn_traced.pt> <output.srt>")); }
    let audio = read_f32(Path::new(&args[1]))?;
    let root = PathBuf::from(&args[2]);
    let traced = PathBuf::from(&args[3]);
    let out = PathBuf::from(&args[4]);
    println!("native_start samples={} seconds={:.2}", audio.len(), audio.len() as f32 / 16000.0);

    let torch_lib = root.join("runtime/python/Lib/site-packages/torch/lib");
    let cuda_lib = unsafe { libloading::Library::new(torch_lib.join("torch_cuda.dll"))? };
    std::mem::forget(cuda_lib); // Torch global destructors still reference this DLL.
    let started = Instant::now();
    let frcrn = CModule::load_on_device(&traced, TchDevice::Cuda(0))?;
    println!("native_model frcrn_load_ms={}", started.elapsed().as_millis());
    let started = Instant::now();
    let enhanced = enhance_reference(&frcrn, &audio, TchDevice::Cuda(0))?;
    println!("native_enhance_ms={} samples={}", started.elapsed().as_millis(), enhanced.len());
    drop(frcrn);

    let helper = PathBuf::from(std::env::args().nth(5).ok_or_else(|| anyhow!("missing native Silero helper path"))?);
    let silero = root.join("runtime/python/Lib/site-packages/faster_whisper/assets/silero_vad_v6.onnx");
    let probs = silero_probs(&silero, &enhanced, &helper, out.parent().unwrap_or(Path::new(".")))?;
    let primary = regions_from_probs(&probs, audio.len(), VadConfig::PRIMARY);
    let sensitive = regions_from_probs(&probs, audio.len(), VadConfig::SENSITIVE);
    let mut all = primary.clone(); all.extend_from_slice(&sensitive);
    let regions = combine(all);
    println!("native_vad primary={} sensitive={} combined={} primary_first={:?} gap_ms={}", primary.len(), sensitive.len(), regions.len(), primary.first(), started.elapsed().as_millis());

    let started = Instant::now();
    // Optional sixth argument selects any multilingual CTranslate2 Whisper model.
    // Keep the old five-argument behavior for bundled/reference turbo compatibility.
    let model_dir = std::env::args().nth(6).map(PathBuf::from).unwrap_or_else(|| root.join("models/whisper/large-v3-turbo"));
    println!("native_model_choice path={}", model_dir.display());
    let whisper = Whisper::new(&model_dir, Ct2Config { device: Ct2Device::CUDA, compute_type: ComputeType::FLOAT16, ..Default::default() })?;
    let prompt = build_initial_prompt(&root);
    println!("native_prompt chars={} vocab_file_found={}", prompt.chars().count(), prompt.contains("語彙候補："));
    println!("native_model turbo_load_ms={}", started.elapsed().as_millis());
    let mut candidates = Vec::new();
    for region in &regions { candidates.extend(transcribe_region(&whisper, &audio, *region, "VAD-ASR", &prompt)?); }
    for (s, e) in recovery_windows(audio.len(), &regions) {
        if has_recoverable_energy(&audio[s..e]) {
            candidates.extend(transcribe_region(&whisper, &audio, Region { start: s as i64, end: e as i64 }, "WINDOW-ASR", &prompt)?);
        }
    }
    let (kept, rejected) = filter_candidates(&candidates);
    let final_records = deduplicate_records(&kept);
    println!("native_done candidates={} kept={} rejected={:?} final={}", candidates.len(), kept.len(), rejected, final_records.len());
    let raw: Vec<RawRecord> = final_records.into_iter().map(|r| RawRecord { start: r.start, end: r.end, text: r.text, source: r.source }).collect();
    let mut f = std::fs::File::create(out)?; f.write_all(write_subtitles(&raw, true).as_bytes())?;
    Ok(())
}
fn main() { if let Err(e) = run() { eprintln!("native_error {e:#}"); std::process::exit(1); } }

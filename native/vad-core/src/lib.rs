//! Pure Rust port of the reference SuperWhisper Silero region logic.

pub const SAMPLE_RATE: usize = 16_000;
pub const WINDOW_SAMPLES: usize = 512;
pub const MERGE_GAP_SAMPLES: i64 = 2_400; // VAD_MERGE_GAP_MS = 150
pub const MAX_REGION_SECONDS: usize = 15;
pub const MAX_REGION_SAMPLES: i64 = (SAMPLE_RATE * MAX_REGION_SECONDS) as i64;
pub const RECOVERY_MIN_GAP_SECONDS: f64 = 0.8;
pub const RECOVERY_WINDOW_SECONDS: f64 = 8.0;
pub const RECOVERY_OVERLAP_SECONDS: f64 = 2.0;
pub const RECOVERY_MIN_RMS: f32 = 0.0005;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Region { pub start: i64, pub end: i64 }

#[derive(Clone, Copy, Debug)]
pub struct VadConfig {
    pub threshold: f32,
    pub neg_threshold: Option<f32>,
    pub min_speech_duration_ms: usize,
    pub min_silence_duration_ms: usize,
    pub speech_pad_ms: usize,
    pub max_speech_duration_s: f64,
}
impl VadConfig {
    pub const PRIMARY: Self = Self { threshold: 0.35, neg_threshold: None, min_speech_duration_ms: 120, min_silence_duration_ms: 350, speech_pad_ms: 500, max_speech_duration_s: 15.0 };
    pub const SENSITIVE: Self = Self { threshold: 0.18, neg_threshold: None, min_speech_duration_ms: 80, min_silence_duration_ms: 250, speech_pad_ms: 700, max_speech_duration_s: 15.0 };
}

/// State-machine port of faster-whisper `get_speech_timestamps`.
pub fn regions_from_probs(probs: &[f32], audio_samples: usize, cfg: VadConfig) -> Vec<Region> {
    let threshold = cfg.threshold;
    let neg_threshold = cfg.neg_threshold.unwrap_or((threshold - 0.15).max(0.01));
    let min_speech_samples = SAMPLE_RATE as f64 * cfg.min_speech_duration_ms as f64 / 1000.0;
    let speech_pad_samples = SAMPLE_RATE as f64 * cfg.speech_pad_ms as f64 / 1000.0;
    let max_speech_samples = SAMPLE_RATE as f64 * cfg.max_speech_duration_s - WINDOW_SAMPLES as f64 - 2.0 * speech_pad_samples;
    let min_silence_samples = SAMPLE_RATE as f64 * cfg.min_silence_duration_ms as f64 / 1000.0;
    let min_silence_at_max = SAMPLE_RATE as f64 * 98.0 / 100.0;
    let mut triggered = false;
    let mut temp_end: i64 = 0;
    let mut prev_end: i64 = 0;
    let mut next_start: i64 = 0;
    let mut current_start: Option<i64> = None;
    let mut speeches: Vec<Region> = Vec::new();
    for (i, &prob) in probs.iter().enumerate() {
        let at = (WINDOW_SAMPLES * i) as i64;
        if prob >= threshold && temp_end != 0 {
            temp_end = 0;
            if next_start < prev_end { next_start = at; }
        }
        if prob >= threshold && !triggered {
            triggered = true;
            current_start = Some(at);
            continue;
        }
        if triggered && (at - current_start.unwrap_or(at)) as f64 > max_speech_samples {
            if prev_end != 0 {
                speeches.push(Region { start: current_start.unwrap_or(0), end: prev_end });
                current_start = None;
                if next_start < prev_end { triggered = false; } else { current_start = Some(next_start); }
                prev_end = 0; next_start = 0; temp_end = 0;
            } else {
                speeches.push(Region { start: current_start.unwrap_or(0), end: at });
                current_start = None; prev_end = 0; next_start = 0; temp_end = 0; triggered = false;
                continue;
            }
        }
        if prob < neg_threshold && triggered {
            if temp_end == 0 { temp_end = at; }
            if (at - temp_end) as f64 > min_silence_at_max { prev_end = temp_end; }
            if ((at - temp_end) as f64) < min_silence_samples { continue; }
            let start = current_start.unwrap_or(0);
            if (temp_end - start) as f64 > min_speech_samples { speeches.push(Region { start, end: temp_end }); }
            current_start = None; prev_end = 0; next_start = 0; temp_end = 0; triggered = false;
            continue;
        }
    }
    if let Some(start) = current_start {
        if (audio_samples as i64 - start) as f64 > min_speech_samples {
            speeches.push(Region { start, end: audio_samples as i64 });
        }
    }
    let len = speeches.len();
    for i in 0..len {
        let pad = speech_pad_samples as i64;
        if i == 0 { speeches[i].start = (speeches[i].start - pad).max(0); }
        if i + 1 != len {
            let silence = speeches[i + 1].start - speeches[i].end;
            if silence < 2 * pad {
                speeches[i].end += silence / 2;
                speeches[i + 1].start = (speeches[i + 1].start - silence / 2).max(0);
            } else {
                speeches[i].end = (speeches[i].end + pad).min(audio_samples as i64);
                speeches[i + 1].start = (speeches[i + 1].start - pad).max(0);
            }
        } else {
            speeches[i].end = (speeches[i].end + pad).min(audio_samples as i64);
        }
    }
    speeches
}

/// Union primary + sensitive, merge close regions, then split at 15 seconds.
pub fn combine(mut regions: Vec<Region>) -> Vec<Region> {
    if regions.is_empty() { return regions; }
    regions.sort_by_key(|r| (r.start, r.end));
    let mut merged: Vec<Region> = Vec::new();
    let mut start = regions[0].start;
    let mut end = regions[0].end;
    for r in regions.into_iter().skip(1) {
        if r.start <= end || (r.start - end <= MERGE_GAP_SAMPLES && r.end - start <= MAX_REGION_SAMPLES) {
            end = end.max(r.end);
        } else {
            merged.push(Region { start, end });
            start = r.start; end = r.end;
        }
    }
    merged.push(Region { start, end });
    let mut chunks = Vec::new();
    for r in merged {
        let mut s = r.start;
        while r.end - s > MAX_REGION_SAMPLES {
            chunks.push(Region { start: s, end: s + MAX_REGION_SAMPLES });
            s += MAX_REGION_SAMPLES;
        }
        if r.end > s { chunks.push(Region { start: s, end: r.end }); }
    }
    chunks
}

pub fn uncovered_gaps(total_samples: usize, regions: &[Region]) -> Vec<(usize, usize)> {
    let min_gap = (RECOVERY_MIN_GAP_SECONDS * SAMPLE_RATE as f64) as usize;
    let mut sorted = regions.to_vec();
    sorted.sort_by_key(|r| r.start);
    let mut cursor = 0usize;
    let mut gaps = Vec::new();
    for r in sorted {
        let start = r.start.max(0).min(total_samples as i64) as usize;
        let end = r.end.max(r.start).min(total_samples as i64) as usize;
        if start >= cursor && start - cursor >= min_gap { gaps.push((cursor, start)); }
        cursor = cursor.max(end);
    }
    if total_samples.saturating_sub(cursor) >= min_gap { gaps.push((cursor, total_samples)); }
    gaps
}

pub fn recovery_windows(total_samples: usize, regions: &[Region]) -> Vec<(usize, usize)> {
    let window = (RECOVERY_WINDOW_SECONDS * SAMPLE_RATE as f64) as usize;
    let overlap = (RECOVERY_OVERLAP_SECONDS * SAMPLE_RATE as f64) as usize;
    let step = window.saturating_sub(overlap).max(1);
    let mut out = Vec::new();
    for (gap_start, gap_end) in uncovered_gaps(total_samples, regions) {
        let mut start = gap_start;
        while start < gap_end {
            let end = gap_end.min(start + window);
            if end > start { out.push((start, end)); }
            if end >= gap_end { break; }
            start += step;
        }
    }
    out
}

pub fn has_recoverable_energy(audio: &[f32]) -> bool {
    if audio.is_empty() { return false; }
    let mean = audio.iter().map(|&x| (x as f64) * (x as f64)).sum::<f64>() / audio.len() as f64;
    let rms = mean.sqrt() as f32;
    let peak = audio.iter().fold(0f32, |a, &x| a.max(x.abs()));
    rms >= RECOVERY_MIN_RMS || peak >= RECOVERY_MIN_RMS * 4.0
}

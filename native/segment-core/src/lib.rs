//! Pure Rust port of SuperWhisper asr._split_segment_by_word_gaps + subtitle.py.
use serde::{Deserialize, Serialize};

pub const WORD_GAP_SPLIT_SECONDS: f64 = 0.45;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Word { pub start: f64, pub end: f64, pub word: String }
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Segment { pub start: f64, pub end: f64, pub text: String, pub words: Vec<Word> }
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct RawRecord { pub start: f64, pub end: f64, pub text: String, pub source: String }

fn compact(s: &str) -> String { s.chars().filter(|c| !c.is_whitespace()).collect() }
fn fallback(segment: &Segment, offset: f64, source: &str) -> Vec<RawRecord> {
    vec![RawRecord { start: offset + segment.start.max(0.0), end: offset + segment.end, text: segment.text.clone(), source: source.into() }]
}

pub fn split_segment_by_word_gaps(segment: &Segment, time_offset: f64, duration: f64, source: &str) -> Vec<RawRecord> {
    let text = segment.text.trim();
    if text.is_empty() { return Vec::new(); }
    if segment.start < -0.05 || segment.end <= segment.start || segment.end > duration + 0.5 { return Vec::new(); }
    if segment.words.is_empty() { return fallback(segment, time_offset, source); }
    let mut aligned: Vec<(f64, f64, &str)> = Vec::new();
    for w in &segment.words {
        let t = w.word.trim();
        if t.is_empty() || w.start < segment.start - 0.15 || w.end <= w.start || w.end > segment.end + 0.15 { continue; }
        aligned.push((w.start, w.end, t));
    }
    if aligned.is_empty() { return fallback(segment, time_offset, source); }
    aligned.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal)));
    let mut groups: Vec<Vec<(f64, f64, &str)>> = Vec::new();
    for item in aligned {
        let split = groups.last().and_then(|g| g.last()).map(|prev| item.0 - prev.1 >= WORD_GAP_SPLIT_SECONDS).unwrap_or(true);
        if split { groups.push(vec![item]); } else { groups.last_mut().unwrap().push(item); }
    }
    let mut records: Vec<RawRecord> = Vec::new();
    for group in groups {
        let text: String = group.iter().map(|x| x.2).collect::<Vec<_>>().join("").trim().to_string();
        if text.is_empty() { continue; }
        let start = group[0].0.max(0.0);
        let end = group.last().unwrap().1.min(duration);
        if end <= start { continue; }
        records.push(RawRecord { start: time_offset + start, end: time_offset + end, text, source: source.into() });
    }
    let reconstructed: String = records.iter().map(|r| r.text.as_str()).collect();
    if records.is_empty() || compact(&reconstructed) != compact(text) { return fallback(segment, time_offset, source); }
    records
}

pub fn format_timestamp(seconds: f64) -> String {
    let mut milliseconds = (seconds.max(0.0) * 1000.0).round_ties_even() as i64;
    let hours = milliseconds / 3_600_000; milliseconds %= 3_600_000;
    let minutes = milliseconds / 60_000; milliseconds %= 60_000;
    let secs = milliseconds / 1000; milliseconds %= 1000;
    format!("{hours:02}:{minutes:02}:{secs:02},{milliseconds:03}")
}
pub fn write_subtitles(records: &[RawRecord], with_bom: bool) -> String {
    let mut out = String::new();
    if with_bom { out.push('\u{feff}'); }
    for (i, r) in records.iter().enumerate() {
        out.push_str(&format!("{}\n{} --> {}\n{}\n\n", i + 1, format_timestamp(r.start), format_timestamp(r.end), r.text.trim()));
    }
    out
}

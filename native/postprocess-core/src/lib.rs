//! Pure Rust port of SuperWhisper's ASR candidate filters and overlap dedupe.
use serde::{Deserialize, Serialize};
use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap, HashSet};
use unicode_normalization::UnicodeNormalization;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Record {
    pub avg_logprob: f64,
    pub no_speech_prob: f64,
    pub compression_ratio: f64,
    pub source: String,
    pub start: f64,
    pub end: f64,
    pub text: String,
}

pub fn normalize_japanese(text: &str) -> String {
    text.nfkc().collect::<String>().to_lowercase().chars().filter(|&c| {
        c.is_alphanumeric() || ('\u{3040}'..='\u{30ff}').contains(&c) || ('\u{4e00}'..='\u{9fff}').contains(&c)
    }).collect()
}
fn is_prompt_echo(text: &str) -> bool {
    let n = normalize_japanese(text);
    ["文字起こししてください", "文字起こしてください", "音声の発音"].iter().any(|p| n.starts_with(p))
}
fn is_pathological_repetition(text: &str) -> bool {
    if is_prompt_echo(text) { return true; }
    let n: Vec<char> = normalize_japanese(text).chars().collect();
    for unit in 2..=12usize {
        for start in 0..n.len() {
            if start + 3 * unit > n.len() { break; }
            let first = &n[start..start + unit];
            if (1..3).all(|k| &n[start + k * unit..start + (k + 1) * unit] == first) { return true; }
        }
    }
    if text.contains('\u{fffd}') { return true; }
    if n.len() < 8 { return false; }
    let mut counts: HashMap<char, usize> = HashMap::new();
    for &c in &n { *counts.entry(c).or_default() += 1; }
    if counts.len() <= 3 && counts.values().copied().max().unwrap_or(0) as f64 / n.len() as f64 >= 0.78 { return true; }
    let mut compact: Vec<char> = Vec::new();
    let mut i = 0;
    while i < n.len() {
        compact.push(n[i]);
        if i + 1 < n.len() && n[i + 1] == n[i] { compact.push(n[i]); i += 2; } else { i += 1; }
        while i < n.len() && n[i] == *compact.last().unwrap() { i += 1; }
    }
    compact.len() <= 4 && n.len() >= 10
}
fn boilerplate() -> &'static [&'static str] {
    // Kept as normalized literals, verified against the reference function in tests.
    &["ご視聴ありがとうございました", "ご覧いただきありがとうございました", "ご清聴ありがとうございました", "ご視聴ありがとうござい"]
}
fn is_boilerplate_hallucination(r: &Record) -> bool {
    let n = normalize_japanese(&r.text);
    if !boilerplate().iter().any(|p| *p == n) { return false; }
    r.no_speech_prob >= 0.60 || (r.no_speech_prob >= 0.35 && r.avg_logprob <= -0.50) || (r.end - r.start >= 6.0 && r.no_speech_prob >= 0.25 && r.avg_logprob <= -0.30)
}
fn repeated_boilerplate(records: &[Record]) -> HashSet<usize> {
    let mut by_phrase: BTreeMap<String, Vec<(f64, f64, usize)>> = BTreeMap::new();
    for (i, r) in records.iter().enumerate() {
        let p = normalize_japanese(&r.text);
        if boilerplate().iter().any(|x| *x == p) && r.end > r.start { by_phrase.entry(p).or_default().push((r.start, r.end, i)); }
    }
    let mut rejected = HashSet::new();
    for (_, mut rows) in by_phrase {
        rows.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(Ordering::Equal).then(a.1.partial_cmp(&b.1).unwrap_or(Ordering::Equal)));
        let mut clusters: Vec<(f64, Vec<usize>)> = Vec::new();
        for (start, end, index) in rows {
            if clusters.last().map(|(e, _)| start > *e + 2.0).unwrap_or(true) { clusters.push((end, vec![index])); }
            else { let c = clusters.last_mut().unwrap(); c.0 = c.0.max(end); c.1.push(index); }
        }
        if clusters.len() >= 2 { for (_, ids) in clusters { rejected.extend(ids); } }
    }
    rejected
}
fn adjacent_boilerplate(records: &[Record]) -> HashSet<usize> {
    let mut ordered: Vec<usize> = (0..records.len()).collect();
    ordered.sort_by(|&a, &b| records[a].start.partial_cmp(&records[b].start).unwrap_or(Ordering::Equal).then(records[a].end.partial_cmp(&records[b].end).unwrap_or(Ordering::Equal)));
    let mut rejected = HashSet::new();
    for pos in 1..ordered.len() {
        let prev = &records[ordered[pos - 1]]; let curr = &records[ordered[pos]];
        let pt = normalize_japanese(&prev.text); let ct = normalize_japanese(&curr.text);
        if !boilerplate().iter().any(|x| *x == pt) || ct != pt { continue; }
        let gap = curr.start - prev.end;
        if (-0.10..=0.50).contains(&gap) && (prev.end - prev.start >= 1.0 || curr.end - curr.start >= 3.0) { rejected.insert(ordered[pos - 1]); rejected.insert(ordered[pos]); }
    }
    rejected
}

pub fn filter_candidates(records: &[Record]) -> (Vec<Record>, BTreeMap<String, usize>) {
    let mut rejected: BTreeMap<String, usize> = ["empty","repetition","window_confidence","boilerplate_hallucination","repeated_boilerplate","invalid"].iter().map(|s| (s.to_string(),0)).collect();
    let adjacent = adjacent_boilerplate(records); let repeated = repeated_boilerplate(records);
    let mut kept = Vec::new();
    for (i, r) in records.iter().enumerate() {
        let text = r.text.trim(); let duration = r.end - r.start;
        if text.is_empty() || duration <= 0.0 { *rejected.get_mut("empty").unwrap() += 1; continue; }
        if is_pathological_repetition(text) { *rejected.get_mut("repetition").unwrap() += 1; continue; }
        if repeated.contains(&i) { *rejected.get_mut("repeated_boilerplate").unwrap() += 1; continue; }
        if adjacent.contains(&i) || is_boilerplate_hallucination(r) { *rejected.get_mut("boilerplate_hallucination").unwrap() += 1; continue; }
        if r.source == "WINDOW-ASR" {
            let bad = r.no_speech_prob > 0.60 || r.avg_logprob < -1.0 || r.compression_ratio > 2.8;
            let long_weak = duration >= 6.8 && r.avg_logprob < -0.65 && r.no_speech_prob > 0.30;
            if bad || long_weak { *rejected.get_mut("window_confidence").unwrap() += 1; continue; }
        }
        kept.push(r.clone());
    }
    (kept, rejected)
}
fn quality(r: &Record) -> (i32, f64, f64, f64, usize) {
    (if r.source == "VAD-ASR" {2} else {1}, -r.no_speech_prob, r.avg_logprob, -r.compression_ratio, normalize_japanese(&r.text).chars().count())
}
fn longest_match(a: &[char], b: &[char]) -> (usize, usize, usize) {
    let (mut best_i, mut best_j, mut best) = (0,0,0);
    for i in 0..a.len() {
        for j in 0..b.len() {
            let mut k = 0;
            while i + k < a.len() && j + k < b.len() && a[i + k] == b[j + k] { k += 1; }
            if k > best { best = k; best_i = i; best_j = j; }
        }
    }
    (best_i, best_j, best)
}
fn matching_chars(a: &[char], b: &[char]) -> usize {
    let (i,j,k) = longest_match(a,b); if k == 0 { return 0; }
    k + matching_chars(&a[..i], &b[..j]) + matching_chars(&a[i+k..], &b[j+k..])
}
fn sequence_ratio(a: &str,b: &str) -> f64 {
    let a:Vec<char>=a.chars().collect(); let b:Vec<char>=b.chars().collect(); if a.is_empty()&&b.is_empty(){return 1.0;} 2.0*matching_chars(&a,&b) as f64/(a.len()+b.len()) as f64
}
fn same_event(a:&Record,b:&Record)->bool {
    let at=normalize_japanese(&a.text); let bt=normalize_japanese(&b.text); if at.is_empty()||bt.is_empty(){return false;}
    let intersection=(a.end.min(b.end)-a.start.max(b.start)).max(0.0); if intersection<=0.0{return false;}
    let ad=(a.end-a.start).max(0.05);let bd=(b.end-b.start).max(0.05);let shorter=intersection/ad.min(bd);
    let union=a.end.max(b.end)-a.start.min(b.start);let iou=intersection/union.max(0.05);let start_delta=(a.start-b.start).abs();
    let similarity=sequence_ratio(&at,&bt);let minlen=at.chars().count().min(bt.chars().count());
    let containment=at.contains(&bt)||bt.contains(&at);let text_match=similarity>=0.78||(containment&&minlen>=3);
    let temporal=shorter>=0.45||(iou>=0.25&&start_delta<=2.5);text_match&&temporal
}
pub fn deduplicate_records(records:&[Record])->Vec<Record>{
    let mut ordered=records.to_vec();ordered.sort_by(|a,b|a.start.partial_cmp(&b.start).unwrap_or(Ordering::Equal).then(a.end.partial_cmp(&b.end).unwrap_or(Ordering::Equal)));
    let mut kept:Vec<Record>=Vec::new();
    for cand in ordered {
        let mut duplicate=None;
        for index in (0..kept.len()).rev(){
            let existing=&kept[index];if existing.end<cand.start-3.0{break;}
            if same_event(&cand,existing){duplicate=Some(index);break;}
        }
        if let Some(index)=duplicate{if quality(&cand)>quality(&kept[index]){kept[index]=cand;}}else{kept.push(cand);}
    }
    kept.sort_by(|a,b|a.start.partial_cmp(&b.start).unwrap_or(Ordering::Equal).then(a.end.partial_cmp(&b.end).unwrap_or(Ordering::Equal)));kept
}

use jpai_segment_core::*;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let raw = std::fs::read_to_string(&args[1]).unwrap();
    // Accept either the full ct2rs probe output (segments) or one Segment object.
    let value: serde_json::Value = serde_json::from_str(&raw).unwrap();
    let segments: Vec<Segment> = if value.is_array() { serde_json::from_value(value).unwrap() } else { vec![serde_json::from_value(value).unwrap()] };
    let duration: f64 = args[2].parse().unwrap();
    let mut records = Vec::new();
    for seg in &segments { records.extend(split_segment_by_word_gaps(seg, 0.0, duration, "VAD-ASR")); }
    std::fs::write(&args[3], serde_json::to_vec_pretty(&records).unwrap()).unwrap();
    std::fs::write(&args[4], write_subtitles(&records, true)).unwrap();
    println!("segments={} split_records={}", segments.len(), records.len());
}

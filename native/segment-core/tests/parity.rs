use jpai_segment_core::*;

#[test]
fn native_ct2rs_words_split_and_srt_match_reference() {
    let segments: Vec<Segment> = serde_json::from_str(include_str!("data/ct2-aligned-full.json")).unwrap();
    let expected: Vec<serde_json::Value> = serde_json::from_str(include_str!("data/expected-segment-records.json")).unwrap();
    let duration = 16.95;
    let mut got = Vec::new();
    for s in &segments { got.extend(split_segment_by_word_gaps(s, 0.0, duration, "VAD-ASR")); }
    assert_eq!(got.len(), expected.len());
    for (a, b) in got.iter().zip(expected.iter()) {
        assert_eq!(a.start, b["start"].as_f64().unwrap());
        assert_eq!(a.end, b["end"].as_f64().unwrap());
        assert_eq!(a.text, b["text"].as_str().unwrap());
        assert_eq!(a.source, "VAD-ASR");
    }
    assert_eq!(write_subtitles(&got, true), include_str!("data/expected-segment.srt"));
}

#[test]
fn gap_boundary_and_reconstruction_fallback() {
    let segment = Segment { start: 0.0, end: 3.0, text: "あいしん".into(), words: vec![
        Word { start: 0.0, end: 0.5, word: "あ".into() },
        Word { start: 0.96, end: 1.2, word: "い".into() }, // gap .46 -> split at >= .45
        Word { start: 1.3, end: 1.5, word: "し".into() },
        Word { start: 1.6, end: 1.8, word: "ん".into() },
    ] };
    let r = split_segment_by_word_gaps(&segment, 10.0, 3.0, "VAD-ASR");
    assert_eq!(r.len(), 2);
    assert_eq!((r[0].start, r[0].end), (10.0, 10.5));
    assert_eq!(r[1].text, "いしん");
    let mut broken = segment.clone();
    broken.text = "いいい".into(); // word texts cannot reconstruct original -> fallback
    let fb = split_segment_by_word_gaps(&broken, 10.0, 3.0, "VAD-ASR");
    assert_eq!(fb.len(), 1);
    assert_eq!(fb[0].text, "いいい");
    assert_eq!(format_timestamp(3725.001), "01:02:05,001");
    assert_eq!(format_timestamp(3600.0), "01:00:00,000");
}

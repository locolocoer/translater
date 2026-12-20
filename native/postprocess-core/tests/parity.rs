use jpai_postprocess_core::*;

fn parse(s: &str) -> Vec<Record> { serde_json::from_str(s).unwrap() }

#[test]
fn real_superwhisper_candidates_match_reference() {
    let input = parse(include_str!("data/candidates.json"));
    let (kept, rejected) = filter_candidates(&input);
    let expected_rejected: std::collections::BTreeMap<String, usize> = serde_json::from_str(include_str!("data/rejected.json")).unwrap();
    assert_eq!(rejected, expected_rejected);
    assert_eq!(kept, parse(include_str!("data/filtered.json")));
    let final_records = deduplicate_records(&kept);
    assert_eq!(final_records, parse(include_str!("data/final-records.json")));
}

#[test]
fn synthetic_filter_and_dedupe_branches_match_reference() {
    let input = parse(include_str!("data/synth-input.json"));
    let (kept, rejected) = filter_candidates(&input);
    let expected_rejected: std::collections::BTreeMap<String, usize> = serde_json::from_str(include_str!("data/synth-rejected.json")).unwrap();
    assert_eq!(rejected, expected_rejected);
    assert_eq!(kept, parse(include_str!("data/synth-filtered.json")));
    assert_eq!(deduplicate_records(&kept), parse(include_str!("data/synth-final.json")));
}

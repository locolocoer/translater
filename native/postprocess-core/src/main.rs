use jpai_postprocess_core::*;
use std::path::Path;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let records: Vec<Record> = serde_json::from_slice(&std::fs::read(&args[1]).unwrap()).unwrap();
    let out = Path::new(&args[2]);
    let (kept, rejected) = filter_candidates(&records);
    let final_records = deduplicate_records(&kept);
    std::fs::write(out.join("rust-filtered.json"), serde_json::to_vec_pretty(&kept).unwrap()).unwrap();
    std::fs::write(out.join("rust-rejected.json"), serde_json::to_vec_pretty(&rejected).unwrap()).unwrap();
    std::fs::write(out.join("rust-final-records.json"), serde_json::to_vec_pretty(&final_records).unwrap()).unwrap();
    println!("input={} kept={} rejected={:?} final={}", records.len(), kept.len(), rejected, final_records.len());
}

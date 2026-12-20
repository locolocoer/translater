use jpai_vad_core::*;
use std::io::Read;

fn show(name: &str, r: &[Region]) {
    let text = r.iter().map(|v| format!("{},{}", v.start, v.end)).collect::<Vec<_>>().join(";");
    println!("{name}={text}");
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let probs_path = &args[1];
    let audio_samples: usize = args[2].parse().unwrap();
    let mut bytes = Vec::new();
    std::fs::File::open(probs_path).unwrap().read_to_end(&mut bytes).unwrap();
    let probs: Vec<f32> = bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    let primary = regions_from_probs(&probs, audio_samples, VadConfig::PRIMARY);
    let sensitive = regions_from_probs(&probs, audio_samples, VadConfig::SENSITIVE);
    let mut all = primary.clone(); all.extend_from_slice(&sensitive);
    let combined = combine(all);
    show("primary", &primary);
    show("sensitive", &sensitive);
    show("combined", &combined);
    println!("gaps={:?}", uncovered_gaps(audio_samples, &combined));
    println!("windows={:?}", recovery_windows(audio_samples, &combined));
}

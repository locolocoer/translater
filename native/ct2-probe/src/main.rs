use anyhow::Result;
use ct2rs::{ComputeType, Config, Device, Whisper, WhisperOptions};
use std::io::Read;
use std::time::Instant;

fn main() -> Result<()> {
    let model = std::env::args().nth(1).expect("CTranslate2 turbo model directory");
    let input = std::env::args().nth(2).expect("raw float32 16k mono audio");
    let out = std::env::args().nth(3).expect("output JSON path");
    let mut bytes = Vec::new();
    std::fs::File::open(&input)?.read_to_end(&mut bytes)?;
    let audio: Vec<f32> = bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    println!("audio samples={} seconds={:.3}", audio.len(), audio.len() as f32 / 16000.0);
    let started = Instant::now();
    let whisper = Whisper::new(&model, Config { device: Device::CUDA, compute_type: ComputeType::FLOAT16, ..Default::default() })?;
    println!("model load ms={} rate={} max_samples={}", started.elapsed().as_millis(), whisper.sampling_rate(), whisper.n_samples());
    let options = WhisperOptions { beam_size: 5, ..Default::default() };
    let started = Instant::now();
    let segments = whisper.generate_segments(&audio, Some("ja"), &options)?;
    println!("transcribe ms={} segments={}", started.elapsed().as_millis(), segments.len());
    let mut json = String::from("[");
    for (i, s) in segments.iter().enumerate() {
        if i > 0 { json.push(','); }
        let esc = s.text.replace('\\', "\\\\").replace('"', "\\\"").replace('\n', "\\n");
        json.push_str(&format!("{{\"start\":{:.3},\"end\":{:.3},\"text\":\"{}\",\"words\":[", s.start, s.end, esc));
        if let Some(words) = &s.words {
            for (j, w) in words.iter().enumerate() {
                if j > 0 { json.push(','); }
                let ew = w.word.replace('\\', "\\\\").replace('"', "\\\"").replace('\n', "\\n");
                json.push_str(&format!("{{\"start\":{:.3},\"end\":{:.3},\"word\":\"{}\",\"p\":{:.5}}}", w.start, w.end, ew, w.probability));
            }
        }
        json.push_str("]}");
        println!("segment {} {:.3}..{:.3} words={} chars={}", i, s.start, s.end, s.words.as_ref().map(|w| w.len()).unwrap_or(0), s.text.chars().count());
    }
    json.push(']');
    std::fs::write(out, json)?;
    Ok(())
}

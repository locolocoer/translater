use ort::session::Session;
use ort::value::TensorRef;
use std::io::Write;
use std::time::Instant;

fn run_vad(model: &str, input: &str, output: &str) -> Result<(), Box<dyn std::error::Error>> {
    let audio_bytes = std::fs::read(input)?;
    let audio: Vec<f32> = audio_bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    let frames = audio.len() / 512;
    assert_eq!(frames * 512, audio.len(), "audio must be padded to 512-sample windows");
    let mut data = vec![0f32; frames * 576];
    for i in 0..frames {
        if i > 0 {
            data[i * 576..i * 576 + 64].copy_from_slice(&audio[(i - 1) * 512 + 448..i * 512]);
        }
        data[i * 576 + 64..i * 576 + 576].copy_from_slice(&audio[i * 512..(i + 1) * 512]);
    }
    let hidden = vec![0f32; 128];
    let env = ort::environment::init().with_name("silero-vad-probe").build()?;
    let mut session = Session::builder(&env)?.with_intra_threads(1)?.with_inter_threads(1)?.commit_from_file(model)?;
    println!("inputs={:?}", session.inputs());
    println!("outputs={:?}", session.outputs());
    let wave = TensorRef::from_array_view((vec![frames as i64, 576i64], data.as_slice()))?;
    let h = TensorRef::from_array_view((vec![1i64, 1, 128], hidden.as_slice()))?;
    let c = TensorRef::from_array_view((vec![1i64, 1, 128], hidden.as_slice()))?;
    let started = Instant::now();
    let outputs = session.run(ort::inputs!["input" => wave, "h" => h, "c" => c])?;
    println!("vad run ms={} output_count={}", started.elapsed().as_millis(), outputs.len());
    for (i, (_name, value)) in outputs.iter().enumerate() {
        let array = value.try_extract_array::<f32>()?;
        println!("out{i} shape={:?} len={}", array.shape(), array.len());
        if array.len() == frames {
            let mut file = std::fs::File::create(output)?;
            for &v in array.as_slice().unwrap() { file.write_all(&v.to_le_bytes())?; }
        }
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let raw_args: Vec<String> = std::env::args().collect();
    if raw_args.get(1).map(String::as_str) == Some("vad") {
        return run_vad(&raw_args[2], &raw_args[3], &raw_args[4]);
    }
    let model = std::env::args().nth(1).expect("onnx model path");
    let n: usize = std::env::args().nth(2).and_then(|v| v.parse().ok()).unwrap_or(16000);
    let env = ort::environment::init().with_name("frcrn-probe").build()?;
    let ep = std::env::args().nth(3).unwrap_or_else(|| "dml".into());
    let mut builder = if ep == "cuda" {
        Session::builder(&env)?.with_execution_providers([ort::ep::CUDA::default().build()])?
    } else {
        Session::builder(&env)?.with_execution_providers([ort::ep::DirectML::default().build()])?
    };
    let mut session = builder.commit_from_file(&model)?;
    println!("inputs: {:?}", session.inputs());
    let wave: Vec<f32> = (0..n).map(|i| ((i as f32) * 0.031).sin() * 0.05).collect();
    let input = TensorRef::from_array_view(([1usize, n], wave.as_slice()))?;
    for iteration in 1..=3 {
        let input = TensorRef::from_array_view(([1usize, n], wave.as_slice()))?;
        let started = Instant::now();
        let outputs = session.run(ort::inputs!["waveform" => input])?;
        let elapsed = started.elapsed().as_millis();
        let first = outputs[0].try_extract_array::<f32>()?;
        println!("run={iteration} ms={elapsed} outputs={} shape={:?} peak={:.6}", outputs.len(), first.shape(), first.iter().fold(0.0f32, |a, b| a.max(b.abs())));
    }
    Ok(())
}

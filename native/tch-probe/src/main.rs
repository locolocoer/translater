use std::io::Read;
use std::time::Instant;
use tch::{CModule, Device, Tensor};

fn decoder_padded_len(t: usize, window: usize, stride: usize) -> usize {
    if t < window { window }
    else if t < window + stride { window + stride }
    else if (t - window) % stride != 0 { t + (t - ((t - window) / stride) * stride) }
    else { t }
}

fn enhance_reference(model: &CModule, audio: &[f32], device: Device) -> Result<Vec<f32>, tch::TchError> {
    let total = audio.len();
    let core_samples = 30 * 16000usize;
    let context_samples = 16000usize;
    let mut output = vec![0f32; total];
    let total_chunks = (total + core_samples - 1) / core_samples.max(1);
    for index in 0..total_chunks {
        let core_start = index * core_samples;
        let core_end = total.min(core_start + core_samples);
        let ext_start = core_start.saturating_sub(context_samples);
        let ext_end = total.min(core_end + context_samples);
        let input_len = ext_end - ext_start;
        let padded_len = decoder_padded_len(input_len, 16000, 12000);
        let mut padded = Vec::with_capacity(padded_len);
        padded.extend_from_slice(&audio[ext_start..ext_end]);
        padded.resize(padded_len, 0.0);
        let input = Tensor::from_slice(&padded).to_device(device).reshape([1, padded_len as i64]);
        let started = Instant::now();
        let enhanced = tch::no_grad(|| model.forward_ts(&[input]))?;
        let cpu = enhanced.to_device(Device::Cpu).contiguous();
        let mut values = vec![0f32; cpu.numel()];
        cpu.copy_data(&mut values, cpu.numel());
        println!("chunk={}/{} input={} padded={} output={} elapsed_ms={}", index + 1, total_chunks, input_len, padded_len, values.len(), started.elapsed().as_millis());
        let crop_start = core_start - ext_start;
        let expected = core_end - core_start;
        for i in 0..expected {
            output[core_start + i] = values.get(crop_start + i).copied().unwrap_or(0.0);
        }
    }
    Ok(output)
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let model_path = std::env::args().nth(1).expect("TorchScript model path");
    let n: usize = std::env::args().nth(2).and_then(|v| v.parse().ok()).unwrap_or(32000);
    // tch's CPU path does not reference a CUDA symbol, so the MSVC linker drops
    // torch_cuda.dll from the import table. Explicitly load the sibling CUDA
    // extension before initializing Torch, just like Python's torch._C does.
    let torch_lib = std::path::PathBuf::from(std::env::var("TORCH_LIB_DIR").expect("TORCH_LIB_DIR"));
    let _cuda_library = unsafe { libloading::Library::new(torch_lib.join("torch_cuda.dll"))? };
    // Keep the CUDA extension mapped until process exit; Torch's global
    // destructors still reference it after main returns.
    std::mem::forget(_cuda_library);
    println!("cuda devices={} cuda available={}", tch::Cuda::device_count(), tch::Cuda::is_available());
    let device = Device::Cuda(0);
    let started = Instant::now();
    let model = CModule::load_on_device(&model_path, device)?;
    println!("load ms={}", started.elapsed().as_millis());
    if let Some(input_path) = std::env::args().nth(3) {
        let output_path = std::env::args().nth(4).expect("output f32 path");
        let mut bytes = Vec::new();
        std::fs::File::open(&input_path)?.read_to_end(&mut bytes)?;
        let audio: Vec<f32> = bytes.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
        let started = Instant::now();
        let enhanced = enhance_reference(&model, &audio, device)?;
        let mut out_bytes = Vec::with_capacity(enhanced.len() * 4);
        for v in &enhanced { out_bytes.extend_from_slice(&v.to_le_bytes()); }
        std::fs::write(&output_path, out_bytes)?;
        println!("enhanced {} samples in {} ms -> {}", enhanced.len(), started.elapsed().as_millis(), output_path);
        return Ok(());
    }
    let wave: Vec<f32> = (0..n).map(|i| ((i as f32) * 0.031).sin() * 0.05).collect();
    for iteration in 1..=4 {
        let input = Tensor::from_slice(&wave).to_device(device).reshape([1, n as i64]);
        let started = Instant::now();
        let output = tch::no_grad(|| model.forward_ts(&[input]))?;
        let elapsed = started.elapsed().as_millis();
        let first: Vec<f32> = (0..8.min(output.size()[1])).map(|i| output.double_value(&[0, i]) as f32).collect();
        println!("run={iteration} ms={elapsed} shape={:?} first={first:?}", output.size());
    }
    Ok(())
}

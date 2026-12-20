use crate::config::{app_dir, Config, OSS_BASE, REPO, VERSION};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

#[derive(Deserialize, Clone, Debug)]
pub struct ModelFile { pub path: String, pub size: u64 }
#[derive(Deserialize, Clone, Debug)]
pub struct CatalogModel { pub id: String, pub short: String, pub language_mode: String, pub supports_japanese: bool, pub revision: String, pub total_size: u64, pub files: Vec<ModelFile> }
#[derive(Deserialize)]
struct Catalog { models: Vec<CatalogModel> }
pub fn catalog() -> Vec<CatalogModel> {
    serde_json::from_str::<Catalog>(include_str!("../assets/models.catalog.json")).map(|c| c.models).unwrap_or_default()
}
impl CatalogModel {
    pub fn folder(&self) -> String { format!("faster-{}", self.short) }
    pub fn alias(&self) -> String {
        if let Some(rest) = self.short.strip_prefix("distil-whisper-") { format!("distil-{rest}") }
        else { self.short.trim_start_matches("whisper-").to_string() }
    }
    pub fn display(&self) -> String {
        format!("{}  ·  {}{}", self.short.trim_start_matches("whisper-"), human_size(self.total_size), if self.supports_japanese { "" } else { "  ·  仅英文" })
    }
}
pub fn human_size(n:u64)->String{let mut v=n as f64;for u in ["B","KB","MB","GB","TB"]{if v<1024.0{return if u=="B"{format!("{v:.0} B")}else{format!("{v:.1} {u}")}}v/=1024.0;}format!("{v:.1} TB")}

fn client(timeout: u64) -> Result<reqwest::blocking::Client, String> {
    reqwest::blocking::Client::builder().user_agent(format!("JpAi-Studio/{VERSION}")).timeout(Duration::from_secs(timeout)).build().map_err(|e| e.to_string())
}
fn get_json(urls: &[String], timeout: u64) -> Result<serde_json::Value, String> {
    let c = client(timeout)?; let mut last = String::new();
    for u in urls {
        match c.get(u).send().and_then(|r| r.error_for_status()).and_then(|r| r.json::<serde_json::Value>()) {
            Ok(v) => return Ok(v), Err(e) => last = e.to_string(),
        }
    }
    Err(format!("无法获取清单：{last}"))
}

pub fn check_update() -> Result<Option<serde_json::Value>, String> {
    let urls = vec![format!("{OSS_BASE}/latest.json"), format!("https://github.com/{REPO}/releases/latest/download/latest.json")];
    let m = get_json(&urls, 8)?;
    let ver = m["version"].as_str().ok_or("更新清单缺少版本号")?;
    let newer = semver::Version::parse(ver.trim_start_matches('v')).ok().zip(semver::Version::parse(VERSION).ok()).map(|(a,b)| a>b).unwrap_or(false);
    Ok(if newer { Some(m) } else { None })
}

fn hash_file(path: &Path) -> Result<(u64, String), String> {
    let mut f = fs::File::open(path).map_err(|e| e.to_string())?;
    let mut buf = vec![0u8; 1024*1024]; let mut h = Sha256::new(); let mut total=0u64;
    loop { let n=f.read(&mut buf).map_err(|e| e.to_string())?; if n==0 {break} h.update(&buf[..n]); total+=n as u64; }
    Ok((total, format!("{:x}", h.finalize())))
}

#[derive(Clone, Debug)]
pub struct UpdateOffer { pub version: String, pub notes: String, pub size: u64, pub sha256: String, pub urls: Vec<String> }
pub fn update_offer_from(v: &serde_json::Value) -> Option<UpdateOffer> {
    let a=&v["asset"];
    Some(UpdateOffer {
        version:v["version"].as_str()?.to_string(), notes:v["notes"].as_str().unwrap_or("").to_string(),
        size:a["size"].as_u64()?, sha256:a["sha256"].as_str()?.to_string(),
        urls:a["urls"].as_array()?.iter().filter_map(|x|x.as_str().map(str::to_string)).collect(),
    })
}

fn download<F: FnMut(u64,u64,String)>(urls: &[String], dest: &Path, size: u64, sha: &str, cancel: &AtomicBool, progress: &mut F) -> Result<(), String> {
    if dest.exists() {
        if let Ok((n,h))=hash_file(dest) { if n==size && h.eq_ignore_ascii_case(sha) { progress(n,size,"已校验".into()); return Ok(()); } }
        let _=fs::remove_file(dest);
    }
    if let Some(p)=dest.parent(){fs::create_dir_all(p).map_err(|e|e.to_string())?;}
    let part=dest.with_file_name(format!("{}.part",dest.file_name().unwrap().to_string_lossy()));
    let c=client(600)?; let mut last=String::new();
    for url in urls {
        let existing=fs::metadata(&part).map(|m|m.len()).unwrap_or(0);
        if existing>size { let _=fs::remove_file(&part); }
        let existing=fs::metadata(&part).map(|m|m.len()).unwrap_or(0);
        let mut req=c.get(url);
        if existing>0 {req=req.header("Range",format!("bytes={}-",existing));}
        let mut resp=match req.send(){Ok(r)=>r,Err(e)=>{last=e.to_string();continue}};
        if !resp.status().is_success(){last=format!("HTTP {}",resp.status());continue}
        let resumed=existing>0 && resp.status()==reqwest::StatusCode::PARTIAL_CONTENT;
        let mut out=if resumed {OpenOptions::new().append(true).open(&part)} else {fs::File::create(&part)}.map_err(|e|e.to_string())?;
        let mut h=Sha256::new(); let mut done=if resumed{existing}else{0};
        if resumed { let mut old=fs::File::open(&part).map_err(|e|e.to_string())?; let mut b=vec![0u8;1024*1024]; loop {let n=old.read(&mut b).map_err(|e|e.to_string())?;if n==0{break}h.update(&b[..n]);}}
        let mut buf=vec![0u8;1024*1024]; let mut net=0u64;
        loop {
            if cancel.load(Ordering::Relaxed){return Err("已取消".into());}
            let n=match resp.read(&mut buf){Ok(n)=>n,Err(e)=>{last=e.to_string();break}};
            if n==0 {break}
            out.write_all(&buf[..n]).map_err(|e|e.to_string())?; h.update(&buf[..n]);done+=n as u64;net+=n as u64;
            if net>=500*1024 {net=0;progress(done,size,"下载中".into());}
        }
        drop(out);
        if done!=size {last=format!("下载未完成 {done}/{size}");continue}
        let actual=format!("{:x}",h.finalize());
        if !actual.eq_ignore_ascii_case(sha) { let _=fs::remove_file(&part);last=format!("SHA-256 不匹配");continue }
        fs::rename(&part,dest).map_err(|e|e.to_string())?;progress(done,size,"已校验".into());return Ok(())
    }
    Err(format!("下载失败：{last}"))
}

pub fn download_update<F: FnMut(u64,u64,String)>(offer: &UpdateOffer, cancel: &AtomicBool, mut progress: F) -> Result<PathBuf,String> {
    let updates=app_dir().join("updates");fs::create_dir_all(&updates).map_err(|e|e.to_string())?;
    let dest=updates.join(format!("JpAiStudio-{}.exe",offer.version));
    download(&offer.urls,&dest,offer.size,&offer.sha256,cancel,&mut progress)?;Ok(dest)
}
fn ps_quote(p:&str)->String{format!("'{}'",p.replace('\'',"''"))}
pub fn launch_updater(target_exe: &Path, new_exe: &Path) -> Result<PathBuf,String> {
    let updates=app_dir().join("updates");fs::create_dir_all(&updates).map_err(|e|e.to_string())?;
    let pid=std::process::id();let script=updates.join(format!("apply-update-{pid}.ps1"));
    let target=target_exe.to_string_lossy();let new=new_exe.to_string_lossy();let log=updates.join("update.log");let backup=format!("{}.previous",target);
    let lines=["$ErrorActionPreference = 'Stop'","try {", &format!("$log = {}",ps_quote(&log.to_string_lossy())), &format!("$target = {}",ps_quote(&target)), &format!("$new = {}",ps_quote(&new)), &format!("$backup = {}",ps_quote(&backup)),
    &format!("for ($i=0; $i -lt 180; $i++) {{ if (-not (Get-Process -Id {pid} -ErrorAction SilentlyContinue)) {{ break }}; Start-Sleep -Milliseconds 500 }}"),
    "Start-Sleep -Milliseconds 500","if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue }","if (Test-Path -LiteralPath $target) { Move-Item -LiteralPath $target -Destination $backup -Force }",
    "try { Copy-Item -LiteralPath $new -Destination $target -Force } catch { if ((Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $target)) { Copy-Item -LiteralPath $backup -Destination $target -Force }; throw }",
    "$psi = New-Object System.Diagnostics.ProcessStartInfo","$psi.FileName = $target","$psi.WorkingDirectory = (Split-Path -Parent $target)","$psi.UseShellExecute = $false","[System.Diagnostics.Process]::Start($psi) | Out-Null",
    "Add-Content -LiteralPath $log -Encoding UTF8 -Value ((Get-Date -Format o) + ' OK ' + $target)","Start-Sleep -Seconds 2","Remove-Item -LiteralPath $new -Force -ErrorAction SilentlyContinue","Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue",
    "} catch { Add-Content -LiteralPath $log -Encoding UTF8 -Value ((Get-Date -Format o) + ' ERROR ' + $_.Exception.Message); exit 1 }"];
    let mut bytes=vec![0xEF,0xBB,0xBF];bytes.extend(lines.join("\r\n").bytes());bytes.extend(b"\r\n");fs::write(&script,bytes).map_err(|e|e.to_string())?;
    let logf=OpenOptions::new().create(true).append(true).open(updates.join("bootstrap.log")).map_err(|e|e.to_string())?;let err=logf.try_clone().map_err(|e|e.to_string())?;
    Command::new("powershell.exe").args(["-NoProfile","-NoLogo","-ExecutionPolicy","Bypass","-File"]).arg(&script).stdout(Stdio::from(logf)).stderr(Stdio::from(err)).creation_flags(0x08000000).spawn().map_err(|e|e.to_string())?;
    Ok(script)
}

pub fn dependencies_manifest() -> Result<serde_json::Value,String> {
    get_json(&[format!("{OSS_BASE}/deps/dependencies.json"),format!("https://github.com/{REPO}/releases/latest/download/dependencies.json")],30)
}
fn urls(v:&serde_json::Value)->Vec<String>{v.as_array().map(|a|a.iter().filter_map(|x|x.as_str().map(str::to_string)).collect()).unwrap_or_default()}
fn manifest_model<'a>(manifest: &'a serde_json::Value, alias: &str) -> Option<&'a serde_json::Value> {
    // Match the exact alias only. Suffix matching is ambiguous: "-large-v2"
    // also matches "faster-distil-whisper-large-v2", which precedes the real
    // multilingual model in the manifest and is English-only.
    manifest["models"].as_array()?.iter().find(|m| m["alias"].as_str() == Some(alias))
}
pub fn install_dependencies<F: FnMut(String,f32)>(cfg: &Config, alias: &str, manifest: &serde_json::Value, cancel: &AtomicBool, mut progress:F) -> Result<(),String> {
    let model_meta=manifest_model(manifest,alias).ok_or("组件清单中没有该模型")?;
    let e=&manifest["engine"];let need_engine=!cfg.engine_ready();let esize=if need_engine{e["size"].as_u64().unwrap_or(0)}else{0};
    let model_total=model_meta["files"].as_array().unwrap().iter().filter_map(|f|f["size"].as_u64()).sum::<u64>();
    let total=esize+model_total;let mut base_done=0u64;
    if need_engine {
        let d=app_dir().join("downloads");fs::create_dir_all(&d).map_err(|e|e.to_string())?;let archive=d.join("whisper-engine.zip");let size=e["size"].as_u64().unwrap_or(0);let sha=e["sha256"].as_str().unwrap_or("");
        download(&urls(&e["urls"]),&archive,size,sha,cancel,&mut |done,_t,m|progress(format!("Whisper 引擎 · {m}"),0.02+0.60*done as f32/size.max(1) as f32))?;
        progress("解压 Whisper 引擎".into(),0.63);
        let parent=PathBuf::from(&cfg.engine_dir);let container=parent.parent().ok_or("引擎目录无效")?.to_path_buf();fs::create_dir_all(&container).map_err(|e|format!("无法创建引擎上级目录：{e}"))?;
        // Remove a staging directory left by v2.0.1/v2.0.2, then extract
        // directly into the final folder. This avoids Windows directory renames
        // (which can fail with os error 5 when a scanner still holds a handle).
        let legacy_stage=container.join(".Faster-Whisper-XXL.installing");
        if legacy_stage.exists(){let _=fs::remove_dir_all(&legacy_stage);}
        let mut list_cmd=Command::new("tar.exe");list_cmd.args(["-tf"]).arg(&archive).creation_flags(0x08000000);
        let list=list_cmd.output().map_err(|e|format!("无法读取 Whisper 压缩包：{e}"))?;if !list.status.success(){return Err("无法读取 Whisper 压缩包".into());}
        let names=String::from_utf8_lossy(&list.stdout);if names.lines().any(|l| l.starts_with('/')||l.starts_with("\\")||l.split(['/','\\']).any(|x|x=="..")){return Err("压缩包包含不安全路径".into());}
        if parent.exists(){fs::remove_dir_all(&parent).map_err(|e|format!("无法清理旧引擎目录：{e}"))?;}
        fs::create_dir_all(&parent).map_err(|e|format!("无法创建引擎目录：{e}"))?;
        let mut extract_cmd=Command::new("tar.exe");extract_cmd.args(["-xf"]).arg(&archive).arg("-C").arg(&parent).creation_flags(0x08000000);
        let out=extract_cmd.status().map_err(|e|format!("无法启动解压：{e}"))?;
        if !out.success(){
            let _=fs::remove_dir_all(&parent);
            return Err("解压 Whisper 失败".into());
        }
        // Normalize an archive that has one top-level folder (our OSS build is
        // already rooted at the EXE, but this keeps third-party mirrors usable).
        if !parent.join("faster-whisper-xxl.exe").is_file(){
            if let Some(nested)=fs::read_dir(&parent).ok().and_then(|r|r.flatten().map(|e|e.path()).find(|p|p.is_dir()&&p.join("faster-whisper-xxl.exe").is_file())){
                if let Ok(entries)=fs::read_dir(&nested){for entry in entries.flatten(){let to=parent.join(entry.file_name());if !to.exists(){fs::rename(entry.path(),to).map_err(|e|format!("无法整理引擎文件：{e}"))?;}}}
                let _=fs::remove_dir_all(&nested);
            }
        }
        if !parent.join("faster-whisper-xxl.exe").is_file()||!parent.join("ffmpeg.exe").is_file()||!parent.join("_xxl_data").is_dir(){return Err("Whisper 引擎包不完整".into());}
        let _=fs::remove_file(&archive);base_done=size;
    }
    let folder=model_meta["folder"].as_str().unwrap_or("faster-whisper-large-v3");let target=PathBuf::from(&cfg.models_dir).join(folder);fs::create_dir_all(&cfg.models_dir).map_err(|e|e.to_string())?;
    let stage=PathBuf::from(&cfg.models_dir).join(format!(".{folder}.installing"));fs::create_dir_all(&stage).map_err(|e|e.to_string())?;
    let mut model_done=0u64;
    for f in model_meta["files"].as_array().unwrap(){
        let name=f["path"].as_str().unwrap_or("");if name.contains("..")||name.contains('/')||name.contains('\\'){return Err("模型文件名不安全".into());}
        let size=f["size"].as_u64().unwrap_or(0);let sha=f["sha256"].as_str().unwrap_or("");let dest=stage.join(name);
        if let Ok((n,h))=hash_file(&dest){if n==size&&h.eq_ignore_ascii_case(sha){model_done+=size;continue;}}
        let b=base_done;let md=model_done;
        download(&urls(&f["urls"]),&dest,size,sha,cancel,&mut |done,_t,m|progress(format!("{} · {name} · {m}",alias),0.63+0.36*(b+md+done) as f32/total.max(1) as f32))?;
        model_done+=size;
    }
    if target.exists(){let _=fs::remove_dir_all(&target);}fs::rename(&stage,&target).map_err(|e|e.to_string())?;
    progress("组件安装完成".into(),1.0);Ok(())
}

const NATIVE_RUNTIME_FILES: [(&str, u64, &str); 3] = [
    ("jpai-native-runner.exe", 7_319_040, "176809fcb494c3bee6584c8a78e5017dc5d50056453445e4be5e6c22a8450b57"),
    ("jpai-silero-helper.exe", 24_374_272, "7adcc2042b03ddabcee6813d38e076f624602d417c5ab7f64c688b90dc79cad7"),
    ("frcrn_traced.pt", 59_939_160, "52d276ef13b7cd70f13445cf36a815290e13e17d56ffb9b53ea399ee7cbbbe1e"),
];

/// Fetch the native runner, Silero helper and FRCRN model weights on demand.
/// These are versioned, hash-pinned payloads, not the huge reference model weights.
pub fn install_native_runtime<F: FnMut(String, f32)>(dest: &Path, cancel: &AtomicBool, mut progress: F) -> Result<(), String> {
    let total: u64 = NATIVE_RUNTIME_FILES.iter().map(|x| x.1).sum();
    let mut completed = 0u64;
    for (name, size, sha) in NATIVE_RUNTIME_FILES {
        let urls = vec![format!("{OSS_BASE}/native/v2/{name}"), format!("https://github.com/{REPO}/releases/download/native-runtime-v2/{name}")];
        download(&urls, &dest.join(name), size, sha, cancel, &mut |done, _, state| {
            progress(format!("原生运行时 · {name} · {state}"), (completed + done.min(size)) as f32 / total as f32);
        })?;
        completed += size;
        progress(format!("原生运行时已校验 {name}"), completed as f32 / total as f32);
    }
    Ok(())
}

pub fn app_url(rel:&str)->String{format!("{OSS_BASE}/{rel}")}
pub fn _touch_version()->&'static str{VERSION}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn model_alias_match_is_exact_and_not_a_suffix_collision() {
        // Same ordering as the published manifest: distil precedes multilingual.
        let manifest = json!({"models":[
            {"alias":"distil-large-v2","id":"Systran/faster-distil-whisper-large-v2","folder":"faster-distil-whisper-large-v2","language_mode":"english_only","supports_japanese":false},
            {"alias":"large-v2","id":"Systran/faster-whisper-large-v2","folder":"faster-whisper-large-v2","language_mode":"multilingual","supports_japanese":true}
        ]});
        assert_eq!(manifest_model(&manifest, "large-v2").unwrap()["folder"], "faster-whisper-large-v2");
        assert_eq!(manifest_model(&manifest, "distil-large-v2").unwrap()["folder"], "faster-distil-whisper-large-v2");
        assert!(manifest_model(&manifest, "large-v3").is_none());
    }
}

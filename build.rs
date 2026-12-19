fn main() {
    println!("cargo:rerun-if-changed=dist/SubtitleTranslate - JpAi.ico");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        let mut res = winresource::WindowsResource::new();
        res.set_icon("dist/SubtitleTranslate - JpAi.ico");
        res.set("ProductName", "JpAi Studio");
        res.set("FileDescription", "JpAi Studio — Japanese & English subtitle workshop");
        res.set("LegalCopyright", "Copyright (c) 2026 locolocoer");
        res.set("OriginalFilename", "JpAiStudio.exe");
        res.compile().expect("failed to embed Windows icon resource");
    }
}

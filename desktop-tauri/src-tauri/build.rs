fn main() {
    // The development build runs the source checkout. Release builds must
    // include the engine prepared by the frontend build hook.
    if !std::path::Path::new("engine").exists() {
        std::fs::create_dir("engine").expect("create development resource directory");
        std::fs::write("engine/.placeholder", "").expect("create development placeholder");
    }
    if std::env::var("PROFILE").as_deref() == Ok("release") {
        assert!(std::path::Path::new("engine/.generated").is_file(),
                "Missing bundled Python engine, run cargo tauri build");
    }
    tauri_build::build()
}

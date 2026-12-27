//! Where an Android build keeps its files.
//!
//! Every directory `dirs` offers is read from `HOME`, which an app process does
//! not have, so the desktop paths Arnis asks for (Desktop, Documents,
//! Downloads, the XDG cache) all come back empty and the fallbacks that
//! replace them write into the current directory, which an app cannot write to
//! either. The app's own directories are therefore read off the process: the
//! package name from `/proc/self/cmdline` and the Android user from the owner
//! of `/proc/self`. That needs no JNI handle, so it works before Tauri has
//! started and before any cache has picked a root.
//!
//! Everything below names a path under the app's private directory or under
//! its app-specific external directory (`Android/data/<package>/files`), which
//! is writable without a runtime permission on every Android version and can be
//! read over USB, so a generated `.mcworld` can be moved into Minecraft.

use std::path::{Path, PathBuf};

/// The app's package name, e.g. `com.louisdev.arnis`, taken from the process's
/// command line, which is the package name for an app process.
pub fn package_name() -> Option<String> {
    let cmdline = std::fs::read("/proc/self/cmdline").ok()?;
    let name = cmdline.split(|byte| *byte == 0).next()?;
    let name = String::from_utf8_lossy(name).trim().to_string();
    // An app process is named after its package; anything else (a shell, an
    // instrumentation runner) has a path or a different shape and is refused,
    // so a wrong name never becomes a directory.
    if name.is_empty() || name.contains('/') || name.contains(':') {
        None
    } else {
        Some(name)
    }
}

/// The Android user this process runs as, `uid / 100000`, which is 0 for the
/// owner of the device.
fn user_id() -> u32 {
    use std::os::unix::fs::MetadataExt;
    std::fs::metadata("/proc/self")
        .map(|meta| meta.uid() / 100_000)
        .unwrap_or(0)
}

fn env_dir(key: &str) -> Option<PathBuf> {
    std::env::var_os(key)
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

/// `/data/user/<user>/<package>`, the app's private directory.
pub fn data_dir() -> PathBuf {
    if let Some(dir) = env_dir("ARNIS_ANDROID_DATA") {
        return dir;
    }
    match package_name() {
        Some(package) => PathBuf::from(format!("/data/user/{}/{}", user_id(), package)),
        // Unreachable for a real install; a temporary directory keeps a stray
        // build from writing into a path nothing owns.
        None => std::env::temp_dir(),
    }
}

/// The app's private files directory.
pub fn files_dir() -> PathBuf {
    env_dir("ARNIS_ANDROID_FILES").unwrap_or_else(|| data_dir().join("files"))
}

/// The app's private cache directory, which Android may clear under storage
/// pressure. Nothing generated for the user is kept here.
pub fn cache_dir() -> PathBuf {
    env_dir("ARNIS_ANDROID_CACHE").unwrap_or_else(|| data_dir().join("cache"))
}

/// `/storage/emulated/<user>/Android/data/<package>/files`, the app's own
/// external directory: writable with no permission and reachable over USB.
pub fn external_files_dir() -> PathBuf {
    if let Some(dir) = env_dir("ARNIS_ANDROID_EXTERNAL") {
        return dir;
    }
    match package_name() {
        Some(package) => PathBuf::from(format!(
            "/storage/emulated/{}/Android/data/{}/files",
            user_id(),
            package
        )),
        None => files_dir(),
    }
}

/// `dir` when it exists or can be created, else the private files directory,
/// which preparation has already created.
fn ensured(dir: &Path) -> PathBuf {
    if std::fs::create_dir_all(dir).is_ok() {
        dir.to_path_buf()
    } else {
        files_dir()
    }
}

/// Where a Java Edition world is written. Android's Minecraft is Bedrock, so
/// this only holds a world to copy to a computer; it sits outside the app's
/// private storage so a file manager can reach it.
pub fn java_saves_dir() -> PathBuf {
    ensured(&external_files_dir().join("java-saves"))
}

/// Where `.mcworld` files are written, for import into Minecraft Bedrock.
pub fn bedrock_dir() -> PathBuf {
    ensured(&external_files_dir().join("bedrock"))
}

/// Where Luanti (Minetest) worlds are written.
pub fn luanti_dir() -> PathBuf {
    ensured(&external_files_dir().join("luanti"))
}

/// Where Hytale worlds are written.
pub fn hytale_dir() -> PathBuf {
    ensured(&external_files_dir().join("hytale"))
}

/// `dir` when it is a place this app can write to `file_name`, else the
/// private files directory, so a Bedrock run never fails on a default alone.
pub fn writable_dir(dir: &Path, file_name: &str) -> PathBuf {
    let probe = dir.join(format!(".arnis-probe-{file_name}"));
    match std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&probe)
    {
        Ok(file) => {
            drop(file);
            let _ = std::fs::remove_file(&probe);
            dir.to_path_buf()
        }
        Err(_) => files_dir(),
    }
}

/// Appends a line to `arnis-boot.log` in the external files directory.
///
/// A release build has no reachable webview console, and an app that dies
/// before the window appears leaves the launcher saying only "the app stopped".
/// The steps below and every panic are therefore written to a file the user can
/// open or send, which is the only diagnostic an Android build has.
pub fn note(message: &str) {
    use std::io::Write as _;
    let line = format!(
        "[{}] {}\n",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0),
        message
    );
    for dir in [external_files_dir(), files_dir(), cache_dir()] {
        if std::fs::create_dir_all(&dir).is_err() {
            continue;
        }
        let log = dir.join("arnis-boot.log");
        if let Ok(mut file) = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log)
        {
            let _ = file.write_all(line.as_bytes());
            return;
        }
    }
}

/// Creates the directories the app writes before the UI asks for them, and
/// points the environment overrides at them.
///
/// Called once, before the GUI starts: `elevation::cache::user_cache_dir` reads
/// `ARNIS_CACHE_ROOT` once and keeps it, so setting it later would leave the
/// caches split across two roots. The live server's directory is set the same
/// way, which keeps it inside the app instead of `dirs::data_local_dir`, which
/// resolves to nothing here.
pub fn prepare() {
    let files = files_dir();
    let cache = cache_dir();
    for dir in [&files, &cache] {
        let _ = std::fs::create_dir_all(dir);
    }
    std::env::set_var("ARNIS_ANDROID_FILES", &files);
    std::env::set_var("ARNIS_ANDROID_CACHE", &cache);
    std::env::set_var("ARNIS_CACHE_ROOT", &cache);
    std::env::set_var("ARNIS_LIVE_SERVER_DIR", files.join("live-server"));
    note(&format!("files: {}", files.display()));
    note(&format!("cache: {}", cache.display()));
    for dir in [java_saves_dir(), bedrock_dir(), luanti_dir(), hytale_dir()] {
        note(&format!("output: {}", dir.display()));
    }
}

#!/usr/bin/env python3
"""Turns a checkout of louis-e/arnis 3.5.0 into something Tauri can build for
Android.

Run from the repository root, after the upstream source has been cloned into
`./arnis` (or pass the directory as the only argument):

    python3 scripts/android_patches.py [upstream-dir]

Every patch names its anchor exactly and asserts it was found the expected
number of times, so a moved anchor fails the build here, with the text printed,
instead of leaving a half-patched tree that fails much later with an obscure
error. The Android build has no local test loop: the CI log is the only
feedback, and a patch that silently did not apply costs a full rebuild.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import sys

# Details of the upstream release these anchors were written against.
EXPECTED_VERSION = "3.5.0"

# Where the patched source is, and the templates beside this script.
ROOT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "arnis")
SRC = ROOT / "src"
TEMPLATES = pathlib.Path(__file__).resolve().parent / "templates"

applied: list[str] = []


def read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def write(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def patch(path: pathlib.Path, old: str, new: str, description: str, count: int = 1) -> None:
    """Replaces `old` with `new`, insisting on exactly `count` occurrences."""
    text = read(path)
    found = text.count(old)
    if found != count:
        raise SystemExit(
            f"\n[FAIL] {description}\n"
            f"  file:   {path}\n"
            f"  anchor: {found} occurrence(s), expected {count}\n"
            f"  text:\n{old}\n"
            "Upstream moved this code. Fix the anchor in scripts/android_patches.py."
        )
    write(path, text.replace(old, new, count))
    applied.append(description)


def create(path: pathlib.Path, text: str, description: str) -> None:
    if path.exists():
        raise SystemExit(f"[FAIL] {description}: {path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, text)
    applied.append(description)


def summary() -> None:
    print(f"\n{len(applied)} patches applied:")
    for description in applied:
        print(f"  * {description}")


# ---------------------------------------------------------------------------
# 0. Which upstream this is
# ---------------------------------------------------------------------------
if not (ROOT / "Cargo.toml").is_file():
    raise SystemExit(f"[FAIL] no Cargo.toml in {ROOT.resolve()}; clone louis-e/arnis first")

version = re.search(r'^version = "([^"]+)"', read(ROOT / "Cargo.toml"), re.MULTILINE)
if not version:
    raise SystemExit("[FAIL] Cargo.toml has no version line")
found_version = version.group(1)
print(f"Upstream version: {found_version}")
if found_version != EXPECTED_VERSION:
    raise SystemExit(
        f"[FAIL] the anchors below were written for {EXPECTED_VERSION}, found {found_version}.\n"
        "        Update EXPECTED_VERSION and the anchors deliberately, do not guess."
    )

# ---------------------------------------------------------------------------
# 1. Cargo.toml: a library target, and no desktop-only crates on Android
# ---------------------------------------------------------------------------
cargo = ROOT / "Cargo.toml"

patch(
    cargo,
    '[profile.release]\nlto = "thin"\n',
    """[lib]
# Tauri's Android entry point is generated into a library, and Gradle loads a
# shared object, so the crate is a library as well as the desktop binary.
name = "arnis"
crate-type = ["staticlib", "cdylib", "rlib"]
path = "src/lib.rs"

[profile.release]
lto = "thin"
""",
    "Cargo.toml: [lib] target for Android",
)

# `rfd` backs the folder picker and has no Android backend at all: no platform
# module is compiled in, so `pick_folder` has no implementation. `trash` asks
# for a platform module that is deliberately `not(target_os = "android")`,
# which leaves `TrashContext` without its `platform_specific` field. Neither is
# reached on Android once the code is gated, but Cargo still compiles a
# dependency that a feature enables, so both move out of the Android graph.
# The same table takes mimalloc: its initial-exec TLS model is unsafe in a
# library that Android dlopens.
patch(
    cargo,
    'rfd = { version = "0.17.2", optional = true }\n',
    "",
    "Cargo.toml: rfd out of the Android dependency graph",
)
patch(
    cargo,
    'trash = { version = "5.3.0", optional = true }\n',
    "",
    "Cargo.toml: trash out of the Android dependency graph",
)
patch(
    cargo,
    'mimalloc = "0.1"\n',
    "",
    "Cargo.toml: mimalloc out of the Android dependency graph",
)
patch(
    cargo,
    '[dev-dependencies]\ntempfile = "3.26.0"\n',
    """# Only the desktop systems compile these. The `gui` feature still names rfd
# and trash, as upstream already does for webkit2gtk, which is declared for
# Linux alone: a feature that names an optional dependency the target does not
# have simply contributes nothing there.
[target.'cfg(not(target_os = "android"))'.dependencies]
rfd = { version = "0.17.2", optional = true }
trash = { version = "5.3.0", optional = true }
mimalloc = "0.1"

[dev-dependencies]
tempfile = "3.26.0"
""",
    "Cargo.toml: desktop-only crates behind a target table",
)

# ---------------------------------------------------------------------------
# 2. src/lib.rs: the library half, with the mobile entry point
# ---------------------------------------------------------------------------
main_rs = SRC / "main.rs"
lib_rs = SRC / "lib.rs"

source = read(main_rs)
# The attribute is a binary's; a library keeps no Windows subsystem.
if not source.startswith('#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]\n'):
    raise SystemExit("[FAIL] src/main.rs does not start with the windows_subsystem attribute")
source = source.replace(
    '#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]\n',
    "",
    1,
)
if source.count("fn main() {") != 1:
    raise SystemExit("[FAIL] src/main.rs has more than one `fn main()`")
source = source.replace(
    "fn main() {",
    '#[cfg_attr(mobile, tauri::mobile_entry_point)]\npub fn run() {',
    1,
)

# The Android entry. `std::env::args()` cannot be trusted here: the process is
# started by JNI, so the desktop "no arguments means the GUI" test may or may
# not hold, and the CLI branch exits when `--bbox` is missing.
source = source.replace(
    "    // Only run CLI mode if the user supplied args.\n",
    """    // Android has no command line: the process is started by JNI, so the
    // desktop test for "no arguments" says nothing. The GUI is the only front
    // end, and the CLI below would exit on a missing `--bbox`.
    #[cfg(target_os = "android")]
    {
        crate::android_paths::prepare();
        // The webview console is unreachable in a release build, so the steps
        // before the window appears and every panic are written to a file.
        let previous_hook = std::panic::take_hook();
        std::panic::set_hook(Box::new(move |info| {
            crate::android_paths::note(&format!("panic: {info}"));
            previous_hook(info);
        }));
        crate::android_paths::note("starting the GUI");
        match gui::run_gui() {
            Ok(()) => crate::android_paths::note("the GUI returned"),
            Err(error) => {
                crate::android_paths::note(&format!("the GUI failed: {error}"));
                std::process::exit(1);
            }
        }
        return;
    }

    // Only run CLI mode if the user supplied args.
""",
    1,
)

# The allocator is mimalloc's on the desktop, where Cargo still links it.
source = source.replace(
    "#[global_allocator]\nstatic GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;\n",
    """#[cfg(not(target_os = "android"))]
#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;
""",
    1,
)

if "crate::android_paths::note" not in source:
    raise SystemExit("[FAIL] the Android entry was not inserted into lib.rs")

# The app's own directories, declared before the modules that use them.
source = source.replace(
    "mod args;\n",
    "mod args;\n#[cfg(target_os = \"android\")]\nmod android_paths;\n",
    1,
)

create(lib_rs, source, "src/lib.rs: the crate as a library, with the Android entry")

write(
    main_rs,
    """// The desktop binary. Android builds the library above instead, so this stays
// a thin wrapper and both front ends share one copy of the code.
fn main() {
    arnis::run();
}
""",
    )
applied.append("src/main.rs: desktop binary reduced to a wrapper")

copy_paths = SRC / "android_paths.rs"
shutil.copyfile(TEMPLATES / "android_paths.rs", copy_paths)
applied.append("src/android_paths.rs: the app's Android directories")

# ---------------------------------------------------------------------------
# 3. src/gui.rs: what a phone cannot do
# ---------------------------------------------------------------------------
gui = SRC / "gui.rs"

patch(
    gui,
    "use rfd::FileDialog;\n",
    '#[cfg(not(target_os = "android"))]\nuse rfd::FileDialog;\n',
    "gui.rs: rfd import only on the desktop",
)

patch(
    gui,
    """/// Opens a native folder-picker dialog and returns the chosen path.
#[tauri::command]
fn gui_pick_save_directory(start_path: String) -> Result<String, String> {
    let start = PathBuf::from(&start_path);
    let mut dialog = FileDialog::new();
    if start.is_dir() {
        dialog = dialog.set_directory(&start);
    }
    match dialog.pick_folder() {
        Some(folder) => Ok(folder.display().to_string()),
        None => Ok(start_path),
    }
}
""",
    """/// Opens a native folder-picker dialog and returns the chosen path.
#[cfg(target_os = "android")]
#[tauri::command]
fn gui_pick_save_directory(start_path: String) -> Result<String, String> {
    // Android's folder picker hands back a `content://` tree URI that the
    // world writer cannot open, and the dialog crate is not a dependency here.
    // The settings box is the picker instead: it is editable, and a typed path
    // to the app's own directory is what every output path already is.
    let _ = start_path;
    Err("Type the folder path in the box; Android has no folder picker for this.".to_string())
}

/// Opens a native folder-picker dialog and returns the chosen path.
#[cfg(not(target_os = "android"))]
#[tauri::command]
fn gui_pick_save_directory(start_path: String) -> Result<String, String> {
    let start = PathBuf::from(&start_path);
    let mut dialog = FileDialog::new();
    if start.is_dir() {
        dialog = dialog.set_directory(&start);
    }
    match dialog.pick_folder() {
        Some(folder) => Ok(folder.display().to_string()),
        None => Ok(start_path),
    }
}
""",
    "gui.rs: folder picker",
)

patch(
    gui,
    """fn trash_world(world: &Path) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let bin = {
        use trash::macos::{DeleteMethod, TrashContextExtMacos};
        let mut bin = trash::TrashContext::new();
        // Finder's way asks for permission to control Finder first.
        bin.set_delete_method(DeleteMethod::NsFileManager);
        bin
    };
    #[cfg(not(target_os = "macos"))]
    let bin = trash::TrashContext::new();
    bin.delete(world)
        .map_err(|e| format!("Could not move the world to the trash: {e}"))
}
""",
    """/// Deletes a One World outright: Android has no trash for an app to move a
/// directory into, and the crate has no backend there. The confirmation in the
/// UI already says the world is removed.
#[cfg(target_os = "android")]
fn trash_world(world: &Path) -> Result<(), String> {
    std::fs::remove_dir_all(world).map_err(|e| format!("Could not delete the world: {e}"))
}

#[cfg(not(target_os = "android"))]
fn trash_world(world: &Path) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let bin = {
        use trash::macos::{DeleteMethod, TrashContextExtMacos};
        let mut bin = trash::TrashContext::new();
        // Finder's way asks for permission to control Finder first.
        bin.set_delete_method(DeleteMethod::NsFileManager);
        bin
    };
    #[cfg(not(target_os = "macos"))]
    let bin = trash::TrashContext::new();
    bin.delete(world)
        .map_err(|e| format!("Could not move the world to the trash: {e}"))
}
""",
    "gui.rs: deleting a world without a trash",
)

patch(
    gui,
    """#[tauri::command]
fn gui_show_in_folder(path: String) -> Result<(), String> {
""",
    """#[cfg(target_os = "android")]
#[tauri::command]
fn gui_show_in_folder(path: String) -> Result<(), String> {
    // No file manager answers a desktop "reveal" request here. The path is
    // handed back so the UI's error line can name the folder it is in.
    Err(format!(
        "The file is in {path}; open it with a file manager or over USB."
    ))
}

#[cfg(not(target_os = "android"))]
#[tauri::command]
fn gui_show_in_folder(path: String) -> Result<(), String> {
""",
    "gui.rs: revealing a file",
)

patch(
    gui,
    """fn detect_minecraft_saves_directory() -> PathBuf {
    // Try standard Minecraft saves directories per OS
""",
    """fn detect_minecraft_saves_directory() -> PathBuf {
    // Java Edition's saves folder is a desktop thing, and Android's Minecraft
    // is Bedrock: this is only a place to keep a world on its way elsewhere.
    #[cfg(target_os = "android")]
    {
        return crate::android_paths::java_saves_dir();
    }
    // Try standard Minecraft saves directories per OS
""",
    "gui.rs: Java saves directory",
)

patch(
    gui,
    """fn gui_get_platform() -> &'static str {
    if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "macos") {
        "macos"
    } else if cfg!(target_os = "linux") {
        "linux"
    } else {
        "unknown"
    }
}
""",
    """fn gui_get_platform() -> &'static str {
    if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "macos") {
        "macos"
    } else if cfg!(target_os = "linux") {
        "linux"
    } else if cfg!(target_os = "android") {
        "android"
    } else {
        "unknown"
    }
}
""",
    "gui.rs: platform name",
)

patch(
    gui,
    """async fn gui_get_update_info() -> Result<version_check::UpdateInfo, String> {
    tauri::async_runtime::spawn_blocking(|| {
""",
    """async fn gui_get_update_info() -> Result<version_check::UpdateInfo, String> {
    // This app is installed from this repository's release, not from
    // upstream's, so upstream's release feed would offer the wrong download.
    #[cfg(target_os = "android")]
    {
        return Err("Update checks are not available in the Android build.".to_string());
    }
    tauri::async_runtime::spawn_blocking(|| {
""",
    "gui.rs: update check",
)

patch(
    gui,
    """fn gui_discord_available() -> bool {
    crate::discord::available()
}
""",
    """fn gui_discord_available() -> bool {
    // The client's socket is not reachable from an app's sandbox, so the
    // toggle would promise something that can never work.
    #[cfg(target_os = "android")]
    {
        return false;
    }
    crate::discord::available()
}
""",
    "gui.rs: Discord status",
)

patch(
    gui,
    """fn gui_live_start(options: LiveStartOptions) -> Result<(), String> {
    use crate::live::server;
""",
    """fn gui_live_start(options: LiveStartOptions) -> Result<(), String> {
    // Live mode runs a vanilla Java server, which needs a JVM that Android
    // does not have. Refused here rather than after a multi-hundred-megabyte
    // download, and the settings row still shows why.
    #[cfg(target_os = "android")]
    {
        return Err("Live mode needs a Java runtime, which Android does not have.".to_string());
    }
    use crate::live::server;
""",
    "gui.rs: Live mode",
)

# ---------------------------------------------------------------------------
# 4. src/world_utils.rs: where the worlds go
# ---------------------------------------------------------------------------
world_utils = SRC / "world_utils.rs"

for function, anchor, target, description in [
    (
        "default_bedrock_output_directory",
        "pub fn default_bedrock_output_directory() -> PathBuf {\n",
        "bedrock_dir",
        "world_utils.rs: default .mcworld directory",
    ),
    (
        "get_bedrock_output_directory",
        "pub fn get_bedrock_output_directory() -> PathBuf {\n",
        "bedrock_dir",
        "world_utils.rs: writable .mcworld directory",
    ),
    (
        "get_luanti_worlds_directory",
        "pub fn get_luanti_worlds_directory() -> PathBuf {\n",
        "luanti_dir",
        "world_utils.rs: Luanti worlds directory",
    ),
    (
        "get_hytale_saves_directory",
        "pub fn get_hytale_saves_directory() -> PathBuf {\n",
        "hytale_dir",
        "world_utils.rs: Hytale worlds directory",
    ),
]:
    patch(
        world_utils,
        anchor,
        anchor
        + f"""    #[cfg(target_os = "android")]
    {{
        return crate::android_paths::{target}();
    }}
""",
        description,
    )

# ---------------------------------------------------------------------------
# 5. The caches, which otherwise resolve to nothing
# ---------------------------------------------------------------------------
patch(
    SRC / "elevation" / "cache.rs",
    """        std::env::var_os("ARNIS_CACHE_ROOT")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(dirs::cache_dir)
""",
    """        let root = std::env::var_os("ARNIS_CACHE_ROOT")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(dirs::cache_dir);
        // `dirs` reads HOME, which an app process does not have, so the app's
        // own cache stands in. This is read once, hence `prepare` setting
        // ARNIS_CACHE_ROOT before anything asks.
        #[cfg(target_os = "android")]
        let root = root.or_else(|| Some(crate::android_paths::cache_dir()));
        root
""",
    "elevation/cache.rs: cache root",
)

patch(
    SRC / "world_editor" / "bedrock.rs",
    "    dirs::cache_dir().map(|dir| dir.join(\"arnis\").join(\"bedrock-staging\"))\n",
    """    #[cfg(target_os = "android")]
    let root = Some(crate::android_paths::cache_dir().join("arnis").join("bedrock-staging"));
    #[cfg(not(target_os = "android"))]
    let root = dirs::cache_dir().map(|dir| dir.join("arnis").join("bedrock-staging"));
    root
""",
    "world_editor/bedrock.rs: staging directory",
)

# ---------------------------------------------------------------------------
# 6. src/retrieve_data.rs: an Overpass fallback that answers
# ---------------------------------------------------------------------------
retrieve = SRC / "retrieve_data.rs"

patch(
    retrieve,
    """/// `--overpass-url`: self-hosted instances asked, in order, in place of ours.
static OVERPASS_URLS: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());
""",
    """/// Public instances the Android build falls back to when Arnis's own does not
/// answer. It answers 403 or 429 to some networks, and a phone has no
/// `--overpass-url` with which to point elsewhere, so without this a run that
/// misses the tile archive cannot finish at all. Upstream deliberately drops
/// the public instances for desktop, where the tile archive covers the run.
#[cfg(target_os = "android")]
const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
];

/// `--overpass-url`: self-hosted instances asked, in order, in place of ours.
static OVERPASS_URLS: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());
""",
    "retrieve_data.rs: Overpass mirrors",
)

patch(
    retrieve,
    """    if urls.is_empty() {
        vec![ARNIS_OVERPASS_URL.to_string()]
    } else {
""",
    """    if urls.is_empty() {
        // A phone cannot pass `--overpass-url`, so the mirrors ride along after
        // Arnis's own instance and the fetch loop skips whichever fails.
        #[allow(unused_mut)]
        let mut servers = vec![ARNIS_OVERPASS_URL.to_string()];
        #[cfg(target_os = "android")]
        servers.extend(MIRROR_OVERPASS_URLS.iter().map(|url| url.to_string()));
        servers
    } else {
""",
    "retrieve_data.rs: Overpass server list",
)

# ---------------------------------------------------------------------------
# 7. Nothing rfd or trash shaped may survive outside a desktop block
# ---------------------------------------------------------------------------
text = read(gui)
checks = [
    (
        "the rfd import is gated",
        text.count("use rfd::FileDialog;") == 1
        and '#[cfg(not(target_os = "android"))]\nuse rfd::FileDialog;' in text,
    ),
    (
        "only the desktop trash_world names the trash crate",
        text.count("trash::TrashContext") == 2,
    ),
    (
        "trash_world has one Android form and one desktop form",
        text.count('#[cfg(not(target_os = "android"))]\nfn trash_world') == 1
        and text.count('#[cfg(target_os = "android")]\nfn trash_world') == 1,
    ),
    (
        "the folder picker has one Android form and one desktop form",
        text.count('#[cfg(target_os = "android")]\n#[tauri::command]\nfn gui_pick_save_directory') == 1
        and text.count(
            '#[cfg(not(target_os = "android"))]\n#[tauri::command]\nfn gui_pick_save_directory'
        )
        == 1,
    ),
    (
        "revealing a file has one Android form and one desktop form",
        text.count('#[cfg(target_os = "android")]\n#[tauri::command]\nfn gui_show_in_folder') == 1
        and text.count(
            '#[cfg(not(target_os = "android"))]\n#[tauri::command]\nfn gui_show_in_folder'
        )
        == 1,
    ),
]
for description, ok in checks:
    if not ok:
        raise SystemExit(f"[FAIL] {description}")

# ---------------------------------------------------------------------------
# 8. The map's selection cannot be zero-width or zero-height
# ---------------------------------------------------------------------------
# A tap with the "Choose area" tool (no drag) still fires draw:created with a
# zero-area rectangle. Every handle lands on one point, the parent window says
# "selection confirmed", and only Start fails with a raw
# "Failed to parse bounding box: Invalid LLBBox: min_lng ... >= max_lng ..."
# because the backend refuses equal corners. A box that collapses below the
# 6-decimal precision formatBounds sends is refused the same way, so the check
# is done on that same rounded text: the map drops the box and explains, the
# manual coordinate field asks for min < max too.
bbox_js = SRC / "gui" / "js" / "bbox.js"
main_js = SRC / "gui" / "js" / "main.js"
locale = SRC / "gui" / "locales" / "zh-CN.json"

patch(
    bbox_js,
    """    map.on('draw:created', function (e) {
        var area = isArea(e.layer);
        var adding = area && _drawing && _addToSelection && !_shapesLocked && areaLayers().length > 0;
""",
    """    map.on('draw:created', function (e) {
        var area = isArea(e.layer);
        // A tap with the rectangle tool draws a zero-area box; a handle dragged onto
        // the opposite edge collapses one too. The backend refuses equal corners, so
        // drop the box here while the user can still see why.
        if (area) {
            var drawn = e.layer.getBounds();
            if (drawn.getNorth().toFixed(6) === drawn.getSouth().toFixed(6) ||
                drawn.getEast().toFixed(6) === drawn.getWest().toFixed(6)) {
                showRotationToast(mapText('map_area_too_small', 'Selection is too small: drag a larger area.'));
                return;
            }
        }
        var adding = area && _drawing && _addToSelection && !_shapesLocked && areaLayers().length > 0;
""",
    "gui/js/bbox.js: refuse zero-area map selections",
)

patch(
    main_js,
    """        lat2 >= -90 && lat2 <= 90 &&
        lng2 >= -180 && lng2 <= 180
      ) {
""",
    """        lat2 >= -90 && lat2 <= 90 &&
        lng2 >= -180 && lng2 <= 180 &&
        // Equal or swapped corners parse as a box the backend refuses; treat them as input error.
        lat1 < lat2 && lng1 < lng2
      ) {
""",
    "gui/js/main.js: manual bbox input needs min < max",
)

patch(
    locale,
    """  "map_shape_date_line": "请在 180° 经线的一侧绘制区域。",
""",
    """  "map_shape_date_line": "请在 180° 经线的一侧绘制区域。",
  "map_area_too_small": "选区太小，请拖拽出一个更大的区域。",
""",
    "locales/zh-CN.json: message for a zero-area selection",
)


# ---------------------------------------------------------------------------
# 9. Amap tiles as the default map, corrected from GCJ-02 to WGS-84
# ---------------------------------------------------------------------------
# The default OSM host is slow or unreachable on many mainland networks. Amap
# serves its (Chinese-labelled, detailed) tiles from domestic CDNs, but in
# GCJ-02: drawn as-is they are several hundred metres off the WGS-84
# coordinates the selection and the OSM backend use. The tile layer is nudged
# by the projection difference at the map centre, so imagery, selection and
# markers all agree.
index_html = SRC / "gui" / "index.html"
locale_en = SRC / "gui" / "locales" / "en-US.json"

patch(
    bbox_js,
    """    // Define available tile themes
    var tileThemes = {
        'osm': {
""",
    """    // Mainland Chinese tile providers (Amap here) serve GCJ-02 tiles while the
    // rest of the app works in WGS-84. The offset is a few hundred metres and
    // varies by city, so a GCJ tile layer is nudged by the projection of the
    // difference at the map centre: imagery lines up with selections and markers.
    function gcj02Delta(lat, lng) {
        if (lng < 72.004 || lng > 137.8347 || lat < 0.8293 || lat > 55.8271) {
            return [0, 0];
        }
        var a = 6378245.0, ee = 0.00669342162296594323;
        var x = lng - 105.0, y = lat - 35.0;
        var dLat = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x));
        dLat += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
        dLat += (20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin(y / 3.0 * Math.PI)) * 2.0 / 3.0;
        dLat += (160.0 * Math.sin(y / 12.0 * Math.PI) + 320.0 * Math.sin(y * Math.PI / 30.0)) * 2.0 / 3.0;
        var dLng = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x));
        dLng += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
        dLng += (20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin(x / 3.0 * Math.PI)) * 2.0 / 3.0;
        dLng += (150.0 * Math.sin(x / 12.0 * Math.PI) + 300.0 * Math.sin(x / 30.0 * Math.PI)) * 2.0 / 3.0;
        var radLat = lat / 180.0 * Math.PI;
        var magic = Math.sin(radLat);
        magic = 1 - ee * magic * magic;
        var sqrtMagic = Math.sqrt(magic);
        dLat = (dLat * 180.0) / ((a * (1 - ee)) / (magic * sqrtMagic) * Math.PI);
        dLng = (dLng * 180.0) / (a / sqrtMagic * Math.cos(radLat) * Math.PI);
        return [dLat, dLng];
    }

    function applyGcjCorrection(layer) {
        // The nudge moves the tiles off the viewport they were loaded for, so ask
        // for a ring of extra tiles around it: without this the far edges go blank.
        var baseTiledPixelBounds = layer._getTiledPixelBounds;
        layer._getTiledPixelBounds = function (center) {
            var bounds = baseTiledPixelBounds.call(this, center);
            var delta = gcj02Delta(center.lat, center.lng);
            if (delta[0] === 0 && delta[1] === 0) return bounds;
            var zoom = this._tileZoom;
            var here = this._map.project(center, zoom);
            var gcj = this._map.project(
                L.latLng(center.lat + delta[0], center.lng + delta[1]), zoom);
            if (isNaN(here.x) || isNaN(here.y) || isNaN(gcj.x) || isNaN(gcj.y)) return bounds;
            var pad = L.point(Math.abs(here.x - gcj.x), Math.abs(here.y - gcj.y)).add([1, 1]);
            return L.bounds(bounds.min.subtract(pad), bounds.max.add(pad));
        };
        // GridLayer recomputes the tile container transform on every view change;
        // wrapping it keeps the nudge in step with panning and zooming.
        layer._setZoomTransform = function (level, center, zoom) {
            var scale = this._map.getZoomScale(zoom, level.zoom);
            var pos = level.origin.multiplyBy(scale)
                .subtract(this._map._getNewPixelOrigin(center, zoom)).round();
            var delta = gcj02Delta(center.lat, center.lng);
            if (delta[0] !== 0 || delta[1] !== 0) {
                var here = this._map.project(center, zoom);
                var gcj = this._map.project(L.latLng(center.lat + delta[0], center.lng + delta[1]), zoom);
                pos = pos.add(new L.Point(here.x - gcj.x, here.y - gcj.y)).round();
            }
            if (L.Browser.any3d) {
                L.DomUtil.setTransform(level.el, pos, scale);
            } else {
                L.DomUtil.setPosition(level.el, pos);
            }
        };
    }

    // Define available tile themes
    var tileThemes = {
        // Amap: Chinese labels and a domestic CDN; GCJ-02 tiles, corrected above.
        'amap': {
            url: 'https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}',
            options: {
                attribution: '&copy; <a href="https://www.amap.com/" target="_blank">高德地图</a>',
                subdomains: '1234',
                maxZoom: 18
            },
            gcj: true
        },
        'amap-satellite': {
            url: 'https://webst0{s}.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}',
            options: {
                attribution: '&copy; <a href="https://www.amap.com/" target="_blank">高德地图</a>',
                subdomains: '1234',
                maxZoom: 18
            },
            gcj: true
        },
        'osm': {
""",
    "gui/js/bbox.js: Amap tile themes with GCJ-02 correction",
)

patch(
    bbox_js,
    """            currentTileLayer = L.tileLayer(theme.url, theme.options);

            var errorCount = 0;
""",
    """            currentTileLayer = L.tileLayer(theme.url, theme.options);
            if (theme.gcj) applyGcjCorrection(currentTileLayer);

            var errorCount = 0;
""",
    "gui/js/bbox.js: apply GCJ-02 correction to GCJ themes",
)

patch(
    bbox_js,
    """    var BASEMAP_FALLBACK_CHAIN = [
        'osm',
""",
    """    var BASEMAP_FALLBACK_CHAIN = [
        'amap',
        'amap-satellite',
        'osm',
""",
    "gui/js/bbox.js: Amap first in the basemap failover chain",
)

patch(
    bbox_js,
    """    // Load saved theme or default to OSM
    var savedTheme = localStorage.getItem('selectedTileTheme') || 'osm';
    var selectedEarthTheme = savedTheme;
""",
    """    // Amap is the default now. Once per install the old default ('osm', or
    // nothing stored) is migrated; picking OSM again afterwards still sticks.
    if (!localStorage.getItem('amapDefaultV1')) {
        localStorage.setItem('amapDefaultV1', '1');
        if (!localStorage.getItem('selectedTileTheme') || localStorage.getItem('selectedTileTheme') === 'osm') {
            localStorage.setItem('selectedTileTheme', 'amap');
        }
    }
    var savedTheme = localStorage.getItem('selectedTileTheme') || 'amap';
    var selectedEarthTheme = savedTheme;
""",
    "gui/js/bbox.js: default to Amap with a one-time preference migration",
)

patch(
    index_html,
    """                      <option value="osm">Standard</option>
                      <option value="esri-imagery" data-localize="map_theme_satellite">Satellite</option>
""",
    """                      <option value="amap" data-localize="map_theme_amap">高德地图</option>
                      <option value="amap-satellite" data-localize="map_theme_amap_satellite">高德卫星</option>
                      <option value="osm">Standard</option>
                      <option value="esri-imagery" data-localize="map_theme_satellite">Satellite</option>
""",
    "gui/index.html: Amap options in the map theme selector",
)

patch(
    main_js,
    """  // Load saved tile theme preference
  const savedTileTheme = localStorage.getItem('selectedTileTheme') || 'osm';
  tileThemeSelect.value = savedTileTheme;
""",
    """  // The map defaults to Amap now; run the same one-time migration as the map frame.
  if (!localStorage.getItem('amapDefaultV1')) {
    localStorage.setItem('amapDefaultV1', '1');
    if (!localStorage.getItem('selectedTileTheme') || localStorage.getItem('selectedTileTheme') === 'osm') {
      localStorage.setItem('selectedTileTheme', 'amap');
    }
  }
  // Load saved tile theme preference
  const savedTileTheme = localStorage.getItem('selectedTileTheme') || 'amap';
  tileThemeSelect.value = savedTileTheme;
""",
    "gui/js/main.js: default theme migration in the theme selector",
)

patch(
    locale,
    """  "map_theme": "地图主题",
""",
    """  "map_theme": "地图主题",
  "map_theme_amap": "高德地图",
  "map_theme_amap_satellite": "高德卫星",
""",
    "locales/zh-CN.json: Amap theme labels",
)

patch(
    locale_en,
    """  "map_theme": "Map Theme",
""",
    """  "map_theme": "Map Theme",
  "map_theme_amap": "Amap",
  "map_theme_amap_satellite": "Amap Satellite",
""",
    "locales/en-US.json: Amap theme labels",
)

# ---------------------------------------------------------------------------
# 10. A run that cannot stay at 0-1%: probe the data sources and fail fast
# ---------------------------------------------------------------------------
# On a phone, the first network steps of a run are: the tile archive index
# (120 s timeout), then Overpass instances one after another (360 s each). A
# host that does not answer on the user's network therefore keeps the bar at
# 0-1% for many minutes per host, with no hint of what is happening. Android
# has no --overpass-url either. So: probe the Overpass instances in parallel
# with a tiny query and put the ones that answered first; shorten the connect
# timeouts; and report which source is being tried on the status line.
patch(
    retrieve,
    """const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
];
""",
    """const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
];
""",
    "retrieve_data.rs: more Overpass mirrors",
)

patch(
    retrieve,
    """        servers
    } else {
        urls.clone()
    }
}
""",
    """        servers
    } else {
        urls.clone()
    }
}

/// Asks every Overpass instance a tiny query at once and returns the ones that
/// answered, fastest first. Android has no `--overpass-url`: without this a
/// dead mirror costs its full timeout before the next one is even tried.
#[cfg(target_os = "android")]
fn probe_overpass_urls(candidates: &[String]) -> Vec<String> {
    use std::sync::mpsc;
    use std::time::Instant;
    let (tx, rx) = mpsc::channel::<(u128, String)>();
    for url in candidates {
        let url = url.clone();
        let tx = tx.clone();
        std::thread::spawn(move || {
            let started = Instant::now();
            let Ok(client) = ClientBuilder::new()
                .connect_timeout(Duration::from_secs(5))
                .timeout(Duration::from_secs(12))
                .user_agent(OSM_USER_AGENT)
                .build()
            else {
                return;
            };
            let query = "[out:json][timeout:5];node(1);out;";
            if let Ok(resp) = client.get(url.as_str()).query(&[("data", query)]).send() {
                if resp.status().is_success() {
                    if let Ok(body) = resp.text() {
                        if body.contains("\\"version\\"") {
                            let _ = tx.send((started.elapsed().as_millis(), url));
                        }
                    }
                }
            }
        });
    }
    drop(tx);
    let mut answered: Vec<(u128, String)> = rx.iter().collect();
    answered.sort_by_key(|(ms, _)| *ms);
    answered.into_iter().map(|(_, url)| url).collect()
}
""",
    "retrieve_data.rs: parallel Overpass reachability probe",
)

patch(
    retrieve,
    """    let client: Client = ClientBuilder::new()
        .timeout(Duration::from_secs(timeout_secs))
        .user_agent(OSM_USER_AGENT)
        .build()?;
""",
    """    let client: Client = ClientBuilder::new()
        // A host that never answers must not hold the run: Android relies on the
        // mirrors getting a turn in seconds, not after a full timeout.
        .connect_timeout(Duration::from_secs(8))
        .timeout(Duration::from_secs(timeout_secs))
        .user_agent(OSM_USER_AGENT)
        .build()?;
""",
    "retrieve_data.rs: connect timeout for Overpass requests",
)

patch(
    retrieve,
    """    let arnis_api_servers = overpass_urls();
    let api_servers: Vec<&str> = vec![];
""",
    """    #[allow(unused_mut)]
    let mut arnis_api_servers = overpass_urls();
    // Probe first on Android: the instances that answer go first, the rest stay
    // behind them as a last resort so nothing that might work is dropped.
    #[cfg(target_os = "android")]
    {
        emit_gui_progress_update(
            crate::progress::MESSAGE_ONLY,
            "Checking OSM data sources...",
        );
        let answered = probe_overpass_urls(&arnis_api_servers);
        // Not one instance answered a few-node query: the long query cannot
        // succeed either, and trying each for its full timeout is the
        // "stuck at 1%" this probe exists to avoid.
        if answered.is_empty() {
            let msg = "No OSM data source could be reached. Check the network and try again.";
            crate::progress::emit_gui_error(msg);
            return Err(msg.into());
        }
        let mut rest = arnis_api_servers.clone();
        rest.retain(|u| !answered.contains(u));
        arnis_api_servers = answered;
        arnis_api_servers.extend(rest);
    }
    let api_servers: Vec<&str> = vec![];
""",
    "retrieve_data.rs: probe instances before the long query",
)

patch(
    retrieve,
    """            for (i, (url, kind)) in request_plan.iter().enumerate() {
                let timeout_secs = if url.contains("private.coffee") {
                    120
                } else {
                    360
                };
                println!("Downloading from {url} with method {download_method}...");
""",
    """            for (i, (url, kind)) in request_plan.iter().enumerate() {
                // A phone gives up on a slow instance sooner than a desktop run;
                // the probe already put the answering instances first.
                #[cfg(target_os = "android")]
                let timeout_secs = 90;
                #[cfg(not(target_os = "android"))]
                let timeout_secs = if url.contains("private.coffee") {
                    120
                } else {
                    360
                };
                // Every source tried moves the bar on (1% to 5%), so a run that
                // is working through slow instances no longer looks stuck at 1%.
                #[cfg(target_os = "android")]
                emit_gui_progress_update(
                    1.0 + 4.0 * (i as f64 / total.max(1) as f64),
                    &format!(
                        "Downloading data from source {}/{} ({})...",
                        i + 1,
                        total,
                        url_host(url)
                    ),
                );
                println!("Downloading from {url} with method {download_method}...");
""",
    "retrieve_data.rs: per-source status, progress and shorter Android timeout",
)

patch(
    retrieve,
    """                        if i + 1 < total {
                            let delay_secs = if *kind == ServerKind::Fallback { 5 } else { 3 };
                            println!("Retrying in {delay_secs}s (attempt {}/{total})...", i + 1);
""",
    """                        if i + 1 < total {
                            // On a phone the next source answers sooner than the wait:
                            // keep the pause short so a run of dead mirrors passes fast.
                            #[cfg(target_os = "android")]
                            let delay_secs = if *kind == ServerKind::Fallback { 2 } else { 1 };
                            #[cfg(not(target_os = "android"))]
                            let delay_secs = if *kind == ServerKind::Fallback { 5 } else { 3 };
                            println!("Retrying in {delay_secs}s (attempt {}/{total})...", i + 1);
""",
    "retrieve_data.rs: shorter retry pause on Android",
)

patch(
    SRC / "osm_tiles.rs",
    """    crate::net::ensure_online("OSM tile archive index")?;
    let body = client
        .get(&url)
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.bytes())
""",
    """    crate::net::ensure_online("OSM tile archive index")?;
    // On Android an index host that does not answer must hand over to Overpass
    // quickly instead of holding the run at 1% for two minutes.
    #[cfg(target_os = "android")]
    let client = Client::builder()
        .connect_timeout(Duration::from_secs(4))
        .timeout(Duration::from_secs(12))
        .user_agent(crate::retrieve_data::OSM_USER_AGENT)
        .build()
        .map_err(|e| e.to_string())?;
    let body = client
        .get(&url)
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.bytes())
""",
    "osm_tiles.rs: short index timeout on Android",
)

# ---------------------------------------------------------------------------
# 11. The front end says why a start was refused
# ---------------------------------------------------------------------------
# A refused gui_start_generation used to be logged and then wipe the status
# line, leaving the bar at 0%. The reason belongs on the line.
patch(
    main_js,
    """  } catch (error) {
    console.error("Error starting generation:", error);
  } finally {
""",
    """  } catch (error) {
    console.error("Error starting generation:", error);
    // A refused start used to clear the status line and leave the bar at 0%,
    // which reads as a hung run: show the backend's reason instead.
    const info = document.getElementById('progress-info');
    if (info) {
      info.textContent = (error && (error.message || error.toString())) || String(error);
      info.style.color = "#fa7878";
    }
  } finally {
""",
    "gui/js/main.js: show the reason when the start is refused",
)

# ---------------------------------------------------------------------------
# 12. The "no source answered" error in the window's own language
# ---------------------------------------------------------------------------
# emit_gui_error cuts the status line to 35 characters, so this arrives as
# "Error! No OSM data source could be reac". Show the full localized message.
meld_js = SRC / "gui" / "js" / "meld-features.js"
patch(
    meld_js,
    """export function progressText({ message = '', detail = '' }) {
  if (message.startsWith('region_download_fallback')) {
""",
    """export function progressText({ message = '', detail = '' }) {
  if ((detail || '').includes('No OSM data source could be reached') || message.includes('No OSM data source')) {
    const text = t('osm_no_source', 'No OSM data source could be reached. Check the network and try again.');
    return { text, title: detail, log: detail || message, notice: false };
  }
  if (message.startsWith('region_download_fallback')) {
""",
    "gui/js/meld-features.js: localized text for the no-source error",
)

patch(
    locale,
    """  "map_area_too_small": "选区太小，请拖拽出一个更大的区域。",
""",
    """  "map_area_too_small": "选区太小，请拖拽出一个更大的区域。",
  "osm_no_source": "无法连接 OSM 数据源（所有 Overpass 镜像均无应答），请检查网络或切换网络后重试。",
""",
    "locales/zh-CN.json: no-source error text",
)


# ---------------------------------------------------------------------------
# 13. A readable, detailed progress panel
# ---------------------------------------------------------------------------
# On a light phone screen the old progress bar was a pale grey track
# (#e0e0e0) on a near-white page, filled with mid green (#4caf50) and labelled
# in near-white text: the states were almost the same colour, so the run was
# hard to read. The panel becomes a dark card of its own in both colour schemes
# with a bright amber fill, a phase badge, a large percentage, stage ticks and
# an elapsed / remaining / current-step line. The stage lines from the engine
# get their Chinese wording in meld-features.js.
gui_css = SRC / "gui" / "css" / "styles.css"
progress_js = SRC / "gui" / "js" / "progress-ui.js"

patch(
    gui_css,
    r""".progress-info-text {
  font-size: 0.9em;
  color: #ececec;
  display: block;
  font-weight: bold;
  min-height: 1.5em;
  line-height: 1.25em;
  margin-bottom: 5px;
}
""",
    r""".progress-info-text {
  display: block;
  min-height: 1.4em;
  margin-bottom: 6px;
  font-size: 0.82em;
  font-weight: 700;
  line-height: 1.35;
  color: #ffffff;
  overflow-wrap: anywhere;
}
""",
    "gui/css/styles.css: bright status text on the progress card",
)

patch(
    gui_css,
    r""".progress-eta-overlay {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  z-index: 1;
  color: #ffffff;
  font-size: 0.85em;
  line-height: 1;
  font-weight: 700;
  white-space: nowrap;
  pointer-events: none;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.85), 0 0 2px rgba(0, 0, 0, 0.7);
  opacity: 0;
  transition: opacity 0.3s ease;
}
""",
    r""".progress-eta-overlay {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  z-index: 3;
  padding: 0 7px;
  border-radius: 999px;
  background: rgba(8, 10, 13, 0.86);
  color: #ffffff;
  font-size: 0.68em;
  line-height: 1.6;
  font-weight: 700;
  white-space: nowrap;
  pointer-events: none;
  text-shadow: none;
  opacity: 0;
  transition: opacity 0.3s ease;
}
""",
    "gui/css/styles.css: ETA pill over the bar",
)

patch(
    gui_css,
    r""".progress-section {
  margin-top: auto;
}

.progress-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.progress-bar-container {
  flex: 1;
  height: 20px;
  background-color: #e0e0e0;
  border-radius: 10px;
  overflow: hidden;
  position: relative;
}

#progress-detail {
  min-width: 40px;
  text-align: right;
  font-size: 0.9em;
  color: #fff;
}

.progress-bar {
  height: 100%;
  width: 0%;
  background-color: #4caf50;
  transition: width 0.4s;
  position: relative;
  overflow: hidden;
}

/* Subtle modern sheen: evenly-spaced soft diagonal highlights drifting across.
   Period is 16px along the 45deg axis; the keyframe shifts by 16/cos45 so the
   loop is seamless. Animates background-position only (width stays JS-driven). */
.progress-bar::after {
  content: "";
  position: absolute;
  inset: 0;
  pointer-events: none;
  background-image: repeating-linear-gradient(
    45deg,
    transparent 0,
    transparent 6px,
    rgba(255, 255, 255, 0.12) 8px,
    rgba(255, 255, 255, 0.12) 11px,
    transparent 13px,
    transparent 16px
  );
  will-change: background-position;
  animation: progress-sheen 2s linear infinite;
}

@keyframes progress-sheen {
  from { background-position: 0 0; }
  to { background-position: 22.627px 0; }
}

@media (prefers-reduced-motion: reduce) {
  .progress-bar::after { animation: none; will-change: auto; }
}
""",
    r"""/* The progress panel is a dark card of its own, in light and dark mode alike:
   on the light window the old light-grey track and pale text were nearly the
   same colour as the page. */
.progress-section {
  margin-top: auto;
  padding: 9px 11px 8px;
  border: 1px solid #4b525c;
  border-radius: 10px;
  background: #23262b;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.28);
}

/* Phase badge on the left, the big percentage on the right. */
.progress-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 24px;
  margin-bottom: 4px;
}

.progress-stage {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 2px 9px;
  border-radius: 999px;
  background: #ffcc3f;
  color: #1b1b1b;
  font-size: 0.74em;
  font-weight: 800;
  line-height: 1.55;
  letter-spacing: 0.02em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.progress-stage[hidden] {
  display: none;
}

.progress-stage::before {
  content: "";
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

@keyframes progress-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.25; }
}

.progress-section[data-state="running"] .progress-stage::before {
  animation: progress-pulse 1.1s ease-in-out infinite;
}

.progress-section[data-state="done"] .progress-stage {
  background: #2fd07a;
  color: #0c2417;
}

.progress-section[data-state="error"] .progress-stage {
  background: #ff5a5a;
  color: #2a0505;
}

.progress-section[data-state="stopped"] .progress-stage {
  background: #a7b0bc;
  color: #1a1c20;
}

.progress-row {
  display: block;
}

.progress-bar-container {
  width: 100%;
  height: 18px;
  background: #121418;
  border: 1px solid #5b6470;
  border-radius: 9px;
  overflow: hidden;
  position: relative;
  box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.6);
}

/* Where the stages change (20 / 70 / 90 / 97 %), so a run's phases show on the bar. */
.progress-bar-container::after {
  content: "";
  position: absolute;
  inset: 0;
  z-index: 2;
  pointer-events: none;
  background-image:
    linear-gradient(90deg, transparent calc(20% - 1px), rgba(255, 255, 255, 0.22) calc(20% - 1px) 20%, transparent 20%),
    linear-gradient(90deg, transparent calc(70% - 1px), rgba(255, 255, 255, 0.22) calc(70% - 1px) 70%, transparent 70%),
    linear-gradient(90deg, transparent calc(90% - 1px), rgba(255, 255, 255, 0.22) calc(90% - 1px) 90%, transparent 90%),
    linear-gradient(90deg, transparent calc(97% - 1px), rgba(255, 255, 255, 0.22) calc(97% - 1px) 97%, transparent 97%);
}

#progress-detail {
  margin-inline-start: auto;
  min-width: 0;
  text-align: right;
  font-size: 1.45em;
  font-weight: 800;
  line-height: 1;
  letter-spacing: -0.01em;
  color: #ffd65c;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.progress-section[data-state="done"] #progress-detail {
  color: #4ce08e;
}

.progress-section[data-state="error"] #progress-detail {
  color: #ff7b7b;
}

.progress-bar {
  height: 100%;
  width: 0%;
  border-radius: 8px;
  background: linear-gradient(90deg, #ffc93c 0%, #ff9f1c 100%);
  transition: width 0.4s;
  position: relative;
  overflow: hidden;
}

.progress-section[data-state="done"] .progress-bar {
  background: linear-gradient(90deg, #2fd07a 0%, #16b364 100%);
}

.progress-section[data-state="error"] .progress-bar {
  background: linear-gradient(90deg, #ff6b6b 0%, #e23b3b 100%);
}

/* Subtle modern sheen: evenly-spaced soft diagonal highlights drifting across.
   Period is 16px along the 45deg axis; the keyframe shifts by 16/cos45 so the
   loop is seamless. Animates background-position only (width stays JS-driven). */
.progress-bar::after {
  content: "";
  position: absolute;
  inset: 0;
  pointer-events: none;
  background-image: repeating-linear-gradient(
    45deg,
    transparent 0,
    transparent 6px,
    rgba(255, 255, 255, 0.26) 8px,
    rgba(255, 255, 255, 0.26) 11px,
    transparent 13px,
    transparent 16px
  );
  will-change: background-position;
  animation: progress-sheen 2s linear infinite;
}

@keyframes progress-sheen {
  from { background-position: 0 0; }
  to { background-position: 22.627px 0; }
}

/* Elapsed time, estimated time left and the current step, under the bar. */
.progress-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1px 10px;
  margin-top: 6px;
  font-size: 0.72em;
  line-height: 1.5;
  color: #c6ced8;
  font-variant-numeric: tabular-nums;
}

.progress-stats > span {
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.progress-stats > span:empty {
  display: none;
}

#progress-step {
  color: #ffd65c;
  font-weight: 600;
}

@media (prefers-reduced-motion: reduce) {
  .progress-bar::after { animation: none; will-change: auto; }
  .progress-section[data-state="running"] .progress-stage::before { animation: none; }
}
""",
    "gui/css/styles.css: high-contrast progress card, phase badge, stage ticks, stats row",
)

patch(
    index_html,
    r"""            <span id="progress-info" class="progress-info-text"></span>
""",
    "",
    "gui/index.html: move the status line under the progress head",
)

patch(
    index_html,
    r"""            <div class="progress-row">
              <div class="progress-bar-container">
                <div class="progress-bar" id="progress-bar"></div>
                <span id="progress-eta" class="progress-eta-overlay" dir="ltr"><span class="eta-on" aria-hidden="true"></span><span class="eta-off"></span></span>
              </div>
              <span id="progress-detail">0%</span>
            </div>
""",
    r"""            <div class="progress-head">
              <span id="progress-stage" class="progress-stage" hidden></span>
              <span id="progress-detail" class="progress-percent" aria-live="off">0%</span>
            </div>
            <span id="progress-info" class="progress-info-text"></span>
            <div class="progress-row">
              <div class="progress-bar-container">
                <div class="progress-bar" id="progress-bar"></div>
                <span id="progress-eta" class="progress-eta-overlay" dir="ltr"><span class="eta-on" aria-hidden="true"></span><span class="eta-off"></span></span>
              </div>
            </div>
            <div id="progress-stats" class="progress-stats">
              <span id="progress-elapsed"></span>
              <span id="progress-remaining"></span>
              <span id="progress-step"></span>
            </div>
""",
    "gui/index.html: phase badge, large percentage, stats row",
)

patch(
    index_html,
    r"""  <script type="module" src="./js/main.js" defer></script>
""",
    r"""  <script type="module" src="./js/main.js" defer></script>
  <script type="module" src="./js/progress-ui.js" defer></script>
""",
    "gui/index.html: load progress-ui.js",
)

create(
    progress_js,
    r"""// Detailed generation progress: a phase badge, the current step and the elapsed
// and estimated remaining time around the main progress bar. Self-contained:
// it only listens to `progress-update` (and to the Start button) and writes to
// its own elements, so it never fights main.js over the bar, the ETA or the
// status line.

import { t } from './meld-features.js';

const $ = (id) => document.getElementById(id);

// Where each stage of the run sits on the monotonic 0-100% bar (see progress.rs).
const PHASES = [
  { hi: 10, key: 'progress_phase_download', fallback: 'Downloading data' },
  { hi: 20, key: 'progress_phase_prepare', fallback: 'Preparing data' },
  { hi: 70, key: 'progress_phase_area', fallback: 'Generating area' },
  { hi: 90, key: 'progress_phase_ground', fallback: 'Generating ground' },
  { hi: 97, key: 'progress_phase_save', fallback: 'Saving world' },
  { hi: Infinity, key: 'progress_phase_finalize', fallback: 'Finalizing' },
];

let state = 'idle'; // idle | running | done | error | stopped
let progress = 0;
let stage = null;
let step = '';
let startedAt = 0;
let endedAt = 0;
let pendingStart = 0;
let timer = null;

function phaseFor(p) {
  for (const phase of PHASES) {
    if (p < phase.hi) return phase;
  }
  return PHASES[PHASES.length - 1];
}

function formatDuration(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const mm = h ? String(m).padStart(2, '0') : String(m);
  const ss = String(s).padStart(2, '0');
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

// main.js writes the countdown into #progress-eta ("1m 5s", "45s", "2h 3m");
// read it back so the stats line can say it in the window's language.
function etaSeconds() {
  const off = document.querySelector('#progress-eta .eta-off');
  const text = off ? off.textContent.trim() : '';
  if (!text) return null;
  const m = /^(?:(\d+)h )?(?:(\d+)m )?(?:(\d+)s)?$/.exec(text);
  if (!m) return null;
  const total = Number(m[1] || 0) * 3600 + Number(m[2] || 0) * 60 + Number(m[3] || 0);
  return total > 0 ? total : null;
}

function stepFor(message) {
  let m = /^Downloading data from source (\d+)\/(\d+) \(([^)]+)\)/.exec(message);
  if (m) return t('progress_step_source', 'Source {i}/{n} · {host}', { i: m[1], n: m[2], host: m[3] });
  m = /^Building pieces\.\.\. (\d+)\/(\d+)/.exec(message);
  if (m) return t('progress_step_cells', 'Cells {done}/{total}', { done: m[1], total: m[2] });
  m = /^Facades: .+ (\d+)\/(\d+)/.exec(message);
  if (m) return t('progress_step_fine', 'Step {done}/{total}', { done: m[1], total: m[2] });
  return '';
}

function renderTimes() {
  const elapsedEl = $('progress-elapsed');
  if (elapsedEl) {
    if (state === 'idle' || !startedAt) {
      elapsedEl.textContent = '';
    } else {
      const end = endedAt || performance.now();
      elapsedEl.textContent = t('progress_elapsed', 'Elapsed {time}', {
        time: formatDuration((end - startedAt) / 1000),
      });
    }
  }
  const remainingEl = $('progress-remaining');
  if (remainingEl) {
    const eta = state === 'running' ? etaSeconds() : null;
    remainingEl.textContent =
      eta == null
        ? ''
        : t('progress_remaining', 'About {time} left', { time: formatDuration(eta) });
  }
}

function render() {
  const section = document.querySelector('.progress-section');
  if (section) section.dataset.state = state;

  const badge = $('progress-stage');
  if (badge) {
    let text = '';
    if (state === 'done') text = t('progress_phase_done', 'Done');
    else if (state === 'error') text = t('progress_phase_error', 'Error');
    else if (state === 'stopped') text = t('progress_phase_stopped', 'Stopped');
    else if (state === 'running' && stage) text = t(stage.key, stage.fallback);
    badge.textContent = text;
    badge.hidden = !text;
  }

  const stepEl = $('progress-step');
  if (stepEl) {
    stepEl.textContent = step;
    stepEl.title = step;
  }

  renderTimes();
}

function stopTimer() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

function startTimer() {
  if (timer) return;
  timer = setInterval(renderTimes, 500);
}

function begin() {
  const now = performance.now();
  state = 'running';
  // The click is when the user's wait started: the first event can be a while later.
  startedAt = pendingStart && now - pendingStart < 10 * 60 * 1000 ? pendingStart : now;
  endedAt = 0;
  pendingStart = 0;
  startTimer();
}

function finish(next) {
  if (!startedAt) startedAt = pendingStart || performance.now();
  state = next;
  endedAt = performance.now();
  if (next === 'done') progress = 100;
  if (next === 'error') progress = 0;
  stage = phaseFor(progress);
  step = '';
  stopTimer();
  render();
}

function clearRun() {
  state = 'idle';
  progress = 0;
  stage = null;
  step = '';
  startedAt = 0;
  endedAt = 0;
  stopTimer();
}

function onProgress(payload) {
  if (!payload || typeof payload !== 'object' || payload.piece) return;
  const p = typeof payload.progress === 'number' ? payload.progress : -1;
  const message = typeof payload.message === 'string' ? payload.message : '';

  const ending = /^Done!/.test(message)
    ? 'done'
    : /^Error!/.test(message)
      ? 'error'
      : /^(Stopped\.|The retried cells are built)/.test(message)
        ? 'stopped'
        : null;
  if (ending) {
    finish(ending);
    return;
  }

  // A leftover end state gives way to the first event of a new run.
  if (state !== 'running' && state !== 'idle' && (p > 0 || message)) clearRun();

  if (p > 0) {
    if (state !== 'running') begin();
    if (p >= progress) progress = p; // the bar only moves forward
    stage = phaseFor(progress);
  } else if (message && state !== 'running') {
    // The probe stage only carries a message (progress = -1).
    begin();
    if (!stage) stage = phaseFor(progress);
  }

  step = stepFor(message);
  render();
}

function onClickStart() {
  pendingStart = performance.now();
  clearRun();
  render();
}

function init() {
  const button = $('start-button');
  if (button) button.addEventListener('click', onClickStart, { capture: true, passive: true });

  const tauri = window.__TAURI__;
  if (tauri && tauri.event && typeof tauri.event.listen === 'function') {
    tauri.event.listen('progress-update', (event) => {
      try {
        onProgress(event && event.payload);
      } catch (err) {
        console.error('progress-ui:', err);
      }
    });
  }
  render();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
""",
    "gui/js/progress-ui.js: phase badge, elapsed / remaining time and current step",
)

patch(
    meld_js,
    r"""export function progressText({ message = '', detail = '' }) {
""",
    r"""// The engine's stage lines are English. Show them in the loaded language when
// the language has a string for them, and leave the raw line alone otherwise.
function localizedStage(message) {
  const L = window.localization;
  if (!L) return null;
  const say = (key, vars) => (L[key] ? t(key, message, vars) : null);
  const stages = [
    [/^Downloading data from source (\d+)\/(\d+) \(([^)]+)\)\.\.\.$/, 'progress_msg_source', (m) => ({ i: m[1], n: m[2], host: m[3] })],
    [/^Downloading data\.\.\.$/, 'progress_msg_downloading'],
    [/^Checking OSM data sources\.\.\.$/, 'progress_msg_checking'],
    [/^Loading data from file\.\.\.$/, 'progress_msg_loading_file'],
    [/^Reading the \.pbf extract\.\.\.$/, 'progress_msg_pbf'],
    [/^Processing elevation\.\.\.$/, 'progress_msg_elevation'],
    [/^Processing terrain\.\.\.$/, 'progress_msg_terrain'],
    [/^Transforming map\.\.\.$/, 'progress_msg_transform'],
    [/^Processing data\.\.\.$/, 'progress_msg_processing'],
    [/^Generating area\.\.\.$/, 'progress_msg_area'],
    [/^Generating ground\.\.\.$/, 'progress_msg_ground'],
    [/^Saving world\.\.\.$/, 'progress_msg_saving'],
    [/^Saving Bedrock world\.\.\.$/, 'progress_msg_saving_bedrock'],
    [/^Finalizing world\.\.\.$/, 'progress_msg_finalizing'],
    [/^Carving caves\.\.\.$/, 'progress_msg_caves'],
    [/^Sprinkling ore veins\.\.\.$/, 'progress_msg_ores'],
    [/^Done! World generation completed\.$/, 'progress_msg_done'],
    [/^Done! The local archive is ready\.$/, 'progress_msg_archive_ready'],
  ];
  for (const [re, key, vars] of stages) {
    const m = re.exec(message);
    if (m) return say(key, vars ? vars(m) : undefined);
  }
  return null;
}

export function progressText({ message = '', detail = '' }) {
""",
    "gui/js/meld-features.js: stage lines in the window's language",
)

patch(
    meld_js,
    r"""  return { text: message, title: detail, log: detail || null, notice: false };
}
""",
    r"""  const stage = localizedStage(message);
  if (stage) return { text: stage, title: detail, log: detail || null, notice: false };
  return { text: message, title: detail, log: detail || null, notice: false };
}
""",
    "gui/js/meld-features.js: use the localized stage lines",
)

patch(
    locale,
    r"""  "lidar_over_limit": "已跳过激光数据：该区域约需 {mb} MB，超过下载上限（{limit} MB）。可在 自定义设置 > 高级 > 激光数据 中调高。"
}
""",
    r"""  "lidar_over_limit": "已跳过激光数据：该区域约需 {mb} MB，超过下载上限（{limit} MB）。可在 自定义设置 > 高级 > 激光数据 中调高。",
  "progress_phase_download": "下载数据",
  "progress_phase_prepare": "处理数据",
  "progress_phase_area": "生成区域",
  "progress_phase_ground": "生成地面",
  "progress_phase_save": "保存世界",
  "progress_phase_finalize": "收尾",
  "progress_phase_done": "完成",
  "progress_phase_error": "出错",
  "progress_phase_stopped": "已停止",
  "progress_elapsed": "已用 {time}",
  "progress_remaining": "剩余约 {time}",
  "progress_step_source": "数据源 {i}/{n} · {host}",
  "progress_step_cells": "单元格 {done}/{total}",
  "progress_step_fine": "步骤 {done}/{total}",
  "progress_msg_downloading": "正在下载地图数据…",
  "progress_msg_source": "正在从数据源 {i}/{n} 下载地图…",
  "progress_msg_checking": "正在检测可用数据源…",
  "progress_msg_loading_file": "正在读取本地数据…",
  "progress_msg_pbf": "正在读取 .pbf 数据…",
  "progress_msg_elevation": "正在处理高程数据…",
  "progress_msg_terrain": "正在处理地形…",
  "progress_msg_transform": "正在转换地图数据…",
  "progress_msg_processing": "正在处理地图数据…",
  "progress_msg_area": "正在生成区域…",
  "progress_msg_ground": "正在生成地面…",
  "progress_msg_saving": "正在保存世界…",
  "progress_msg_saving_bedrock": "正在保存 Bedrock 世界…",
  "progress_msg_finalizing": "正在收尾…",
  "progress_msg_caves": "正在雕刻洞穴…",
  "progress_msg_ores": "正在生成矿脉…",
  "progress_msg_done": "生成完成！",
  "progress_msg_archive_ready": "本地缓存已就绪。"
}
""",
    "locales/zh-CN.json: detailed progress texts",
)

patch(
    locale_en,
    r"""  "lidar_over_limit": "Laser data skipped: the area needs about {mb} MB, more than the Download Limit of {limit} MB. Raise it under Settings > Advanced > Laser Data."
}
""",
    r"""  "lidar_over_limit": "Laser data skipped: the area needs about {mb} MB, more than the Download Limit of {limit} MB. Raise it under Settings > Advanced > Laser Data.",
  "progress_phase_download": "Downloading data",
  "progress_phase_prepare": "Preparing data",
  "progress_phase_area": "Generating area",
  "progress_phase_ground": "Generating ground",
  "progress_phase_save": "Saving world",
  "progress_phase_finalize": "Finalizing",
  "progress_phase_done": "Done",
  "progress_phase_error": "Error",
  "progress_phase_stopped": "Stopped",
  "progress_elapsed": "Elapsed {time}",
  "progress_remaining": "About {time} left",
  "progress_step_source": "Source {i}/{n} · {host}",
  "progress_step_cells": "Cells {done}/{total}",
  "progress_step_fine": "Step {done}/{total}",
  "progress_msg_downloading": "Downloading map data…",
  "progress_msg_source": "Downloading from source {i}/{n}…",
  "progress_msg_checking": "Checking available OSM sources…",
  "progress_msg_loading_file": "Loading local data…",
  "progress_msg_pbf": "Reading the .pbf extract…",
  "progress_msg_elevation": "Processing elevation…",
  "progress_msg_terrain": "Processing terrain…",
  "progress_msg_transform": "Transforming the map…",
  "progress_msg_processing": "Processing map data…",
  "progress_msg_area": "Generating area…",
  "progress_msg_ground": "Generating ground…",
  "progress_msg_saving": "Saving world…",
  "progress_msg_saving_bedrock": "Saving Bedrock world…",
  "progress_msg_finalizing": "Finalizing…",
  "progress_msg_caves": "Carving caves…",
  "progress_msg_ores": "Sprinkling ore veins…",
  "progress_msg_done": "Generation complete!",
  "progress_msg_archive_ready": "Local archive is ready."
}
""",
    "locales/en-US.json: detailed progress texts",
)


summary()

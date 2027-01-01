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



# ---------------------------------------------------------------------------
# 14. Detailed transfer counters: downloaded / total, bytes a second, items done
# ---------------------------------------------------------------------------
# The progress panel could say which phase it was in, but not how far a
# download or a build actually was. The engine now rides structured counts on
# the existing progress event (`meta`): bytes done / total and the byte rate
# while a download streams, tiles / elements / columns / regions / chunks done
# and total for the build passes. The window shows them as three tiles under
# the bar and, on a phone, docks the whole panel to the bottom of the screen at
# full width instead of squeezing it into the narrow control column.
progress_rs = SRC / "progress.rs"
osm_tiles_rs = SRC / "osm_tiles.rs"
data_processing_rs = SRC / "data_processing.rs"
ground_generation_rs = SRC / "ground_generation.rs"
java_editor_rs = SRC / "world_editor" / "java.rs"
bedrock_editor_rs = SRC / "world_editor" / "bedrock.rs"
patch(
    progress_rs,
    r"""    }
}

/// A job's `piece` record (see `progress_json`), for the map in the window.
pub fn emit_gui_piece(piece: &serde_json::Value) {
    if let Some(window) = get_main_window() {
""",
    r"""    }
}

/// A progress emit that also carries structured detail for the window (`meta` in
/// the payload): the bytes of a download in flight, the tiles of an area build.
/// Additive field, like `streaming`; sites that have nothing to add stay on the
/// plain fn.
pub fn emit_gui_progress_meta(progress: f64, message: &str, meta: serde_json::Value) {
    emit_gui_progress_meta_ex(progress, message, None, meta);
}

/// [`emit_gui_progress_meta`] with the stream-to-disk flag of
/// [`emit_gui_progress_update_ex`] where the stage knows it.
pub fn emit_gui_progress_meta_ex(
    progress: f64,
    message: &str,
    streaming: Option<bool>,
    meta: serde_json::Value,
) {
    if emits_suppressed(progress, message) {
        return;
    }
    remember_status(message);
    crate::progress_json::progress(progress, message);
    crate::discord::progress(message);
    if let Some(window) = get_main_window() {
        let mut payload = json!({
            "progress": clamp_progress(progress),
            "message": message,
            "meta": meta
        });
        if let Some(streaming) = streaming {
            payload["streaming"] = json!(streaming);
        }
        if let Err(e) = window.emit("progress-update", payload) {
            eprintln!("Failed to emit progress event: {e}");
        }
    }
}

/// A job's `piece` record (see `progress_json`), for the map in the window.
pub fn emit_gui_piece(piece: &serde_json::Value) {
    if let Some(window) = get_main_window() {
""",
    "src/progress.rs: progress emits that carry structured `meta`",
)
patch(
    retrieve,
    r"""    url: &str,
    query: &str,
    timeout_secs: u64,
) -> Result<String, Box<dyn std::error::Error>> {
    // reqwest's `gzip` feature sets Accept-Encoding and decodes; setting it here disables that.
    let client: Client = ClientBuilder::new()
        // A host that never answers must not hold the run: Android relies on the
""",
    r"""    url: &str,
    query: &str,
    timeout_secs: u64,
    progress_base: f64,
    progress_span: f64,
) -> Result<String, Box<dyn std::error::Error>> {
    use std::io::Read as _;
    use std::time::Instant;

    // reqwest's `gzip` feature sets Accept-Encoding and decodes; setting it here disables that.
    let client: Client = ClientBuilder::new()
        // A host that never answers must not hold the run: Android relies on the
""",
    "src/retrieve_data.rs: download_with_reqwest takes the source's bar share",
)
patch(
    retrieve,
    r"""        .user_agent(OSM_USER_AGENT)
        .build()?;

    let response: Result<reqwest::blocking::Response, reqwest::Error> =
        client.get(url).query(&[("data", query)]).send();

    match response {
        Ok(resp) => {
            emit_gui_progress_update(3.0, "");
            if resp.status().is_success() {
                // reqwest says only "error decoding response body"; the cause is in its sources.
                let text = resp.text().map_err(|e| with_causes(&e))?;
                if text.is_empty() {
                    return Err("Received invalid data from server".into());
                }
""",
    r"""        .user_agent(OSM_USER_AGENT)
        .build()?;

    let response: Result<reqwest::blocking::Response, reqwest::Error> = client
        .get(url)
        .query(&[("data", query)])
        // The announced length then counts the bytes read, for "downloaded / total".
        .header(reqwest::header::ACCEPT_ENCODING, "identity")
        .send();

    match response {
        Ok(mut resp) => {
            if resp.status().is_success() {
                // A server that compresses anyway announces the compressed length:
                // the total is unknown then, and only the bytes read are shown.
                let encoded = resp
                    .headers()
                    .get(reqwest::header::CONTENT_ENCODING)
                    .and_then(|v| v.to_str().ok())
                    .is_some_and(|v| !v.is_empty() && !v.eq_ignore_ascii_case("identity"));
                let total = if encoded {
                    0
                } else {
                    resp.content_length().unwrap_or(0)
                };
                // Read in chunks: the body is tens of MB and the window shows how
                // much has arrived and how fast, not just a bar that jumps at the end.
                let mut body: Vec<u8> = Vec::with_capacity(total.min(64 * 1024 * 1024) as usize);
                let mut buf = vec![0u8; 64 * 1024];
                let mut meter = crate::transfer::RateMeter::default();
                let started = Instant::now();
                let mut rate = 0.0f64;
                let mut last_emit = started - Duration::from_millis(500);
                loop {
                    // reqwest says only "error decoding response body"; the cause is in its sources.
                    let n = resp.read(&mut buf).map_err(|e| with_causes(&e))?;
                    if n == 0 {
                        break;
                    }
                    body.extend_from_slice(&buf[..n]);
                    let done = body.len() as u64;
                    rate = meter.add(started.elapsed().as_secs_f64(), done);
                    if last_emit.elapsed() >= Duration::from_millis(250) {
                        last_emit = Instant::now();
                        let frac = if total > 0 {
                            (done as f64 / total as f64).clamp(0.0, 1.0)
                        } else {
                            0.0
                        };
                        crate::progress::emit_gui_progress_meta(
                            progress_base + progress_span * frac * 0.95,
                            "",
                            serde_json::json!({
                                "download": {
                                    "done": done,
                                    "total": total,
                                    "rate": rate.round()
                                }
                            }),
                        );
                    }
                }
                let done = body.len() as u64;
                crate::progress::emit_gui_progress_meta(
                    progress_base + progress_span * 0.95,
                    "",
                    serde_json::json!({
                        "download": {
                            "done": done,
                            "total": if total > 0 { total } else { done },
                            "rate": rate.round()
                        }
                    }),
                );
                let text = String::from_utf8_lossy(&body).into_owned();
                if text.is_empty() {
                    return Err("Received invalid data from server".into());
                }
""",
    "src/retrieve_data.rs: stream the Overpass body, reporting bytes and rate",
)
patch(
    retrieve,
    r"""                } else {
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
                let result = match download_method {
                    "requests" => download_with_reqwest(url, &query, timeout_secs),
                    "curl" => download_with_curl(url, &query).map_err(|e| e.into()),
                    "wget" => download_with_wget(url, &query).map_err(|e| e.into()),
                    _ => download_with_reqwest(url, &query, timeout_secs), // Default to requests
                };

                // A body that arrived is not yet an answer: parse it here so a
""",
    r"""                } else {
                    360
                };
                let progress_base = 1.0 + 4.0 * (i as f64 / total.max(1) as f64);
                let progress_span = 4.0 / total.max(1) as f64;
                // Every source tried moves the bar on (1% to 5%), so a run that
                // is working through slow instances no longer looks stuck at 1%.
                #[cfg(target_os = "android")]
                crate::progress::emit_gui_progress_meta(
                    progress_base,
                    &format!(
                        "Downloading data from source {}/{} ({})...",
                        i + 1,
                        total,
                        url_host(url)
                    ),
                    serde_json::json!({ "download": { "done": 0, "total": 0, "rate": 0 } }),
                );
                println!("Downloading from {url} with method {download_method}...");
                let result = match download_method {
                    "requests" => {
                        download_with_reqwest(url, &query, timeout_secs, progress_base, progress_span)
                    }
                    "curl" => download_with_curl(url, &query).map_err(|e| e.into()),
                    "wget" => download_with_wget(url, &query).map_err(|e| e.into()),
                    // Default to requests
                    _ => download_with_reqwest(url, &query, timeout_secs, progress_base, progress_span),
                };

                // A body that arrived is not yet an answer: parse it here so a
""",
    "src/retrieve_data.rs: hand each source its share of the bar",
)
patch(
    osm_tiles_rs,
    r"""use crate::coordinate_system::geographic::LLBBox;
use crate::osm_parser::{OsmData, OsmElement, OsmMember};
use crate::overture::pmtiles::{self, Archive, TILE_TYPE_UNKNOWN};
use crate::progress::emit_gui_progress_update;
use colored::Colorize;
use rayon::prelude::*;
use reqwest::blocking::Client;
""",
    r"""use crate::coordinate_system::geographic::LLBBox;
use crate::osm_parser::{OsmData, OsmElement, OsmMember};
use crate::overture::pmtiles::{self, Archive, TILE_TYPE_UNKNOWN};
use crate::progress::{emit_gui_progress_meta, emit_gui_progress_update};
use colored::Colorize;
use rayon::prelude::*;
use reqwest::blocking::Client;
""",
    "src/osm_tiles.rs: import the meta emit",
)
patch(
    osm_tiles_rs,
    r"""    let mut opened: Vec<Archive> = Vec::new();
    // Only AOT2 archives hold whole relations; AOT1 ones are not searched for them.
    let mut aot2: Vec<bool> = Vec::new();
    for entry in manifest.archives.iter().filter(|a| a.covers(&cells, &bbox)) {
        if !entry.file_is_safe() {
            return Err(format!(
                "archive index has an unusable name: {:?}",
""",
    r"""    let mut opened: Vec<Archive> = Vec::new();
    // Only AOT2 archives hold whole relations; AOT1 ones are not searched for them.
    let mut aot2: Vec<bool> = Vec::new();
    let archives: Vec<&ArchiveEntry> = manifest
        .archives
        .iter()
        .filter(|a| a.covers(&cells, &bbox))
        .collect();
    // The download is the first 4 % of the bar (1 % -> 5 %); each archive takes
    // an equal share of it so the bar keeps moving between archives and tiles.
    let archive_share = 4.0 / archives.len().max(1) as f64;
    for entry in archives {
        if !entry.file_is_safe() {
            return Err(format!(
                "archive index has an unusable name: {:?}",
""",
    "src/osm_tiles.rs: per-archive share of the download bar",
)
patch(
    osm_tiles_rs,
    r"""            }
        }
        let k = opened.len();
        let mut is_aot2 = false;
        let tiles_before = tiles_read;
        // Fetched and decompressed in parallel: a large bbox is dozens of tiles, and serially
""",
    r"""            }
        }
        let k = opened.len();
        // Stored bytes of this archive's tiles, for the window's "downloaded /
        // total" line: each finished tile adds its stored length, so the two
        // add up to the same figure.
        let archive_total: u64 = located.iter().map(|(_, _, loc)| u64::from(loc.length)).sum();
        let archive_base = 1.0 + archive_share * k as f64;
        let archive_done = std::sync::atomic::AtomicU64::new(0);
        // Start time, last report time and the rate meter, behind one lock.
        let archive_clock = std::sync::Mutex::new((
            std::time::Instant::now(),
            std::time::Instant::now() - std::time::Duration::from_millis(500),
            crate::transfer::RateMeter::default(),
        ));
        if archive_total > 0 {
            emit_gui_progress_meta(
                archive_base,
                "",
                serde_json::json!({
                    "download": { "done": 0, "total": archive_total, "rate": 0 }
                }),
            );
        }
        let mut is_aot2 = false;
        let tiles_before = tiles_read;
        // Fetched and decompressed in parallel: a large bbox is dozens of tiles, and serially
""",
    "src/osm_tiles.rs: count this archive's stored bytes for the window",
)
patch(
    osm_tiles_rs,
    r"""                    let (on_wire, plain) = unpack(raw, &format!("tile {ZOOM}/{x}/{y}"))?;
                    if plain.is_empty() {
                        return Ok(None);
                    }
                    let tile = decode(&plain)?;
                    Ok(Some((on_wire, plain.starts_with(b"AOT2"), tile)))
""",
    r"""                    let (on_wire, plain) = unpack(raw, &format!("tile {ZOOM}/{x}/{y}"))?;
                    if plain.is_empty() {
                        return Ok(None);
                    }
                    // Report the bytes arrived so far, at most every 250 ms so
                    // the window is not flooded while a batch runs.
                    if archive_total > 0 {
                        let done = archive_done
                            .fetch_add(u64::from(loc.length), std::sync::atomic::Ordering::Relaxed)
                            + u64::from(loc.length);
                        let rate = {
                            let mut clock = archive_clock.lock().unwrap_or_else(|e| e.into_inner());
                            if clock.1.elapsed() >= std::time::Duration::from_millis(250) {
                                clock.1 = std::time::Instant::now();
                                let t = clock.0.elapsed().as_secs_f64();
                                Some(clock.2.add(t, done))
                            } else {
                                None
                            }
                        };
                        if let Some(rate) = rate {
                            let frac = (done as f64 / archive_total as f64).clamp(0.0, 1.0);
                            emit_gui_progress_meta(
                                archive_base + archive_share * frac * 0.95,
                                "",
                                serde_json::json!({
                                    "download": {
                                        "done": done,
                                        "total": archive_total,
                                        "rate": rate.round()
                                    }
                                }),
                            );
                        }
                    }
                    let tile = decode(&plain)?;
                    Ok(Some((on_wire, plain.starts_with(b"AOT2"), tile)))
""",
    "src/osm_tiles.rs: report bytes and rate as tiles arrive",
)
patch(
    osm_tiles_rs,
    r"""                absorb(tile, &mut collected);
                tiles_read += 1;
            }
        }
        if tiles_read > tiles_before {
            let date = entry
""",
    r"""                absorb(tile, &mut collected);
                tiles_read += 1;
            }
        }
        // The last tile may have come in under the 250 ms gate; close the line
        // with the full count so the window shows the transfer finished.
        if archive_total > 0 {
            let rate = {
                let mut clock = archive_clock.lock().unwrap_or_else(|e| e.into_inner());
                let t = clock.0.elapsed().as_secs_f64();
                clock.2.add(t, archive_total)
            };
            emit_gui_progress_meta(
                archive_base + archive_share * 0.95,
                "",
                serde_json::json!({
                    "download": {
                        "done": archive_total,
                        "total": archive_total,
                        "rate": rate.round()
                    }
                }),
            );
        }
        if tiles_read > tiles_before {
            let date = entry
""",
    "src/osm_tiles.rs: close the transfer line with the full count",
)
patch(
    data_processing_rs,
    r"""    ProcessedNode, ProcessedRelation, ProcessedWay,
};
use crate::progress::{
    emit_gui_progress_update, emit_gui_progress_update_ex, emit_map_preview_ready,
    emit_show_in_folder, MESSAGE_ONLY,
};
#[cfg(feature = "gui")]
use crate::telemetry::{send_log, LogLevel};
""",
    r"""    ProcessedNode, ProcessedRelation, ProcessedWay,
};
use crate::progress::{
    emit_gui_progress_meta, emit_gui_progress_meta_ex, emit_gui_progress_update,
    emit_gui_progress_update_ex, emit_map_preview_ready, emit_show_in_folder, MESSAGE_ONLY,
};
#[cfg(feature = "gui")]
use crate::telemetry::{send_log, LogLevel};
""",
    "src/data_processing.rs: import the meta emits",
)
patch(
    data_processing_rs,
    r"""
            let tile_road_overrides = tile_editor.take_road_surface_overrides();

            // Emit on whole-percent steps only; the monotonic clamp
            // reconciles these with the merge-side emits.
            let placed = tiles_placed.fetch_add(1, std::sync::atomic::Ordering::Relaxed) + 1;
            if (placed * 50 / total_tiles) != ((placed - 1) * 50 / total_tiles) {
                let pct = 20.0 + (placed as f64 / total_tiles as f64) * 50.0;
                emit_gui_progress_update_ex(pct, "Generating area...", eviction_active);
            }

            (
                tile_idx,
""",
    r"""
            let tile_road_overrides = tile_editor.take_road_surface_overrides();

            // Every tile carries its count, so the window shows "done / total"
            // and a rate; the monotonic clamp keeps the bar from moving back.
            let placed = tiles_placed.fetch_add(1, std::sync::atomic::Ordering::Relaxed) + 1;
            let pct = 20.0 + (placed as f64 / total_tiles as f64) * 50.0;
            emit_gui_progress_meta_ex(
                pct,
                "Generating area...",
                Some(eviction_active),
                serde_json::json!({ "area": { "done": placed, "total": total_tiles } }),
            );

            (
                tile_idx,
""",
    "src/data_processing.rs: report tiles placed / total in the area build",
)
patch(
    data_processing_rs,
    r"""            }
            current_progress_prcs += progress_increment_prcs;
            if (current_progress_prcs - last_emitted_progress).abs() > 0.25 {
                emit_gui_progress_update(current_progress_prcs, "");
                last_emitted_progress = current_progress_prcs;
            }

""",
    r"""            }
            current_progress_prcs += progress_increment_prcs;
            if (current_progress_prcs - last_emitted_progress).abs() > 0.25 {
                emit_gui_progress_meta(
                    current_progress_prcs,
                    "",
                    serde_json::json!({
                        "elements": { "done": index + 1, "total": elements_count }
                    }),
                );
                last_emitted_progress = current_progress_prcs;
            }

""",
    "src/data_processing.rs: report elements processed / total on the sequential path",
)
patch(
    ground_generation_rs,
    r"""use crate::ground::Ground;
use crate::ground_decoration::{LOOSE_PLANTS, STACKED_PLANT_PARTS, WOOD};
use crate::land_cover;
use crate::progress::emit_gui_progress_update;
use crate::terrain_surface;
use crate::world_editor::WorldEditor;
use crate::world_editor::{min_y, terrain_floor_y};
""",
    r"""use crate::ground::Ground;
use crate::ground_decoration::{LOOSE_PLANTS, STACKED_PLANT_PARTS, WOOD};
use crate::land_cover;
use crate::progress::{emit_gui_progress_meta, emit_gui_progress_update};
use crate::terrain_surface;
use crate::world_editor::WorldEditor;
use crate::world_editor::{min_y, terrain_floor_y};
""",
    "src/ground_generation.rs: import the meta emit",
)
patch(
    ground_generation_rs,
    r"""                    if show_progress {
                        gui_progress_grnd += progress_increment_grnd;
                        if (gui_progress_grnd - last_emitted_progress).abs() > 0.25 {
                            emit_gui_progress_update(gui_progress_grnd, "");
                            last_emitted_progress = gui_progress_grnd;
                        }
                    }
""",
    r"""                    if show_progress {
                        gui_progress_grnd += progress_increment_grnd;
                        if (gui_progress_grnd - last_emitted_progress).abs() > 0.25 {
                            emit_gui_progress_meta(
                                gui_progress_grnd,
                                "",
                                serde_json::json!({
                                    "ground": { "done": block_counter, "total": total_blocks }
                                }),
                            );
                            last_emitted_progress = gui_progress_grnd;
                        }
                    }
""",
    "src/ground_generation.rs: report columns done / total in the ground pass",
)
patch(
    java_editor_rs,
    r"""use super::common::{Chunk, ChunkToModify, Section};
use super::WorldEditor;
use crate::block_definitions::Block;
use crate::progress::emit_gui_progress_update;
use colored::Colorize;
use fastanvil::Region;
use fastnbt::{ByteArray, LongArray, Value};
""",
    r"""use super::common::{Chunk, ChunkToModify, Section};
use super::WorldEditor;
use crate::block_definitions::Block;
use crate::progress::{emit_gui_progress_meta, emit_gui_progress_update};
use colored::Colorize;
use fastanvil::Region;
use fastnbt::{ByteArray, LongArray, Value};
""",
    "src/world_editor/java.rs: import the meta emit",
)
patch(
    java_editor_rs,
    r"""                let update_interval = (total_regions / 10).max(1);
                if regions_done.is_multiple_of(update_interval) || regions_done == total_regions {
                    let progress = 90.0 + (regions_done as f64 / total_regions as f64) * 7.0;
                    emit_gui_progress_update(progress, "Saving world...");
                }

                save_pb.inc(1);
""",
    r"""                let update_interval = (total_regions / 10).max(1);
                if regions_done.is_multiple_of(update_interval) || regions_done == total_regions {
                    let progress = 90.0 + (regions_done as f64 / total_regions as f64) * 7.0;
                    emit_gui_progress_meta(
                        progress,
                        "Saving world...",
                        serde_json::json!({
                            "save": { "done": regions_done, "total": total_regions }
                        }),
                    );
                }

                save_pb.inc(1);
""",
    "src/world_editor/java.rs: report regions saved / total",
)
patch(
    bedrock_editor_rs,
    r"""use crate::coordinate_system::cartesian::XZBBox;
use crate::coordinate_system::geographic::LLBBox;
use crate::ground::Ground;
use crate::progress::emit_gui_progress_update;
use crate::world_utils::{check_disk_space, estimated_world_bytes, WorldSizeOptions};

use byteorder::{LittleEndian, WriteBytesExt};
""",
    r"""use crate::coordinate_system::cartesian::XZBBox;
use crate::coordinate_system::geographic::LLBBox;
use crate::ground::Ground;
use crate::progress::{emit_gui_progress_meta, emit_gui_progress_update};
use crate::world_utils::{check_disk_space, estimated_world_bytes, WorldSizeOptions};

use byteorder::{LittleEndian, WriteBytesExt};
""",
    "src/world_editor/bedrock.rs: import the meta emit",
)
patch(
    bedrock_editor_rs,
    r"""        // Two threads may emit out of order; the emitter never lets the bar move back.
        let step = (self.total / 200).max(1);
        if done.is_multiple_of(step) || done == self.total {
            emit_gui_progress_update(92.0 + done as f64 / self.total as f64 * 5.0, "");
        }
    }
}
""",
    r"""        // Two threads may emit out of order; the emitter never lets the bar move back.
        let step = (self.total / 200).max(1);
        if done.is_multiple_of(step) || done == self.total {
            emit_gui_progress_meta(
                92.0 + done as f64 / self.total as f64 * 5.0,
                "",
                serde_json::json!({
                    "chunks": { "done": done, "total": self.total }
                }),
            );
        }
    }
}
""",
    "src/world_editor/bedrock.rs: report chunks written / total",
)
patch(
    lib_rs,
    r"""        crate::progress_json::progress(progress, message);
    }
    pub fn emit_gui_progress_update_ex(progress: f64, message: &str, _streaming: bool) {
        crate::progress_json::progress(progress, message);
    }
    pub fn emit_gui_piece(_piece: &serde_json::Value) {}
""",
    r"""        crate::progress_json::progress(progress, message);
    }
    pub fn emit_gui_progress_update_ex(progress: f64, message: &str, _streaming: bool) {
        crate::progress_json::progress(progress, message);
    }
    /// Mirrors the GUI module's meta emit; the JSON stream keeps the plain records.
    pub fn emit_gui_progress_meta(progress: f64, message: &str, _meta: serde_json::Value) {
        crate::progress_json::progress(progress, message);
    }
    pub fn emit_gui_progress_meta_ex(
        progress: f64,
        message: &str,
        _streaming: Option<bool>,
        _meta: serde_json::Value,
    ) {
        crate::progress_json::progress(progress, message);
    }
    pub fn emit_gui_piece(_piece: &serde_json::Value) {}
""",
    "src/lib.rs: the no-GUI progress stub mirrors the meta emits",
)
patch(
    index_html,
    r"""                <span id="progress-eta" class="progress-eta-overlay" dir="ltr"><span class="eta-on" aria-hidden="true"></span><span class="eta-off"></span></span>
              </div>
            </div>
            <div id="progress-stats" class="progress-stats">
              <span id="progress-elapsed"></span>
              <span id="progress-remaining"></span>
""",
    r"""                <span id="progress-eta" class="progress-eta-overlay" dir="ltr"><span class="eta-on" aria-hidden="true"></span><span class="eta-off"></span></span>
              </div>
            </div>
            <div id="progress-facts" class="progress-facts" hidden></div>
            <div id="progress-stats" class="progress-stats">
              <span id="progress-elapsed"></span>
              <span id="progress-remaining"></span>
""",
    "gui/index.html: the counters row under the bar",
)
patch(
    gui_css,
    r"""  to { background-position: 22.627px 0; }
}

/* Elapsed time, estimated time left and the current step, under the bar. */
.progress-stats {
  display: flex;
""",
    r"""  to { background-position: 22.627px 0; }
}

/* The engine's counters (downloaded / total bytes and rate; tiles, columns or
   regions done / total and rate) sit between the bar and the stats line. */
.progress-facts {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
  margin-top: 7px;
}

.progress-facts[hidden] {
  display: none;
}

.progress-fact {
  min-width: 0;
  padding: 5px 7px 6px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 7px;
  background: rgba(255, 255, 255, 0.06);
  text-align: left;
}

.progress-fact-label {
  display: block;
  font-size: 0.6em;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: 0.02em;
  color: #aeb9c6;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.progress-fact-value {
  display: block;
  font-size: 0.92em;
  font-weight: 800;
  line-height: 1.3;
  color: #ffffff;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.progress-fact.is-rate .progress-fact-value {
  color: #ffd65c;
}

/* Elapsed time, estimated time left and the current step, under the bar. */
.progress-stats {
  display: flex;
""",
    "gui/css/styles.css: counter tiles",
)
patch(
    gui_css,
    r"""#progress-step {
  color: #ffd65c;
  font-weight: 600;
}

@media (prefers-reduced-motion: reduce) {
""",
    r"""#progress-step {
  color: #ffd65c;
  font-weight: 600;
}

/* A phone has the controls in a ~130 px column: the progress panel would be
   squeezed there, so a run's panel docks to the bottom of the screen at full
   width, with larger numbers. A finished run keeps it until the next Start. */
@media (max-width: 640px) {
  .progress-section[data-state="running"],
  .progress-section[data-state="done"],
  .progress-section[data-state="error"],
  .progress-section[data-state="stopped"] {
    position: fixed;
    left: 8px;
    right: 8px;
    bottom: 10px;
    z-index: 70;
    width: auto;
    max-height: 66vh;
    overflow-y: auto;
    margin: 0;
    padding: 14px 15px 12px;
    border-width: 2px;
    border-color: #5d6673;
    border-radius: 16px;
    box-shadow: 0 10px 34px rgba(0, 0, 0, 0.55);
  }

  .progress-section .progress-head {
    min-height: 30px;
    margin-bottom: 6px;
  }

  .progress-section .progress-stage {
    font-size: 0.92em;
    padding: 3px 12px;
  }

  .progress-section #progress-detail {
    font-size: 2em;
  }

  .progress-section .progress-info-text {
    font-size: 1em;
    margin-bottom: 8px;
  }

  .progress-section .progress-bar-container {
    height: 26px;
    border-radius: 13px;
  }

  .progress-section .progress-bar {
    border-radius: 12px;
  }

  .progress-section .progress-eta-overlay {
    font-size: 0.8em;
  }

  .progress-section .progress-facts {
    gap: 7px;
    margin-top: 10px;
  }

  .progress-section .progress-fact {
    padding: 7px 9px 8px;
    border-radius: 9px;
  }

  .progress-section .progress-fact-label {
    font-size: 0.68em;
  }

  .progress-section .progress-fact-value {
    font-size: 1.02em;
  }

  .progress-section .progress-stats {
    font-size: 0.82em;
    margin-top: 8px;
  }
}

@media (prefers-reduced-motion: reduce) {
""",
    "gui/css/styles.css: dock the run panel full-width on a phone",
)
patch(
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
    r"""// Detailed generation progress: a phase badge, the current step and the elapsed
// and estimated remaining time around the main progress bar, plus the counters
// the engine sends in `meta` (downloaded / total bytes and rate; tiles, columns
// or regions done / total and rate). Self-contained: it only listens to
// `progress-update` (and to the Start button) and writes to its own elements,
// so it never fights main.js over the bar, the ETA or the status line.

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

// The counters the engine reports with `meta` (see progress.rs): the label key
// and the unit whose locale keys say "{done} / {total} <unit>" and the rate.
const COUNTERS = {
  download: { label: 'progress_fact_downloaded', fallback: 'Downloaded' },
  area: { label: 'progress_fact_generated', fallback: 'Built', unit: 'tiles' },
  elements: { label: 'progress_fact_processed', fallback: 'Processed', unit: 'elements' },
  ground: { label: 'progress_fact_generated', fallback: 'Built', unit: 'columns' },
  save: { label: 'progress_fact_saved', fallback: 'Saved', unit: 'regions' },
  chunks: { label: 'progress_fact_written', fallback: 'Written', unit: 'chunks' },
};

// Which phase badge a set of counters belongs to: the counters go when the run
// moves on to a stage they do not describe.
const COUNTER_PHASE = {
  download: 'progress_phase_download',
  area: 'progress_phase_area',
  elements: 'progress_phase_area',
  ground: 'progress_phase_ground',
  save: 'progress_phase_save',
  chunks: 'progress_phase_save',
};

let state = 'idle'; // idle | running | done | error | stopped
let progress = 0;
let stage = null;
let step = '';
let startedAt = 0;
let endedAt = 0;
let pendingStart = 0;
let timer = null;
let facts = null; // { kind, done, total, rate } from `meta`
let samples = []; // (ms, done) of the current pass, for counters without a rate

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

function formatInt(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  try {
    return v.toLocaleString();
  } catch {
    return String(v);
  }
}

function formatRate(n) {
  const v = Math.max(0, Number(n) || 0);
  if (v > 0 && v < 0.1) return v.toFixed(2);
  if (v < 10) return v.toFixed(1);
  return formatInt(v);
}

function formatBytes(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  const digits = v >= 100 ? 0 : v >= 10 ? 1 : 2;
  return `${v.toFixed(digits)} ${units[i]}`;
}

// Counters without a rate of their own: items a second over the last five
// seconds. A count that goes down starts a new pass.
function rateFromSamples(done) {
  const now = performance.now();
  if (samples.length && done < samples[samples.length - 1][1]) samples = [];
  samples.push([now, done]);
  while (samples.length > 2 && samples[1][0] <= now - 5000) samples.shift();
  const [t0, d0] = samples[0];
  const dt = (now - t0) / 1000;
  return dt >= 0.2 ? Math.max(0, (done - d0) / dt) : 0;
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

// The counter the engine put in this event, if any.
function readMeta(meta) {
  if (!meta || typeof meta !== 'object') return null;
  for (const kind of Object.keys(COUNTERS)) {
    const m = meta[kind];
    if (m && typeof m === 'object') {
      return {
        kind,
        done: Math.max(0, Number(m.done) || 0),
        total: Math.max(0, Number(m.total) || 0),
        rate: Math.max(0, Number(m.rate) || 0),
      };
    }
  }
  return null;
}

// A counter belongs to the stage its message names; anything else means the
// run has moved on.
function messageFitsFacts(kind, message) {
  if (/^(Checking OSM data sources|Downloading data)/.test(message)) return kind === 'download';
  if (/^Generating area/.test(message)) return kind === 'area' || kind === 'elements';
  if (/^Generating ground/.test(message)) return kind === 'ground';
  if (/^Saving (world|Bedrock world|Hytale world)/.test(message)) return kind === 'save' || kind === 'chunks';
  return false;
}

function factBlock(label, value, isRate) {
  const box = document.createElement('div');
  box.className = `progress-fact${isRate ? ' is-rate' : ''}`;
  const head = document.createElement('span');
  head.className = 'progress-fact-label';
  head.textContent = label;
  const num = document.createElement('span');
  num.className = 'progress-fact-value';
  num.textContent = value;
  num.title = value;
  box.append(head, num);
  return box;
}

function renderFacts() {
  const el = $('progress-facts');
  if (!el) return;
  if (!facts || state === 'idle') {
    el.hidden = true;
    el.replaceChildren();
    return;
  }
  const spec = COUNTERS[facts.kind];
  const blocks = [];
  if (facts.kind === 'download') {
    blocks.push(factBlock(t(spec.label, spec.fallback), formatBytes(facts.done), false));
    if (facts.total > 0) {
      blocks.push(factBlock(t('progress_fact_total', 'Total size'), formatBytes(facts.total), false));
    }
    if (facts.rate > 0) {
      blocks.push(factBlock(t('progress_fact_speed', 'Speed'), `${formatBytes(facts.rate)}/s`, true));
    }
  } else {
    const singular = {
      tiles: 'blocks',
      elements: 'elements',
      columns: 'columns',
      regions: 'regions',
      chunks: 'chunks',
    }[spec.unit];
    const countText =
      facts.total > 0
        ? t(`progress_count_${spec.unit}`, `{done} / {total} ${singular}`, {
            done: formatInt(facts.done),
            total: formatInt(facts.total),
          })
        : formatInt(facts.done);
    blocks.push(factBlock(t(spec.label, spec.fallback), countText, false));
    if (facts.rate > 0) {
      const rateText = t(`progress_rate_${spec.unit}`, `{rate} ${singular}/s`, {
        rate: formatRate(facts.rate),
      });
      blocks.push(factBlock(t('progress_fact_speed', 'Speed'), rateText, true));
    }
  }
  el.style.gridTemplateColumns = `repeat(${blocks.length}, minmax(0, 1fr))`;
  el.replaceChildren(...blocks);
  el.hidden = false;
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
  renderFacts();
}

function stopTimer() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

function startTimer() {
  if (timer) return;
  timer = setInterval(() => {
    renderTimes();
    // A sampled rate cools down while nothing arrives.
    if (state === 'running' && facts && facts.kind !== 'download') {
      facts.rate = rateFromSamples(facts.done);
      renderFacts();
    }
  }, 500);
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
  facts = null;
  samples = [];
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

  const nextFacts = readMeta(payload.meta);
  if (nextFacts) {
    if (!facts || facts.kind !== nextFacts.kind) samples = [];
    // Downloads carry their byte rate from the engine; the build passes are
    // timed here, from the counts as they arrive.
    if (nextFacts.kind !== 'download' && !nextFacts.rate) {
      nextFacts.rate = rateFromSamples(nextFacts.done);
    }
    facts = nextFacts;
  } else if (facts) {
    if (message && !messageFitsFacts(facts.kind, message)) {
      facts = null;
      samples = [];
    } else if (stage && COUNTER_PHASE[facts.kind] && COUNTER_PHASE[facts.kind] !== stage.key) {
      facts = null;
      samples = [];
    }
  }

  // Only a message names a new step; a counter-only event leaves the step alone.
  if (message) step = stepFor(message);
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
    "gui/js/progress-ui.js: counter tiles, rates and stage matching",
)
patch(
    locale,
    r"""  "progress_msg_caves": "正在雕刻洞穴…",
  "progress_msg_ores": "正在生成矿脉…",
  "progress_msg_done": "生成完成！",
  "progress_msg_archive_ready": "本地缓存已就绪。"
}
""",
    r"""  "progress_msg_caves": "正在雕刻洞穴…",
  "progress_msg_ores": "正在生成矿脉…",
  "progress_msg_done": "生成完成！",
  "progress_msg_archive_ready": "本地缓存已就绪。",
  "progress_fact_downloaded": "已下载",
  "progress_fact_total": "总大小",
  "progress_fact_speed": "速度",
  "progress_fact_generated": "已生成",
  "progress_fact_processed": "已处理",
  "progress_fact_saved": "已保存",
  "progress_fact_written": "已写入",
  "progress_count_tiles": "{done} / {total} 块",
  "progress_count_elements": "{done} / {total} 个元素",
  "progress_count_columns": "{done} / {total} 列",
  "progress_count_regions": "{done} / {total} 个区域",
  "progress_count_chunks": "{done} / {total} 个区块",
  "progress_rate_tiles": "{rate} 块/秒",
  "progress_rate_elements": "{rate} 个/秒",
  "progress_rate_columns": "{rate} 列/秒",
  "progress_rate_regions": "{rate} 个/秒",
  "progress_rate_chunks": "{rate} 个/秒"
}
""",
    "locales/zh-CN.json: counter labels, counts and rates",
)
patch(
    locale_en,
    r"""  "progress_msg_caves": "Carving caves…",
  "progress_msg_ores": "Sprinkling ore veins…",
  "progress_msg_done": "Generation complete!",
  "progress_msg_archive_ready": "Local archive is ready."
}
""",
    r"""  "progress_msg_caves": "Carving caves…",
  "progress_msg_ores": "Sprinkling ore veins…",
  "progress_msg_done": "Generation complete!",
  "progress_msg_archive_ready": "Local archive is ready.",
  "progress_fact_downloaded": "Downloaded",
  "progress_fact_total": "Total size",
  "progress_fact_speed": "Speed",
  "progress_fact_generated": "Built",
  "progress_fact_processed": "Processed",
  "progress_fact_saved": "Saved",
  "progress_fact_written": "Written",
  "progress_count_tiles": "{done} / {total} blocks",
  "progress_count_elements": "{done} / {total} elements",
  "progress_count_columns": "{done} / {total} columns",
  "progress_count_regions": "{done} / {total} regions",
  "progress_count_chunks": "{done} / {total} chunks",
  "progress_rate_tiles": "{rate} blocks/s",
  "progress_rate_elements": "{rate} elements/s",
  "progress_rate_columns": "{rate} columns/s",
  "progress_rate_regions": "{rate} regions/s",
  "progress_rate_chunks": "{rate} chunks/s"
}
""",
    "locales/en-US.json: counter labels, counts and rates",
)

# ---- 15. gui/css/styles.css: phone stacking, larger docked panel, bigger counters ----
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""
/* The progress panel is a dark card of its own, in light and dark mode alike:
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

""",
    r"""
/* The progress panel is a dark card of its own, in light and dark mode alike:
   on the light window the old light-grey track and pale text were nearly the
   same colour as the page. */
.progress-section {
  margin-top: auto;
  padding: 11px 13px 10px;
  border: 1px solid #4b525c;
  border-radius: 10px;
  background: #23262b;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.28);
}

""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r""".progress-row {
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
""",
    r""".progress-row {
  display: block;
}

.progress-bar-container {
  width: 100%;
  height: 22px;
  background: #121418;
  border: 1px solid #5b6470;
  border-radius: 11px;
  overflow: hidden;
  position: relative;
  box-shadow: inset 0 1px 3px rgba(0, 0, 0, 0.6);
}

/* Where the stages change (20 / 70 / 90 / 97 %), so a run's phases show on the bar. */
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""}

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
""",
    r"""}

#progress-detail {
  margin-inline-start: auto;
  min-width: 0;
  text-align: right;
  font-size: 1.7em;
  font-weight: 800;
  line-height: 1;
  letter-spacing: -0.01em;
  color: #ffd65c;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""  background: rgba(255, 255, 255, 0.06);
  text-align: left;
}

.progress-fact-label {
  display: block;
  font-size: 0.6em;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: 0.02em;
  color: #aeb9c6;
  white-space: nowrap;
  overflow: hidden;
""",
    r"""  background: rgba(255, 255, 255, 0.06);
  text-align: left;
}

.progress-fact-label {
  display: block;
  font-size: 0.66em;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: 0.02em;
  color: #aeb9c6;
  white-space: nowrap;
  overflow: hidden;
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""  overflow: hidden;
  text-overflow: ellipsis;
}

.progress-fact-value {
  display: block;
  font-size: 0.92em;
  font-weight: 800;
  line-height: 1.3;
  color: #ffffff;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
""",
    r"""  overflow: hidden;
  text-overflow: ellipsis;
}

.progress-fact-value {
  display: block;
  font-size: 1.04em;
  font-weight: 800;
  line-height: 1.3;
  color: #ffffff;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r""".progress-stats {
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
""",
    r""".progress-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1px 10px;
  margin-top: 6px;
  font-size: 0.78em;
  line-height: 1.5;
  color: #c6ced8;
  font-variant-numeric: tabular-nums;
}

.progress-stats > span {
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""
#progress-step {
  color: #ffd65c;
  font-weight: 600;
}

/* A phone has the controls in a ~130 px column: the progress panel would be
   squeezed there, so a run's panel docks to the bottom of the screen at full
   width, with larger numbers. A finished run keeps it until the next Start. */
@media (max-width: 640px) {
  .progress-section[data-state="running"],
  .progress-section[data-state="done"],
  .progress-section[data-state="error"],
  .progress-section[data-state="stopped"] {
    position: fixed;
    left: 8px;
""",
    r"""
#progress-step {
  color: #ffd65c;
  font-weight: 600;
}

/* A phone has the controls in a narrow column (about a third of the screen):
   the map and the controls stack vertically there, each at full width. */
@media (max-width: 640px) {
  body:not(.map-first) .flex-container {
    flex-direction: column;
    gap: 8px;
    min-height: 0;
  }

  body:not(.map-first) .map-box {
    width: 100%;
    height: 40vh;
    min-height: 180px;
    flex: 0 0 auto;
  }

  body:not(.map-first) .controls-box {
    width: 100%;
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
  }

  body.map-first .flex-container .controls-box {
    top: 68px;
    bottom: auto;
    left: 8px;
    right: 8px;
    width: auto;
    max-height: calc(100% - 76px);
    /* The card is a stacking context of its own (z-index 5 on desktop): it has
       to outrank the footer, or the docked progress panel inside it paints
       under the footer pill. */
    z-index: 30;
  }
}

/* A run's progress panel docks to the bottom of a phone's screen at full width,
   with larger numbers; a finished run keeps it until the next Start. The short
   window rule also catches a phone held in landscape, where the width is over
   640 px but the height is small. */
@media (max-width: 640px), (max-height: 520px) {
  .progress-section[data-state="running"],
  .progress-section[data-state="done"],
  .progress-section[data-state="error"],
  .progress-section[data-state="stopped"] {
    position: fixed;
    left: 8px;
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""    position: fixed;
    left: 8px;
    right: 8px;
    bottom: 10px;
    z-index: 70;
    width: auto;
    max-height: 66vh;
    overflow-y: auto;
    margin: 0;
    padding: 14px 15px 12px;
    border-width: 2px;
    border-color: #5d6673;
    border-radius: 16px;
    box-shadow: 0 10px 34px rgba(0, 0, 0, 0.55);
  }

""",
    r"""    position: fixed;
    left: 8px;
    right: 8px;
    bottom: 10px;
    z-index: 70;
    width: auto;
    max-height: 78vh;
    overflow-y: auto;
    margin: 0;
    padding: 15px 16px 13px;
    border-width: 2px;
    border-color: #5d6673;
    border-radius: 16px;
    box-shadow: 0 10px 34px rgba(0, 0, 0, 0.55);
  }

""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
patch(
    ROOT / 'src/gui/css/styles.css',
    r"""    border-color: #5d6673;
    border-radius: 16px;
    box-shadow: 0 10px 34px rgba(0, 0, 0, 0.55);
  }

  .progress-section .progress-head {
    min-height: 30px;
    margin-bottom: 6px;
  }

  .progress-section .progress-stage {
    font-size: 0.92em;
    padding: 3px 12px;
  }

  .progress-section #progress-detail {
    font-size: 2em;
  }

  .progress-section .progress-info-text {
    font-size: 1em;
    margin-bottom: 8px;
  }

  .progress-section .progress-bar-container {
    height: 26px;
    border-radius: 13px;
  }

  .progress-section .progress-bar {
    border-radius: 12px;
  }

  .progress-section .progress-eta-overlay {
    font-size: 0.8em;
  }

  .progress-section .progress-facts {
    gap: 7px;
    margin-top: 10px;
  }

  .progress-section .progress-fact {
    padding: 7px 9px 8px;
    border-radius: 9px;
  }

  .progress-section .progress-fact-label {
    font-size: 0.68em;
  }

  .progress-section .progress-fact-value {
    font-size: 1.02em;
  }

  .progress-section .progress-stats {
    font-size: 0.82em;
    margin-top: 8px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .progress-bar::after { animation: none; will-change: auto; }
  .progress-section[data-state="running"] .progress-stage::before { animation: none; }
""",
    r"""    border-color: #5d6673;
    border-radius: 16px;
    box-shadow: 0 10px 34px rgba(0, 0, 0, 0.55);
  }

  .progress-section .progress-head {
    min-height: 34px;
    margin-bottom: 6px;
  }

  .progress-section .progress-stage {
    font-size: 1em;
    padding: 4px 14px;
  }

  .progress-section #progress-detail {
    font-size: 2.5em;
  }

  .progress-section .progress-info-text {
    font-size: 1.05em;
    margin-bottom: 8px;
  }

  .progress-section .progress-bar-container {
    height: 30px;
    border-radius: 15px;
  }

  .progress-section .progress-bar {
    border-radius: 14px;
  }

  .progress-section .progress-eta-overlay {
    font-size: 0.85em;
  }

  .progress-section .progress-facts {
    gap: 8px;
    margin-top: 12px;
  }

  .progress-section .progress-fact {
    padding: 9px 10px 10px;
    border-radius: 10px;
  }

  .progress-section .progress-fact-label {
    font-size: 0.74em;
  }

  .progress-section .progress-fact-value {
    /* Scales with the screen: "1,450 / 3,500 blocks" has to fit a 360 px phone too. */
    font-size: clamp(15px, 4.7vw, 19.2px);
  }

  .progress-section .progress-stats {
    font-size: 0.9em;
    margin-top: 10px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .progress-bar::after { animation: none; will-change: auto; }
  .progress-section[data-state="running"] .progress-stage::before { animation: none; }
""",
    'gui/css/styles.css: phone stacking, larger docked panel, bigger counters',
)
# ---- 15. gui/js/progress-ui.js: download share label, unknown total, wider rate tile ----
patch(
    ROOT / 'src/gui/js/progress-ui.js',
    r"""  const v = Math.max(0, Number(n) || 0);
  if (v > 0 && v < 0.1) return v.toFixed(2);
  if (v < 10) return v.toFixed(1);
  return formatInt(v);
}

function formatBytes(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
""",
    r"""  const v = Math.max(0, Number(n) || 0);
  if (v > 0 && v < 0.1) return v.toFixed(2);
  if (v < 10) return v.toFixed(1);
  return formatInt(v);
}

function formatBytes(bytes, maxFrac = 2) {
  const n = Math.max(0, Number(bytes) || 0);
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
""",
    'gui/js/progress-ui.js: download share label, unknown total, wider rate tile',
)
patch(
    ROOT / 'src/gui/js/progress-ui.js',
    r"""  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  const digits = v >= 100 ? 0 : v >= 10 ? 1 : 2;
  return `${v.toFixed(digits)} ${units[i]}`;
}

// Counters without a rate of their own: items a second over the last five
// seconds. A count that goes down starts a new pass.
function rateFromSamples(done) {
""",
    r"""  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  const digits = Math.min(maxFrac, v >= 100 ? 0 : v >= 10 ? 1 : 2);
  return `${v.toFixed(digits)} ${units[i]}`;
}

// Counters without a rate of their own: items a second over the last five
// seconds. A count that goes down starts a new pass.
function rateFromSamples(done) {
""",
    'gui/js/progress-ui.js: download share label, unknown total, wider rate tile',
)
patch(
    ROOT / 'src/gui/js/progress-ui.js',
    r"""    el.replaceChildren();
    return;
  }
  const spec = COUNTERS[facts.kind];
  const blocks = [];
  if (facts.kind === 'download') {
    blocks.push(factBlock(t(spec.label, spec.fallback), formatBytes(facts.done), false));
    if (facts.total > 0) {
      blocks.push(factBlock(t('progress_fact_total', 'Total size'), formatBytes(facts.total), false));
    }
    if (facts.rate > 0) {
      blocks.push(factBlock(t('progress_fact_speed', 'Speed'), `${formatBytes(facts.rate)}/s`, true));
    }
  } else {
    const singular = {
      tiles: 'blocks',
      elements: 'elements',
      columns: 'columns',
""",
    r"""    el.replaceChildren();
    return;
  }
  const spec = COUNTERS[facts.kind];
  const blocks = [];
  if (facts.kind === 'download') {
    // The big percentage at the top is the whole run (the download is 1-5 % of
    // the bar), so the download's own share goes next to its label.
    const pct = facts.total > 0 ? Math.round((facts.done / facts.total) * 100) : null;
    blocks.push(
      factBlock(
        pct == null ? t(spec.label, spec.fallback) : `${t(spec.label, spec.fallback)} ${pct}%`,
        formatBytes(facts.done),
        false,
      ),
    );
    // A server that sends no length (chunked Overpass answers) leaves the total
    // unknown; say so rather than dropping the tile, and let the engine's last
    // event fill in the real size when the download ends.
    blocks.push(
      factBlock(
        t('progress_fact_total', 'Total size'),
        facts.total > 0 ? formatBytes(facts.total) : t('progress_fact_unknown', 'Unknown'),
        false,
      ),
    );
    if (facts.rate > 0) {
      blocks.push(factBlock(t('progress_fact_speed', 'Speed'), `${formatBytes(facts.rate, 1)}/s`, true));
    }
  } else {
    const singular = {
      tiles: 'blocks',
      elements: 'elements',
      columns: 'columns',
""",
    'gui/js/progress-ui.js: download share label, unknown total, wider rate tile',
)
patch(
    ROOT / 'src/gui/js/progress-ui.js',
    r"""      const rateText = t(`progress_rate_${spec.unit}`, `{rate} ${singular}/s`, {
        rate: formatRate(facts.rate),
      });
      blocks.push(factBlock(t('progress_fact_speed', 'Speed'), rateText, true));
    }
  }
  el.style.gridTemplateColumns = `repeat(${blocks.length}, minmax(0, 1fr))`;
  el.replaceChildren(...blocks);
  el.hidden = false;
}

function renderTimes() {
  const elapsedEl = $('progress-elapsed');
""",
    r"""      const rateText = t(`progress_rate_${spec.unit}`, `{rate} ${singular}/s`, {
        rate: formatRate(facts.rate),
      });
      blocks.push(factBlock(t('progress_fact_speed', 'Speed'), rateText, true));
    }
  }
  // A rate is the longest value ("1.8 MB/s"): when three tiles sit in a row the
  // last one gets the widest column so it is not cut off with an ellipsis.
  const columns =
    blocks.length === 3
      ? 'minmax(0, 1fr) minmax(0, 1fr) minmax(0, 1.24fr)'
      : `repeat(${blocks.length}, minmax(0, 1fr))`;
  el.style.gridTemplateColumns = columns;
  el.replaceChildren(...blocks);
  el.hidden = false;
}

function renderTimes() {
  const elapsedEl = $('progress-elapsed');
""",
    'gui/js/progress-ui.js: download share label, unknown total, wider rate tile',
)
# ---- 15. gui/locales/zh-CN.json: unknown total label ----
patch(
    ROOT / 'src/gui/locales/zh-CN.json',
    r"""  "progress_msg_caves": "正在雕刻洞穴…",
  "progress_msg_ores": "正在生成矿脉…",
  "progress_msg_done": "生成完成！",
  "progress_msg_archive_ready": "本地缓存已就绪。",
  "progress_fact_downloaded": "已下载",
  "progress_fact_total": "总大小",
  "progress_fact_speed": "速度",
  "progress_fact_generated": "已生成",
  "progress_fact_processed": "已处理",
  "progress_fact_saved": "已保存",
  "progress_fact_written": "已写入",
  "progress_count_tiles": "{done} / {total} 块",
""",
    r"""  "progress_msg_caves": "正在雕刻洞穴…",
  "progress_msg_ores": "正在生成矿脉…",
  "progress_msg_done": "生成完成！",
  "progress_msg_archive_ready": "本地缓存已就绪。",
  "progress_fact_downloaded": "已下载",
  "progress_fact_total": "总大小",
  "progress_fact_unknown": "未知",
  "progress_fact_speed": "速度",
  "progress_fact_generated": "已生成",
  "progress_fact_processed": "已处理",
  "progress_fact_saved": "已保存",
  "progress_fact_written": "已写入",
  "progress_count_tiles": "{done} / {total} 块",
""",
    'gui/locales/zh-CN.json: unknown total label',
)
# ---- 15. gui/locales/en-US.json: unknown total label ----
patch(
    ROOT / 'src/gui/locales/en-US.json',
    r"""  "progress_msg_caves": "Carving caves…",
  "progress_msg_ores": "Sprinkling ore veins…",
  "progress_msg_done": "Generation complete!",
  "progress_msg_archive_ready": "Local archive is ready.",
  "progress_fact_downloaded": "Downloaded",
  "progress_fact_total": "Total size",
  "progress_fact_speed": "Speed",
  "progress_fact_generated": "Built",
  "progress_fact_processed": "Processed",
  "progress_fact_saved": "Saved",
  "progress_fact_written": "Written",
  "progress_count_tiles": "{done} / {total} blocks",
""",
    r"""  "progress_msg_caves": "Carving caves…",
  "progress_msg_ores": "Sprinkling ore veins…",
  "progress_msg_done": "Generation complete!",
  "progress_msg_archive_ready": "Local archive is ready.",
  "progress_fact_downloaded": "Downloaded",
  "progress_fact_total": "Total size",
  "progress_fact_unknown": "Unknown",
  "progress_fact_speed": "Speed",
  "progress_fact_generated": "Built",
  "progress_fact_processed": "Processed",
  "progress_fact_saved": "Saved",
  "progress_fact_written": "Written",
  "progress_count_tiles": "{done} / {total} blocks",
""",
    'gui/locales/en-US.json: unknown total label',
)


# ---- 16. gui/css/styles.css + gui/css/map-controls.css: map-first search box under the footer pill ----
patch(
    ROOT / "src/gui/css/styles.css",
    r"""body.map-first .footer a {
  color: #ececec;
}
""",
    r"""body.map-first .footer a {
  color: #ececec;
}

/* The pill sits at the bottom centre, over the map iframe, and the map-first
   search box fills the bottom left of that iframe. Once the window is narrower
   than 1020 px the centred pill reaches the search box, so a tap on the field
   lands on the copyright link and the field never takes focus. Phones and short
   windows hide the pill; the search field has to stay reachable. */
@media (max-width: 1020px), (max-height: 520px) {
  body.map-first .footer {
    display: none;
  }
}
""",
    "gui/css/styles.css: hide the footer pill where it covers the map-first search box",
)

patch(
    ROOT / "src/gui/css/map-controls.css",
    r""".map-first .bbox-hint-overlay,
.map-first .rotation-toast {
  bottom: 44px;
}
""",
    r""".map-first .bbox-hint-overlay,
.map-first .rotation-toast {
  bottom: 44px;
}

/* On a phone the map-first field spans the map instead of keeping its fixed
   340 px, which is wider than the narrow iframe and clips the search button. */
@media (max-width: 640px) {
  .map-first #search-container {
    left: 8px;
    right: 8px;
  }

  .map-first #city-search {
    flex: 1 1 auto;
    width: auto;
    min-width: 0;
  }
}
""",
    "gui/css/map-controls.css: map-first search box fits a phone-width map",
)



# ---- 17. gui/js/main.js: localized Starting placeholder, Preparing event ----
patch(
    ROOT / 'src/gui/js/main.js',
    r"""
// What the status line says between the click and the backend's first real
// progress event. Kept in a constant because the abort paths have to be able to
// recognize it as still-unclaimed and take it back down.
const STARTING_MESSAGE = "Starting...";

// The bar and the status line only ever move on a `progress-update` event, and
// the first one is a long way from the click: a world folder gets created, a
// spawn point written into level.dat, a datapack possibly installed, disk space
// probed and a session lock taken, all before the download that emits 1%. Until
// then the previous run's green "Done!" and full bar sit there, which reads as
// the button having done nothing. So claim both here, at the moment the click
""",
    r"""
// What the status line says between the click and the backend's first real
// progress event. Kept in a constant because the abort paths have to be able to
// recognize it as still-unclaimed and take it back down.
const STARTING_MESSAGE = "Starting...";

// The placeholder in the window's language when one is loaded; the abort paths
// then have to recognize both spellings as still-unclaimed.
function startingText() {
  return (window.localization && window.localization.progress_msg_starting) || STARTING_MESSAGE;
}

function isStartingText(text) {
  return text === STARTING_MESSAGE || text === startingText();
}

// The bar and the status line only ever move on a `progress-update` event, and
// the first one is a long way from the click: a world folder gets created, a
// spawn point written into level.dat, a datapack possibly installed, disk space
// probed and a session lock taken, all before the download that emits 1%. Until
// then the previous run's green "Done!" and full bar sit there, which reads as
// the button having done nothing. So claim both here, at the moment the click
""",
    'gui/js/main.js: localized Starting placeholder, Preparing event',
)
patch(
    ROOT / 'src/gui/js/main.js',
    r"""  const bar = document.getElementById("progress-bar");
  const info = document.getElementById("progress-info");
  const detail = document.getElementById("progress-detail");
  if (bar) bar.style.width = "0%";
  if (detail) detail.textContent = "0%";
  if (info) {
    info.textContent = message;
    info.style.color = "#ececec";
    info.classList.remove("is-notice");
  }
  noticeSince = 0;
  prefetchDone = false;
  resetEta();
""",
    r"""  const bar = document.getElementById("progress-bar");
  const info = document.getElementById("progress-info");
  const detail = document.getElementById("progress-detail");
  if (bar) bar.style.width = "0%";
  if (detail) detail.textContent = "0%";
  if (info) {
    info.textContent = message === STARTING_MESSAGE ? startingText() : message;
    info.style.color = "#ececec";
    info.classList.remove("is-notice");
  }
  noticeSince = 0;
  prefetchDone = false;
  resetEta();
""",
    'gui/js/main.js: localized Starting placeholder, Preparing event',
)
patch(
    ROOT / 'src/gui/js/main.js',
    r"""
    const oneWorld = isOneWorldEnabled();
    const oneWorldBBox = selectedBBox;
    // The overlap dialog leaves the page live, so the body, format or area may have changed under it.
    if (oneWorld && (!(await prepareOneWorldRun(held || prewarm)) || !isOneWorldEnabled() || selectedBBox !== oneWorldBBox)) {
      const info = document.getElementById('progress-info');
      if (info && info.textContent === STARTING_MESSAGE) info.textContent = "";
      return;
    }
    lastRunOneWorld = oneWorld;
    lastRunPrewarm = prewarm;
    const place = oneWorld && !prewarm && document.getElementById('advanced-meld-features-toggle').checked
      ? placeForRun(searchedPlace, selectedBBox) : '';
""",
    r"""
    const oneWorld = isOneWorldEnabled();
    const oneWorldBBox = selectedBBox;
    // The overlap dialog leaves the page live, so the body, format or area may have changed under it.
    if (oneWorld && (!(await prepareOneWorldRun(held || prewarm)) || !isOneWorldEnabled() || selectedBBox !== oneWorldBBox)) {
      const info = document.getElementById('progress-info');
      if (info && isStartingText(info.textContent)) info.textContent = "";
      return;
    }
    lastRunOneWorld = oneWorld;
    lastRunPrewarm = prewarm;
    const place = oneWorld && !prewarm && document.getElementById('advanced-meld-features-toggle').checked
      ? placeForRun(searchedPlace, selectedBBox) : '';
""",
    'gui/js/main.js: localized Starting placeholder, Preparing event',
)
patch(
    ROOT / 'src/gui/js/main.js',
    r"""    // progress message releases it instead.
    if (!started) {
      // Some abort paths say why (handleWorldSelectionError writes here); the
      // rest would leave our placeholder claiming a run that never began, so
      // clear it only if nothing else has taken the line since.
      const info = document.getElementById('progress-info');
      if (info && info.textContent === STARTING_MESSAGE) info.textContent = "";
      setGenerationButtonEnabled(true);
      window.arnisPreview3D?.setGenerationRunning(false);
    }
    refreshPrecomputeButton();
  }
  return started;
""",
    r"""    // progress message releases it instead.
    if (!started) {
      // Some abort paths say why (handleWorldSelectionError writes here); the
      // rest would leave our placeholder claiming a run that never began, so
      // clear it only if nothing else has taken the line since.
      const info = document.getElementById('progress-info');
      if (info && isStartingText(info.textContent)) info.textContent = "";
      setGenerationButtonEnabled(true);
      window.arnisPreview3D?.setGenerationRunning(false);
    }
    refreshPrecomputeButton();
  }
  return started;
""",
    'gui/js/main.js: localized Starting placeholder, Preparing event',
)
# ---- 17. gui/js/meld-features.js: Preparing world stage label ----
patch(
    ROOT / 'src/gui/js/meld-features.js',
    r"""// the language has a string for them, and leave the raw line alone otherwise.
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
""",
    r"""// the language has a string for them, and leave the raw line alone otherwise.
function localizedStage(message) {
  const L = window.localization;
  if (!L) return null;
  const say = (key, vars) => (L[key] ? t(key, message, vars) : null);
  const stages = [
    [/^Preparing world\.\.\.$/, 'progress_msg_preparing'],
    [/^Downloading data from source (\d+)\/(\d+) \(([^)]+)\)\.\.\.$/, 'progress_msg_source', (m) => ({ i: m[1], n: m[2], host: m[3] })],
    [/^Downloading data\.\.\.$/, 'progress_msg_downloading'],
    [/^Checking OSM data sources\.\.\.$/, 'progress_msg_checking'],
    [/^Loading data from file\.\.\.$/, 'progress_msg_loading_file'],
    [/^Reading the \.pbf extract\.\.\.$/, 'progress_msg_pbf'],
    [/^Processing elevation\.\.\.$/, 'progress_msg_elevation'],
""",
    'gui/js/meld-features.js: Preparing world stage label',
)
# ---- 17. gui/locales/zh-CN.json: preparing/starting strings ----
patch(
    ROOT / 'src/gui/locales/zh-CN.json',
    r"""  "progress_phase_stopped": "已停止",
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
""",
    r"""  "progress_phase_stopped": "已停止",
  "progress_elapsed": "已用 {time}",
  "progress_remaining": "剩余约 {time}",
  "progress_step_source": "数据源 {i}/{n} · {host}",
  "progress_step_cells": "单元格 {done}/{total}",
  "progress_step_fine": "步骤 {done}/{total}",
  "progress_msg_preparing": "正在准备世界…",
  "progress_msg_downloading": "正在下载地图数据…",
  "progress_msg_starting": "正在准备…",
  "progress_msg_source": "正在从数据源 {i}/{n} 下载地图…",
  "progress_msg_checking": "正在检测可用数据源…",
  "progress_msg_loading_file": "正在读取本地数据…",
  "progress_msg_pbf": "正在读取 .pbf 数据…",
  "progress_msg_elevation": "正在处理高程数据…",
  "progress_msg_terrain": "正在处理地形…",
""",
    'gui/locales/zh-CN.json: preparing/starting strings',
)
# ---- 17. gui/locales/en-US.json: preparing/starting strings ----
patch(
    ROOT / 'src/gui/locales/en-US.json',
    r"""  "progress_phase_stopped": "Stopped",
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
""",
    r"""  "progress_phase_stopped": "Stopped",
  "progress_elapsed": "Elapsed {time}",
  "progress_remaining": "About {time} left",
  "progress_step_source": "Source {i}/{n} · {host}",
  "progress_step_cells": "Cells {done}/{total}",
  "progress_step_fine": "Step {done}/{total}",
  "progress_msg_preparing": "Preparing the world…",
  "progress_msg_downloading": "Downloading map data…",
  "progress_msg_starting": "Starting…",
  "progress_msg_source": "Downloading from source {i}/{n}…",
  "progress_msg_checking": "Checking available OSM sources…",
  "progress_msg_loading_file": "Loading local data…",
  "progress_msg_pbf": "Reading the .pbf extract…",
  "progress_msg_elevation": "Processing elevation…",
  "progress_msg_terrain": "Processing terrain…",
""",
    'gui/locales/en-US.json: preparing/starting strings',
)
# ---- 17. gui.rs: first progress event at worker start, skip reverse geocode on Android, run log ----
patch(
    ROOT / 'src/gui.rs',
    r"""
/// Whether a run names and places its output. A prewarm writes none, so it asks Nominatim for
/// no Bedrock place name and creates no Luanti worlds folder.
fn names_output(prewarm: bool) -> bool {
    !prewarm
}

/// Whether the window's format string is Java, whose new world the frontend made itself.
fn java_format(world_format: &str) -> bool {
    world_format != "bedrock" && world_format != "hytale" && !world_format.starts_with("luanti")
}

""",
    r"""
/// Whether a run names and places its output. A prewarm writes none, so it asks Nominatim for
/// no Bedrock place name and creates no Luanti worlds folder.
fn names_output(prewarm: bool) -> bool {
    !prewarm
}

/// A line in the Android run log (`arnis-boot.log` in the app's external files):
/// the start path has no console, so a run that stops before its first progress
/// event has to say how far it got somewhere the user can send.
#[cfg(target_os = "android")]
fn trace(stage: &str) {
    crate::android_paths::note(&format!("gen: {stage}"));
}

#[cfg(not(target_os = "android"))]
fn trace(_stage: &str) {}

/// Whether the window's format string is Java, whose new world the frontend made itself.
fn java_format(world_format: &str) -> bool {
    world_format != "bedrock" && world_format != "hytale" && !world_format.starts_with("luanti")
}

""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""
    // Calculate center coordinates of bbox
    let center_lat = (bbox.min().lat() + bbox.max().lat()) / 2.0;
    let center_lon = (bbox.min().lng() + bbox.max().lng()) / 2.0;

    // Nominatim would reverse-geocode lunar coordinates into a terrestrial place.
    let area_name = if !body.is_earth() {
        body.display_name().to_string()
    } else {
        match retrieve_data::fetch_area_name(center_lat, center_lon) {
            Ok(Some(name)) => name,
            _ => return world_path, // Keep original name if no area name found
""",
    r"""
    // Calculate center coordinates of bbox
    let center_lat = (bbox.min().lat() + bbox.max().lat()) / 2.0;
    let center_lon = (bbox.min().lng() + bbox.max().lng()) / 2.0;

    // Nominatim would reverse-geocode lunar coordinates into a terrestrial place.
    // On a phone the reverse geocode ran before the first progress event and a
    // slow or blocked geocoder held the window at "Starting..." with nothing
    // moving. The place name is decoration; a phone build keeps the plain name.
    if cfg!(target_os = "android") {
        let _ = (center_lat, center_lon);
        return world_path;
    }
    let area_name = if !body.is_earth() {
        body.display_name().to_string()
    } else {
        match retrieve_data::fetch_area_name(center_lat, center_lon) {
            Ok(Some(name)) => name,
            _ => return world_path, // Keep original name if no area name found
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""    flags: Vec<String>,
    selection_shapes: Option<Vec<Vec<(f64, f64)>>>,
) -> Result<(), String> {
    use progress::emit_gui_error;
    use LLBBox;
    let is_new_world = owns_selected_world(is_new_world, one_world, &flags);

    // Shapes replace the rectangle; the status line holds 35 characters, so details go to the log.
    let shapes = match selection_shapes.filter(|rings| !rings.is_empty()) {
        Some(rings) => match LLShapes::new(rings.into_iter().map(|ring| vec![ring]).collect()) {
            Ok(shapes) => Some(shapes),
            Err(e) => {
""",
    r"""    flags: Vec<String>,
    selection_shapes: Option<Vec<Vec<(f64, f64)>>>,
) -> Result<(), String> {
    use progress::emit_gui_error;
    use LLBBox;
    let is_new_world = owns_selected_world(is_new_world, one_world, &flags);
    trace(&format!(
        "command bbox={bbox_text} format={world_format} new={is_new_world} one_world={one_world}"
    ));

    // Shapes replace the rectangle; the status line holds 35 characters, so details go to the log.
    let shapes = match selection_shapes.filter(|rings| !rings.is_empty()) {
        Some(rings) => match LLShapes::new(rings.into_iter().map(|ring| vec![ring]).collect()) {
            Ok(shapes) => Some(shapes),
            Err(e) => {
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""        let _generation_slot = generation_slot;
        // Declared after the slot, so it is reset before the next run can set its own.
        let _run_net = run_net;
        let _presence = presence;
        let run_pool = pool.clone();
        let work = move || -> Result<(), String> {
            // Declared first, so it is removed last: after the lock and the cleanup guard.
            let scratch = match extra.prewarm.then(prewarm_scratch).transpose() {
                Ok(scratch) => scratch,
                Err(e) => {
                    emit_gui_error(&e);
                    return Err(e);
""",
    r"""        let _generation_slot = generation_slot;
        // Declared after the slot, so it is reset before the next run can set its own.
        let _run_net = run_net;
        let _presence = presence;
        let run_pool = pool.clone();
        let work = move || -> Result<(), String> {
            // Say the worker is alive before the long local steps (world folder,
            // session lock, disk probe): the window shows "Starting..." from the
            // click until the first event, and the start path used to be silent
            // all the way there.
            emit_gui_progress_update(progress::MESSAGE_ONLY, "Preparing world...");
            trace("worker begin");
            // Declared first, so it is removed last: after the lock and the cleanup guard.
            let scratch = match extra.prewarm.then(prewarm_scratch).transpose() {
                Ok(scratch) => scratch,
                Err(e) => {
                    emit_gui_error(&e);
                    return Err(e);
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                        }
                    }
                } else {
                    None
                };

            // Parse the bounding box from the text with proper error handling
            let mut bbox = match LLBBox::from_str(&bbox_text) {
                Ok(bbox) => bbox,
                Err(e) => {
                    let error_msg = format!("Failed to parse bounding box: {e}");
                    eprintln!("{error_msg}");
""",
    r"""                        }
                    }
                } else {
                    None
                };

            trace("session lock held");
            // Parse the bounding box from the text with proper error handling
            let mut bbox = match LLBBox::from_str(&bbox_text) {
                Ok(bbox) => bbox,
                Err(e) => {
                    let error_msg = format!("Failed to parse bounding box: {e}");
                    eprintln!("{error_msg}");
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                    );
                }
                emit_gui_error(e.short());
                return Err(e.detail);
            }

            // Determine output path and level name based on format
            let (generation_path, level_name) = match world_format {
                _ if !names_output(args.prewarm) => (world_path.clone(), None),
                WorldFormat::JavaAnvil => {
                    // Java: use the selected world path, add localized name if new
                    let updated_path = if is_new_world {
""",
    r"""                    );
                }
                emit_gui_error(e.short());
                return Err(e.detail);
            }

            trace("size check passed");
            // Determine output path and level name based on format
            let (generation_path, level_name) = match world_format {
                _ if !names_output(args.prewarm) => (world_path.clone(), None),
                WorldFormat::JavaAnvil => {
                    // Java: use the selected world path, add localized name if new
                    let updated_path = if is_new_world {
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                        path.display().to_string().bright_white().bold()
                    );
                    (path, Some(world_name))
                }
            };

            // Create generation options. Spawn point and facade job are set below.
            let mut generation_options = GenerationOptions {
                path: generation_path.clone(),
                format: world_format,
                level_name,
                spawn_point: None,
""",
    r"""                        path.display().to_string().bright_white().bold()
                    );
                    (path, Some(world_name))
                }
            };

            trace("world path settled");
            // Create generation options. Spawn point and facade job are set below.
            let mut generation_options = GenerationOptions {
                path: generation_path.clone(),
                format: world_format,
                level_name,
                spawn_point: None,
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                        &mut xzbbox,
                        &mut ground,
                    )
                    .map_err(|e| format!("Rotation failed: {e}"))?;
                }

                if let Err(e) = data_processing::generate_world_with_options(
                    parsed_elements,
                    xzbbox,
                    bbox,
                    ground,
                    &args,
""",
    r"""                        &mut xzbbox,
                        &mut ground,
                    )
                    .map_err(|e| format!("Rotation failed: {e}"))?;
                }

                trace("world build begin");
                if let Err(e) = data_processing::generate_world_with_options(
                    parsed_elements,
                    xzbbox,
                    bbox,
                    ground,
                    &args,
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                    // The error as its text, which is all that is read of it, so it can cross threads.
                    let fetch_result = fetch_result.map_err(|e| e.to_string());
                    (fetch_result, overture_data, ground_handle.join().ok())
                })
            };
            let (fetch_result, overture_data, ground) = off_worker(fetch_all);

            offline_complete()?;
            let Some(ground) = ground else {
                let error_msg = "Terrain fetch failed unexpectedly".to_string();
                eprintln!("{error_msg}");
                emit_gui_error(&error_msg);
""",
    r"""                    // The error as its text, which is all that is read of it, so it can cross threads.
                    let fetch_result = fetch_result.map_err(|e| e.to_string());
                    (fetch_result, overture_data, ground_handle.join().ok())
                })
            };
            let (fetch_result, overture_data, ground) = off_worker(fetch_all);
            trace(&format!(
                "fetch finished ok={} ground={}",
                fetch_result.is_ok(),
                ground.is_some()
            ));
            if let Err(e) = &fetch_result {
                let text: String = e.to_string().chars().take(240).collect();
                trace(&format!("fetch error: {text}"));
            }

            offline_complete()?;
            let Some(ground) = ground else {
                let error_msg = "Terrain fetch failed unexpectedly".to_string();
                eprintln!("{error_msg}");
                emit_gui_error(&error_msg);
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                            &mut xzbbox,
                            &mut ground,
                        )
                        .map_err(|e| format!("Rotation failed: {e}"))?;
                    }

                    if let Err(e) = data_processing::generate_world_with_options(
                        parsed_elements,
                        xzbbox,
                        bbox,
                        ground,
                        &args,
""",
    r"""                            &mut xzbbox,
                            &mut ground,
                        )
                        .map_err(|e| format!("Rotation failed: {e}"))?;
                    }

                    trace("world build begin");
                    if let Err(e) = data_processing::generate_world_with_options(
                        parsed_elements,
                        xzbbox,
                        bbox,
                        ground,
                        &args,
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""                    if let Some(g) = cleanup_guard.as_mut() {
                        g.disarm();
                    }
                    // Explicitly release session lock before showing Done message
                    // so Minecraft can open the world immediately
                    drop(_session_lock);
                    emit_gui_progress_update(100.0, "Done! World generation completed.");
                    println!("{}", "Done! World generation completed.".green().bold());

                    Ok(())
                }
                Err(e) => {
""",
    r"""                    if let Some(g) = cleanup_guard.as_mut() {
                        g.disarm();
                    }
                    // Explicitly release session lock before showing Done message
                    // so Minecraft can open the world immediately
                    drop(_session_lock);
                    trace("world build done");
                    emit_gui_progress_update(100.0, "Done! World generation completed.");
                    println!("{}", "Done! World generation completed.".green().bold());

                    Ok(())
                }
                Err(e) => {
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
patch(
    ROOT / 'src/gui.rs',
    r"""        };
        let blocking = move || match pool {
            Some(pool) => pool.install(work),
            None => work(),
        };
        if let Err(e) = tokio::task::spawn_blocking(blocking).await {
            let error_msg = format!("Error in blocking task: {e}");
            eprintln!("{error_msg}");
            emit_gui_error(&error_msg);
            // Session lock will be automatically released when the task fails
        }
    });
""",
    r"""        };
        let blocking = move || match pool {
            Some(pool) => pool.install(work),
            None => work(),
        };
        if let Err(e) = tokio::task::spawn_blocking(blocking).await {
            trace(&format!("worker failed: {e}"));
            let error_msg = format!("Error in blocking task: {e}");
            eprintln!("{error_msg}");
            emit_gui_error(&error_msg);
            // Session lock will be automatically released when the task fails
        }
    });
""",
    'gui.rs: first progress event at worker start, skip reverse geocode on Android, run log',
)
# ---- 17. retrieve_data.rs: bounded reverse geocode request ----
patch(
    ROOT / 'src/retrieve_data.rs',
    r"""pub fn fetch_area_name(lat: f64, lon: f64) -> Result<Option<String>, Box<dyn std::error::Error>> {
    // A name is optional, so offline it is simply absent rather than a miss.
    if crate::net::offline() {
        return Ok(None);
    }
    let client = Client::builder()
        .timeout(Duration::from_secs(20))
        .user_agent(OSM_USER_AGENT)
        .build()?;

    let url = format!("https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lon}&addressdetails=1");

    let resp = client.get(&url).send()?;
""",
    r"""pub fn fetch_area_name(lat: f64, lon: f64) -> Result<Option<String>, Box<dyn std::error::Error>> {
    // A name is optional, so offline it is simply absent rather than a miss.
    if crate::net::offline() {
        return Ok(None);
    }
    let client = Client::builder()
        // A name is decoration: a host that does not answer must not hold the
        // caller (the window's start path waits on this) for long.
        .connect_timeout(Duration::from_secs(4))
        .timeout(Duration::from_secs(6))
        .user_agent(OSM_USER_AGENT)
        .build()?;

    let url = format!("https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lon}&addressdetails=1");

    let resp = client.get(&url).send()?;
""",
    'retrieve_data.rs: bounded reverse geocode request',
)

# ---- 18. retrieve_data.rs: no Switzerland-only mirror in the probe ----
# overpass.osm.ch holds only data for Switzerland: the start probe asks it
# `node(1);out;`, gets HTTP 200 with an empty elements list, and on a network
# where it answers fastest it lands first in the probe ordering. The long query
# then returns zero elements, which the download path accepts as "this area has
# nothing mapped", so a run outside Switzerland produced a world with no OSM
# buildings or roads at all. The remaining mirrors are all full-planet.
patch(
    ROOT / 'src/retrieve_data.rs',
    r"""const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
];
""",
    r"""const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
];
""",
    'retrieve_data.rs: drop the Switzerland-only Overpass mirror',
)

# ---- 19. HTTPS on Android: verify against roots embedded in the APK ----
# reqwest's rustls backend verifies through rustls-platform-verifier. On
# Android that verifier calls the JVM class
# org.rustls.platformverifier.CertificateVerifier, which only exists when the
# app ships the Kotlin component from the crate's Gradle setup (the
# rustls-platform-verifier-android artifact). This project has no such
# component, so on a phone every HTTPS request from Rust failed at the
# certificate step while the WebView's tiles loaded fine: the Overpass probe
# then had no answer from any mirror and the run stopped at "No OSM data
# source could be reached". Route every reqwest builder through
# src/android_tls.rs, which passes the Mozilla roots embedded in the APK to
# tls_certs_only() and lets rustls-webpki verify inside the process. On the
# desktop the wrapper is the identity.
shutil.copyfile(TEMPLATES / "android_tls.rs", SRC / "android_tls.rs")
shutil.copyfile(TEMPLATES / "android-roots.pem", SRC / "android-roots.pem")
applied.append("src/android_tls.rs: embedded root store for HTTPS on Android")

lib_text = read(lib_rs)
module_anchor = 'mod args;\n#[cfg(target_os = "android")]\nmod android_paths;\n'
if module_anchor not in lib_text:
    raise SystemExit("[FAIL] src/lib.rs has no module list to extend")
write(lib_rs, lib_text.replace(module_anchor, module_anchor + "mod android_tls;\n", 1))
applied.append("src/lib.rs: declare the TLS helper module")

tls_files = 0
for path in sorted(SRC.rglob("*.rs")):
    text = read(path)
    before = text
    text = text.replace(
        "reqwest::blocking::Client::builder()",
        "crate::android_tls::blocking_builder(reqwest::blocking::Client::builder())",
    )
    text = re.sub(
        r"(?<![\w:])ClientBuilder::new\(\)",
        "crate::android_tls::blocking_builder(ClientBuilder::new())",
        text,
    )
    text = re.sub(
        r"(?<![\w:])Client::builder\(\)",
        "crate::android_tls::blocking_builder(Client::builder())",
        text,
    )
    if text != before:
        write(path, text)
        tls_files += 1
if tls_files == 0:
    raise SystemExit("[FAIL] no reqwest client builders were found to wrap")
applied.append(f"src: {tls_files} files build HTTPS clients with the embedded roots")

# ---- 20. the probe is a hint, not a gate ----
# A probe that fails on a slow link must not end the run: the real query is
# longer but just as able to get through. Raise the probe budget, log which
# mirrors answered into the boot log, and when none did, still try every
# mirror in order with a shorter per-source timeout. Only when no host ever
# delivered a body does the run end with the localized "no source" error.
patch(
    retrieve,
    """                .connect_timeout(Duration::from_secs(5))
                .timeout(Duration::from_secs(12))
                .user_agent(OSM_USER_AGENT)""",
    """                .connect_timeout(Duration::from_secs(8))
                .timeout(Duration::from_secs(25))
                .user_agent(OSM_USER_AGENT)""",
    "retrieve_data.rs: a longer probe budget for slow mobile links",
)

patch(
    retrieve,
    """    // Probe first on Android: the instances that answer go first, the rest stay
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
""",
    """    // Probe first on Android: the instances that answer go first, the rest stay
    // behind them as a last resort so nothing that might work is dropped.
    #[cfg(target_os = "android")]
    let mut probe_failed = false;
    #[cfg(target_os = "android")]
    {
        emit_gui_progress_update(
            crate::progress::MESSAGE_ONLY,
            "Checking OSM data sources...",
        );
        let answered = probe_overpass_urls(&arnis_api_servers);
        let answered_hosts: Vec<String> = answered.iter().map(|u| url_host(u)).collect();
        crate::android_paths::note(&format!(
            "probe: {}/{} answered [{}]",
            answered.len(),
            arnis_api_servers.len(),
            answered_hosts.join(", ")
        ));
        if answered.is_empty() {
            // A slow link can lose the short probe and still carry the real
            // query, so the list stays and every mirror gets its turn below
            // with a shorter per-source timeout.
            probe_failed = true;
            crate::android_paths::note("probe: none answered, trying the mirrors in order");
        } else {
            let mut rest = arnis_api_servers.clone();
            rest.retain(|u| !answered.contains(u));
            arnis_api_servers = answered;
            arnis_api_servers.extend(rest);
        }
    }
""",
    "retrieve_data.rs: a failed probe no longer ends the run",
)

patch(
    retrieve,
    """                #[cfg(target_os = "android")]
                let timeout_secs = 90;
""",
    """                #[cfg(target_os = "android")]
                let timeout_secs = if probe_failed { 45 } else { 90 };
""",
    "retrieve_data.rs: shorter per-source timeout after a failed probe",
)

patch(
    retrieve,
    """            return Err(last_error.unwrap_or_else(|| "All servers failed".into()));
""",
    """            if answered == 0 {
                let msg =
                    "No OSM data source could be reached. Check the network and try again.";
                crate::progress::emit_gui_error(msg);
                return Err(msg.into());
            }
            return Err(last_error.unwrap_or_else(|| "All servers failed".into()));
""",
    "retrieve_data.rs: the localized no-source error when no host answered at all",
)

# ---- 21. mirror order: the instances that answer from China first ----
# Only matters when the probe could not rank them (and for the desktop CLI,
# which asks them in list order). overpass-api.de is the one that times out
# from Chinese networks; openstreetmap.fr, private.coffee and maps.mail.ru
# answered in 1-9 s there.
patch(
    retrieve,
    """const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
];
""",
    """const MIRROR_OVERPASS_URLS: &[&str] = &[
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass-api.de/api/interpreter",
];
""",
    "retrieve_data.rs: mirrors that answer from China first",
)


# ---- 22. gui.rs: the Done event says where the world was written ----
# On a phone the output sits under Android/data/<package>/files, which most
# file managers hide and desktop Arnis never had to mention (it opened the
# folder instead). The Done event now carries the path and the world format in
# its `meta`, and the window shows them with a copy button (patches 23-26).
gui = SRC / "gui.rs"

patch(
    gui,
    "/// Returns the default directory for Bedrock .mcworld files (the Desktop). Checked for\n",
    """/// The Done event carries where the world went, so the window can show the
/// path instead of leaving the user to find `Android/data` themselves. The
/// format comes along because a Bedrock run ends at a `.mcworld` file and the
/// others at a folder.
fn emit_saved_progress(
    progress: f64,
    message: &str,
    path: &std::path::Path,
    format: crate::world_editor::WorldFormat,
) {
    progress::emit_gui_progress_meta(
        progress,
        message,
        serde_json::json!({
            "saved": {
                "path": path.display().to_string(),
                "format": format.game(),
                "isDir": format != crate::world_editor::WorldFormat::BedrockMcWorld,
            }
        }),
    );
}

/// Returns the default directory for Bedrock .mcworld files (the Desktop). Checked for
""",
    "gui.rs: emit the saved path with the Done event",
)

patch(
    gui,
    """                    drop(_session_lock);
                    emit_gui_progress_update(100.0, "Done! World generation completed.");
                    println!("{}", "Done! World generation completed.".green().bold());
                    return Ok(());
""",
    """                    drop(_session_lock);
                    emit_saved_progress(
                        100.0,
                        "Done! World generation completed.",
                        &world_path,
                        world_format,
                    );
                    println!("{}", "Done! World generation completed.".green().bold());
                    return Ok(());
""",
    "gui.rs: Done carries the path of a world built in pieces",
)

patch(
    gui,
    """                    drop(_session_lock);
                    trace("world build done");
                    emit_gui_progress_update(100.0, "Done! World generation completed.");
                    println!("{}", "Done! World generation completed.".green().bold());
""",
    """                    drop(_session_lock);
                    trace("world build done");
                    emit_saved_progress(
                        100.0,
                        "Done! World generation completed.",
                        &generation_path,
                        world_format,
                    );
                    println!("{}", "Done! World generation completed.".green().bold());
""",
    "gui.rs: Done carries the saved path of a full world",
)

patch(
    gui,
    """                drop(_session_lock);
                emit_gui_progress_update(100.0, "Done! World generation completed.");
                println!("{}", "Done! World generation completed.".green().bold());
""",
    """                drop(_session_lock);
                emit_saved_progress(
                    100.0,
                    "Done! World generation completed.",
                    &generation_path,
                    world_format,
                );
                println!("{}", "Done! World generation completed.".green().bold());
""",
    "gui.rs: Done carries the saved path of a terrain-only run",
)

# ---- 23. index.html: the box that shows where the world went ----
patch(
    index_html,
    """            <div id="progress-facts" class="progress-facts" hidden></div>
""",
    """            <div id="progress-facts" class="progress-facts" hidden></div>
            <!-- Where the finished world was written (progress-ui.js). On a phone that is
                 under Android/data, which file managers hide, so it is shown here with a
                 copy button instead of being left to the user to find. -->
            <div id="progress-saved" class="progress-saved" hidden>
              <div class="progress-saved-head">
                <span id="progress-saved-label" class="progress-saved-label"></span>
                <button type="button" id="progress-saved-copy" class="progress-saved-copy"></button>
              </div>
              <div id="progress-saved-path" class="progress-saved-path" dir="ltr"></div>
            </div>
""",
    "index.html: the saved-path box",
)

# ---- 24. progress-ui.js: read meta.saved on the Done event and show it ----
patch(
    progress_js,
    """let facts = null; // { kind, done, total, rate } from `meta`
let samples = []; // (ms, done) of the current pass, for counters without a rate
""",
    """let facts = null; // { kind, done, total, rate } from `meta`
let saved = null; // { path, format, isDir } from `meta.saved` on the Done event
let samples = []; // (ms, done) of the current pass, for counters without a rate
""",
    "progress-ui.js: state for the saved path",
)

patch(
    progress_js,
    """function render() {
  const section = document.querySelector('.progress-section');
""",
    """// Where a finished world was written. The Done event carries it in `meta`;
// it stays in the panel (which survives until the next run starts) because on
// Android the output lives under Android/data, a folder file managers hide.
function renderSaved() {
  const el = $('progress-saved');
  if (!el) return;
  if (!saved || state !== 'done') {
    el.hidden = true;
    return;
  }
  const label = $('progress-saved-label');
  if (label) {
    const kind = saved.format
      ? t(`progress_saved_kind_${saved.format}`, saved.format)
      : '';
    const text = t('progress_saved_to', 'Saved to');
    label.textContent = kind ? `${text} · ${kind}` : text;
  }
  const pathEl = $('progress-saved-path');
  if (pathEl) {
    pathEl.textContent = saved.path;
    pathEl.title = saved.path;
  }
  const copy = $('progress-saved-copy');
  if (copy && !copy.dataset.busy) {
    copy.textContent = t('progress_saved_copy', 'Copy path');
  }
  el.hidden = false;
}

function copySavedPath() {
  if (!saved || !saved.path) return;
  const copy = $('progress-saved-copy');
  const done = () => {
    if (!copy) return;
    copy.dataset.busy = '1';
    copy.textContent = t('progress_saved_copied', 'Copied');
    setTimeout(() => {
      delete copy.dataset.busy;
      copy.textContent = t('progress_saved_copy', 'Copy path');
    }, 1600);
  };
  const fallback = () => {
    // The WebView clipboard API needs a secure context; a textarea copy works
    // everywhere the app runs.
    const ta = document.createElement('textarea');
    ta.value = saved.path;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand('copy');
    } catch (_) {
      ok = false;
    }
    ta.remove();
    if (ok) done();
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(saved.path).then(done, fallback);
  } else {
    fallback();
  }
}

function render() {
  const section = document.querySelector('.progress-section');
""",
    "progress-ui.js: render the saved path with a copy button",
)

patch(
    progress_js,
    """  renderTimes();
  renderFacts();
}
""",
    """  renderTimes();
  renderFacts();
  renderSaved();
}
""",
    "progress-ui.js: paint the saved path with the rest of the panel",
)

patch(
    progress_js,
    """function clearRun() {
  state = 'idle';
  progress = 0;
  stage = null;
  step = '';
  startedAt = 0;
  endedAt = 0;
  facts = null;
  samples = [];
""",
    """function clearRun() {
  state = 'idle';
  progress = 0;
  stage = null;
  step = '';
  startedAt = 0;
  endedAt = 0;
  facts = null;
  saved = null;
  samples = [];
""",
    "progress-ui.js: a new run clears the previous saved path",
)

patch(
    progress_js,
    """  const ending = /^Done!/.test(message)
""",
    """  // The Done event names the written world; remember it before finish()
  // renders the done state.
  const savedMeta = payload.meta && typeof payload.meta === 'object' ? payload.meta.saved : null;
  if (savedMeta && typeof savedMeta === 'object' && typeof savedMeta.path === 'string' && savedMeta.path) {
    saved = {
      path: savedMeta.path,
      format: typeof savedMeta.format === 'string' ? savedMeta.format : '',
      isDir: !!savedMeta.isDir,
    };
  }

  const ending = /^Done!/.test(message)
""",
    "progress-ui.js: take meta.saved off the Done event",
)

patch(
    progress_js,
    """  const button = $('start-button');
  if (button) button.addEventListener('click', onClickStart, { capture: true, passive: true });
""",
    """  const button = $('start-button');
  if (button) button.addEventListener('click', onClickStart, { capture: true, passive: true });

  const copy = $('progress-saved-copy');
  if (copy) copy.addEventListener('click', copySavedPath);
""",
    "progress-ui.js: the copy button",
)

# ---- 25. styles.css: the saved-path box ----
patch(
    gui_css,
    """.progress-facts[hidden] {
  display: none;
}
""",
    """.progress-facts[hidden] {
  display: none;
}

/* Where the finished world went: under Android/data on a phone, so the path is
   printed in full (wrapped, selectable) next to a one-tap copy button. */
.progress-saved {
  margin-top: 8px;
  padding: 7px 9px 8px;
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.08);
  text-align: left;
}

.progress-saved[hidden] {
  display: none;
}

.progress-saved-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.progress-saved-label {
  min-width: 0;
  font-size: 0.68em;
  font-weight: 700;
  letter-spacing: 0.02em;
  color: #c7d2df;
}

.progress-saved-copy {
  flex: 0 0 auto;
  padding: 3px 9px;
  border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.14);
  color: #ffffff;
  font: inherit;
  font-size: 0.68em;
  font-weight: 700;
  line-height: 1.4;
  cursor: pointer;
}

.progress-saved-copy:active {
  background: rgba(255, 255, 255, 0.26);
}

.progress-saved-path {
  margin-top: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.8em;
  line-height: 1.4;
  color: #ffffff;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: break-all;
  user-select: all;
  -webkit-user-select: all;
}
""",
    "styles.css: the saved-path box",
)

patch(
    gui_css,
    """  .progress-section .progress-facts {
    gap: 8px;
    margin-top: 12px;
  }
""",
    """  .progress-section .progress-facts {
    gap: 8px;
    margin-top: 12px;
  }

  .progress-section .progress-saved {
    margin-top: 10px;
    padding: 9px 10px 10px;
    border-radius: 10px;
  }

  .progress-section .progress-saved-label,
  .progress-section .progress-saved-copy {
    font-size: 0.76em;
  }

  .progress-section .progress-saved-path {
    font-size: clamp(12px, 3.4vw, 15px);
  }
""",
    "styles.css: the saved-path box on a phone",
)

# ---- 26. locales: the saved-path wording ----
patch(
    locale,
    """  "progress_fact_written": "已写入",
""",
    """  "progress_fact_written": "已写入",
  "progress_saved_to": "已保存到",
  "progress_saved_copy": "复制路径",
  "progress_saved_copied": "已复制",
  "progress_saved_kind_Bedrock": "Bedrock 存档（.mcworld）",
  "progress_saved_kind_Java": "Java 存档（文件夹）",
  "progress_saved_kind_Luanti": "Luanti 世界（文件夹）",
  "progress_saved_kind_Hytale": "Hytale 存档（文件夹）",
""",
    "zh-CN.json: saved-path wording",
)

patch(
    locale_en,
    """  "progress_fact_written": "Written",
""",
    """  "progress_fact_written": "Written",
  "progress_saved_to": "Saved to",
  "progress_saved_copy": "Copy path",
  "progress_saved_copied": "Copied",
  "progress_saved_kind_Bedrock": "Bedrock world (.mcworld)",
  "progress_saved_kind_Java": "Java world (folder)",
  "progress_saved_kind_Luanti": "Luanti world (folder)",
  "progress_saved_kind_Hytale": "Hytale world (folder)",
""",
    "en-US.json: saved-path wording",
)



# ---- 27. main.js: no Discord invite popup on the phone ----
# Upstream invites to Discord after the second finished world of a session. On
# a phone that dialog lands exactly on the progress card that just said where
# the world was saved, so it is not shown at all. The modal markup and the
# close paths stay; nothing else opens it, and the Discord presence setting is
# a different, separate row.
patch(
    main_js,
    """// Invites once ever, after the second finished world of a session. If another
// dialog is up at that moment, it waits for the next one.
function noteGenerationDone() {
  sessionGenerations++;
  if (sessionGenerations < 2) return;
  // A beat later, so the green "Done!" registers before the dialog covers it.
  setTimeout(() => {
    if (localStorage.getItem(DISCORD_PROMPT_KEY)) return;
    const modal = document.getElementById("discord-modal");
    const busy = [...document.querySelectorAll(".modal, #settings-modal")]
      .some((m) => m.style.display === "flex");
    if (!modal || busy) return;
    // Marked on show, so closing Arnis without answering also counts.
    localStorage.setItem(DISCORD_PROMPT_KEY, "true");
    showModal(modal);
  }, 1000);
}
""",
    """// Upstream invites to Discord after the second finished world of a session.
// On the phone that dialog lands exactly on the progress card that just said
// where the world was saved, so it is not shown at all.
function noteGenerationDone() {
  return;
}
""",
    "main.js: no Discord invite popup after a finished run",
)


summary()

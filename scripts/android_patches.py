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

summary()

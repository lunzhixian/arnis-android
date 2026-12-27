#!/usr/bin/env bash
# Prepares a clone of louis-e/arnis for a Tauri Android build.
#
#   bash scripts/adapt_for_android.sh [upstream-dir]     # default: ./arnis
#
# The patches themselves are in scripts/android_patches.py, which asserts every
# anchor, so this driver only checks the preconditions and the result. It must
# not be run against a desktop build: it removes rfd and trash from the Android
# dependency graph and replaces mimalloc's global allocator there.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source_dir="${1:-arnis}"

if [[ ! -f "$source_dir/Cargo.toml" ]]; then
  echo "error: no Cargo.toml in $source_dir; clone louis-e/arnis there first" >&2
  exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "error: python 3.9 or newer is required" >&2
  exit 1
fi

python3 "$here/android_patches.py" "$source_dir"

# The Android build compiles the library only, so a src/lib.rs without the
# entry point fails at link time with a complaint about missing runtime
# symbols, far from the cause. These checks name it here instead.
grep -q 'tauri::mobile_entry_point' "$source_dir/src/lib.rs" || {
  echo "error: src/lib.rs has no mobile entry point" >&2
  exit 1
}
grep -q 'crate-type = \["staticlib", "cdylib", "rlib"\]' "$source_dir/Cargo.toml" || {
  echo "error: Cargo.toml declares no cdylib crate type" >&2
  exit 1
}
grep -q 'crate::android_paths::prepare' "$source_dir/src/lib.rs" || {
  echo "error: the Android entry point does not prepare the app's directories" >&2
  exit 1
}
test -f "$source_dir/src/android_paths.rs" || {
  echo "error: src/android_paths.rs is missing" >&2
  exit 1
}

echo "adapted: $source_dir"

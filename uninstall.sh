#!/usr/bin/env bash
# Chunk64 uninstaller. Removes only this tool's installed artifacts.
set -eu

chunk64_default_root="$HOME"
chunk64_user_root="${CHUNK64_USER_ROOT:-$chunk64_default_root}"
if command -v cygpath >/dev/null 2>&1; then
    chunk64_user_root="$(cygpath -u "$chunk64_user_root")"
fi
chunk64_python=()
for chunk64_candidate in python3 python py; do
    if ! command -v "$chunk64_candidate" >/dev/null 2>&1; then
        continue
    fi
    chunk64_probe=("$chunk64_candidate")
    if [ "$chunk64_candidate" = py ]; then
        chunk64_probe+=("-3")
    fi
    if "${chunk64_probe[@]}" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
        chunk64_python=("${chunk64_probe[@]}")
        break
    fi
done
if [ "${#chunk64_python[@]}" -eq 0 ]; then
    printf '%s\n' 'Python 3.10 or newer is needed to remove the managed shell configuration.' >&2
    exit 1
fi

MSYS2_ARG_CONV_EXCL='*' "${chunk64_python[@]}" -I - "$chunk64_user_root" <<'PY'
import json
import os
from pathlib import Path
import re
import sys

if os.name == "nt":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")


def native_path(value):
    if os.name == "nt":
        match = re.fullmatch(r"/([a-zA-Z])(?:/(.*))?", value)
        if match:
            value = f"{match[1].upper()}:/{match[2] or ''}"
    return Path(value).expanduser().resolve()


def has_marker(path, marker):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as file:
        return marker.encode("ascii") in file.read(1024)


try:
    value = sys.argv[1]
    if not (value.startswith(("/", "\\\\")) or re.match(r"^[a-zA-Z]:[/\\]", value)):
        raise RuntimeError("CHUNK64_USER_ROOT must be an absolute path.")
    user_root = native_path(value)
    app_dir = user_root / ".local" / "share" / "chunk64"
    launcher = user_root / ".local" / "bin" / "chunk64"
    if app_dir.is_symlink():
        raise RuntimeError(f"Installation folder is a symlink; leave it unchanged: {app_dir}")
    manifest_path = app_dir / "install.json"
    created_profiles = set()
    manifest_owned = False
    if manifest_path.is_symlink() or (manifest_path.exists() and not manifest_path.is_file()):
        raise RuntimeError(f"Unrecognized installation record: {manifest_path}")
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("tool") != "chunk64" or manifest.get("schema") != 1:
            raise RuntimeError(f"Unrecognized installation record: {manifest_path}")
        previous = manifest.get("created_profiles", [])
        if not isinstance(previous, list) or any(name not in (".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc") for name in previous):
            raise RuntimeError("Invalid profile list in installation record.")
        created_profiles.update(previous)
        manifest_owned = True
    pattern = re.compile(
        r"^# >>> chunk64 PATH >>>\r?\n.*?^# <<< chunk64 PATH <<<[^\S\r\n]*(?:\r?\n|$)",
        re.MULTILINE | re.DOTALL,
    )
    updates = []
    for name in (".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc"):
        profile = user_root / name
        if not profile.exists():
            continue
        original = profile.read_bytes().decode("utf-8")
        if "# >>> chunk64 PATH >>>" not in original and "# <<< chunk64 PATH <<<" not in original:
            continue
        if not pattern.search(original):
            raise RuntimeError(f"Incomplete chunk64 PATH block in {profile}; repair it before uninstalling.")
        updates.append((profile, pattern.sub("", original)))

    # Preflight every candidate before changing any files. Unexpected files are
    # preserved, including any unrelated replacement command or user additions.
    remove = []
    preserve = []
    if launcher.exists() or launcher.is_symlink():
        if has_marker(launcher, "# Chunk64 launcher"):
            remove.append(launcher)
        else:
            preserve.append(launcher)
    for name, marker in (("chunk64.py", '"""Chunk64:'), ("uninstall.sh", "# Chunk64 uninstaller")):
        path = app_dir / name
        if path.exists() or path.is_symlink():
            if has_marker(path, marker):
                remove.append(path)
            else:
                preserve.append(path)
    if manifest_owned:
        remove.append(manifest_path)
    for profile, updated in updates:
        if not updated and profile.name in created_profiles and not profile.is_symlink():
            profile.unlink()
        else:
            profile.write_bytes(updated.encode("utf-8"))
    for path in remove:
        path.unlink()
    if app_dir.is_dir() and not any(app_dir.iterdir()):
        app_dir.rmdir()
    print("Chunk64 removed. Reopen your terminal to refresh PATH and command lookup.")
    for path in preserve:
        print(f"Preserved unrelated file: {path}")
except (OSError, UnicodeError, RuntimeError, ValueError) as error:
    print(f"Uninstall error: {error}", file=sys.stderr)
    sys.exit(1)
PY

#!/usr/bin/env bash
# Chunk64 user-level installer. Compatible with macOS Bash 3.2 and Git Bash.
set -eu

chunk64_source_dir="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
chunk64_user_root="${CHUNK64_USER_ROOT:-$HOME}"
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
    printf '%s\n' 'Chunk64 needs Python 3.10 or newer. Install Python, reopen this terminal, and run this installer again.' >&2
    exit 1
fi

# Keep Git Bash's /c/... paths intact here; normalize them inside native Python.
MSYS2_ARG_CONV_EXCL='*' "${chunk64_python[@]}" -I - "$chunk64_source_dir" "$chunk64_user_root" <<'PY'
import os
import json
from pathlib import Path
import re
import shlex
import shutil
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
    source = native_path(sys.argv[1]) / "chunk64.py"
    uninstall_source = native_path(sys.argv[1]) / "uninstall.sh"
    if not (sys.argv[2].startswith(("/", "\\\\")) or re.match(r"^[a-zA-Z]:[/\\]", sys.argv[2])):
        raise RuntimeError("CHUNK64_USER_ROOT must be an absolute path.")
    user_root = native_path(sys.argv[2])
    bin_dir = user_root / ".local" / "bin"
    app_dir = user_root / ".local" / "share" / "chunk64"
    program = app_dir / "chunk64.py"
    launcher = bin_dir / "chunk64"
    manifest_path = app_dir / "install.json"
    if not source.is_file():
        raise RuntimeError(f"Program not found beside installer: {source}")
    if not uninstall_source.is_file():
        raise RuntimeError(f"Uninstaller not found beside installer: {uninstall_source}")
    if launcher.is_symlink() or (launcher.exists() and not has_marker(launcher, "# Chunk64 launcher")):
        raise RuntimeError(f"Another command already occupies {launcher}; choose a different installation root.")
    if app_dir.is_symlink():
        raise RuntimeError(f"Installation folder is a symlink; leave it unchanged: {app_dir}")
    installed_uninstall = app_dir / "uninstall.sh"
    for path, marker in ((program, '"""Chunk64:'), (installed_uninstall, "# Chunk64 uninstaller")):
        if path.is_symlink() or (path.exists() and not has_marker(path, marker)):
            raise RuntimeError(f"An unrelated file already occupies {path}; choose a different installation root.")

    # Python uses native paths; profiles need the POSIX paths understood by Bash.
    shell_bin = sys.argv[2].rstrip("/") + "/.local/bin"
    path_block = (
        "# >>> chunk64 PATH >>>\n"
        f"chunk64_bin={shlex.quote(shell_bin)}\n"
        'case ":$PATH:" in\n'
        '  *":$chunk64_bin:"*) ;;\n'
        '  *) export PATH="$chunk64_bin:$PATH" ;;\n'
        "esac\n"
        "unset chunk64_bin\n"
        "# <<< chunk64 PATH <<<\n"
    )
    profiles = [user_root / ".bashrc"]
    login_profile = next(
        (user_root / name for name in (".bash_profile", ".bash_login", ".profile") if (user_root / name).exists()),
        user_root / ".bash_profile",
    )
    profiles.append(login_profile)
    if sys.platform == "darwin":
        profiles.append(user_root / ".zshrc")
    created_profiles = set()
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
    updates = []
    block_pattern = re.compile(
        r"^# >>> chunk64 PATH >>>\r?\n.*?^# <<< chunk64 PATH <<<[^\S\r\n]*(?:\r?\n|$)",
        re.MULTILINE | re.DOTALL,
    )
    for profile in profiles:
        if not profile.exists():
            created_profiles.add(profile.name)
        original = profile.read_bytes().decode("utf-8") if profile.exists() else ""
        if "# >>> chunk64 PATH >>>" in original or "# <<< chunk64 PATH <<<" in original:
            if not block_pattern.search(original):
                raise RuntimeError(f"Incomplete chunk64 PATH block in {profile}; repair it before reinstalling.")
            updated = block_pattern.sub(lambda _: path_block, original)
        else:
            updated = original + ("\n" if original and not original.endswith("\n") else "") + path_block
        updates.append((profile, original, updated))

    app_dir.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    if source != program.resolve():
        shutil.copyfile(source, program)
    launcher_text = r'''#!/usr/bin/env bash
# Chunk64 launcher
set -eu
chunk64_program=PROGRAM_PATH
if [ -t 0 ]; then export CHUNK64_STDIN_TTY=1; else unset CHUNK64_STDIN_TTY; fi
if [ -t 1 ]; then export CHUNK64_STDOUT_TTY=1; else unset CHUNK64_STDOUT_TTY; fi
if [ -t 2 ]; then export CHUNK64_STDERR_TTY=1; else unset CHUNK64_STDERR_TTY; fi
for chunk64_candidate in python3 python py; do
    if ! command -v "$chunk64_candidate" >/dev/null 2>&1; then
        continue
    fi
    chunk64_python=("$chunk64_candidate")
    if [ "$chunk64_candidate" = py ]; then
        chunk64_python+=("-3")
    fi
    if "${chunk64_python[@]}" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
        exec "${chunk64_python[@]}" -I "$chunk64_program" "$@"
    fi
done
printf '%s\n' 'Chunk64 needs Python 3.10 or newer. Install Python and reopen this terminal.' >&2
exit 1
'''.replace("PROGRAM_PATH", shlex.quote(program.as_posix()))
    launcher.write_bytes(launcher_text.encode("utf-8"))
    launcher.chmod(launcher.stat().st_mode | 0o111)
    uninstall_text = uninstall_source.read_text(encoding="utf-8")
    uninstall_text = uninstall_text.replace(
        'chunk64_default_root="$HOME"',
        f"chunk64_default_root={shlex.quote(sys.argv[2])}", 1,
    )
    installed_uninstall.write_bytes(uninstall_text.encode("utf-8"))
    installed_uninstall.chmod(installed_uninstall.stat().st_mode | 0o111)
    for profile, original, updated in updates:
        if original != updated:
            profile.write_bytes(updated.encode("utf-8"))
    manifest_path.write_text(json.dumps({
        "tool": "chunk64", "schema": 1,
        "created_profiles": sorted(created_profiles),
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Installed Chunk64 {program}")
    print(f"Command: {launcher}")
    print("Reopen your terminal, then run: chunk64")
    print(f"To remove later: bash {shlex.quote((app_dir / 'uninstall.sh').as_posix())}")
except (OSError, UnicodeError, RuntimeError, ValueError) as error:
    print(f"Installation error: {error}", file=sys.stderr)
    sys.exit(1)
PY

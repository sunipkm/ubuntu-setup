#!/usr/bin/env bash
# restore.sh — Restores a backup written by backup.py, then runs the installation.
#
# Usage:
#   bash restore.sh [--no-install] [BUNDLE]
#   bash restore.sh --compare FOLDER
#
# BUNDLE defaults to the newest *.bundle.gpg in the folder of this script, and
# otherwise in the current folder. The script requires bash; it installs GnuPG,
# tar, rsync, curl, git and dialog when they are missing.
#
# Steps:
#   1. Decrypt and extract the bundle into a private temporary folder.
#   2. Import the GPG secret keys and owner trust; configure Git signing.
#   3. Restore the files under $HOME; make private items accessible only to
#      their owner. Files that the repository's dotfiles provide are saved in
#      ~/.local/share/ubuntu-setup/previous-dotfiles/ for comparison instead,
#      and install.sh installs the current versions.
#   4. Present the install settings in a checklist and write ~/.setup.conf.
#   5. Install the VS Code extensions, when VS Code is installed.
#   6. Delete the decrypted files, then run setup.sh with the restored settings,
#      without the configuration wizard (skipped with --no-install).
#   7. Compare the previous copies of the repository's dotfiles with the
#      installed versions, and write the result to COMPARISON.txt beside them.
#
# --compare FOLDER repeats step 7 for a folder of previous copies.

set -uo pipefail

# ── Output helpers ─────────────────────────────────────────────────────────────
if [[ -t 1 ]]; then tty_escape() { printf "\033[%sm" "$1"; }
else               tty_escape() { :; }; fi
tty_mkbold() { tty_escape "1;$1"; }
tty_blue="$(tty_mkbold 34)"; tty_red="$(tty_mkbold 31)"
tty_bold="$(tty_mkbold 39)"; tty_reset="$(tty_escape 0)"
ohai()  { printf "${tty_blue}==>${tty_bold} %s${tty_reset}\n" "$*"; }
info()  { printf "${tty_blue}INFO${tty_reset}: %s\n" "$*"; }
warn()  { printf "[${tty_red}WARN${tty_reset}] %s\n" "$*" >&2; }
abort() { printf "%s\n" "$*" >&2; exit 1; }

# ── Arguments ──────────────────────────────────────────────────────────────────
NO_INSTALL=false
BUNDLE=""
COMPARE_DIR=""
while (( $# > 0 )); do
    _arg="$1"
    case "$_arg" in
        --no-install) NO_INSTALL=true ;;
        --compare)    COMPARE_DIR="${2:-}"; shift
                      [[ -n "$COMPARE_DIR" ]] || abort "--compare requires a folder." ;;
        -h|--help)    sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*)           abort "Unknown option: $_arg" ;;
        *)            BUNDLE="$_arg" ;;
    esac
    shift
done

# The folder the script was started from (a symbolic link is not resolved, so
# a bundle beside ~/.local/bin/setup-restore is not expected), and the
# repository checkout that contains the script (resolved).
INVOKED_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

SELF="$INVOKED_DIR/$(basename "${BASH_SOURCE[0]}")"

# compare_dotfiles FOLDER: compare the previous copies in FOLDER with the files
# installed under $HOME, and write the result to FOLDER/COMPARISON.txt.
# JSON (with comments), TOML and YAML files are compared by key and value, so
# key order, indentation, commas and comments do not count as differences.
# Other text files are compared line by line; binary files only for equality.
compare_dotfiles() {
    local dir="$1"
    [[ -d "$dir" ]] || abort "Not a folder: $dir"
    # The Python that install.sh manages has json5 and PyYAML; uv provides them
    # on demand. A plain python3 falls back to a built-in comment remover.
    local -a py
    if command -v uv &>/dev/null; then
        py=(uv run --quiet --no-project --with json5 --with pyyaml python)
    elif [[ -x "$HOME/.uvpython3/bin/python" ]]; then
        py=("$HOME/.uvpython3/bin/python")
    elif [[ -x "$HOME/.miniconda3/bin/python" ]]; then
        py=("$HOME/.miniconda3/bin/python")
    elif command -v python3 &>/dev/null; then
        py=(python3)
    else
        warn "Python is not installed; listing the files that differ instead."
        (cd "$dir" && find . -type f ! -name COMPARISON.txt -print0 \
            | while IFS= read -r -d '' f; do cmp -s "$f" "$HOME/$f" || echo "differs: ${f#./}"; done)
        return 0
    fi
    "${py[@]}" - "$dir" "$HOME" <<'PY'
import difflib
import json
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python older than 3.11
    tomllib = None
try:
    import yaml
except ImportError:
    yaml = None
try:
    import json5  # Parses comments and trailing commas
except ImportError:
    json5 = None

previous_root, home = Path(sys.argv[1]), Path(sys.argv[2])


def strip_jsonc(text):
    """Remove the comments and trailing commas of JSON with comments.

    Used only when json5 is not installed.
    """
    out, i, n = [], 0, len(text)
    while i < n:  # Comments, outside strings
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    text, out, i, n = "".join(out), [], 0, 0
    n = len(text)
    while i < n:  # Trailing commas, outside strings
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
            continue
        if c == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def load(path):
    """Return (format, data) for a structured file, or (None, reason)."""
    suffix = path.suffix.lower()
    text = path.read_text(encoding="utf-8")
    # JSON, and JSON with comments and trailing commas (VS Code settings).
    if suffix in (".json", ".jsonc", ".json5", ".code-workspace"):
        try:
            return "JSON", json.loads(text)
        except ValueError:
            if json5 is not None:
                return "JSON with comments", json5.loads(text)
            return "JSON with comments", json.loads(strip_jsonc(text))
    if suffix == ".toml":
        if tomllib is None:
            return None, "TOML requires Python 3.11 or later"
        return "TOML", tomllib.loads(text)
    if suffix in (".yaml", ".yml"):
        if yaml is None:
            return None, "YAML requires PyYAML"
        return "YAML", yaml.safe_load(text)
    return None, None


def flatten(value, path=()):
    """Map each key path to its value; lists are compared whole."""
    if isinstance(value, dict) and value:
        flat = {}
        for key, item in value.items():
            flat.update(flatten(item, path + (str(key),)))
        return flat
    return {path: value}


def show(value):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 100 else text[:97] + "..."


def name(path):
    return " > ".join(path) if path else "(whole file)"


def is_binary(path):
    return b"\0" in path.read_bytes()[:8192]


report, identical, differing = [], 0, 0
for prev in sorted(p for p in previous_root.rglob("*") if p.is_file()):
    rel = prev.relative_to(previous_root)
    if str(rel) == "COMPARISON.txt":
        continue
    inst = home / rel
    if not inst.is_file():
        differing += 1
        report.append(f"{rel}\n  Not installed: the repository no longer provides this file.\n")
        continue
    if prev.read_bytes() == inst.read_bytes():
        identical += 1
        continue
    if is_binary(prev) or is_binary(inst):
        differing += 1
        report.append(f"{rel}\n  Binary file; the previous copy and the installed version differ.\n")
        continue
    lines = []
    try:
        fmt, a = load(prev)
        if fmt is not None:
            _, b = load(inst)
            fa, fb = flatten(a), flatten(b)
            for key in sorted(fa.keys() | fb.keys()):
                if key not in fb:
                    lines.append(f"  Only in the previous copy:  {name(key)} = {show(fa[key])}")
                elif key not in fa:
                    lines.append(f"  Only in the installed file: {name(key)} = {show(fb[key])}")
                elif fa[key] != fb[key]:
                    lines.append(f"  Changed: {name(key)}: {show(fa[key])} (previous) -> "
                                 f"{show(fb[key])} (installed)")
            if not lines:
                identical += 1  # Only formatting, order or comments differ
                continue
            header = f"{rel}  ({fmt}; compared by key)"
        else:
            note = f"; {a}" if a else ""
            raise ValueError(f"compared line by line{note}")
    except (ValueError, UnicodeDecodeError) as exc:
        reason = str(exc) if str(exc).startswith("compared") else f"not parsed ({exc}); compared line by line"
        header = f"{rel}  ({reason})"
        diff = difflib.unified_diff(
            prev.read_text(errors="replace").splitlines(),
            inst.read_text(errors="replace").splitlines(),
            "previous", "installed", lineterm="",
        )
        lines = ["  " + d for d in diff]
    differing += 1
    report.append(header + "\n" + "\n".join(lines) + "\n")

out = previous_root / "COMPARISON.txt"
summary = (f"{identical} file(s) match the installed version (formatting, key order and "
           f"comments ignored for JSON, TOML and YAML); {differing} differ.")
out.write_text(summary + "\n\n" + "\n".join(report))
print(summary)
if differing:
    print(f"Details: {out}")
PY
}

if [[ -n "$COMPARE_DIR" ]]; then
    compare_dotfiles "$COMPARE_DIR"
    exit 0
fi

if [[ -z "$BUNDLE" ]]; then
    for _dir in "$INVOKED_DIR" "$PWD"; do
        BUNDLE=$(find "$_dir" -maxdepth 1 -name '*.bundle.gpg' 2>/dev/null | sort | tail -1)
        [[ -n "$BUNDLE" ]] && break
    done
fi
[[ -n "$BUNDLE" && -f "$BUNDLE" ]] || abort "No bundle found. Pass the path of a *.bundle.gpg file."
info "Bundle: $BUNDLE"

# ── Prerequisites (only those that are missing) ────────────────────────────────
_missing=()
for _cmd in gpg tar rsync curl git dialog zstd; do
    command -v "$_cmd" &>/dev/null || _missing+=("$_cmd")
done
if (( ${#_missing[@]} > 0 )); then
    ohai "Installing prerequisites: ${_missing[*]}"
    _pkgs=()
    for _cmd in "${_missing[@]}"; do
        case "$_cmd" in
            gpg) if [[ -f /etc/fedora-release ]]; then _pkgs+=(gnupg2); else _pkgs+=(gnupg); fi ;;
            *)   _pkgs+=("$_cmd") ;;
        esac
    done
    if [[ "$(uname -s)" == Darwin ]]; then
        command -v brew &>/dev/null || \
            /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
        if [[ "$(uname -m)" == arm64 ]]; then eval "$(/opt/homebrew/bin/brew shellenv)"
        else eval "$(/usr/local/bin/brew shellenv)"; fi
        brew install "${_pkgs[@]}"
    elif [[ -f /etc/debian_version ]]; then
        sudo apt-get update -y >/dev/null && sudo apt-get install -y "${_pkgs[@]}"
    elif [[ -f /etc/arch-release ]]; then
        sudo pacman -S --noconfirm --needed "${_pkgs[@]}"
    elif [[ -f /etc/fedora-release ]]; then
        sudo dnf install -y "${_pkgs[@]}"
    else
        abort "Unsupported platform. Install manually: ${_pkgs[*]}"
    fi
fi

# ── Decrypt ────────────────────────────────────────────────────────────────────
WORK_DIR=$(mktemp -d)
chmod 700 "$WORK_DIR"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT INT TERM
PAYLOAD="$WORK_DIR/payload"

ohai "Decrypting the bundle"
# gpg does not create an explicitly named home folder, and a new machine may
# have none; it must exist with mode 700.
mkdir -p "${GNUPGHOME:-$HOME/.gnupg}" && chmod 700 "${GNUPGHOME:-$HOME/.gnupg}"
_ok=false
for _attempt in 1 2 3; do
    mkdir -p "$PAYLOAD"
    printf "%sPassphrase:%s " "$tty_bold" "$tty_reset" >&2
    IFS= read -rs _PASS; printf "\n" >&2
    if gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 3 \
            --decrypt "$BUNDLE" 3<<<"$_PASS" 2>"$WORK_DIR/gpg.err" \
            | tar -xz -C "$PAYLOAD" 2>/dev/null; then
        _ok=true
        break
    fi
    rm -rf "$PAYLOAD"
    warn "Decryption failed: $(tail -1 "$WORK_DIR/gpg.err" 2>/dev/null)"
done
$_ok || { unset _PASS; abort "The bundle could not be decrypted."; }

# ── Folder archive (same passphrase) ───────────────────────────────────
CODES="${BUNDLE%.bundle.gpg}.files.tar.zst.gpg"
if [[ -f "$CODES" ]]; then
    ohai "Restoring the folders from $(basename "$CODES")"
    command -v zstd &>/dev/null || abort "zstd is required to extract $CODES."
    # Existing files are kept: GNU tar needs --skip-old-files (its -k fails on
    # each existing file), BSD tar skips them with -k. Paths are relative to $HOME.
    if tar --version 2>/dev/null | grep -q 'GNU tar'; then _keep=--skip-old-files; else _keep=-k; fi
    if gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 3 \
            --decrypt "$CODES" 3<<<"$_PASS" | zstd -dq | tar -xp "$_keep" -C "$HOME"; then
        info "Folders restored."
    else
        warn "The folder archive could not be extracted completely."
    fi
fi
unset _PASS

# ── GPG keys and Git signing ───────────────────────────────────────────────────
GPG_FINGERPRINT=""
if [[ -f "$PAYLOAD/gpg-secret.asc" ]]; then
    ohai "Importing GPG keys"
    if gpg --batch --import "$PAYLOAD/gpg-secret.asc"; then
        [[ -f "$PAYLOAD/gpg-ownertrust.txt" ]] && \
            gpg --batch --import-ownertrust "$PAYLOAD/gpg-ownertrust.txt" 2>/dev/null
        GPG_FINGERPRINT=$(gpg --list-secret-keys --with-colons 2>/dev/null \
            | awk -F: '/^fpr/{print $10; exit}')
        if [[ -n "$GPG_FINGERPRINT" ]]; then
            _uid=$(gpg --list-secret-keys --with-colons "$GPG_FINGERPRINT" 2>/dev/null \
                | awk -F: '/^uid/{print $10; exit}')
            git config --global user.name       "${_uid% <*}"
            git config --global user.email      "$(sed 's/.*<\(.*\)>/\1/' <<<"$_uid")"
            git config --global user.signingkey "$GPG_FINGERPRINT"
            git config --global commit.gpgsign  true
            info "Imported $_uid ($GPG_FINGERPRINT); Git signs commits with it."
        fi
    else
        warn "GPG import failed; continuing without a signing key."
    fi
fi

# ── Files under $HOME ──────────────────────────────────────────────────────────
if [[ -d "$PAYLOAD/home" ]]; then
    ohai "Restoring files"
    rsync -a "$PAYLOAD/home/" "$HOME/"
    while IFS= read -r _rel; do
        [[ -n "$_rel" ]] && info "  ~/$_rel"
    done < "$PAYLOAD/home.list"
    # Private items: credentials, keys, browser profiles, Claude Code data.
    while IFS= read -r _rel; do
        [[ -n "$_rel" && -e "$HOME/$_rel" ]] && chmod -R go-rwx "$HOME/$_rel"
    done < "$PAYLOAD/private.list"
    [[ -d "$HOME/.ssh" ]] && chmod 700 "$HOME/.ssh"
    if grep -qx '.gnupg' "$PAYLOAD/private.list"; then
        # Restart the agent so that it reads the restored keyring and trust database.
        gpgconf --kill gpg-agent 2>/dev/null || true
    fi
    if grep -qx '.local/share/keyrings' "$PAYLOAD/private.list"; then
        warn "The restored GNOME Keyring unlocks after the next login."
    fi
fi

# ── Previous copies of the repository's dotfiles ──────────────────────────────
# install.sh installs the current versions from the repository. The copies
# from the backup are kept for comparison only: installed in place, a copy
# newer than the release would block the repository's update.
PREVIOUS_DOTFILES=""
if [[ -d "$PAYLOAD/previous-dotfiles" ]]; then
    PREVIOUS_DOTFILES="$HOME/.local/share/ubuntu-setup/previous-dotfiles/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$PREVIOUS_DOTFILES"
    rsync -a "$PAYLOAD/previous-dotfiles/" "$PREVIOUS_DOTFILES/"
    info "The backed-up copies of the repository's dotfiles are saved in $PREVIOUS_DOTFILES."
fi

# ── Install settings ───────────────────────────────────────────────────────────
if [[ -s "$PAYLOAD/setup.conf" ]]; then
    ohai "Install settings"
    # shellcheck source=/dev/null
    source "$PAYLOAD/setup.conf"
    [[ -n "$GPG_FINGERPRINT" ]] && GPG_FINGERPRINT_RESTORED="$GPG_FINGERPRINT"
    GPG_FINGERPRINT="${GPG_FINGERPRINT_RESTORED:-${GPG_FINGERPRINT:-}}"

    if [[ -t 0 && -t 1 ]] && command -v dialog &>/dev/null; then
        _on() { [[ "${1:-false}" == true ]] && echo on || echo off; }
        _TMP=$(mktemp)
        dialog --backtitle "ubuntu-setup restore" --title " Install Settings " --checklist \
"The settings of the backed-up machine are preselected.\n\
Space toggles an item; Enter confirms; Esc keeps the preselection." \
            0 0 15 \
            "INTERACTIVE"  "Desktop (interactive) system"        "$(_on "${IS_INTERACTIVE:-false}")" \
            "ZSH"          "zsh as the login shell"              "$(_on "${ZSH_AS_DEFAULT:-false}")" \
            "UV"           "uv Python backend (not Miniconda)"   "$(_on "${USE_UV:-false}")" \
            "VSCODE"       "VS Code"                             "$(_on "${INSTALL_VSCODE:-false}")" \
            "FONTS"        "Nerd Fonts"                          "$(_on "${INSTALL_FONTS:-false}")" \
            "KITTY"        "Kitty terminal emulator"             "$(_on "${INSTALL_KITTY:-false}")" \
            "DOCKER"       "Docker"                              "$(_on "${INSTALL_DOCKER:-false}")" \
            "PODMAN"       "Podman"                              "$(_on "${INSTALL_PODMAN:-false}")" \
            "RUST"         "Rust toolchain (rustup)"             "$(_on "${INSTALL_RUST:-false}")" \
            "RUST_WASM"    "  +- WASM target"                    "$(_on "${INSTALL_RUST_WASM:-false}")" \
            "RUST_NIGHTLY" "  +- Nightly toolchain"              "$(_on "${INSTALL_RUST_NIGHTLY:-false}")" \
            "TYPST"        "  +- Typst"                          "$(_on "${INSTALL_TYPST:-false}")" \
            "CROSS"        "  +- Cross (Rust + Docker/Podman)"   "$(_on "${INSTALL_CROSS:-false}")" \
            "NODEJS"       "Node.js LTS (nvm)"                   "$(_on "${INSTALL_NODEJS:-false}")" \
            "TECTONIC"     "Tectonic LaTeX engine"               "$(_on "${INSTALL_TECTONIC:-true}")" \
            2>"$_TMP"
        _rc=$?
        _SEL=$(cat "$_TMP"); rm -f "$_TMP"
        clear
        if [[ $_rc -eq 0 ]]; then
            _sel() { grep -qw "$1" <<<"$_SEL" && echo true || echo false; }
            IS_INTERACTIVE=$(_sel INTERACTIVE); ZSH_AS_DEFAULT=$(_sel ZSH); USE_UV=$(_sel UV)
            INSTALL_VSCODE=$(_sel VSCODE); INSTALL_FONTS=$(_sel FONTS); INSTALL_KITTY=$(_sel KITTY)
            INSTALL_DOCKER=$(_sel DOCKER); INSTALL_PODMAN=$(_sel PODMAN); INSTALL_RUST=$(_sel RUST)
            INSTALL_RUST_WASM=$(_sel RUST_WASM); INSTALL_RUST_NIGHTLY=$(_sel RUST_NIGHTLY)
            INSTALL_TYPST=$(_sel TYPST); INSTALL_CROSS=$(_sel CROSS)
            INSTALL_NODEJS=$(_sel NODEJS); INSTALL_TECTONIC=$(_sel TECTONIC)
            # The same dependencies as configure.sh.
            if [[ $INSTALL_RUST_WASM == true || $INSTALL_RUST_NIGHTLY == true || \
                  $INSTALL_TYPST == true || $INSTALL_CROSS == true ]]; then
                INSTALL_RUST=true
            fi
            if [[ $INSTALL_CROSS == true && $INSTALL_DOCKER != true && $INSTALL_PODMAN != true ]]; then
                INSTALL_DOCKER=true
            fi
        else
            info "Checklist cancelled; the preselected settings are kept."
        fi
    fi

    cat > "$HOME/.setup.conf" <<CONF
# ubuntu-setup configuration
# Restored by restore.sh on $(date -u +"%Y-%m-%dT%H:%M:%SZ")

SETUP_HOSTNAME=$(printf '%q' "${SETUP_HOSTNAME:-$(hostname)}")
IS_INTERACTIVE=${IS_INTERACTIVE:-false}

GIT_NAME=$(printf '%q' "${GIT_NAME:-}")
GIT_EMAIL=$(printf '%q' "${GIT_EMAIL:-}")

# Fingerprint of the imported GPG key; empty when none was imported.
GPG_FINGERPRINT=$(printf '%q' "${GPG_FINGERPRINT:-}")

ZSH_AS_DEFAULT=${ZSH_AS_DEFAULT:-false}

USE_UV=${USE_UV:-false}

INSTALL_VSCODE=${INSTALL_VSCODE:-false}
INSTALL_FONTS=${INSTALL_FONTS:-false}
INSTALL_KITTY=${INSTALL_KITTY:-false}
INSTALL_DOCKER=${INSTALL_DOCKER:-false}
INSTALL_PODMAN=${INSTALL_PODMAN:-false}
INSTALL_RUST=${INSTALL_RUST:-false}
INSTALL_RUST_WASM=${INSTALL_RUST_WASM:-false}
INSTALL_RUST_NIGHTLY=${INSTALL_RUST_NIGHTLY:-false}
INSTALL_CROSS=${INSTALL_CROSS:-false}
INSTALL_TYPST=${INSTALL_TYPST:-false}
INSTALL_NODEJS=${INSTALL_NODEJS:-false}
INSTALL_TECTONIC=${INSTALL_TECTONIC:-true}
CONF
    chmod 600 "$HOME/.setup.conf"
    info "~/.setup.conf written."
fi

# ── VS Code extensions ─────────────────────────────────────────────────────────
# VS Code verifies extension signatures with vsce-sign, whose .NET runtime loads
# libssl.so.3 and aborts without it. Ubuntu 26.10 installs only OpenSSL 4, so
# every extension install fails there with "UnknownError". The OpenSSL 3 library
# is still packaged, and installs beside OpenSSL 4.
ensure_vscode_libssl() {
    command -v apt-get &>/dev/null || return 0
    PATH="$PATH:/usr/sbin:/sbin" ldconfig -p 2>/dev/null \
        | grep -F 'libssl.so.3 ' >/dev/null && return 0
    info "Installing OpenSSL 3, which VS Code needs to verify extensions..."
    { sudo apt-get update -y >/dev/null; sudo apt-get install -y libssl3t64; } \
        || warn "Could not install libssl3t64; VS Code extensions may fail to install."
}

if [[ -f "$PAYLOAD/vscode-extensions.txt" ]]; then
    _code=""
    for _b in code code-insiders codium; do
        command -v "$_b" &>/dev/null && { _code="$_b"; break; }
    done
    if [[ -n "$_code" ]]; then
        ensure_vscode_libssl
        ohai "Installing VS Code extensions"
        while IFS= read -r _ext || [[ -n "$_ext" ]]; do
            [[ -z "$_ext" ]] && continue
            if _out=$("$_code" --install-extension "$_ext" --force 2>&1 </dev/null); then
                info "  $_ext"
            else
                warn "  Failed to install $_ext"
                grep -vi 'deprecat' <<< "$_out" | tail -n 3 | sed 's/^/      /' >&2
            fi
        done < "$PAYLOAD/vscode-extensions.txt"
    else
        # install.sh installs VS Code, then the extensions of this saved list.
        info "VS Code is not installed; install.sh installs the extensions after VS Code."
        mkdir -p "$HOME/.local/share/ubuntu-setup"
        cp "$PAYLOAD/vscode-extensions.txt" "$HOME/.local/share/ubuntu-setup/restored-extensions.txt"
    fi
fi

# ── Installation ───────────────────────────────────────────────────────────────
rm -rf "$PAYLOAD"   # The decrypted files are not kept during the installation.

if $NO_INSTALL; then
    ohai "Restore complete. The installation was skipped (--no-install)."
    if [[ -n "$PREVIOUS_DOTFILES" ]]; then
        info "install.sh installs the repository's dotfiles. After it, compare them with:"
        printf '  bash %q --compare %q\n' "$SELF" "$PREVIOUS_DOTFILES"
    fi
    exit 0
fi

if [[ -f "$REPO_DIR/setup.sh" ]]; then
    SETUP_SH="$REPO_DIR/setup.sh"
else
    ohai "Downloading setup.sh"
    SETUP_SH="$WORK_DIR/setup.sh"
    curl -fsSL "https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/setup.sh" \
        -o "$SETUP_SH" || abort "Could not download setup.sh."
fi

ohai "Running setup.sh with the restored settings"
UBUNTU_SETUP_RESTORED=true bash "$SETUP_SH"
_status=$?
if [[ -n "$PREVIOUS_DOTFILES" ]]; then
    ohai "Comparing the previous dotfiles with the installed versions"
    compare_dotfiles "$PREVIOUS_DOTFILES"
fi
exit "$_status"

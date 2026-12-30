#!/usr/bin/env bash
# restore.sh — Restores a backup written by backup.py, then runs the installation.
#
# Usage:
#   bash restore.sh [--no-install] [BUNDLE]
#
# BUNDLE defaults to the newest *.bundle.gpg in the folder of this script, and
# otherwise in the current folder. The script requires bash; it installs GnuPG,
# tar, rsync, curl, git and dialog when they are missing.
#
# Steps:
#   1. Decrypt and extract the bundle into a private temporary folder.
#   2. Import the GPG secret keys and owner trust; configure Git signing.
#   3. Restore the files under $HOME; make private items accessible only to
#      their owner.
#   4. Present the install settings in a checklist and write ~/.setup.conf.
#   5. Install the VS Code extensions, when VS Code is installed.
#   6. Delete the decrypted files, then run setup.sh with the restored settings,
#      without the configuration wizard (skipped with --no-install).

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
for _arg in "$@"; do
    case "$_arg" in
        --no-install) NO_INSTALL=true ;;
        -h|--help)    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*)           abort "Unknown option: $_arg" ;;
        *)            BUNDLE="$_arg" ;;
    esac
done

# The folder the script was started from (a symbolic link is not resolved, so
# a bundle beside ~/.local/bin/setup-restore is not expected), and the
# repository checkout that contains the script (resolved).
INVOKED_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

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

# ── Project folder archive (same passphrase) ───────────────────────────────────
CODES="${BUNDLE%.bundle.gpg}.codes.tar.zst.gpg"
if [[ -f "$CODES" ]]; then
    ohai "Restoring the project folder from $(basename "$CODES")"
    command -v zstd &>/dev/null || abort "zstd is required to extract $CODES."
    # Existing files are kept: GNU tar needs --skip-old-files (its -k fails on
    # each existing file), BSD tar skips them with -k. Paths are relative to $HOME.
    if tar --version 2>/dev/null | grep -q 'GNU tar'; then _keep=--skip-old-files; else _keep=-k; fi
    if gpg --batch --quiet --pinentry-mode loopback --passphrase-fd 3 \
            --decrypt "$CODES" 3<<<"$_PASS" | zstd -dq | tar -xp "$_keep" -C "$HOME"; then
        info "Project folder restored."
    else
        warn "The project folder archive could not be extracted completely."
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
if [[ -f "$PAYLOAD/vscode-extensions.txt" ]]; then
    _code=""
    for _b in code code-insiders codium; do
        command -v "$_b" &>/dev/null && { _code="$_b"; break; }
    done
    if [[ -n "$_code" ]]; then
        ohai "Installing VS Code extensions"
        while IFS= read -r _ext || [[ -n "$_ext" ]]; do
            [[ -z "$_ext" ]] && continue
            "$_code" --install-extension "$_ext" --force >/dev/null 2>&1 \
                && info "  $_ext" || warn "  Failed to install $_ext"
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

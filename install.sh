#!/usr/bin/env bash
# install.sh — Fully unattended system installer driven by a config file
# produced by configure.sh.
#
# Usage:
#   bash install.sh --config ~/.setup.conf
#   bash install.sh              # uses ~/.setup.conf by default
#
# This script NEVER asks interactive questions.  All decisions come from the
# config file.  Run configure.sh first if you don't have one.

set -uo pipefail

# ── Require bash ───────────────────────────────────────────────────────────────
if [ -z "${BASH_VERSION:-}" ]; then
    echo "Bash is required to run this script." >&2; exit 1
fi

# ── Colour helpers ─────────────────────────────────────────────────────────────
if [[ -t 1 ]]; then tty_escape() { printf "\033[%sm" "$1"; }
else               tty_escape() { :; }; fi
tty_mkbold() { tty_escape "1;$1"; }
tty_blue="$(tty_mkbold 34)"; tty_red="$(tty_mkbold 31)"
tty_bold="$(tty_mkbold 39)"; tty_reset="$(tty_escape 0)"

shell_join() {
    local arg; printf "%s" "$1"; shift
    for arg in "$@"; do printf " "; printf "%s" "${arg// /\ }"; done
}
chomp() { printf "%s" "${1/"$'\n'"/}"; }
ohai()  { printf "${tty_blue}==>${tty_bold} %s${tty_reset}\n" "$(shell_join "$@")"; }
info()  { printf "${tty_blue}INFO${tty_reset}: %s\n" "$(chomp "$1")" >&2; }
warn()  { printf "[${tty_red}WARN${tty_reset}] %s\n" "$(chomp "$1")" >&2; }
abort() { printf "%s\n" "$@" >&2; exit 1; }

# ── Sudo helpers ───────────────────────────────────────────────────────────────
unset HAVE_SUDO_ACCESS
have_sudo_access() {
    if [[ ! -x "/usr/bin/sudo" ]]; then return 1; fi
    local -a SUDO=("/usr/bin/sudo")
    [[ -n "${SUDO_ASKPASS-}" ]] && SUDO+=("-A")
    if [[ -z "${HAVE_SUDO_ACCESS-}" ]]; then
        "${SUDO[@]}" -v && "${SUDO[@]}" -l mkdir &>/dev/null
        HAVE_SUDO_ACCESS="$?"
    fi
    [[ "${HAVE_SUDO_ACCESS}" -ne 0 ]] && \
        abort "Need sudo access (user ${USER} must be an administrator)."
    return "${HAVE_SUDO_ACCESS}"
}
execute() { if ! "$@"; then abort "$(printf "Failed during: %s" "$(shell_join "$@")")"; fi; }
execute_sudo() {
    local -a args=("$@")
    if [[ "${EUID:-${UID}}" != "0" ]] && have_sudo_access; then
        [[ -n "${SUDO_ASKPASS-}" ]] && args=("-A" "${args[@]}")
        ohai "/usr/bin/sudo" "${args[@]}"
        execute "/usr/bin/sudo" "${args[@]}"
    fi
}

# ── Parse arguments ────────────────────────────────────────────────────────────
CONFIG_FILE="$HOME/.setup.conf"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --config) CONFIG_FILE="$2"; shift 2 ;;
        --config=*) CONFIG_FILE="${1#--config=}"; shift ;;
        *) abort "Unknown argument: $1" ;;
    esac
done

# Directory this script lives in (a local clone, or the temp dir setup.sh
# downloaded it to); resolved now, before the script cd's elsewhere.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"

[[ -f "$CONFIG_FILE" ]] || abort "Config file not found: $CONFIG_FILE\nRun configure.sh first."

ohai "Loading config from $CONFIG_FILE"
# shellcheck source=/dev/null
source "$CONFIG_FILE"

# ── Config defaults (in case of older/partial config files) ────────────────────
SETUP_HOSTNAME="${SETUP_HOSTNAME:-}"
IS_INTERACTIVE="${IS_INTERACTIVE:-false}"
GIT_NAME="${GIT_NAME:-}"
GIT_EMAIL="${GIT_EMAIL:-}"
GPG_FINGERPRINT="${GPG_FINGERPRINT:-}"
ZSH_AS_DEFAULT="${ZSH_AS_DEFAULT:-false}"
USE_UV="${USE_UV:-false}"
INSTALL_VSCODE="${INSTALL_VSCODE:-$IS_INTERACTIVE}"
INSTALL_FONTS="${INSTALL_FONTS:-$IS_INTERACTIVE}"
INSTALL_KITTY="${INSTALL_KITTY:-$IS_INTERACTIVE}"
INSTALL_DOCKER="${INSTALL_DOCKER:-false}"
INSTALL_PODMAN="${INSTALL_PODMAN:-false}"
INSTALL_RUST="${INSTALL_RUST:-false}"
INSTALL_RUST_WASM="${INSTALL_RUST_WASM:-false}"
INSTALL_RUST_NIGHTLY="${INSTALL_RUST_NIGHTLY:-false}"
INSTALL_CROSS="${INSTALL_CROSS:-false}"
INSTALL_TYPST="${INSTALL_TYPST:-false}"
INSTALL_NODEJS="${INSTALL_NODEJS:-false}"
INSTALL_TECTONIC="${INSTALL_TECTONIC:-true}"

# ── Temp workspace ─────────────────────────────────────────────────────────────
WORK_DIR=$(mktemp -d)
[[ -d "$WORK_DIR" ]] || abort "Could not create temp directory."
cleanup() { cd "$HOME" || true; rm -rf "$WORK_DIR"; }
trap cleanup EXIT
cd "$WORK_DIR"

# ── Platform detection ─────────────────────────────────────────────────────────
PLATFORM=$(uname -s)
ARCH=$(uname -m)

IS_MACOS=false; IS_DEBIAN=false; IS_ARCHLINUX=false; IS_FEDORA=false
IS_WSL=false
grep -qiE "microsoft|wsl" /proc/version 2>/dev/null && IS_WSL=true

MACOS()    { [[ "$IS_MACOS"     == true ]]; }
DEBIAN()   { [[ "$IS_DEBIAN"    == true ]]; }
ARCHLINUX(){ [[ "$IS_ARCHLINUX" == true ]]; }
FEDORA()   { [[ "$IS_FEDORA"    == true ]]; }
WSL()      { [[ "$IS_WSL"       == true ]]; }
INTERACTIVE() { [[ "$IS_INTERACTIVE" == true ]]; }

if [[ "$PLATFORM" == "Linux" ]]; then
    ohai "Detected Linux"
    if [[ -f /etc/debian_version ]]; then
        IS_DEBIAN=true
        alias update-my-alternatives='update-alternatives --altdir ~/.local/etc/alternatives --admindir ~/.local/var/lib/alternatives'
        mkdir -p ~/.local/var/lib/alternatives ~/.local/etc/alternatives
        UPDATE="execute_sudo apt-get update -y"
        UPGRADE="execute_sudo apt-get upgrade -y"
        INSTALL="execute_sudo apt-get install -y"
        ADMIN=root
    elif [[ -f /etc/arch-release ]]; then
        IS_ARCHLINUX=true
        UPDATE="execute_sudo pacman -Sy --noconfirm"
        UPGRADE="execute_sudo pacman -Syu --noconfirm"
        INSTALL="execute_sudo pacman -S --noconfirm --needed"
        ADMIN=root
    elif [[ -f /etc/fedora-release ]]; then
        IS_FEDORA=true
        UPDATE="execute_sudo dnf makecache -y"
        UPGRADE="execute_sudo dnf upgrade -y"
        INSTALL="execute_sudo dnf install -y"
        ADMIN=root
    else
        abort "Unsupported Linux distribution."
    fi
elif [[ "$PLATFORM" == "Darwin" ]]; then
    ohai "Detected macOS"
    IS_MACOS=true
    if ! xcode-select -p &>/dev/null; then
        ohai "Installing Xcode command-line tools..."
        xcode-select --install
        until xcode-select --print-path &>/dev/null; do sleep 5; done
    fi
    # Touch ID for sudo. A clean macOS ships only sudo_local.template, so create
    # the file when missing; skip if an active (uncommented) pam_tid line exists.
    SUDO_LOCAL=/etc/pam.d/sudo_local
    if ! grep -qs '^auth.*pam_tid\.so' "$SUDO_LOCAL"; then
        ohai "Enabling Touch ID for sudo..."
        echo "auth       sufficient     pam_tid.so" | sudo tee -a "$SUDO_LOCAL" >/dev/null
    fi
    # Never stop to ask: Homebrew's default ask mode prompts whenever an install
    # pulls in dependencies; NONINTERACTIVE skips the installer's RETURN prompt.
    export HOMEBREW_NO_ASK=1 HOMEBREW_NO_ENV_HINTS=1 NONINTERACTIVE=1
    if ! command -v brew &>/dev/null; then
        ohai "Installing Homebrew..."
        /usr/bin/sudo -v || abort "Need sudo access to install Homebrew."
        curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh \
            --output "$WORK_DIR/brew_install.sh"
        bash "$WORK_DIR/brew_install.sh"
    fi
    if [[ "$ARCH" == "arm64" ]]; then eval "$(/opt/homebrew/bin/brew shellenv)"
    else                              eval "$(/usr/local/bin/brew shellenv)"; fi
    UPDATE="brew update"
    UPGRADE="brew upgrade"
    INSTALL="brew install"
    ADMIN=admin
else
    abort "Unsupported platform: $PLATFORM"
fi

# ── Hostname ───────────────────────────────────────────────────────────────────
if [[ -n "$SETUP_HOSTNAME" && "$SETUP_HOSTNAME" != "$(hostname)" ]]; then
    ohai "Setting hostname to $SETUP_HOSTNAME"
    if MACOS; then
        sudo scutil --set HostName      "$SETUP_HOSTNAME"
        sudo scutil --set LocalHostName "$SETUP_HOSTNAME"
        sudo scutil --set ComputerName  "$SETUP_HOSTNAME"
    else
        execute_sudo hostnamectl set-hostname "$SETUP_HOSTNAME" 2>/dev/null || \
            echo "$SETUP_HOSTNAME" | execute_sudo tee /etc/hostname >/dev/null
    fi
fi

# ── Git configuration ──────────────────────────────────────────────────────────
# configure.sh sets these on the source machine; on a fresh install from a
# restore the git config is empty, so we re-apply from the config file.
ohai "Configuring git"
[[ -n "$GIT_NAME"  ]] && git config --global user.name  "$GIT_NAME"
[[ -n "$GIT_EMAIL" ]] && git config --global user.email "$GIT_EMAIL"
git config --global init.defaultBranch master 2>/dev/null || true
if [[ -n "$GPG_FINGERPRINT" ]]; then
    git config --global user.signingkey "$GPG_FINGERPRINT"
    git config --global commit.gpgsign  true
    info "Git commit signing enabled with key $GPG_FINGERPRINT"
fi

# ── Package manager update / upgrade ──────────────────────────────────────────
ohai "Updating package manager"
$UPDATE
$UPGRADE

# ── Essential build tools ─────────────────────────────────────────────────────
ohai "Installing essential build tools"
if MACOS; then
    $INSTALL wget gnupg pinentry-mac pkg-config libusb gfortran pv
elif DEBIAN; then
    $INSTALL build-essential pkg-config libusb-1.0-0-dev libclang-dev \
             gfortran cifs-utils git git-lfs gnupg pinentry-curses
elif ARCHLINUX; then
    $INSTALL base-devel pkgconf libusb clang gcc-fortran cifs-utils \
             wget python-pip git git-lfs gnupg pinentry
elif FEDORA; then
    $INSTALL gcc gcc-c++ make pkgconf-pkg-config libusbx-devel clang \
             gcc-gfortran cifs-utils wget python3-pip git git-lfs gnupg2 pinentry
fi

# ── gpg-agent pinentry ────────────────────────────────────────────────────────
# Without a pinentry-program, gpg-agent cannot prompt for the key passphrase
# (e.g. when git signs a commit).
mkdir -p "$HOME/.gnupg" && chmod 700 "$HOME/.gnupg"
if MACOS; then
    PINENTRY_BIN="$(brew --prefix)/bin/pinentry-mac"
else
    PINENTRY_BIN="$(command -v pinentry-curses || command -v pinentry || true)"
fi
if [[ -n "$PINENTRY_BIN" && -x "$PINENTRY_BIN" ]]; then
    GPG_AGENT_CONF="$HOME/.gnupg/gpg-agent.conf"
    touch "$GPG_AGENT_CONF"
    if grep -q '^pinentry-program' "$GPG_AGENT_CONF"; then
        sed -i.bak "s|^pinentry-program.*|pinentry-program $PINENTRY_BIN|" "$GPG_AGENT_CONF" \
            && rm -f "$GPG_AGENT_CONF.bak"
    else
        echo "pinentry-program $PINENTRY_BIN" >> "$GPG_AGENT_CONF"
    fi
    gpgconf --kill gpg-agent &>/dev/null || true
    info "gpg-agent configured to use $PINENTRY_BIN"
else
    warn "No pinentry program found; GPG passphrase prompts may fail."
fi

# ── rsync ─────────────────────────────────────────────────────────────────────
if ! MACOS && ! command -v rsync &>/dev/null; then
    info "Installing rsync..."
    $INSTALL rsync
fi

# ── zsh ───────────────────────────────────────────────────────────────────────
if ! MACOS && ! command -v zsh &>/dev/null; then
    ohai "Installing zsh"
    if DEBIAN; then execute_sudo apt-get install -y zsh
    else $INSTALL zsh; fi
fi
if [[ "$ZSH_AS_DEFAULT" == true ]] && [[ "$SHELL" != "$(command -v zsh)" ]]; then
    ohai "Setting zsh as default shell"
    chsh -s "$(command -v zsh)" "$USER"
fi

# ── Local bin path ─────────────────────────────────────────────────────────────
mkdir -p "$HOME/.local/bin"
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"

# ── QoL CLI tools ─────────────────────────────────────────────────────────────
ohai "Installing QoL CLI tools"

command -v zoxide &>/dev/null || { info "zoxide..."; $INSTALL zoxide; }
command -v fzf    &>/dev/null || { info "fzf...";    $INSTALL fzf; }
command -v tmux   &>/dev/null || { info "tmux...";   $INSTALL tmux; }
command -v rg     &>/dev/null || { info "ripgrep..."; $INSTALL ripgrep; }
command -v jq     &>/dev/null || { info "jq...";     $INSTALL jq; }
command -v btop   &>/dev/null || { info "btop...";   $INSTALL btop; }

# eza / exa
if ! command -v eza &>/dev/null && ! command -v exa &>/dev/null; then
    info "eza..."
    $INSTALL eza || $INSTALL exa || warn "Could not install eza/exa."
fi

# bat (Debian has a name conflict → batcat)
if ! command -v bat &>/dev/null && ! command -v batcat &>/dev/null; then
    info "bat..."
    $INSTALL bat || $INSTALL batcat || warn "Could not install bat."
    if DEBIAN && command -v batcat &>/dev/null; then
        ln -sf /usr/bin/batcat "$HOME/.local/bin/bat"
    fi
fi

# fd / fd-find
if ! command -v fd &>/dev/null && ! command -v fdfind &>/dev/null; then
    info "fd..."
    if DEBIAN; then
        $INSTALL fd-find && \
            ln -sf /usr/bin/fdfind "$HOME/.local/bin/fd"
    elif FEDORA; then
        $INSTALL fd-find
    else
        $INSTALL fd
    fi
fi

# ── SSH / OpenSSL / unzip ──────────────────────────────────────────────────────
ohai "Installing SSH / OpenSSL / unzip"
if DEBIAN; then
    $INSTALL openssh-server openssh-client libssl-dev unzip
elif ARCHLINUX; then
    $INSTALL openssh openssl unzip
elif FEDORA; then
    $INSTALL openssh-server openssh-clients openssl-devel unzip
elif MACOS; then
    $INSTALL openssl nano
fi
mkdir -p "$HOME/.ssh"; chmod 700 "$HOME/.ssh"

# -- Fonts ---------------------------------------------------------------------
if [[ "$INSTALL_FONTS" == true ]]; then
    ohai "Installing fonts"
    SYSTEM_FONT_DIR=""; FONT_TARGET_DIR=""; FONT_INSTALLED=false; FONTS_ALREADY_PRESENT=false
    if DEBIAN;    then SYSTEM_FONT_DIR="/usr/share/fonts/truetype"; fi
    if ARCHLINUX; then SYSTEM_FONT_DIR="/usr/share/fonts/TTF";      fi
    if FEDORA;    then SYSTEM_FONT_DIR="/usr/share/fonts/truetype"; fi

    if [[ -n "$SYSTEM_FONT_DIR" ]]; then
        execute_sudo mkdir -p "$SYSTEM_FONT_DIR"; FONT_TARGET_DIR="$SYSTEM_FONT_DIR"
    elif MACOS; then
        FONT_TARGET_DIR="$HOME/Library/Fonts"; mkdir -p "$FONT_TARGET_DIR"
    fi

    if [[ -n "$FONT_TARGET_DIR" ]]; then
        if compgen -G "$FONT_TARGET_DIR/*Caskaydia*Cove*NerdFont*.ttf" >/dev/null && \
           compgen -G "$FONT_TARGET_DIR/*Meslo*LGS*NerdFont*.ttf"      >/dev/null; then
            if DEBIAN; then
                compgen -G "$FONT_TARGET_DIR/*Aptos*.ttf" >/dev/null && FONTS_ALREADY_PRESENT=true
            else
                FONTS_ALREADY_PRESENT=true
            fi
        fi
    fi

    if $FONTS_ALREADY_PRESENT; then
        info "Required fonts already installed; skipping."
    else
        cd "$WORK_DIR"
        NERDFONT_VERSION=$(curl -s "https://api.github.com/repos/ryanoasis/nerd-fonts/releases/latest" \
            | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
        info "Downloading CascadiaCode NerdFont v${NERDFONT_VERSION}..."
        curl -Lo CascadiaCode.tar.xz \
            "https://github.com/ryanoasis/nerd-fonts/releases/download/v${NERDFONT_VERSION}/CascadiaCode.tar.xz"
        tar xf CascadiaCode.tar.xz
        info "Downloading Meslo NerdFont..."
        curl -Lo Meslo.tar.xz \
            "https://github.com/ryanoasis/nerd-fonts/releases/download/v${NERDFONT_VERSION}/Meslo.tar.xz"
        tar xf Meslo.tar.xz
        if DEBIAN; then
            info "Downloading Microsoft Aptos fonts..."
            curl -Lo aptos.zip \
                "https://download.microsoft.com/download/8/6/0/860a94fa-7feb-44ef-ac79-c072d9113d69/Microsoft%20Aptos%20Fonts.zip"
            unzip -o aptos.zip -d aptos
        fi
        for font_file in "$WORK_DIR"/*.ttf; do
            [[ -f "$font_file" ]] || continue
            if DEBIAN || ARCHLINUX || FEDORA; then
                execute_sudo cp "$font_file" "$SYSTEM_FONT_DIR/"
                FONT_INSTALLED=true
            elif MACOS; then
                cp "$font_file" "$FONT_TARGET_DIR/"
                FONT_INSTALLED=true
            fi
        done
        if (DEBIAN || ARCHLINUX || FEDORA) && $FONT_INSTALLED; then
            info "Updating font cache..."
            execute_sudo fc-cache -f -v
        fi
        cd "$WORK_DIR"
    fi
    # macOS does not reliably pick up fonts merely copied into ~/Library/Fonts:
    # they stay invisible to apps (VS Code then falls back to a font without
    # the Nerd Font icons). Register them with CoreText, as Font Book does.
    # Fonts that are already registered are reported as failures; harmless.
    if MACOS; then
        info "Registering fonts with macOS..."
        cat > "$WORK_DIR/register_fonts.js" <<'EOF'
ObjC.import('CoreText');
function run(argv) {
  var urls = argv.map(function (p) { return $.NSURL.fileURLWithPath(p); });
  $.CTFontManagerRegisterFontsForURLs($(urls), $.kCTFontManagerScopePersistent, null);
}
EOF
        _FONTS=()
        for font_file in "$FONT_TARGET_DIR"/*NerdFont*.ttf "$FONT_TARGET_DIR"/*Aptos*.ttf; do
            [[ -f "$font_file" ]] && _FONTS+=("$font_file")
        done
        (( ${#_FONTS[@]} )) && osascript -l JavaScript "$WORK_DIR/register_fonts.js" "${_FONTS[@]}" >/dev/null 2>&1
        unset _FONTS
    fi
fi

# ── starship ───────────────────────────────────────────────────────────────────
if ! command -v starship &>/dev/null; then
    ohai "Installing starship"
    curl -sSf https://starship.rs/install.sh | sh -s -- -y -b "$HOME/.local/bin"
fi

# -- kitty terminal ------------------------------------------------------------
if [[ "$INSTALL_KITTY" == true ]]; then
    if (DEBIAN || ARCHLINUX || FEDORA) && ! command -v kitty &>/dev/null; then
        ohai "Installing kitty"
        if ARCHLINUX || FEDORA; then
            $INSTALL kitty
        else
            curl -L https://sw.kovidgoyal.net/kitty/installer.sh | sh /dev/stdin launch=n
            ln -sf "$HOME/.local/kitty.app/bin/kitty" \
                   "$HOME/.local/kitty.app/bin/kitten" "$HOME/.local/bin/"
            mkdir -p "$HOME/.local/share/applications"
            cp "$HOME/.local/kitty.app/share/applications/kitty.desktop" \
               "$HOME/.local/kitty.app/share/applications/kitty-open.desktop" \
               "$HOME/.local/share/applications/" 2>/dev/null || true
            sed -i "s|Icon=kitty|Icon=$(readlink -f ~)/.local/kitty.app/share/icons/hicolor/256x256/apps/kitty.png|g" \
                "$HOME/.local/share/applications/kitty"*.desktop
            sed -i "s|Exec=kitty|Exec=$(readlink -f ~)/.local/kitty.app/bin/kitty|g" \
                "$HOME/.local/share/applications/kitty"*.desktop
            echo 'kitty.desktop' > "$HOME/.config/xdg-terminals.list"
            update-my-alternatives --install "$HOME/.local/bin/x-terminal-emulator" \
                x-terminal-emulator "$HOME/.local/bin/kitty" 50 2>/dev/null || true
        fi
    elif MACOS && [[ ! -d "/Applications/kitty.app" ]]; then
        ohai "Installing kitty (macOS)"
        curl -L https://sw.kovidgoyal.net/kitty/installer.sh | sh /dev/stdin launch=n
    fi
fi

# ── Podman ─────────────────────────────────────────────────────────────────────
PODMAN_INSTALLED=false
if command -v podman &>/dev/null; then
    PODMAN_INSTALLED=true
elif [[ "$INSTALL_PODMAN" == true ]]; then
    ohai "Installing Podman"
    $INSTALL podman && PODMAN_INSTALLED=true || warn "Podman install failed."
fi

# ── Docker ─────────────────────────────────────────────────────────────────────
DOCKER_INSTALLED=false
if command -v docker &>/dev/null; then
    DOCKER_INSTALLED=true
elif [[ "$INSTALL_DOCKER" == true ]]; then
    ohai "Installing Docker"
    if (DEBIAN || FEDORA) && ! WSL; then
        curl -fsSL https://get.docker.com -o "$WORK_DIR/get-docker.sh" \
            && execute_sudo sh "$WORK_DIR/get-docker.sh" && DOCKER_INSTALLED=true
    elif ARCHLINUX && ! WSL; then
        $INSTALL docker docker-buildx && DOCKER_INSTALLED=true
    elif MACOS; then
        brew install --cask docker-desktop && DOCKER_INSTALLED=true
    elif WSL; then
        warn "On WSL, install Docker Desktop on Windows and enable WSL integration instead."
    fi
    if $DOCKER_INSTALLED && ! MACOS; then
        execute_sudo systemctl enable --now docker || true
        execute_sudo usermod -aG docker "$USER" \
            && info "Added $USER to the docker group (log out and back in to take effect)."
    fi
    $DOCKER_INSTALLED || warn "Docker install failed."
fi

# ── Rust toolchain ─────────────────────────────────────────────────────────────
RUST_INSTALLED=false
if [[ -f "$HOME/.cargo/env" ]]; then
    # shellcheck source=/dev/null
    source "$HOME/.cargo/env"
    RUST_INSTALLED=true
elif [[ "$INSTALL_RUST" == true ]]; then
    ohai "Installing Rust toolchain"
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
    # shellcheck source=/dev/null
    source "$HOME/.cargo/env"
    RUST_INSTALLED=true
fi

if $RUST_INSTALLED; then
    if [[ "$INSTALL_RUST_WASM" == true ]]; then
        ohai "Adding WASM target"
        rustup target add wasm32-unknown-unknown
    fi
    if [[ "$INSTALL_RUST_NIGHTLY" == true ]]; then
        ohai "Installing nightly toolchain"
        rustup toolchain install nightly
    fi
    cargo install cargo-cache    || true
    cargo install cargo-clean-all || true
fi

# ── Cross ──────────────────────────────────────────────────────────────────────
if [[ "$INSTALL_CROSS" == true ]] && $RUST_INSTALLED && { $DOCKER_INSTALLED || $PODMAN_INSTALLED; }; then
    if ! command -v cross &>/dev/null; then
        ohai "Installing cross"
        cargo install cross --git https://github.com/cross-rs/cross
    fi
fi

# ── lazygit ────────────────────────────────────────────────────────────────────
if ! command -v lazygit &>/dev/null; then
    ohai "Installing lazygit"
    if DEBIAN || FEDORA; then
        LAZYGIT_VERSION=$(curl -s "https://api.github.com/repos/jesseduffield/lazygit/releases/latest" \
            | grep -Po '"tag_name": *"v\K[^"]*')
        curl -Lo "$WORK_DIR/lazygit.tar.gz" \
            "https://github.com/jesseduffield/lazygit/releases/download/v${LAZYGIT_VERSION}/lazygit_${LAZYGIT_VERSION}_Linux_x86_64.tar.gz"
        tar xf "$WORK_DIR/lazygit.tar.gz" -C "$WORK_DIR" lazygit
        install "$WORK_DIR/lazygit" -D -t "$HOME/.local/bin/"
    elif ARCHLINUX; then $INSTALL lazygit
    elif MACOS;     then $INSTALL lazygit
    fi
fi

# ── Neovim ─────────────────────────────────────────────────────────────────────
if ! command -v nvim &>/dev/null; then
    ohai "Installing Neovim"
    if DEBIAN; then
        NEOVIM_VERSION=$(curl -s "https://api.github.com/repos/neovim/neovim/releases/latest" \
            | grep -Po '"tag_name": *"v\K[^"]*')
        curl -Lo "$WORK_DIR/neovim.tar.gz" \
            "https://github.com/neovim/neovim/releases/download/v${NEOVIM_VERSION}/nvim-linux-x86_64.tar.gz"
        tar xf "$WORK_DIR/neovim.tar.gz" -C "$WORK_DIR"
        execute_sudo cp -r "$WORK_DIR/nvim-linux-x86_64/." /usr/local
    elif ARCHLINUX; then $INSTALL neovim
    elif FEDORA;    then $INSTALL neovim
    elif MACOS;     then $INSTALL neovim
    fi
fi

# ── termdown / countdown ───────────────────────────────────────────────────────
if ! command -v termdown &>/dev/null && ! command -v countdown &>/dev/null; then
    ohai "Installing termdown"
    if DEBIAN; then
        /usr/bin/python3 -m pip install --break-system-packages termdown
    elif ARCHLINUX || FEDORA; then
        /usr/bin/python3 -m pip install --user termdown
    elif MACOS; then
        $INSTALL countdown
    fi
fi

# ── Typst ──────────────────────────────────────────────────────────────────────
if [[ "$INSTALL_TYPST" == true ]]; then
    if ! command -v typst &>/dev/null; then
        if $RUST_INSTALLED; then
            ohai "Installing Typst"
            cargo install --locked typst-cli
            [[ -e "/usr/local/bin/typst" || -L "/usr/local/bin/typst" ]] && \
                execute_sudo rm -f /usr/local/bin/typst
            execute_sudo ln -s "$HOME/.cargo/bin/typst" /usr/local/bin/typst
        else
            warn "Typst requires Rust; skipping."
        fi
    fi
fi

# ── Tectonic (LaTeX engine; default LaTeX Workshop recipe) ─────────────────────
if [[ "$INSTALL_TECTONIC" == true ]] && ! command -v tectonic &>/dev/null; then
    ohai "Installing Tectonic"
    # Packaged on Homebrew, Arch and Fedora; Debian/Ubuntu have no package.
    if MACOS || ARCHLINUX || FEDORA; then
        $INSTALL tectonic || warn "Package install failed; trying the official binary."
    fi
    if ! command -v tectonic &>/dev/null; then
        # Official installer: drops a prebuilt binary into the current directory.
        mkdir -p "$HOME/.local/bin"
        if (cd "$HOME/.local/bin" && \
                curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh); then
            info "Tectonic installed to ~/.local/bin/tectonic"
        else
            warn "Tectonic install failed; LaTeX Workshop's tectonic recipe will not work."
        fi
    fi
fi

# ── oh-my-zsh + plugins ────────────────────────────────────────────────────────
ohai "Installing oh-my-zsh and plugins"
if [[ ! -d "$HOME/.oh-my-zsh" ]]; then
    sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)" \
        "" --unattended
fi

_OMZ_CUSTOM="${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}"

[[ -d "$_OMZ_CUSTOM/themes/powerlevel10k" ]] || \
    git clone --depth=1 https://github.com/romkatv/powerlevel10k.git \
        "$_OMZ_CUSTOM/themes/powerlevel10k" || warn "powerlevel10k clone failed."

[[ -d "$_OMZ_CUSTOM/plugins/zsh-autosuggestions" ]] || \
    git clone https://github.com/zsh-users/zsh-autosuggestions \
        "$_OMZ_CUSTOM/plugins/zsh-autosuggestions" || warn "zsh-autosuggestions clone failed."

[[ -d "$_OMZ_CUSTOM/plugins/zsh-syntax-highlighting" ]] || \
    git clone https://github.com/zsh-users/zsh-syntax-highlighting.git \
        "$_OMZ_CUSTOM/plugins/zsh-syntax-highlighting" || warn "zsh-syntax-highlighting clone failed."

[[ -d "$_OMZ_CUSTOM/plugins/fzf-tab" ]] || \
    git clone https://github.com/Aloxaf/fzf-tab.git \
        "$_OMZ_CUSTOM/plugins/fzf-tab" || warn "fzf-tab clone failed."

# ── tmux plugins ───────────────────────────────────────────────────────────────
ohai "Installing tmux plugins"
if [[ ! -d "$HOME/.config/tmux/plugins/catppuccin/tmux" ]]; then
    CATPPUCCIN_VERSION=$(curl -s "https://api.github.com/repos/catppuccin/tmux/releases/latest" \
        | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
    mkdir -p "$HOME/.config/tmux/plugins/catppuccin"
    git clone -b "v${CATPPUCCIN_VERSION}" https://github.com/catppuccin/tmux.git \
        "$HOME/.config/tmux/plugins/catppuccin/tmux" || warn "catppuccin/tmux clone failed."
fi

if [[ ! -d "$HOME/.tmux/plugins/tmuxifier" ]]; then
    mkdir -p "$HOME/.tmux/plugins"
    git clone https://github.com/jimeh/tmuxifier.git \
        "$HOME/.tmux/plugins/tmuxifier" || warn "tmuxifier clone failed."
fi

if [[ ! -d "$HOME/.tmux/plugins/tpm" ]]; then
    mkdir -p "$HOME/.tmux/plugins"
    git clone https://github.com/tmux-plugins/tpm.git \
        "$HOME/.tmux/plugins/tpm" || warn "tpm clone failed."
fi

# ── zplug ──────────────────────────────────────────────────────────────────────
if [[ ! -d "$HOME/.zplug" ]]; then
    ohai "Installing zplug"
    git clone https://github.com/zplug/zplug "$HOME/.zplug" || warn "zplug clone failed."
fi

# ── Dotfiles ───────────────────────────────────────────────────────────────────
ohai "Installing dotfiles"
cd "$WORK_DIR"
# /releases/latest never returns pre-releases; use the releases list and
# pick the first entry (most recent, including pre-releases) when the
# UBUNTU_SETUP_PRERELEASE env var is set, otherwise use /releases/latest.
if [[ "${UBUNTU_SETUP_PRERELEASE:-}" == "1" ]]; then
    UBUNTU_SETUP_VERSION=$(curl -s "https://api.github.com/repos/sunipkm/ubuntu-setup/releases" \
        | grep tag_name | head -1 | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+(-pre[0-9]+)?).*/\1/p')
else
    UBUNTU_SETUP_VERSION=$(curl -s "https://api.github.com/repos/sunipkm/ubuntu-setup/releases/latest" \
        | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
fi
if [[ -n "$UBUNTU_SETUP_VERSION" ]]; then
    curl -Lo dotfiles_installer.sh \
        "https://github.com/sunipkm/ubuntu-setup/releases/download/v${UBUNTU_SETUP_VERSION}/dotfiles_installer.sh"
    DOTFILES_VERSION=$(grep -m1 '^DOTFILES_VERSION=' dotfiles_installer.sh | cut -d'"' -f2)
    ohai "Installing dotfiles ${DOTFILES_VERSION:-v${UBUNTU_SETUP_VERSION}}"
    bash dotfiles_installer.sh || warn "dotfiles_installer.sh failed."
else
    warn "Could not determine ubuntu-setup release version; skipping dotfiles."
fi

# ── Install setup-backup and setup-restore ─────────────────────────────────────
# backup.py reads the repository's dotfiles/ tree and requirements.txt, so the
# commands link into a checkout rather than into single downloaded files.
ohai "Installing setup-backup and setup-restore"
UBUNTU_SETUP_HOME="$HOME/.local/share/ubuntu-setup"
if [[ -d "$UBUNTU_SETUP_HOME/.git" ]]; then
    git -C "$UBUNTU_SETUP_HOME" pull --ff-only --quiet || warn "Could not update $UBUNTU_SETUP_HOME."
else
    git clone --depth 1 --quiet https://github.com/sunipkm/ubuntu-setup.git "$UBUNTU_SETUP_HOME" \
        || warn "Could not clone ubuntu-setup into $UBUNTU_SETUP_HOME."
fi
if [[ -f "$UBUNTU_SETUP_HOME/backup.py" && -f "$UBUNTU_SETUP_HOME/restore.sh" ]]; then
    mkdir -p "$HOME/.local/bin"
    ln -sf "$UBUNTU_SETUP_HOME/backup.py"  "$HOME/.local/bin/setup-backup"
    ln -sf "$UBUNTU_SETUP_HOME/restore.sh" "$HOME/.local/bin/setup-restore"
    rm -f "$HOME/.local/bin/setup-snapshot"   # Replaced by setup-backup
    info "setup-backup and setup-restore installed to ~/.local/bin"
else
    warn "setup-backup and setup-restore are not available."
fi

# ── Platform-specific .zshrc patches ──────────────────────────────────────────
ohai "Patching .zshrc for platform"
if DEBIAN || ARCHLINUX || FEDORA; then
    sed -i '/#LD_LIBRARY_PATH/c\export LD_LIBRARY_PATH=/usr/local/lib:/usr/lib:$LD_LIBRARY_PATH' \
        "$HOME/.zshrc" 2>/dev/null || true
    if ARCHLINUX; then
        mkdir -p "$HOME/.config/Code - OSS/User"
        [[ -f "$HOME/.config/Code/User/settings.json" ]] && \
            cp "$HOME/.config/Code/User/settings.json" \
               "$HOME/.config/Code - OSS/User/settings.json"
    fi
elif MACOS; then
    mkdir -p "$HOME/Library/Application Support/Code/User"
    [[ -f "$HOME/.config/Code/User/settings.json" ]] && \
        cp "$HOME/.config/Code/User/settings.json" \
           "$HOME/Library/Application Support/Code/User/"
    sed -i '' "s/#LD_LIBRARY_PATH/export DYLD_LIBRARY_PATH=\/usr\/local\/lib:\/usr\/lib:\$DYLD_LIBRARY_PATH/g" \
        "$HOME/.zshrc" 2>/dev/null || true
    sed -i '' "s/termdown/countdown/g" "$HOME/.zshrc" 2>/dev/null || true
    if [[ "$ARCH" == "arm64" ]]; then
        sed -i '' 's/#HOMEBREW_IMPORT/eval "$(\/opt\/homebrew\/bin\/brew shellenv)"/g' \
            "$HOME/.zshrc" 2>/dev/null || true
    else
        sed -i '' 's/#HOMEBREW_IMPORT/eval "$(\/usr\/local\/bin\/brew shellenv)"/g' \
            "$HOME/.zshrc" 2>/dev/null || true
    fi
    sed -i '' 's/#HOMEBREW_COMPLETIONS/fpath=($fpath "$HOMEBREW_PREFIX\/share\/zsh\/site-functions")/g' \
        "$HOME/.zshrc" 2>/dev/null || true
    # nano does not expand environment variables in `include`, so write the
    # resolved path (share/nano is stable across nano versions, unlike Cellar).
    # Replace any earlier include of Homebrew's syntax files instead of appending.
    _NANO_INC="include \"$(brew --prefix)/share/nano/*.nanorc\""
    touch "$HOME/.nanorc"
    sed -i '' '/^include .*share\/nano\/\*\.nanorc/d' "$HOME/.nanorc"
    echo "$_NANO_INC" >> "$HOME/.nanorc"
    unset _NANO_INC
fi

# NVM init block
if ! grep -q "### NVM INIT ###" "$HOME/.zshrc" 2>/dev/null; then
    cat >> "$HOME/.zshrc" <<'EOF'
### NVM INIT ###
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
[ -s "$NVM_DIR/bash_completion" ] && . "$NVM_DIR/bash_completion"
### END NVM INIT ###
EOF
fi

# ── Python ─────────────────────────────────────────────────────────────────────
ohai "Installing Python"
if [[ "$USE_UV" == true ]]; then
    if ! command -v uv &>/dev/null; then
        info "Installing uv..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
    fi
    if ! UV_PYTHON=$(UV_PYTHON_INSTALL_DIR="$HOME/.local/uvpython" uv python find 3.13 2>/dev/null); then
        uv python install 3.13 --install-dir "$HOME/.local/uvpython" --default
        UV_PYTHON=$(UV_PYTHON_INSTALL_DIR="$HOME/.local/uvpython" uv python find 3.13)
    fi
    UV_VENV="$HOME/.uvpython3"
    # Recreate the venv if it is missing or broken (e.g. an interrupted run)
    if ! "$UV_VENV/bin/python" -c 'import sys' &>/dev/null; then
        rm -rf "$UV_VENV"
        uv venv "$UV_VENV" --python "$UV_PYTHON"
    fi
    export PATH="$UV_VENV/bin:$PATH"
    PIP_INSTALL="uv pip install --python $UV_VENV"
else
    # -u lets the installer repair a partial install from an interrupted run
    if ! "$HOME/.miniconda3/bin/python" -c 'import sys' &>/dev/null; then
        if DEBIAN || ARCHLINUX || FEDORA; then MINICONDA_INSTALLER="Miniconda3-latest-Linux-${ARCH}.sh"
        elif MACOS;                         then MINICONDA_INSTALLER="Miniconda3-latest-MacOSX-${ARCH}.sh"
        fi
        curl -fLo "$WORK_DIR/$MINICONDA_INSTALLER" \
            "https://repo.anaconda.com/miniconda/$MINICONDA_INSTALLER" \
            || abort "Failed to download $MINICONDA_INSTALLER"
        chmod +x "$WORK_DIR/$MINICONDA_INSTALLER"
        "$WORK_DIR/$MINICONDA_INSTALLER" -b -u -p "$HOME/.miniconda3"
        # shellcheck source=/dev/null
        source "$HOME/.miniconda3/bin/activate"
        conda config --set changeps1 false
    else
        # shellcheck source=/dev/null
        source "$HOME/.miniconda3/bin/activate"
    fi
    PIP_INSTALL="pip install"
fi

# ── Python env startup in ~/.zshrc ────────────────────────────────────────────
# Ensures ~/.zshrc activates the chosen Python backend (uv venv or Miniconda)
# through a single managed block, replacing older/legacy copies of it, and
# verifies that zsh actually resolves `python` to that environment.
# Usage: ensure_python_startup true|false   (true = uv, false = Miniconda)
ensure_python_startup() {
    local use_uv="$1" zshrc="$HOME/.zshrc" env_dir backend
    if [[ "$use_uv" == true ]]; then
        env_dir="$HOME/.uvpython3"; backend=uv
    else
        env_dir="$HOME/.miniconda3"; backend=miniconda
    fi
    ohai "Checking Python ($backend) startup in .zshrc"

    if ! "$env_dir/bin/python" -c 'import sys' &>/dev/null; then
        warn "$env_dir/bin/python does not run; the $backend install looks incomplete. Re-run the installer."
    fi
    if [[ ! -f "$zshrc" ]]; then
        warn "$zshrc not found (dotfiles install failed?); creating one with only the Python block."
        touch "$zshrc"
    fi

    local block tmp
    tmp=$(mktemp)
    block=$(cat <<EOF
### PYTHON ENV ### (managed by ubuntu-setup: $backend)
# Activate Python environment: prefer .venv in current dir, then repo root, then the default env
if [[ -f "\$PWD/.venv/bin/activate" ]]; then
    source "\$PWD/.venv/bin/activate"
else
    _git_top=\$(git rev-parse --show-superproject-working-tree --show-toplevel 2>/dev/null | head -1)
    if [[ -n "\$_git_top" && -f "\$_git_top/.venv/bin/activate" ]]; then
        source "\$_git_top/.venv/bin/activate"
    elif [[ -f "$env_dir/bin/activate" ]]; then
        source "$env_dir/bin/activate"
    fi
    unset _git_top
fi
### END PYTHON ENV ###
EOF
)
    # Drop any existing managed block, the legacy unmarked block (from the
    # "# Activate Python environment" comment to the first column-0 "fi"),
    # and - for uv - a `conda init` block, which would activate conda on top.
    # The new block goes where the first removed block was, else at the end.
    BLOCK="$block" awk -v strip_conda="$use_uv" '
        function emit() { if (!done) { print ENVIRON["BLOCK"]; done = 1 } }
        skip == "managed" { if ($0 ~ /^### END PYTHON ENV ###/) skip = ""; next }
        skip == "legacy"  { if ($0 ~ /^fi[[:space:]]*$/) skip = ""; next }
        skip == "conda"   { if ($0 ~ /^# <<< conda initialize <<</) skip = ""; next }
        /^### PYTHON ENV ###/                { emit(); skip = "managed"; next }
        /^# Activate Python environment/     { emit(); skip = "legacy";  next }
        strip_conda == "true" && /^# >>> conda initialize >>>/ { skip = "conda"; next }
        { print }
        END { if (!done) { print ""; print ENVIRON["BLOCK"] } }
    ' "$zshrc" >"$tmp"

    if [[ -n "$(tail -c1 "$tmp")" ]]; then echo >>"$tmp"; fi
    if ! cmp -s "$tmp" "$zshrc"; then
        cp "$zshrc" "$zshrc.pre-python-env"
        cat "$tmp" >"$zshrc"   # keep inode/symlink of an existing .zshrc
        info "Updated Python ($backend) block in $zshrc (backup: $zshrc.pre-python-env)."
    else
        info "Python ($backend) block in $zshrc is up to date."
    fi
    rm -f "$tmp"

    # Verify: run just the managed block in a clean zsh from $HOME.
    if command -v zsh &>/dev/null; then
        local resolved
        resolved=$(CDPATH= cd "$HOME" && zsh -f -c "$block"$'\n''command -v python' 2>/dev/null)
        if [[ "$resolved" == "$env_dir/"* ]]; then
            info "zsh resolves python to $resolved"
        else
            warn "zsh resolves python to '${resolved:-nothing}', expected $env_dir/bin/python."
        fi
    fi
}

ensure_python_startup "$USE_UV"

# ── VS Code machine-specific paths ────────────────────────────────────────────
# Some settings need absolute paths that differ per machine, so they are
# written here rather than shipped in settings.json:
#   python.defaultInterpreterPath - the Python backend actually installed
#                                   (VS Code does not expand "~" here)
#   todo-tree.ripgrep.ripgrep     - Todo Tree can no longer find the ripgrep
#                                   VS Code used to bundle; use the system one
# vscode_set KEY VALUE FILE : replace KEY's string value, or add it at the top.
vscode_set() {
    local key="$1" val="$2" file="$3" key_re
    key_re=$(printf '%s' "$key" | sed 's/\./\\./g')
    if grep -q "\"$key\"" "$file"; then
        sed -i.bak -E "s|(\"$key_re\"[[:space:]]*:[[:space:]]*)\"[^\"]*\"|\1\"$val\"|" "$file"
    else
        local tmp; tmp=$(mktemp)
        awk -v line="    \"$key\": \"$val\"," \
            '{ print } !done && /^[[:space:]]*\{/ { print line; done = 1 }' \
            "$file" >"$tmp" && cat "$tmp" >"$file"
        rm -f "$tmp"
    fi
    rm -f "$file.bak"
}
if [[ "$USE_UV" == true ]]; then VSCODE_PY="$HOME/.uvpython3/bin/python"
else                             VSCODE_PY="$HOME/.miniconda3/bin/python"; fi
VSCODE_RG="$(command -v rg || true)"
for _vsc in "$HOME/.config/Code/User/settings.json" \
            "$HOME/.config/Code - OSS/User/settings.json" \
            "$HOME/Library/Application Support/Code/User/settings.json"; do
    [[ -f "$_vsc" ]] || continue
    vscode_set python.defaultInterpreterPath "$VSCODE_PY" "$_vsc"
    [[ -n "$VSCODE_RG" ]] && vscode_set todo-tree.ripgrep.ripgrep "$VSCODE_RG" "$_vsc"
    info "VS Code paths set in $_vsc (python: $VSCODE_PY, rg: ${VSCODE_RG:-not found})"
done
unset _vsc

ohai "Installing Python packages"
$PIP_INSTALL numpy matplotlib xarray dask netcdf4 astropy scipy \
             scikit-image natsort fortls ipykernel jupyter ruff ty json5 pyyaml
$PIP_INSTALL "skmpython@git+https://github.com/sunipkm/skmpython"

# -- VS Code -------------------------------------------------------------------
# VS Code verifies extension signatures with vsce-sign, whose .NET runtime loads
# libssl.so.3 and aborts without it. Ubuntu 26.10 installs only OpenSSL 4, so
# every extension install fails there with "UnknownError". The OpenSSL 3 library
# is still packaged, and installs beside OpenSSL 4.
ensure_vscode_libssl() {
    command -v apt-get &>/dev/null || return 0
    PATH="$PATH:/usr/sbin:/sbin" ldconfig -p 2>/dev/null \
        | grep -F 'libssl.so.3 ' >/dev/null && return 0
    info "Installing OpenSSL 3, which VS Code needs to verify extensions..."
    # Subshell: execute_sudo exits on failure, which must not end this script.
    ( execute_sudo apt-get update -y; execute_sudo apt-get install -y libssl3t64 ) \
        || warn "Could not install libssl3t64; VS Code extensions may fail to install."
}

EXTENSIONS_URL="https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/extensions.txt"

if [[ "$INSTALL_VSCODE" == true ]]; then
    if ! command -v code &>/dev/null; then
        ohai "Installing VS Code"
        if DEBIAN; then
            execute_sudo apt-get install -y wget gpg
            wget -qO- https://packages.microsoft.com/keys/microsoft.asc \
                | gpg --dearmor > "$WORK_DIR/packages.microsoft.gpg"
            execute_sudo install -D -o root -g root -m 644 \
                "$WORK_DIR/packages.microsoft.gpg" /etc/apt/keyrings/packages.microsoft.gpg
            execute_sudo sh -c \
                'echo "deb [arch=amd64,arm64,armhf signed-by=/etc/apt/keyrings/packages.microsoft.gpg] https://packages.microsoft.com/repos/code stable main" > /etc/apt/sources.list.d/vscode.list'
            execute_sudo apt-get install -y apt-transport-https
            execute_sudo apt-get update
            execute_sudo apt-get install -y code
            execute_sudo apt-get -f install -y
        elif ARCHLINUX; then $INSTALL code
        elif FEDORA; then
            execute_sudo rpm --import https://packages.microsoft.com/keys/microsoft.asc
            printf '[code]\nname=Visual Studio Code\nbaseurl=https://packages.microsoft.com/yumrepos/vscode\nenabled=1\nautorefresh=1\ntype=rpm-md\ngpgcheck=1\ngpgkey=https://packages.microsoft.com/keys/microsoft.asc\n' \
                | execute_sudo tee /etc/yum.repos.d/vscode.repo >/dev/null
            execute_sudo dnf check-update >/dev/null || true
            $INSTALL code || warn "VS Code install failed on Fedora."
        elif MACOS; then
            brew install --cask visual-studio-code
            ln -sf "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code" \
                "$HOME/.local/bin/code"
        fi
    fi
    ensure_vscode_libssl
    # restore.sh saves the backed-up extension list here when VS Code was not
    # yet installed; it installs the list itself when VS Code was present.
    _RESTORED_EXT="$HOME/.local/share/ubuntu-setup/restored-extensions.txt"
    if [[ "${UBUNTU_SETUP_RESTORED:-false}" == true && ! -f "$_RESTORED_EXT" ]]; then
        info "Skipping extension install — already restored by restore.sh."
    else
        ohai "Installing VS Code extensions..."
        # Prefer the restored list, then the list next to this script (local
        # clone, so unpushed edits apply), then the list in the repository.
        if [[ -f "$_RESTORED_EXT" ]]; then
            _EXT_LIST=$(grep -v '^\s*$' "$_RESTORED_EXT")
            rm -f "$_RESTORED_EXT"
        elif [[ -f "$SCRIPT_DIR/extensions.txt" ]]; then
            _EXT_LIST=$(grep -v '^\s*$' "$SCRIPT_DIR/extensions.txt")
        else
            _EXT_LIST=$(curl -fsSL "$EXTENSIONS_URL" | grep -v '^\s*$')
        fi
        _EXT_TOTAL=$(echo "$_EXT_LIST" | wc -l | tr -d ' ')
        _EXT_IDX=0
        _EXT_FAILED=0
        while IFS= read -r ext; do
            [[ -z "$ext" ]] && continue
            (( _EXT_IDX++ ))
            # Print a progress line: [idx/total] extension-id
            printf "\r\033[K  [%d/%d] %s" "$_EXT_IDX" "$_EXT_TOTAL" "$ext"
            if ! code --install-extension "$ext" >"$WORK_DIR/ext.log" 2>&1 </dev/null; then
                (( _EXT_FAILED++ ))
                printf "\n"; warn "Failed to install extension: $ext"
                grep -vi 'deprecat' "$WORK_DIR/ext.log" | tail -n 3 | sed 's/^/      /' >&2
            fi
        done <<< "$_EXT_LIST"
        printf "\r\033[K  Done: %d extension(s) processed, %d failed.\n" "$_EXT_IDX" "$_EXT_FAILED"
    fi
fi

# ── Node.js ────────────────────────────────────────────────────────────────────
if [[ "$INSTALL_NODEJS" == true ]]; then
    export NVM_DIR="$HOME/.nvm"
    mkdir -p "$NVM_DIR"
    if [[ ! -s "$NVM_DIR/nvm.sh" ]]; then
        ohai "Installing nvm + Node.js LTS"
        NVM_VERSION=$(curl -s "https://api.github.com/repos/nvm-sh/nvm/releases/latest" \
            | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
        curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/v${NVM_VERSION}/install.sh" | bash
    fi
    # shellcheck source=/dev/null
    [[ -s "$NVM_DIR/nvm.sh" ]] && source "$NVM_DIR/nvm.sh"
    if command -v nvm &>/dev/null; then
        nvm install --lts
        nvm alias default 'lts/*'
    else
        warn "nvm unavailable after install; skipping Node.js LTS."
    fi
fi

export NVM_DIR="$HOME/.nvm"
[[ -s "$NVM_DIR/nvm.sh" ]] && source "$NVM_DIR/nvm.sh"

if command -v node &>/dev/null && command -v npm &>/dev/null; then
    if ! command -v yarn &>/dev/null; then
        ohai "Installing Yarn"
        npm install --global yarn || warn "Yarn install failed."
    fi
fi

# ── Microsoft fonts ────────────────────────────────────────────────────────────
if DEBIAN; then
    ohai "Installing Microsoft core fonts"
    execute_sudo apt-get install -y ttf-mscorefonts-installer
elif ARCHLINUX; then
    if ! command -v yay &>/dev/null && [[ "${EUID:-${UID}}" != "0" ]]; then
        ohai "Building yay (AUR helper)"
        YAY_BUILD_DIR="$WORK_DIR/yay-build"
        git clone https://aur.archlinux.org/yay-bin.git "$YAY_BUILD_DIR" || \
            git clone https://aur.archlinux.org/yay.git  "$YAY_BUILD_DIR"
        (cd "$YAY_BUILD_DIR" && makepkg -si --noconfirm) || warn "yay build failed."
    fi
    if command -v yay &>/dev/null; then
        yay -S --noconfirm --needed \
            ttf-ms-fonts ttf-vista-fonts ttf-office-2007-fonts \
            ttf-win7-fonts ttf-ms-win8 ttf-ms-win10 ttf-ms-win11 || \
            warn "One or more Microsoft font packages failed."
    fi
elif FEDORA; then
    warn "Microsoft core fonts not available by default on Fedora; skipping."
fi

# ── Ubuntu Dock defaults (Ubuntu desktop only) ─────────────────────────────────
# System-wide dconf defaults: they apply to every user, including users created
# later, need no running desktop session, and remain overridable per user.
# Ubuntu ships no /etc/dconf/profile/user, so users read only their own
# database until the profile below adds the "local" system database.
# Monitor-specific keys (preferred-monitor*) are deliberately not set.
_OS_ID=$( . /etc/os-release 2>/dev/null; echo "${ID:-}" )
if [[ "$_OS_ID" == ubuntu ]] && ! WSL && command -v gnome-shell &>/dev/null \
        && command -v dconf &>/dev/null; then
    ohai "Setting Ubuntu Dock defaults"
    execute_sudo mkdir -p /etc/dconf/profile /etc/dconf/db/local.d
    if [[ ! -f /etc/dconf/profile/user ]]; then
        printf 'user-db:user\nsystem-db:local\n' | execute_sudo tee /etc/dconf/profile/user >/dev/null
    elif ! grep -qx 'system-db:local' /etc/dconf/profile/user; then
        echo 'system-db:local' | execute_sudo tee -a /etc/dconf/profile/user >/dev/null
    fi
    execute_sudo tee /etc/dconf/db/local.d/10-ubuntu-setup-dock >/dev/null <<'DOCK'
# Ubuntu Dock (Dash to Dock) defaults, written by ubuntu-setup install.sh.
[org/gnome/shell/extensions/dash-to-dock]
dock-position='LEFT'
dock-fixed=false
extend-height=false
height-fraction=0.9
dash-max-icon-size=64
background-opacity=0.8
multi-monitor=true
DOCK
    execute_sudo dconf update && info "Dock defaults applied (log out and back in if the dock does not update)."
fi
unset _OS_ID

# ── Cleanup ────────────────────────────────────────────────────────────────────
ohai "Cleaning up"
if DEBIAN; then
    execute_sudo apt-get autoremove -y >/dev/null
elif ARCHLINUX; then
    execute_sudo pacman -Sc --noconfirm >/dev/null
elif FEDORA; then
    execute_sudo dnf autoremove -y >/dev/null
    execute_sudo dnf clean all    >/dev/null
elif MACOS; then
    brew cleanup --prune all &>/dev/null
fi

ohai "Installation complete!"
printf "\nRestart your shell or run:  exec zsh\n\n"

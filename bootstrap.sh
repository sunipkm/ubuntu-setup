#!/bin/bash
set -u

abort() {
    printf "%s\n" "$@" >&2
    exit 1
}

# Fail fast with a concise message when not using bash
# Single brackets are needed here for POSIX compatibility
# shellcheck disable=SC2292
if [ -z "${BASH_VERSION:-}" ]; then
    abort "Bash is required to interpret this script."
fi

# string formatters
if [[ -t 1 ]]; then
    tty_escape() { printf "\033[%sm" "$1"; }
else
    tty_escape() { :; }
fi
tty_mkbold() { tty_escape "1;$1"; }
tty_underline="$(tty_escape "4;39")"
tty_blue="$(tty_mkbold 34)"
tty_red="$(tty_mkbold 31)"
tty_bold="$(tty_mkbold 39)"
tty_reset="$(tty_escape 0)"

shell_join() {
    local arg
    printf "%s" "$1"
    shift
    for arg in "$@"; do
        printf " "
        printf "%s" "${arg// /\ }"
    done
}

chomp() {
    printf "%s" "${1/"$'\n'"/}"
}

ohai() {
    printf "${tty_blue}==>${tty_bold} %s${tty_reset}\n" "$(shell_join "$@")"
}

info() {
    printf "${tty_blue}INFO${tty_reset}: %s\n" "$(chomp "$1")" >&2
}

warn() {
    printf "[${tty_red}WARN${tty_reset}] %s\n" "$(chomp "$1")" >&2
}

unset HAVE_SUDO_ACCESS # unset this from the environment

have_sudo_access() {
    if [[ ! -x "/usr/bin/sudo" ]]; then
        return 1
    fi
    
    local -a SUDO=("/usr/bin/sudo")
    if [[ -n "${SUDO_ASKPASS-}" ]]; then
        SUDO+=("-A")
    fi
    
    if [[ -z "${HAVE_SUDO_ACCESS-}" ]]; then
        "${SUDO[@]}" -v && "${SUDO[@]}" -l mkdir &>/dev/null
        HAVE_SUDO_ACCESS="$?"
    fi
    
    if [[ "${HAVE_SUDO_ACCESS}" -ne 0 ]]; then
        abort "Need sudo access on (e.g. the user ${USER} needs to be an Administrator)!"
    fi
    
    return "${HAVE_SUDO_ACCESS}"
}

execute() {
    if ! "$@"; then
        abort "$(printf "Failed during: %s" "$(shell_join "$@")")"
    fi
}

execute_sudo() {
    local -a args=("$@")
    echo "Executing: ${args[*]}"
    if [[ "${EUID:-${UID}}" != "0" ]] && have_sudo_access; then
        if [[ -n "${SUDO_ASKPASS-}" ]]; then
            args=("-A" "${args[@]}")
        fi
        echo "Running with sudo: ${args[*]}"
        ohai "/usr/bin/sudo" "${args[@]}"
        execute "/usr/bin/sudo" "${args[@]}"
    else
        echo "Running as root, no need for sudo."
        # ohai "${args[@]}"
        # execute "${args[@]}"
    fi
}

confirm() {
    # call with a prompt string or use a default
    read -r -p "${tty_bold}${1:-Are you sure}?${tty_reset} [y/N] " response
    case "$response" in
        [yY][eE][sS] | [yY])
            true
        ;;
        *)
            false
        ;;
    esac
}

# the temp directory used, within $DIR
# omit the -p parameter to create a temporal directory in the default location
WORK_DIR=$(mktemp -d)

# check if tmp dir was created
if [[ ! "$WORK_DIR" || ! -d "$WORK_DIR" ]]; then
    echo "Could not create temp dir"
    exit 1
fi

# deletes the temp directory
function cleanup {
    cd "$HOME" || exit 1
    echo "Cleaning up temporary files..."
    rm -rf "$WORK_DIR"
}

# register the cleanup function to be called on the EXIT signal
trap cleanup EXIT

cd $WORK_DIR

SPWD=$(pwd)
USER=$(whoami)

IS_MACOS=false
IS_DEBIAN=false
IS_ARCHLINUX=false
IS_FEDORA=false
IS_INTERACTIVE=false
IS_WSL=false

if [[ "$(< /proc/version)" == *@(Microsoft|WSL)* ]]; then
    IS_WSL=true
else
    IS_WSL=false
fi

function MACOS() {
    if [[ "$IS_MACOS" == true ]]; then
        return 0
    else
        return 1
    fi
}

function DEBIAN() {
    if [[ "$IS_DEBIAN" == true ]]; then
        return 0
    else
        return 1
    fi
}

function ARCHLINUX() {
    if [[ "$IS_ARCHLINUX" == true ]]; then
        return 0
    else
        return 1
    fi
}

function FEDORA() {
    if [[ "$IS_FEDORA" == true ]]; then
        return 0
    else
        return 1
    fi
}

function WSL() {
    if [[ "$IS_WSL" == true ]]; then
        return 0
    else
        return 1
    fi
}

function INTERACTIVE() {
    if [[ "$IS_INTERACTIVE" == true ]]; then
        return 0
    else
        return 1
    fi
}

PLATFORM=$(uname -s)
ARCH=$(uname -m)
if [[ "$PLATFORM" == "Linux" ]]; then
    echo "Detected Linux platform"
    if [[ -f /etc/debian_version ]]; then
        echo "Detected Debian-based system"
        alias update-my-alternatives='update-alternatives --altdir ~/.local/etc/alternatives --admindir ~/.local/var/lib/alternatives'
        mkdir -p ~/.local/var/lib/alternatives ~/.local/etc/alternatives
        IS_DEBIAN=true
        UPDATE="execute_sudo apt-get update -y"
        UPGRADE="execute_sudo apt-get upgrade -y"
        INSTALL="execute_sudo apt-get install -y"
        $UPDATE
        $UPGRADE
        $INSTALL git git-lfs gnupg pinentry-curses -y &>/dev/null
        ADMIN=root
    elif [[ -f /etc/arch-release ]]; then
        echo "Detected Arch Linux system"
        IS_ARCHLINUX=true
        UPDATE="execute_sudo pacman -Sy --noconfirm"
        UPGRADE="execute_sudo pacman -Syu --noconfirm"
        INSTALL="execute_sudo pacman -S --noconfirm --needed"
        $UPDATE
        $UPGRADE
        $INSTALL git git-lfs gnupg pinentry >/dev/null
        ADMIN=root
    elif [[ -f /etc/fedora-release ]]; then
        echo "Detected Fedora system"
        IS_FEDORA=true
        UPDATE="execute_sudo dnf makecache -y"
        UPGRADE="execute_sudo dnf upgrade -y"
        INSTALL="execute_sudo dnf install -y"
        $UPDATE
        $UPGRADE
        $INSTALL git git-lfs gnupg2 pinentry >/dev/null
        ADMIN=root
    else
        abort "This script is intended for Debian-based, Arch Linux, or Fedora systems only."
    fi
elif [[ "$PLATFORM" == "Darwin" ]]; then
    echo "Detected macOS platform"
    IS_MACOS=true
    # Install xcode-select command line tools if not already installed
    if ! xcode-select -p &>/dev/null; then
        echo "Installing Xcode command line tools..."
        xcode-select --install
        # Wait for the installation to complete
        until $(xcode-select --print-path &>/dev/null); do
            sleep 5
        done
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
    sudo -v
    # Install Homebrew if not already installed
    if ! command -v brew &>/dev/null; then
        echo "Installing Homebrew..."
        curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh --output install.sh
        source ./install.sh
    fi
    UPDATE="brew update"
    UPGRADE="brew upgrade"
    INSTALL="brew install"
    ADMIN=admin
    # Make brew available now: gnupg + pinentry-mac are needed for the GPG import below
    if [[ "$ARCH" == "arm64" ]]; then
        eval "$(/opt/homebrew/bin/brew shellenv)"
    else
        eval "$(/usr/local/bin/brew shellenv)"
    fi
    $INSTALL gnupg pinentry-mac >/dev/null
else
    abort "This script is intended for Debian Linux, Arch Linux, Fedora, and macOS platforms only."
fi

echo ""
echo ""

# Point gpg-agent at a pinentry so the passphrase prompt can actually be shown
mkdir -p "$HOME/.gnupg" && chmod 700 "$HOME/.gnupg"
if MACOS; then
    PINENTRY_BIN="$(brew --prefix)/bin/pinentry-mac"
else
    PINENTRY_BIN="$(command -v pinentry-curses || command -v pinentry || true)"
fi
if [[ -x "$PINENTRY_BIN" ]]; then
    GPG_AGENT_CONF="$HOME/.gnupg/gpg-agent.conf"
    touch "$GPG_AGENT_CONF"
    if grep -q '^pinentry-program' "$GPG_AGENT_CONF"; then
        sed -i.bak "s|^pinentry-program.*|pinentry-program $PINENTRY_BIN|" "$GPG_AGENT_CONF" && rm -f "$GPG_AGENT_CONF.bak"
    else
        echo "pinentry-program $PINENTRY_BIN" >>"$GPG_AGENT_CONF"
    fi
    gpgconf --kill gpg-agent &>/dev/null || true
    info "gpg-agent configured to use $PINENTRY_BIN"
else
    warn "No pinentry program found; GPG passphrase prompts may fail."
fi

# Optionally import a GnuPG identity, then use it to pre-fill git config
GPG_IMPORTED=false
GPG_NAME=""
GPG_EMAIL=""
GPG_FINGERPRINT=""
ohai "GnuPG identity"
if confirm "Import a GnuPG identity"; then
    read -e -p "${tty_bold}Path to exported GPG key file: ${tty_reset}" GPG_KEY_FILE
    GPG_KEY_FILE="${GPG_KEY_FILE/#\~/$HOME}"
    if [[ -f "$GPG_KEY_FILE" ]]; then
        if gpg --import "$GPG_KEY_FILE"; then
            GPG_FINGERPRINT=$(gpg --list-secret-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')
            if [[ -n "$GPG_FINGERPRINT" ]]; then
                GPG_UID=$(gpg --list-secret-keys --with-colons "$GPG_FINGERPRINT" | awk -F: '/^uid/{print $10; exit}')
                GPG_NAME=$(echo "$GPG_UID" | sed 's/ <.*//')
                GPG_EMAIL=$(echo "$GPG_UID" | sed 's/.*<\(.*\)>/\1/')
                ohai "Imported GPG identity: $GPG_UID"
                GPG_IMPORTED=true
            else
                warn "No secret key found in the imported file."
            fi
        else
            warn "GPG import failed."
        fi
    else
        warn "File not found: $GPG_KEY_FILE"
    fi
fi

# Get git email
if [[ $(git config --global user.email) ]]; then
    info "Git email already set: $(git config --global user.email)"
elif $GPG_IMPORTED && [[ -n "$GPG_EMAIL" ]]; then
    info "Using email from GPG identity: $GPG_EMAIL"
    git config --global user.email "$GPG_EMAIL"
else
    read -p "${tty_bold}Enter your git email: ${tty_reset}" GITEMAIL
    git config --global user.email "$GITEMAIL"
fi
# Get git username
if [[ $(git config --global user.name) ]]; then
    info "Git username already set: $(git config --global user.name)"
elif $GPG_IMPORTED && [[ -n "$GPG_NAME" ]]; then
    info "Using name from GPG identity: $GPG_NAME"
    git config --global user.name "$GPG_NAME"
else
    read -p "${tty_bold}Enter your git full name: ${tty_reset}" GITUSER
    git config --global user.name "$GITUSER"
fi

# Configure git commit signing if a GPG key was successfully imported
if $GPG_IMPORTED && [[ -n "$GPG_FINGERPRINT" ]]; then
    git config --global user.signingkey "$GPG_FINGERPRINT"
    git config --global commit.gpgsign true
    info "Git configured to sign commits with GPG key $GPG_FINGERPRINT."
fi

# Set git branch name to master
git config --global init.defaultBranch master &>/dev/null

# Homebrew path
if MACOS; then
    if [[ "$ARCH" == "arm64" ]]; then
        echo "Detected ARM64 architecture"
        eval "$(/opt/homebrew/bin/brew shellenv)"
    else
        echo "Detected x86_64 architecture"
        eval "$(/usr/local/bin/brew shellenv)"
    fi
fi
info "Package manager update..."
$UPDATE >/dev/null
info "Package manager upgrade..."
$UPGRADE >/dev/null
info "Some essential packages..."

if MACOS; then
    $INSTALL wget >/dev/null
    $INSTALL pkg-config libusb gfortran pv
elif DEBIAN; then
    $INSTALL build-essential pkg-config libusb-1.0-0-dev libclang-dev gfortran cifs-utils >/dev/null
elif ARCHLINUX; then
    $INSTALL base-devel pkgconf libusb clang gcc-fortran cifs-utils wget python-pip >/dev/null
elif FEDORA; then
    $INSTALL gcc gcc-c++ make pkgconf-pkg-config libusbx-devel clang gcc-gfortran cifs-utils wget python3-pip >/dev/null
fi

if DEBIAN || ARCHLINUX || FEDORA; then
    if ! which rsync &>/dev/null; then
        info "Installing rsync..."
        $INSTALL rsync >/dev/null
    fi
    if ! which zsh &>/dev/null; then
        info "zsh not found, installing zsh..."
        if DEBIAN; then
            execute_sudo apt-get install zsh -y >/dev/null
        else
            $INSTALL zsh >/dev/null
        fi
        ohai "Enable zsh as default shell?"
        if confirm; then
            chsh -s "$(which zsh)" "$USER"
            info "zsh has been set as the default shell for $USER."
        else
            info "zsh has not been set as the default shell for $USER."
            info "You can set it later by running 'chsh -s \$(which zsh)'."
        fi
    fi
fi

info "Create local install path..."
mkdir -p ~/.local/bin >/dev/null
info "Set path to include local dir..."
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH" >/dev/null

confirm "Is this an interactive system" && IS_INTERACTIVE=true

if DEBIAN || ARCHLINUX || FEDORA ; then
    if INTERACTIVE; then
        if ! which kitty &>/dev/null && ! WSL; then
            if ARCHLINUX || FEDORA; then
                $INSTALL kitty >/dev/null
            else
                curl -L https://sw.kovidgoyal.net/kitty/installer.sh | sh /dev/stdin launch=n
                # Create symbolic links to add kitty and kitten to PATH (assuming ~/.local/bin is in
                # your system-wide PATH)
                ln -sf ~/.local/kitty.app/bin/kitty ~/.local/kitty.app/bin/kitten ~/.local/bin/
                # Place the kitty.desktop file somewhere it can be found by the OS
                cp ~/.local/kitty.app/share/applications/kitty.desktop ~/.local/share/applications/
                # If you want to open text files and images in kitty via your file manager also add the kitty-open.desktop file
                cp ~/.local/kitty.app/share/applications/kitty-open.desktop ~/.local/share/applications/
                # Update the paths to the kitty and its icon in the kitty desktop file(s)
                sed -i "s|Icon=kitty|Icon=$(readlink -f ~)/.local/kitty.app/share/icons/hicolor/256x256/apps/kitty.png|g" ~/.local/share/applications/kitty*.desktop
                sed -i "s|Exec=kitty|Exec=$(readlink -f ~)/.local/kitty.app/bin/kitty|g" ~/.local/share/applications/kitty*.desktop
                # Make xdg-terminal-exec (and hence desktop environments that support it use kitty)
                echo 'kitty.desktop' >~/.config/xdg-terminals.list
                echo "Setting kitty as default terminal..."
                update-my-alternatives --install ~/.local/bin/x-terminal-emulator x-terminal-emulator ~/.local/bin/kitty 50
                # Set as default terminal in gnome settings if gsettings is available
                if ! which gsettings &>/dev/null; then
                    gsettings set org.gnome.desktop.default-applications.terminal exec "$(readlink -f ~)/.local/bin/kitty"
                fi
            fi
        fi
    fi
elif MACOS; then
    if INTERACTIVE && [ ! -f "/Applications/kitty.app" ]; then
        curl -L https://sw.kovidgoyal.net/kitty/installer.sh | sh /dev/stdin launch=n
    fi
fi

info "Some QoL dependencies..."
if ! which zoxide &>/dev/null; then
    $INSTALL zoxide >/dev/null
else
    info "zoxide is already installed"
fi
if ! which fzf &>/dev/null; then
    $INSTALL fzf >/dev/null
else
    info "fzf is already installed"
fi

if (! which eza &>/dev/null) && (! which exa &>/dev/null); then
    $INSTALL eza >/dev/null
    if [ $? -ne 0 ]; then
        warn "Failed to install eza, trying exa..."
        $INSTALL exa >/dev/null
    fi
else
    info "eza or exa is already installed"
fi

if ! which batcat &>/dev/null; then
    $INSTALL bat >/dev/null
    if [ $? -ne 0 ]; then
        warn "Failed to install bat, trying batcat..."
        $INSTALL batcat >/dev/null
    fi
    if DEBIAN; then
        # bat name conflict
        mkdir -p ~/.local/bin >/dev/null
        ln -s /usr/bin/batcat ~/.local/bin/bat &>/dev/null
    fi
else
    info "bat is already installed"
fi
if ! which tmux &>/dev/null; then
    $INSTALL tmux >/dev/null
else
    info "tmux is already installed"
fi
if ! which ripgrep &>/dev/null; then
    $INSTALL ripgrep >/dev/null
else
    info "ripgrep is already installed"
fi
if ! which jq &>/dev/null; then
    $INSTALL jq >/dev/null
else
    info "jq is already installed"
fi
if ! which btop &>/dev/null; then
    $INSTALL btop >/dev/null
else
    info "btop is already installed"
fi

if DEBIAN; then
    if ! which fd-find &>/dev/null; then
        $INSTALL fd-find >/dev/null
        # Create a symlink to fd as fd-find
        mkdir -p ~/.local/bin >/dev/null
        ln -s /usr/bin/fdfind ~/.local/bin/fd &>/dev/null
    else
        info "fd-find is already installed"
    fi
elif MACOS; then
    if ! which fd &>/dev/null; then
        $INSTALL fd >/dev/null
    else
        info "fd is already installed"
    fi
elif ARCHLINUX; then
    if ! which fd &>/dev/null; then
        $INSTALL fd >/dev/null
    else
        info "fd is already installed"
    fi
elif FEDORA; then
    if ! which fd &>/dev/null; then
        $INSTALL fd-find >/dev/null
    else
        info "fd is already installed"
    fi
fi

if DEBIAN; then
    $INSTALL openssh-server openssh-client >/dev/null
    $INSTALL libssl-dev >/dev/null
    $INSTALL unzip >/dev/null
elif ARCHLINUX; then
    $INSTALL openssh openssl unzip >/dev/null
elif FEDORA; then
    $INSTALL openssh-server openssh-clients openssl-devel unzip >/dev/null
elif MACOS; then
    $INSTALL openssl >/dev/null
    $INSTALL nano >/dev/null
fi

# SSH key setup
ohai "SSH keys"
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
if confirm "Copy SSH keys from an existing directory"; then
    read -e -p "${tty_bold}Path to directory containing SSH keys: ${tty_reset}" SSH_SRC_DIR
    SSH_SRC_DIR="${SSH_SRC_DIR/#\~/$HOME}"
    if [[ -d "$SSH_SRC_DIR" ]]; then
        # Copy all key files (private + public), config, and authorized_keys
        for f in "$SSH_SRC_DIR"/id_* "$SSH_SRC_DIR"/*.pub \
                  "$SSH_SRC_DIR/config" "$SSH_SRC_DIR/authorized_keys" \
                  "$SSH_SRC_DIR/known_hosts"; do
            [[ -f "$f" ]] || continue
            cp "$f" "$HOME/.ssh/$(basename "$f")"
            info "Copied $(basename "$f")"
        done
        # Fix permissions: private keys 600, everything else 644
        for f in "$HOME/.ssh"/id_*; do
            [[ -f "$f" && "$f" != *.pub ]] && chmod 600 "$f"
        done
        chmod 644 "$HOME/.ssh"/*.pub "$HOME/.ssh/config" \
                   "$HOME/.ssh/authorized_keys" "$HOME/.ssh/known_hosts" 2>/dev/null
        ohai "SSH keys copied from $SSH_SRC_DIR"
    else
        warn "Directory not found: $SSH_SRC_DIR — skipping SSH key copy."
    fi
fi

if [ ! -f "$HOME/.ssh/id_ed25519" ]; then
    info "Generating SSH key with the ed25519 algorithm..."
    ssh-keygen -t ed25519 -C "$(whoami)@$(hostname)"
fi

# Fonts
if INTERACTIVE || WSL; then
    cd $WORK_DIR
    info "Installing fonts..."
    SYSTEM_FONT_DIR=""
    FONT_TARGET_DIR=""
    FONTS_ALREADY_PRESENT=false
    FONT_INSTALLED=false
    if DEBIAN; then
        SYSTEM_FONT_DIR="/usr/share/fonts/truetype"
    elif ARCHLINUX; then
        SYSTEM_FONT_DIR="/usr/share/fonts/TTF"
    elif FEDORA; then
        SYSTEM_FONT_DIR="/usr/share/fonts/truetype"
    fi

    if [[ -n "$SYSTEM_FONT_DIR" ]] && ! WSL; then
        sudo mkdir -p "$SYSTEM_FONT_DIR"
        FONT_TARGET_DIR="$SYSTEM_FONT_DIR"
    elif MACOS; then
        FONT_TARGET_DIR="$HOME/Library/Fonts"
        mkdir -p "$FONT_TARGET_DIR"
    fi

    if [[ -n "$FONT_TARGET_DIR" ]]; then
        if compgen -G "$FONT_TARGET_DIR/*Caskaydia*Cove*NerdFont*.ttf" >/dev/null && compgen -G "$FONT_TARGET_DIR/*Meslo*LGS*NerdFont*.ttf" >/dev/null; then
            if DEBIAN; then
                if compgen -G "$FONT_TARGET_DIR/*Aptos*.ttf" >/dev/null; then
                    FONTS_ALREADY_PRESENT=true
                fi
            else
                FONTS_ALREADY_PRESENT=true
            fi
        fi
    fi

    if $FONTS_ALREADY_PRESENT; then
        info "Required fonts already installed; skipping font download and installation."
    else
        NERDFONT_VERSION=$(curl -s "https://api.github.com/repos/ryanoasis/nerd-fonts/releases/latest" | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
        echo "Installing nerd fonts..."
        rm -vf *.ttf # delete all font files in there
        echo "Downloading Cascadia Code..."
        curl -Lo CascadiaCode.tar.xz "https://github.com/ryanoasis/nerd-fonts/releases/download/v${NERDFONT_VERSION}/CascadiaCode.tar.xz"
        tar xf CascadiaCode.tar.xz
        echo "Downloading Meslo..."
        curl -Lo Meslo.tar.xz "https://github.com/ryanoasis/nerd-fonts/releases/download/v${NERDFONT_VERSION}/Meslo.tar.xz"
        tar xf Meslo.tar.xz
        if DEBIAN; then
            curl -Lo "aptos.zip" "https://download.microsoft.com/download/8/6/0/860a94fa-7feb-44ef-ac79-c072d9113d69/Microsoft%20Aptos%20Fonts.zip"
            unzip -o aptos.zip -d aptos >/dev/null
        fi
        for font_file in $WORK_DIR/*.ttf; do
            if WSL; then
                if command -v powershell.exe &>/dev/null; then
                    font_base=$(basename "$font_file")
                    win_font_file=$(wslpath -w "$font_file")
                    powershell.exe -NoProfile -Command "[void](New-Item -ItemType Directory -Force -Path (Join-Path \$env:LOCALAPPDATA 'Microsoft\\Windows\\Fonts')); Copy-Item -LiteralPath '$win_font_file' -Destination (Join-Path \$env:LOCALAPPDATA 'Microsoft\\Windows\\Fonts\\$font_base') -Force" >/dev/null
                    powershell.exe -NoProfile -Command "New-ItemProperty -Path 'HKCU:\\Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts' -Name '$font_base (TrueType)' -Value (Join-Path \$env:LOCALAPPDATA 'Microsoft\\Windows\\Fonts\\$font_base') -PropertyType String -Force | Out-Null" >/dev/null
                    FONT_INSTALLED=true
                else
                    warn "powershell.exe not found, skipping Windows font install from WSL."
                    break
                fi
            elif DEBIAN || ARCHLINUX || FEDORA; then
                sudo cp "$font_file" "$SYSTEM_FONT_DIR/"
                FONT_INSTALLED=true
            elif MACOS; then
                cp "$font_file" $HOME/Library/Fonts/
                FONT_INSTALLED=true
            fi
        done
    fi

    if (DEBIAN || ARCHLINUX || FEDORA) && ! WSL && $FONT_INSTALLED; then
        info "Updating font cache..."
        sudo fc-cache -f -v >/dev/null
    fi
fi

if ! which starship &>/dev/null; then
    info "Installing starship..."
    curl -sSf https://starship.rs/install.sh | sh -s -- -y -b $HOME/.local/bin
fi

PODMAN_INSTALLED=false
if ! which podman &>/dev/null; then
    if confirm "Install podman"; then
        if (DEBIAN || ARCHLINUX || FEDORA) && ! WSL; then
            $INSTALL podman
            PODMAN_INSTALLED=true
        elif MACOS; then
            $INSTALL podman
            PODMAN_INSTALLED=true
        fi
    fi
else
    info "Podman is already installed"
    PODMAN_INSTALLED=true
fi

DOCKER_INSTALLED=false
if ! which docker &>/dev/null; then
    if confirm "Install docker engine"; then
        if (DEBIAN || FEDORA) && ! WSL; then
            curl -fsSL https://get.docker.com -o get-docker.sh
            execute_sudo sh get-docker.sh
            rm -f get-docker.sh
            DOCKER_INSTALLED=true
        elif ARCHLINUX && ! WSL; then
            $INSTALL docker docker-buildx
            DOCKER_INSTALLED=true
        elif MACOS; then
            brew install --cask docker-desktop
            DOCKER_INSTALLED=true
        elif WSL; then
            warn "On WSL, install Docker Desktop on Windows and enable WSL integration instead."
        fi
        if $DOCKER_INSTALLED && ! MACOS; then
            execute_sudo systemctl enable --now docker
            execute_sudo usermod -aG docker "$USER"
            info "Added $USER to the docker group (log out and back in to take effect)."
        fi
    fi
else
    info "Docker is already installed"
    DOCKER_INSTALLED=true
fi

if ! [ -f "$HOME/.cargo/env" ]; then
    if confirm "Install Rust toolchain"; then
        info "Installing rust toolchain..."
        curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
        . "$HOME/.cargo/env" # source cargo
        RUST_INSTALLED=true
    else
        warn "Rust toolchain not installed, some features may not work."
    fi
else
    . "$HOME/.cargo/env" # source cargo
    RUST_INSTALLED=true
fi

if $RUST_INSTALLED; then
    confirm "Install WASM toolchain" && rustup target add wasm32-unknown-unknown
    confirm "Install nightly toolchain" && rustup toolchain install nightly
    cargo install cargo-cache
    cargo install cargo-clean-all
fi

if $RUST_INSTALLED && { $DOCKER_INSTALLED || $PODMAN_INSTALLED; }; then
    if ! which cross &>/dev/null; then
        if confirm "Install cross (cross-compilation tool)"; then
            info "Installing cross..."
            # Install cross using cargo
            if ! which cross &>/dev/null; then
                cargo install cross --git https://github.com/cross-rs/cross
            fi
        fi
    fi
fi

if ! which lazygit &>/dev/null; then
    info "Installing lazygit..."
    if DEBIAN || FEDORA; then
        # Lazygit
        LAZYGIT_VERSION=$(curl -s "https://api.github.com/repos/jesseduffield/lazygit/releases/latest" | \grep -Po '"tag_name": *"v\K[^"]*')
        curl -Lo lazygit.tar.gz "https://github.com/jesseduffield/lazygit/releases/download/v${LAZYGIT_VERSION}/lazygit_${LAZYGIT_VERSION}_Linux_x86_64.tar.gz"
        tar xf lazygit.tar.gz lazygit
        install lazygit -D -t $HOME/.local/bin/
    elif ARCHLINUX; then
        $INSTALL lazygit >/dev/null
    elif MACOS; then
        $INSTALL lazygit >/dev/null
    fi
fi

if ! which nvim &>/dev/null; then
    info "Installing neovim..."
    if DEBIAN; then
        NEOVIM_VERSION=$(curl -s "https://api.github.com/repos/neovim/neovim/releases/latest" | \grep -Po '"tag_name": *"v\K[^"]*')
        curl -Lo neovim.tar.gz "https://github.com/neovim/neovim/releases/download/v${NEOVIM_VERSION}/nvim-linux-x86_64.tar.gz"
        tar xf neovim.tar.gz
        execute_sudo "cp" "-r" "nvim-linux-x86_64/." "/usr/local"
    elif ARCHLINUX; then
        $INSTALL neovim >/dev/null
    elif FEDORA; then
        $INSTALL neovim >/dev/null
    elif MACOS; then
        $INSTALL neovim >/dev/null
    fi
fi

# termdown
if ! which termdown &>/dev/null; then
    info "Installing termdown..."
    if DEBIAN; then
        /usr/bin/python3 -m pip install --break-system-packages termdown
    elif ARCHLINUX; then
        /usr/bin/python3 -m pip install --user termdown
    elif FEDORA; then
        /usr/bin/python3 -m pip install --user termdown
    elif MACOS; then
        $INSTALL countdown >/dev/null
    fi
fi

if ! which typst &>/dev/null; then
    if [ "$RUST_INSTALLED" = true ]; then
        if confirm "Install Typst"; then
            cargo install --locked typst-cli
            if [ -e "/usr/local/bin/typst" ] || [ -L "/usr/local/bin/typst" ]; then
                execute_sudo rm -f /usr/local/bin/typst
            fi
            execute_sudo ln -s "$HOME/.cargo/bin/typst" /usr/local/bin/typst
        fi
    else
        warn "Typst requires Rust, install the Rust toolchain, then run 'cargo install --locked typst-cli' to install Typst."
    fi
fi

# Install oh-my-zsh
if ! [ -d "$HOME/.oh-my-zsh" ]; then
    info "Installing oh-my-zsh..."
    sh -c "$(curl -fsSL https://raw.githubusercontent.com/ohmyzsh/ohmyzsh/master/tools/install.sh)" "" --unattended
fi

# Install powerlevel10k
info "Installing powerlevel10k theme for oh-my-zsh..."
git clone --depth=1 https://github.com/romkatv/powerlevel10k.git "$HOME/.oh-my-zsh/custom/themes/powerlevel10k" &>/dev/null
if [ $? -ne 0 ]; then
    warn "Failed to clone powerlevel10k."
fi

info "Installing zsh autosuggestions..."
git clone https://github.com/zsh-users/zsh-autosuggestions $HOME/.oh-my-zsh/custom/plugins/zsh-autosuggestions &>/dev/null
if [ $? -ne 0 ]; then
    warn "Failed to clone zsh-autosuggestions."
fi

info "Installing zsh syntax highlighting..."
git clone https://github.com/zsh-users/zsh-syntax-highlighting.git $HOME/.oh-my-zsh/custom/plugins/zsh-syntax-highlighting &>/dev/null
if [ $? -ne 0 ]; then
    warn "Failed to clone zsh-syntax-highlighting."
fi

info "Installing fzf-tab for zsh..."
git clone https://github.com/Aloxaf/fzf-tab.git $HOME/.oh-my-zsh/custom/plugins/fzf-tab &>/dev/null
if [ $? -ne 0 ]; then
    warn "Failed to clone fzf-tab."
fi

# Install catppuccin for tmux
if ! [ -d "$HOME/.config/tmux/catppuccin" ]; then
    info "Installing catppuccin for tmux..."
    CATPPUCCIN_VERSION=$(curl -s "https://api.github.com/repos/catppuccin/tmux/releases/latest" | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
    mkdir -p $HOME/.config/tmux/plugins/catppuccin
    git clone -b v$CATPPUCCIN_VERSION https://github.com/catppuccin/tmux.git $HOME/.config/tmux/plugins/catppuccin/tmux
fi

if ! [ -d "$HOME/.tmux/plugins/tmuxifier" ]; then
    info "Installing tmuxifier..."
    mkdir -p $HOME/.tmux/plugins
    git clone https://github.com/jimeh/tmuxifier.git $HOME/.tmux/plugins/tmuxifier
    if [ $? -ne 0 ]; then
        warn "Failed to clone tmuxifier."
    fi
fi

if ! [ -d "$HOME/.tmux/plugins/tpm" ]; then
    info "Installing tmux plugin manager..."
    mkdir -p $HOME/.tmux/plugins
    git clone https://github.com/tmux-plugins/tpm.git $HOME/.tmux/plugins/tpm
    if [ $? -ne 0 ]; then
        warn "Failed to clone tpm."
    fi
fi

if ! [ -d "$HOME/.zplug" ]; then
    info "Installing zplug..."
    git clone https://github.com/zplug/zplug $HOME/.zplug
    if [ $? -ne 0 ]; then
        warn "Failed to clone zplug."
    fi
fi

# copy all dotfiles
info "Extracting dotpackages..."
PWD=$(pwd)
echo "Current path: $PWD"
UBUNTU_SETUP_VERSION=$(curl -s "https://api.github.com/repos/sunipkm/ubuntu-setup/releases/latest" | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
curl -Lo dotfiles_installer.sh "https://github.com/sunipkm/ubuntu-setup/releases/download/v$UBUNTU_SETUP_VERSION/dotfiles_installer.sh"
bash dotfiles_installer.sh
if [ $? -ne 0 ]; then
    warn "Failed to extract dotfiles, trying to copy manually..."
fi

if DEBIAN || ARCHLINUX || FEDORA; then
    # set LD_LIBRARY_PATH in .zshrc
    sed -i '/#LD_LIBRARY_PATH/c\export LD_LIBRARY_PATH=/usr/local/lib:/usr/lib:$LD_LIBRARY_PATH' $HOME/.zshrc
    if ARCHLINUX; then
        # VS Code on Arch uses "Code - OSS" instead of "Code"
        mkdir -p "$HOME/.config/Code - OSS/User"
        if [ -f "$HOME/.config/Code/User/settings.json" ]; then
            cp "$HOME/.config/Code/User/settings.json" "$HOME/.config/Code - OSS/User/settings.json"
        fi
    fi
elif MACOS; then
    mkdir -p $HOME/Library/Application\ Support/Code/User
    cp $HOME/.config/Code/User/settings.json $HOME/Library/Application\ Support/Code/User/
    sed -i '' "s/#LD_LIBRARY_PATH/export DYLD_LIBRARY_PATH=\/usr\/local\/lib:\/usr\/lib:\$DYLD_LIBRARY_PATH/g" $HOME/.zshrc
    sed -i '' "s/termdown/countdown/g" $HOME/.zshrc
    if [[ "$ARCH" == "arm64" ]]; then
        sed -i '' "s/#HOMEBREW_IMPORT/eval \"\$\(\/opt\/homebrew\/bin\/brew shellenv\)\"/g" $HOME/.zshrc
    else
        sed -i '' "s/#HOMEBREW_IMPORT/eval \"\$\(\/usr\/local\/bin\/brew shellenv\)\"/g" $HOME/.zshrc
    fi
    sed -i '' "s/#HOMEBREW_COMPLETIONS/fpath\=\(\$fpath \"\$HOMEBREW_PREFIX\/share\/zsh\/site-functions\"\)/g" $HOME/.zshrc
    # nano does not expand environment variables in `include`, so write the
    # resolved path (share/nano is stable across nano versions, unlike Cellar).
    # Replace any earlier include of Homebrew's syntax files instead of appending.
    _NANO_INC="include \"$(brew --prefix)/share/nano/*.nanorc\""
    touch "$HOME/.nanorc"
    sed -i '' '/^include .*share\/nano\/\*\.nanorc/d' "$HOME/.nanorc"
    echo "$_NANO_INC" >> "$HOME/.nanorc"
    unset _NANO_INC
fi

if ! grep -q "### NVM INIT ###" "$HOME/.zshrc"; then
    cat <<'EOF' >>"$HOME/.zshrc"
### NVM INIT ###
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
[ -s "$NVM_DIR/bash_completion" ] && . "$NVM_DIR/bash_completion"
### END NVM INIT ###
EOF
fi

USE_UV=false
confirm "[EXPERIMENTAL] Use uv instead of Miniconda for Python" && USE_UV=true

if $USE_UV; then
    if ! command -v uv &>/dev/null; then
        info "Installing uv..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
    else
        info "uv is already installed"
    fi
    if ! UV_PYTHON=$(UV_PYTHON_INSTALL_DIR="$HOME/.local/uvpython" uv python find 3.13 2>/dev/null); then
        info "Installing Python 3.13 via uv..."
        uv python install 3.13 --install-dir "$HOME/.local/uvpython" --default
        UV_PYTHON=$(UV_PYTHON_INSTALL_DIR="$HOME/.local/uvpython" uv python find 3.13)
    else
        info "Python 3.13 (uv) is already installed at $UV_PYTHON"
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
        info "Installing python..."
        if DEBIAN || ARCHLINUX || FEDORA; then
            MINICONDA_INSTALLER=Miniconda3-latest-Linux-$ARCH.sh
        elif MACOS; then
            MINICONDA_INSTALLER=Miniconda3-latest-MacOSX-$ARCH.sh
        fi
        rm -f "$MINICONDA_INSTALLER"
        wget "https://repo.anaconda.com/miniconda/$MINICONDA_INSTALLER" || abort "Failed to download $MINICONDA_INSTALLER"
        chmod +x $MINICONDA_INSTALLER
        ./$MINICONDA_INSTALLER -b -u -p $HOME/.miniconda3
        source $HOME/.miniconda3/bin/activate
        conda config --set changeps1 false
    else
        source $HOME/.miniconda3/bin/activate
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

# necessary python packages
$PIP_INSTALL numpy matplotlib xarray dask netcdf4 astropy scipy scikit-image natsort fortls ipykernel jupyter
$PIP_INSTALL "skmpython@git+https://github.com/sunipkm/skmpython"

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

if WSL; then
    if command -v powershell.exe &>/dev/null; then
        info "Installing Visual Studio Code on Windows..."
        powershell.exe -NoProfile -Command "\$codeCmd = Join-Path \$env:LOCALAPPDATA 'Programs\\Microsoft VS Code\\bin\\code.cmd'; if (-not (Test-Path \$codeCmd)) { if (Get-Command winget -ErrorAction SilentlyContinue) { winget install -e --id Microsoft.VisualStudioCode --accept-package-agreements --accept-source-agreements --override \"/mergetasks=!runcode,addcontextmenufiles,addcontextmenufolders,addtopath\" } else { Write-Host 'winget not found, skipping VS Code install.' } }" >/dev/null
        win_settings_source="$HOME/.config/Code/User/settings.json"
        if [ -f "$win_settings_source" ]; then
            win_settings_source_win=$(wslpath -w "$win_settings_source")
            powershell.exe -NoProfile -Command "\$dstDir = Join-Path \$env:APPDATA 'Code\\User'; New-Item -ItemType Directory -Force -Path \$dstDir | Out-Null; Copy-Item -LiteralPath '$win_settings_source_win' -Destination (Join-Path \$dstDir 'settings.json') -Force" >/dev/null
        else
            warn "Could not find $HOME/.config/Code/User/settings.json; skipping Windows VS Code settings copy."
        fi
        info "Installing VS Code extensions on Windows..."
        while read -r line; do
            powershell.exe -NoProfile -Command "\$codeCmd = Join-Path \$env:LOCALAPPDATA 'Programs\\Microsoft VS Code\\bin\\code.cmd'; if (Test-Path \$codeCmd) { & \$codeCmd --install-extension '$line' } elseif (Get-Command code -ErrorAction SilentlyContinue) { code --install-extension '$line' } else { Write-Host 'VS Code CLI not found on Windows, skipping extension install.' }" >/dev/null
        done < <(printf '%s\n' "$(curl -fsSL https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/extensions.txt)")
    else
        warn "powershell.exe not found, skipping Windows VS Code install from WSL."
    fi
elif INTERACTIVE; then
    if ! which code &>/dev/null; then
        info "Installing Visual Studio Code..."
        if DEBIAN; then
            sudo apt-get install -y wget gpg >/dev/null
            wget -qO- https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor >packages.microsoft.gpg
            sudo install -D -o root -g root -m 644 packages.microsoft.gpg /etc/apt/keyrings/packages.microsoft.gpg
            sudo sh -c 'echo "deb [arch=amd64,arm64,armhf signed-by=/etc/apt/keyrings/packages.microsoft.gpg] https://packages.microsoft.com/repos/code stable main" > /etc/apt/sources.list.d/vscode.list'
            sudo apt-get install -y apt-transport-https >/dev/null
            sudo apt-get update >/dev/null
            sudo apt-get install -y code >/dev/null
            sudo apt-get -f install -y >/dev/null
        elif ARCHLINUX; then
            $INSTALL code >/dev/null
        elif FEDORA; then
            execute_sudo rpm --import https://packages.microsoft.com/keys/microsoft.asc
            echo -e "[code]\nname=Visual Studio Code\nbaseurl=https://packages.microsoft.com/yumrepos/vscode\nenabled=1\nautorefresh=1\ntype=rpm-md\ngpgcheck=1\ngpgkey=https://packages.microsoft.com/keys/microsoft.asc" | execute_sudo tee /etc/yum.repos.d/vscode.repo >/dev/null
            execute_sudo dnf check-update >/dev/null || true
            $INSTALL code >/dev/null || warn "Could not install code from configured Fedora repositories."
        elif MACOS; then
            brew install --cask visual-studio-code >/dev/null
            ln -s /Applications/Visual\ Studio\ Code.app/Contents/Resources/app/bin/code ~/.local/bin/code
        fi
    fi

    ensure_vscode_libssl
    info "Installing VS Code extensions..."
    while read -r line; do
        code --install-extension "$line" </dev/null
    done < <(printf '%s\n' "$(curl -fsSL https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/extensions.txt)")
fi

if ! which node &>/dev/null; then
    if confirm "Install Node.js"; then
        info "Installing Node.js via nvm..."
        export NVM_DIR="$HOME/.nvm"
        mkdir -p "$NVM_DIR"
        if ! command -v nvm &>/dev/null; then
            NVM_VERSION=$(curl -s "https://api.github.com/repos/nvm-sh/nvm/releases/latest" | grep tag_name | sed -nre 's/^[^0-9]*(([0-9]+\.)*[0-9]+).*/\1/p')
            curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/v${NVM_VERSION}/install.sh" | bash
        fi
        [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
        if command -v nvm &>/dev/null; then
            nvm install --lts
            nvm alias default 'lts/*'
        else
            warn "nvm is not available after installation attempt; skipping Node.js setup."
        fi
    fi
fi

export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"

if ! command -v node &>/dev/null || ! command -v npm &>/dev/null || ! command -v npx &>/dev/null; then
    NODE_INSTALLED=false
else
    NODE_INSTALLED=true
fi

if $NODE_INSTALLED; then
    if ! which yarn &>/dev/null; then
        info "Installing Yarn..."
        npm install --global yarn >/dev/null || warn "Failed to install Yarn globally without sudo. Check npm prefix permissions."
    fi
fi

if DEBIAN; then
    execute_sudo "apt-get" "install" "-y" "ttf-mscorefonts-installer"
elif ARCHLINUX; then
    if ! command -v yay &>/dev/null; then
        if [[ "${EUID:-${UID}}" == "0" ]]; then
            warn "Running as root; skipping yay bootstrap. Install yay as a regular user first."
        else
            info "Installing yay..."
            YAY_BUILD_DIR="$WORK_DIR/yay-build"
            rm -rf "$YAY_BUILD_DIR"
            if ! git clone https://aur.archlinux.org/yay-bin.git "$YAY_BUILD_DIR" >/dev/null 2>&1; then
                git clone https://aur.archlinux.org/yay.git "$YAY_BUILD_DIR" >/dev/null
            fi
            (
                cd "$YAY_BUILD_DIR" || exit 1
                makepkg -si --noconfirm >/dev/null
            ) || warn "Failed to build/install yay."
        fi
    fi

    if command -v yay &>/dev/null; then
        yay -S --noconfirm --needed ttf-ms-fonts ttf-vista-fonts ttf-office-2007-fonts ttf-win7-fonts ttf-ms-win8 ttf-ms-win10 ttf-ms-win11 >/dev/null || warn "Failed to install one or more Microsoft font packages via yay."
    else
        warn "yay is not available; skipping Microsoft font package installation on Arch."
    fi
elif FEDORA; then
    warn "Microsoft core fonts package is not configured by default on Fedora; skipping."
fi

if DEBIAN; then
    info "Cleaning up apt cache..."
    execute_sudo apt-get autoremove -y
elif ARCHLINUX; then
    info "Cleaning up pacman cache..."
    execute_sudo pacman -Sc --noconfirm >/dev/null
elif FEDORA; then
    info "Cleaning up dnf cache..."
    execute_sudo dnf autoremove -y >/dev/null
    execute_sudo dnf clean all >/dev/null
elif MACOS; then
    info "Cleaning up Homebrew cache..."
    brew cleanup --prune all &>/dev/null
fi

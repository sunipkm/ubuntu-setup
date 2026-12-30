# Setup

This document is intended for users who configure a new Linux, macOS or Windows machine with these scripts, and for contributors to the scripts.
The scripts support Debian and the distributions based on it (such as Ubuntu), Windows Subsystem for Linux (WSL), Arch Linux, Fedora and macOS.

## Quick Start (All Platforms)

`setup.sh` installs the prerequisites, starts the configuration wizard (`configure.sh`) and then offers to run the full installation (`install.sh`).

```sh
# With curl
bash -i -c "$(curl -fsSL https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/setup.sh)"

# With wget (Debian and Ubuntu)
bash -i -c "$(wget -qO- https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/setup.sh)"
```

> [!NOTE]
> On macOS, `setup.sh` installs [Homebrew](https://brew.sh/) and the Xcode command-line tools when they are absent.

> [!NOTE]
> When WSL is set up through the [Windows flow](#windows-native), VS Code and the fonts are installed on the Windows side, and the configuration inside WSL disables the interactive components.

## Backup and Restore

`backup.py` writes an encrypted backup of the personalisation of a machine.
`restore.sh` restores it on a new machine and then runs the installation with the restored settings.
`install.sh` links both into `~/.local/bin` as `setup-backup` and `setup-restore`.

### Creating a Backup

```sh
setup-backup                       # Installed by install.sh
python3 backup.py                  # From a clone of this repository
python3 backup.py --root ~/src     # Shows ~/src instead of the home folder as the folder tree
```

On first run, `backup.py` installs its dependencies from `requirements.txt` ([Textual](https://textual.textualize.io/) and PyYAML), with [uv](https://docs.astral.sh/uv/) when it is available and otherwise in a virtual environment in `.venv`.
The script presents a text user interface with one step per screen, in the following order.

| Step        | Contents                                                                                   |
| ----------- | ------------------------------------------------------------------------------------------ |
| Purpose     | A backup only, or a backup and an unattended Ubuntu reinstall; shown only on Ubuntu        |
| Items       | The items to back up                                                                       |
| Folders     | The tree of the home folder, in which folders are ticked for the backup                    |
| Destination | A folder, or a partition that the script mounts with sudo; only partitions for a reinstall |
| Reinstall   | The install disk and the identity of the new system; shown only for a reinstall            |
| Passphrase  | The passphrase that encrypts the backup, entered twice                                     |
| Review      | The summary of the choices, with the button **Write Backup**                               |

The header states the current step, such as "Step 2 of 5: items to back up".
Every step has the buttons **Quit**, **Back** and **Next**, and the mouse operates every control.
Each control shows a tooltip that states its value, the footer lists the keys of the step, and validation errors appear above the buttons.
The keyboard operates them as well: Tab moves between controls, Ctrl+N opens the next step, Escape returns to the previous step, and Ctrl+Q quits.
Quitting asks for confirmation and writes nothing.
The backup is written after the review step closes, in the terminal, where gpg can request the passphrase of a GPG key.
`backup.py` then writes `README.md` beside the backup, which describes its files and the steps that restore it, and prints the same text in the terminal.

The item list offers the items in the table below that exist on the machine.

| Item                     | Contents                                                                                                                             |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| Install settings         | `~/.setup.conf`, or settings reconstructed from the installed tools when the file is absent                                          |
| GPG secret keys          | The secret keys and the owner trust, exported with their passphrase protection intact                                                |
| SSH files                | `id_*`, `*.pub`, `config`, `authorized_keys` and `known_hosts` in `~/.ssh`                                                           |
| Dotfiles                 | `~/.zshrc`, `~/.tmux.conf`, `~/.p10k.zsh`, `~/.nanorc`, `~/.fzf_zsh`, the entries of `dotfiles/.config`, and local additions to them |
| Credentials and settings | Each of the paths in the next table that exists                                                                                      |
| Browser profiles         | The Firefox and Thunderbird profiles: cookies, saved logins, history and add-ons                                                     |
| VS Code extensions       | The output of `code --list-extensions`                                                                                               |

The folders `Code` and `Code - OSS` of `dotfiles/.config` are not copied whole, because VS Code keeps gigabytes of caches in them.
The VS Code settings, keybindings and snippets are copied as credential items instead.

The following paths are offered as credentials and settings.

| Path                                                                 | Contents                                           |
| -------------------------------------------------------------------- | -------------------------------------------------- |
| `~/.pypirc`                                                          | PyPI credentials                                   |
| `~/.wakatime.cfg`                                                    | WakaTime API key and configuration                 |
| `~/.npmrc`                                                           | npm credentials and registry configuration         |
| `~/.netrc`                                                           | Generic network credentials                        |
| `~/.cargo/credentials.toml`, `~/.cargo/config.toml`                  | Cargo registry credentials and configuration       |
| `~/.aws/credentials`, `~/.aws/config`                                | AWS credentials and configuration                  |
| `~/.gnupg/`                                                          | GnuPG home: keys, trust database, agent settings   |
| `~/.local/share/keyrings/`                                           | GNOME Keyring: saved application passwords         |
| `~/.gitconfig`, `~/.git-credentials`                                 | Git configuration and stored credentials           |
| `~/.config/gh/`, `~/.config/glab-cli/`, `~/.config/hub/`             | GitHub and GitLab command-line logins              |
| `~/.config/pip/pip.conf`, `~/.condarc`                               | pip and conda configuration                        |
| `~/.cache/huggingface/token`                                         | Hugging Face token                                 |
| `~/.docker/config.json`, `~/.kube/config`                            | Docker registry logins and Kubernetes settings     |
| `~/.config/gcloud/`, `~/.azure/`                                     | Google Cloud and Azure command-line logins         |
| `~/.terraform.d/credentials.tfrc.json`, `~/.vault-token`             | Terraform Cloud and HashiCorp Vault tokens         |
| `~/.config/rclone/rclone.conf`, `~/.password-store/`                 | rclone remotes and the pass password store         |
| `~/.config/sops/`, `~/.config/age/`                                  | sops configuration and age keys                    |
| `~/.m2/settings.xml`, `~/.gradle/gradle.properties`                  | Maven and Gradle credentials                       |
| `~/.config/github-copilot/`                                          | GitHub Copilot login                               |
| `~/.claude/`, `~/.claude.json`                                       | Claude Code conversations, memory, settings, login |
| `~/.config/Code/User/settings.json`, `keybindings.json`, `snippets/` | VS Code settings, keybindings and snippets         |
| `~/.zsh_history`, `~/.bash_history`, `~/.python_history`             | Shell and Python REPL history                      |

### Folders

The folder step shows the home folder as a tree, in which folders are ticked for the backup.
The ticked folders are written to one archive, without the files that Git ignores.
In each Git repository, the archive holds the tracked files, the untracked files that `.gitignore` does not exclude, and the `.git` folder, so that unpushed commits, branches and stashes are kept.
Submodules and untracked nested repositories are handled the same way.
In folders outside a repository, every file is copied.
The archive never holds `~/.cache`, the trash, the caches of snaps, or the backup destination.

The visible folders, such as `Codes`, `Documents`, `Desktop` and `Downloads`, start ticked.
Hidden folders and `~/snap` start unticked, because the item list covers the credentials, browser profiles and Claude Code data in them.

The following controls operate the tree.

| Action                            | Mouse                     | Keyboard       |
| --------------------------------- | ------------------------- | -------------- |
| Tick or untick a folder           | Click its name            | Space or Enter |
| Open or close a folder            | Click its arrow           | Right or Left  |
| Untick clean, pushed repositories | Click **u** in the footer | U              |

Ticking a folder ticks every folder below it.
Each line states the selection (`[x]` ticked, `[-]` partly ticked, `[ ]` not ticked), the name and the size.
A repository is marked with `[git]`, or `[submodule]` for a submodule, followed by its state: the number of changed and untracked files, the number of unpushed commits, branches without an upstream, and stashes, or "clean, pushed".
A folder that contains repositories states how many of them have local work.
The heading states the size of the selection and the size of its `.git` folders.
The following lines are an example.

```text
[-] ~  56.4 GiB of 119.0 GiB  9 of 61 repositories with local work
├── [x] Codes  35.7 GiB  9 of 47 repositories with local work
│   ├── [x] ubuntu-setup  37.2 MiB  [git] 3 changed, 1 unpushed
│   ├── [ ] kicad  6.7 GiB  [git] clean, pushed
...
├── [ ] .local  35.4 GiB  5 repositories, clean and pushed
```

The key U unticks every repository that is clean, has no unpushed commits or stashes, and tracks an upstream on every branch, because a clone of its remote restores it.

> [!NOTE]
> A build folder outside a repository is copied whole, because no `.gitignore` applies to it.

### Backup Contents

A backup folder contains the following files.

| File                              | Contents                                                      |
| --------------------------------- | ------------------------------------------------------------- |
| `<host>-<date>.bundle.gpg`        | Every item, encrypted with AES-256                            |
| `<host>-<date>.files.tar.zst.gpg` | The ticked folders, encrypted with the same passphrase        |
| `restore.sh`                      | A copy of the restore script                                  |
| `README.md`                       | The description of the backup, with the steps that restore it |
| `autoinstall.yaml`, `firmware/`   | The files of an Ubuntu reinstall, described below             |

### Restoring a Backup

```sh
bash <backup folder>/restore.sh               # Restores, then runs setup.sh
bash <backup folder>/restore.sh --no-install  # Restores only
```

`restore.sh` uses the newest bundle in its own folder, or a bundle given as an argument.
It performs the following steps.

1. Installs GnuPG, tar, rsync, curl, Git, dialog and zstd where they are missing.
2. Requests the passphrase and decrypts the bundle into a private temporary folder.
   It permits three attempts.
3. Extracts the folder archive into `$HOME`, without replacing existing files.
4. Imports the GPG secret keys and the owner trust, and configures Git to sign commits with the key.
   The keys keep their passphrases, which gpg-agent requests at first use through the system pinentry, or `pinentry-mac` on macOS.
5. Restores the files under `$HOME`, except the files that the repository's dotfiles provide.
   Credentials, keys, browser profiles and Claude Code data become accessible only to their owner (`chmod -R go-rwx`).
   The backed-up copies of the files that the repository provides are saved in `~/.local/share/ubuntu-setup/previous-dotfiles/<date>/`.
6. Presents the install settings in a checklist and writes `~/.setup.conf`.
7. Installs the VS Code extensions when VS Code is installed.
   Otherwise, it saves the list, and `install.sh` installs the extensions after VS Code.
8. Deletes the decrypted files.
9. Runs `setup.sh` with the restored settings, which skips the configuration wizard.
10. Compares the previous copies of the repository's dotfiles with the installed versions, as described below.

> [!NOTE]
> The repository is the source of the dotfiles that it provides, including the VS Code settings.
> `install.sh` installs their current versions, so updates to the repository apply after a restore.
> The release installer skips a file that is newer at the destination, so a restored copy installed in place would block the update of that file.
> Local additions, such as an extra kitty theme, do not conflict with the repository and are restored in place.

After the installation, `restore.sh` compares the previous copies with the installed versions and writes the result to `COMPARISON.txt` in the folder of the previous copies.
The comparison depends on the format of each file, as the table below lists.

| Format                                                                                            | Comparison                                                                         |
| ------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| JSON, and JSON with comments and trailing commas (`.json`, `.jsonc`, `.json5`, `.code-workspace`) | By key and value: strict JSON first, then [json5](https://pypi.org/project/json5/) |
| TOML                                                                                              | By key and value, with the standard library's `tomllib`                            |
| YAML                                                                                              | By key and value, with [PyYAML](https://pypi.org/project/PyYAML/)                  |
| Other text                                                                                        | Line by line, as a unified diff                                                    |
| Binary files, such as `dconf/user`                                                                | Equality only                                                                      |

A comparison by key ignores key order, indentation, commas and comments.
It reports each changed value with its key path, such as `[python] > editor.defaultFormatter`, and each key that only one of the versions contains.
The comparison runs with uv when it is installed, and otherwise with the Python environment of `install.sh`, which includes json5 and PyYAML.

```sh
bash restore.sh --compare ~/.local/share/ubuntu-setup/previous-dotfiles/<date>  # Repeats the comparison
```

> [!NOTE]
> A restored GNOME Keyring unlocks after the next login.
> Claude Code stores conversations by project path, so a conversation resumes only when its project is restored to the same path, as the folder archive does.

### Reinstalling Ubuntu

On Ubuntu, the purpose step offers to prepare an unattended reinstall of Ubuntu Desktop with Ubuntu's [autoinstall](https://canonical-subiquity.readthedocs-hosted.com/en/latest/reference/autoinstall-reference.html) format.
The reinstall screen then requests the following additional settings.

- The disk to install to.
  The disk is erased, and the selection is confirmed by typing a six-digit code that the screen shows.
  Each selection of a disk generates a new code.
  The disk that holds the destination partition is not offered.
- A partition on another disk as the destination, selected in the destination step.
  The partition requires at least 8 GiB and one of the file systems NTFS, ext4, exFAT, Btrfs, XFS or VFAT.
- The hostname, user name, full name, password, locale, time zone and keyboard layout.
  The defaults are those of the current system.

`backup.py` writes `autoinstall.yaml` beside the backup.
The configuration selects the install disk by serial number, so the installer aborts when that disk is absent instead of installing to another disk.
Its late-commands copy the bundle, the folder archive, `restore.sh` and `README.md` into `~/ubuntu-setup-backup` on the new system, and set zsh as the login shell.
With `--firmware DIR`, `backup.py` also stages the subdirectories of a linux-firmware-style folder, and the late-commands add each file that the installed system lacks.

To install, follow these steps.

1. Boot the Ubuntu installer image, for example from a Ventoy drive.
2. Mount the backup partition read-only.
3. On the installer's **Automated installation** screen, enter `file:///<mountpoint>/<host>-backup/autoinstall.yaml`.
   If the installer accepts only HTTP or HTTPS addresses, run `python3 -m http.server` in that folder and enter `http://127.0.0.1:8000/autoinstall.yaml`.
4. After the first login, run `bash ~/ubuntu-setup-backup/restore.sh`.

> [!WARNING]
> `autoinstall.yaml` holds the password hash without encryption.
> Delete it after the installation.

## Installed Components

### Core Tooling

1. Git and Git LFS.
   `install.sh` sets the global user name and email, and enables commit signing when a GPG key is configured.
2. The zsh shell, optionally set as the login shell.
3. The build tools of each platform, listed in the table below.
4. The OpenSSH client and server.
   `configure.sh` generates an Ed25519 key in `~/.ssh/id_ed25519` when none exists.
5. The folder `~/.local/bin`, added to `PATH`.

| Platform | Build tools                                                                                            |
| -------- | ------------------------------------------------------------------------------------------------------ |
| Debian   | `build-essential`, `pkg-config`, `libusb-1.0-0-dev`, `libclang-dev`, `gfortran`, `cifs-utils`          |
| Arch     | `base-devel`, `pkgconf`, `libusb`, `clang`, `gcc-fortran`, `cifs-utils`                                |
| Fedora   | `gcc`, `gcc-c++`, `make`, `pkgconf-pkg-config`, `libusbx-devel`, `clang`, `gcc-gfortran`, `cifs-utils` |
| macOS    | `pkg-config`, `libusb`, `gfortran`, from Homebrew                                                      |

### Command-Line Utilities

| Tool                                               | Description                                                                |
| -------------------------------------------------- | -------------------------------------------------------------------------- |
| [zoxide](https://github.com/ajeetdsouza/zoxide)    | Directory jumper that ranks directories by use                             |
| [fzf](https://github.com/junegunn/fzf)             | Fuzzy finder                                                               |
| [eza](https://github.com/eza-community/eza)        | Replacement for `ls`                                                       |
| [bat](https://github.com/sharkdp/bat)              | `cat` with syntax highlighting; on Debian, a `bat` link to `batcat`        |
| [tmux](https://github.com/tmux/tmux/wiki)          | Terminal multiplexer                                                       |
| [ripgrep](https://github.com/BurntSushi/ripgrep)   | Recursive search, a replacement for `grep`                                 |
| [jq](https://jqlang.org/)                          | JSON processor                                                             |
| [btop](https://github.com/aristocratsoftware/btop) | Resource monitor                                                           |
| [fd](https://github.com/sharkdp/fd)                | Replacement for `find`; on Debian, the package `fd-find` with an `fd` link |

### Terminal and Shell

- The [kitty](https://sw.kovidgoyal.net/kitty/) terminal emulator, when the Kitty option is enabled.
  The option is enabled by default on interactive systems.
  On Debian, kitty is registered as the default terminal emulator.
- The [oh-my-zsh](https://ohmyzsh.sh/) framework, with the [powerlevel10k](https://github.com/romkatv/powerlevel10k) theme.
- The zsh plugins [zsh-autosuggestions](https://github.com/zsh-users/zsh-autosuggestions), [zsh-syntax-highlighting](https://github.com/zsh-users/zsh-syntax-highlighting) and [fzf-tab](https://github.com/Aloxaf/fzf-tab).
- The [zplug](https://github.com/zplug/zplug) plugin manager.
- The [starship](https://starship.rs/) prompt.

### Plugins for tmux

- The [Catppuccin theme for tmux](https://github.com/catppuccin/tmux)
- The [tmuxifier](https://github.com/jimeh/tmuxifier) session manager
- The [Tmux Plugin Manager (TPM)](https://github.com/tmux-plugins/tpm)

### Editors

- [Neovim](https://neovim.io/): the latest release binary on Debian, and the distribution package on Arch, Fedora and macOS.
- [Visual Studio Code](https://code.visualstudio.com/), when the VS Code option is enabled, with the extensions listed in `extensions.txt`.
  The option is enabled by default on interactive systems.
  - On Ubuntu 26.10, `libssl3t64` is installed as well, because VS Code cannot verify extension signatures with OpenSSL 4 alone.
  - For Python, [Ruff](https://docs.astral.sh/ruff/) formats the code, applies fixes and sorts imports on save.
    The [ty](https://docs.astral.sh/ty/) extension is the language server and type checker.
    The setting `"python.languageServer": "None"` disables Pylance.
  - For LaTeX, the first LaTeX Workshop recipe is `tectonic 🦀`.
    The `latexmk` recipes require a full TeX distribution.

### Fonts

- CaskaydiaCove Nerd Font and Meslo LGS Nerd Font from [Nerd Fonts](https://www.nerdfonts.com/), when the Fonts option is enabled.
  The option is enabled by default on interactive systems.
- Microsoft Aptos, on Debian, when the Fonts option is enabled.
- The Microsoft core fonts, on every Debian system, and on every Arch system through `yay`.

### Ubuntu Dock

On Ubuntu desktop systems, `install.sh` sets system-wide defaults for the Ubuntu Dock in `/etc/dconf/db/local.d/10-ubuntu-setup-dock`.
The defaults apply to every user, including users created later, and each user can override them in Settings.
`install.sh` also creates `/etc/dconf/profile/user`, which Ubuntu does not ship, so that users read the system database.
The defaults take effect at the next login.

| Key                  | Value    | Effect                                      |
| -------------------- | -------- | ------------------------------------------- |
| `dock-position`      | `'LEFT'` | Places the dock on the left edge            |
| `dock-fixed`         | `false`  | Hides the dock automatically                |
| `extend-height`      | `false`  | Fits the dock to its icons                  |
| `height-fraction`    | `0.9`    | Limits the dock to 90% of the screen height |
| `dash-max-icon-size` | `64`     | Limits icons to 64 px                       |
| `background-opacity` | `0.8`    | Sets the background opacity to 80%          |
| `multi-monitor`      | `true`   | Shows the dock on every monitor             |

The defaults apply to systems whose `/etc/os-release` identifies them as Ubuntu, with GNOME Shell installed, outside WSL.

### Languages and Runtimes

- Rust, when the Rust option is enabled, through `rustup`.
  The WASM target and the nightly toolchain are separate options.
- [Typst](https://typst.app/), when the Typst option is enabled, built with `cargo install --locked typst-cli`.
  The option requires Rust.
- [Tectonic](https://tectonic-typesetting.github.io/), a self-contained LaTeX engine that downloads packages on demand.
  The option is enabled by default on every system.
  `install.sh` installs the Homebrew, pacman or dnf package, and otherwise the official prebuilt binary in `~/.local/bin`.
- Python, in a [uv](https://docs.astral.sh/uv/) environment in `~/.uvpython3` when the uv option is enabled, and otherwise in [Miniconda](https://docs.anaconda.com/miniconda/) in `~/.miniconda3`.
  The environment receives `numpy`, `matplotlib`, `xarray`, `dask`, `netcdf4`, `astropy`, `scipy`, `scikit-image`, `natsort`, `fortls`, `ipykernel`, `jupyter`, `ruff`, `ty` and `skmpython`.
- Node.js LTS, when the Node.js option is enabled, through [nvm](https://github.com/nvm-sh/nvm), with [Yarn](https://yarnpkg.com/).

### Other Tools

- The [lazygit](https://github.com/jesseduffield/lazygit) program, a terminal user interface for Git.
- The terminal countdown timer [termdown](https://github.com/trehn/termdown) on Linux, and `countdown` on macOS.
- [Docker](https://www.docker.com/), when the Docker option is enabled.
  On WSL, `install.sh` recommends Docker Desktop on Windows with WSL integration instead.
- [Podman](https://podman.io/), when the Podman option is enabled.
- The [cross](https://github.com/cross-rs/cross) tool, when the Cross option is enabled, for cross-compilation of Rust code.
  The option requires Rust, and Docker or Podman.
- The dotfiles of this repository, installed in `$HOME` from the latest release.

---

## Windows (Native)

A PowerShell wizard installs a development environment on Windows 10 Build 17763 (version 1809) and later, and on Windows 11.
WSL 2 requires Build 19041 (version 2004) or later.
On earlier builds, the wizard configures WSL 1.

### Quick Start

Run the following command in PowerShell as Administrator.

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/sunipkm/ubuntu-setup/master/windows/setup.ps1 | iex"
```

### Installation Flow

The first phase runs immediately and performs the following steps.

1. Restarts itself as Administrator when required.
2. Verifies that the Windows build is 17763 or later.
3. Verifies that `winget` (App Installer) is available.
4. Installs Git for Windows with `winget`.
5. Enables the Windows features **Windows Subsystem for Linux** and **Virtual Machine Platform** with DISM, which does not require the Microsoft Store.
6. Copies the setup scripts to `C:\ProgramData\ubuntu-setup\`, where they persist across the restart.
7. Registers a scheduled task, `UbuntuSetupResume`, that runs at the next logon.
8. Restarts the computer after 10 seconds.
   Ctrl+C cancels the restart.

The second phase runs after the next logon and performs the following steps.

1. The scheduled task runs `setup.ps1 -Resume` and removes itself.
2. The configuration wizard collects these settings:
   - The hostname, and the Git name and email.
   - An optional GPG secret key file.
   - The WSL distribution, and the Linux user name and password.
   - The optional components, such as Rust, Node.js, Docker and Podman.
3. The unattended installer, `install.ps1`, performs these steps:
   - Installs VS Code and the extensions listed in `extensions.txt`.
   - Installs the Nerd Fonts (CaskaydiaCove and Meslo LGS) and Aptos in the font folder of the Windows user.
   - Installs the selected WSL distribution and creates the Linux user.
   - Imports the GPG key and copies the SSH keys.
   - Runs `wsl_bootstrap.sh` inside WSL, which installs the Linux tools described above.

### Requirements

| Requirement | Minimum                                 |
| ----------- | --------------------------------------- |
| Windows     | Windows 10 Build 17763 (version 1809)   |
| WSL 2       | Windows 10 Build 19041 (version 2004)   |
| winget      | App Installer, from the Microsoft Store |
| PowerShell  | 5.1, the built-in `powershell.exe`      |

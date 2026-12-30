#!/usr/bin/env python3
"""Backup of the personalisation of a machine, with optional Ubuntu reinstall preparation.

The script writes an encrypted bundle that restore.sh restores on a new machine.
The bundle holds the install settings, the GPG secret keys, the SSH files, the
dotfiles of this repository, credentials, browser profiles, Claude Code data and
the list of VS Code extensions.
An optional archive of the home folder is written beside the bundle, encrypted
with the same passphrase.

On Ubuntu, the script can also prepare an unattended reinstall: it selects the
install disk, writes autoinstall.yaml, and stages the bundle on a partition of
another disk, from which the installer copies it into the new home folder.

On first run, the script installs its dependencies from requirements.txt, with
uv when it is available and otherwise in a virtual environment in .venv.

Usage:
    python3 backup.py [--firmware DIR]

The script runs as a regular user. It uses sudo only to mount a partition.
"""

from __future__ import annotations

import argparse
import getpass
import importlib.util
import json
import os
import pwd
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent
REQUIREMENTS = REPO / "requirements.txt"
RESTORE_SH = REPO / "restore.sh"


def _bootstrap() -> None:
    """Re-run this script with its dependencies when they cannot be imported."""
    if all(importlib.util.find_spec(m) for m in ("questionary", "yaml")):
        return
    if os.environ.get("UBUNTU_SETUP_BOOTSTRAPPED"):
        sys.exit(f"The dependencies in {REQUIREMENTS} could not be loaded.")
    env = {**os.environ, "UBUNTU_SETUP_BOOTSTRAPPED": "1"}
    script = str(Path(__file__).resolve())
    uv = shutil.which("uv")
    if uv:
        os.execve(
            uv,
            [
                uv,
                "run",
                "--quiet",
                "--no-project",
                "--with-requirements",
                str(REQUIREMENTS),
                "python",
                script,
                *sys.argv[1:],
            ],
            env,
        )
    venv_python = REPO / ".venv" / "bin" / "python"
    if not venv_python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(REPO / ".venv")], check=True)
        subprocess.run(
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--quiet",
                "-r",
                str(REQUIREMENTS),
            ],
            check=True,
        )
    os.execve(str(venv_python), [str(venv_python), script, *sys.argv[1:]], env)


_bootstrap()

import questionary
import yaml
from questionary import Choice

MOUNT_POINT = Path("/mnt/ubuntu-setup-backup")
BACKUP_FS = {"ntfs", "ext4", "exfat", "btrfs", "xfs", "vfat"}
MOUNT_TYPE = {"ntfs": "ntfs3"}  # lsblk fstype -> mount -t
MIN_BACKUP_SIZE = 8 << 30

# Dotfiles of this repository, restored from the live copies in $HOME.
DOTFILES = [".zshrc", ".tmux.conf", ".p10k.zsh", ".nanorc", ".fzf_zsh"]
# Folders of dotfiles/.config that are not copied whole: VS Code keeps
# gigabytes of caches there. Its settings are captured as credential items.
CONFIG_EXCLUDED = {"Code", "Code - OSS"}
SSH_PATTERNS = ["id_*", "*.pub", "config", "authorized_keys", "known_hosts"]

# Files and folders under $HOME that hold credentials or personal settings.
CREDENTIALS: list[tuple[str, str]] = [
    (".pypirc", "PyPI credentials"),
    (".wakatime.cfg", "WakaTime API key and configuration"),
    (".npmrc", "npm credentials and registry configuration"),
    (".netrc", "Generic network credentials"),
    (".cargo/credentials.toml", "Cargo registry credentials"),
    (".cargo/config.toml", "Cargo configuration"),
    (".aws/credentials", "AWS credentials"),
    (".aws/config", "AWS configuration"),
    (".gnupg", "GnuPG home: keys, trust database, agent settings"),
    (".local/share/keyrings", "GNOME Keyring: saved application passwords"),
    (".gitconfig", "Git configuration"),
    (".git-credentials", "Git stored credentials"),
    (".config/gh", "GitHub CLI login"),
    (".config/glab-cli", "GitLab CLI login"),
    (".config/hub", "hub (GitHub) login"),
    (".config/pip/pip.conf", "pip configuration"),
    (".condarc", "conda configuration"),
    (".cache/huggingface/token", "Hugging Face token"),
    (".docker/config.json", "Docker registry logins"),
    (".kube/config", "Kubernetes configuration"),
    (".config/gcloud", "Google Cloud SDK login"),
    (".azure", "Azure CLI login"),
    (".terraform.d/credentials.tfrc.json", "Terraform Cloud token"),
    (".vault-token", "HashiCorp Vault token"),
    (".config/rclone/rclone.conf", "rclone remotes"),
    (".password-store", "pass password store"),
    (".config/sops", "sops configuration"),
    (".config/age", "age keys"),
    (".m2/settings.xml", "Maven settings"),
    (".gradle/gradle.properties", "Gradle properties"),
    (".config/github-copilot", "GitHub Copilot login"),
    (".claude", "Claude Code: conversations, memory, settings, login"),
    (".claude.json", "Claude Code: account and project state"),
    (".config/Code/User/settings.json", "VS Code settings"),
    (".config/Code/User/keybindings.json", "VS Code keybindings"),
    (".config/Code/User/snippets", "VS Code snippets"),
    (".config/Code - OSS/User/settings.json", "Code - OSS settings"),
    ("Library/Application Support/Code/User/settings.json", "VS Code settings (macOS)"),
    (".zsh_history", "zsh history"),
    (".bash_history", "bash history"),
    (".python_history", "Python REPL history"),
]

# Browser profiles: (label, folder under $HOME, profile folder, excluded names).
APPS = {
    "firefox": (
        "Firefox",
        "snap/firefox/common",
        ".mozilla",
        {"cache2", "Crash Reports"},
    ),
    "thunderbird": (
        "Thunderbird",
        "snap/thunderbird/common",
        ".thunderbird",
        {"cache2", "Crash Reports"},
    ),
}


class Cancelled(Exception):
    """The user cancelled the backup."""


# ── Prompt helpers (questionary returns None on Ctrl+C) ───────────────────────


def _ask(question):
    answer = question.ask()
    if answer is None:
        raise Cancelled
    return answer


def text(msg: str, default: str = "", validate=None) -> str:
    """Ask for a line of text."""
    return _ask(questionary.text(msg, default=default, validate=validate))


def secret(msg: str, validate=None) -> str:
    """Ask for a hidden value."""
    return _ask(questionary.password(msg, validate=validate))


def select(msg: str, choices: list[Choice], default=None):
    """Ask for one of several choices."""
    return _ask(questionary.select(msg, choices=choices, default=default))


def checkbox(msg: str, choices: list[Choice]) -> list:
    """Ask for any number of choices."""
    return _ask(questionary.checkbox(msg, choices=choices))


def confirm(msg: str, default: bool = False) -> bool:
    """Ask a yes/no question."""
    return _ask(questionary.confirm(msg, default=default))


def say(msg: str, style: str = "bold") -> None:
    """Print a styled message."""
    questionary.print(msg, style=style)


def step(msg: str) -> None:
    """Print the heading of an action."""
    say(f"\n== {msg}", "bold fg:blue")


def regex_validator(pattern: str, error: str) -> Callable[[str], bool | str]:
    """Return a validator that accepts values matching a pattern."""
    return lambda s: True if re.fullmatch(pattern, s) else error


# ── System helpers ─────────────────────────────────────────────────────────────


def run(cmd: list[str], **kw) -> str:
    """Run a command and return its standard output."""
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw).stdout


def output_or_empty(cmd: list[str]) -> str:
    """Return the standard output of a command, or an empty string if it fails."""
    try:
        return subprocess.run(
            cmd, check=False, capture_output=True, text=True
        ).stdout.strip()
    except OSError:
        return ""


def human(n: float) -> str:
    """Format a size in bytes with a binary unit."""
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1024 or unit == "T":
            return f"{n:.0f}{unit}" if unit in "BK" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)


def mounts(dev: dict) -> list[str]:
    """The mount points of a block device."""
    return [m for m in (dev.get("mountpoints") or []) if m]


def block_devices() -> list[dict]:
    """The disks of the system, with their partitions, from lsblk."""
    out = run(
        [
            "lsblk",
            "-J",
            "-b",
            "-e7",
            "-o",
            "NAME,PATH,SIZE,TYPE,MODEL,SERIAL,FSTYPE,LABEL,UUID,MOUNTPOINTS,TRAN,RM",
        ]
    )
    return [d for d in json.loads(out)["blockdevices"] if d["type"] == "disk"]


def describe_disk(d: dict) -> str:
    """A one-line description of a disk."""
    model = (d.get("model") or "unknown model").strip()
    return f"{d['path']:<14} {human(d['size']):>7}  {model}  [{d.get('serial') or 'no serial'}]"


def describe_parts(d: dict) -> str:
    """A description of the partitions of a disk, one per line."""
    lines = []
    for p in d.get("children") or []:
        bits = [f"{p['name']:<12}", f"{human(p['size']):>7}", p.get("fstype") or "-"]
        if p.get("label"):
            bits.append(f"'{p['label']}'")
        if mounts(p):
            bits.append("mounted at " + ", ".join(mounts(p)))
        lines.append("    " + "  ".join(bits))
    return "\n".join(lines) or "    (no partitions)"


def os_id() -> str:
    """The ID field of /etc/os-release, or an empty string."""
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("ID="):
                return line[3:].strip().strip('"')
    except OSError:
        pass
    return ""


def is_running(app: str) -> bool:
    """Whether a process of the application is running."""
    for args in (["-f", f"/snap/{app}/.*/{app}( |$)"], ["-x", app]):
        if (
            subprocess.run(
                ["pgrep", *args], check=False, capture_output=True
            ).returncode
            == 0
        ):
            return True
    return False


def sha512_crypt(password: str) -> str:
    """Return the SHA-512 crypt hash of a password."""
    # The stdlib crypt module was removed in Python 3.13; openssl is always present.
    return run(["openssl", "passwd", "-6", "-stdin"], input=password).strip()


def vscode_binary() -> str | None:
    """The first VS Code command found on PATH."""
    return next(
        (b for b in ("code", "code-insiders", "codium") if shutil.which(b)), None
    )


def gpg_secret_fingerprints() -> list[str]:
    """The fingerprints of the GPG secret keys."""
    out = output_or_empty(["gpg", "--list-secret-keys", "--with-colons"])
    return [ln.split(":")[9] for ln in out.splitlines() if ln.startswith("fpr:")]


# ── Install settings ───────────────────────────────────────────────────────────


def reconstruct_setup_conf() -> str:
    """Return a ~/.setup.conf reconstructed from the installed tools."""
    has = shutil.which
    rust = bool(has("rustup") or has("cargo"))
    fonts = "NerdFont" in output_or_empty(["fc-list"]) or bool(
        re.search(r"CascadiaCode|MesloLGS", output_or_empty(["fc-list"]))
    )
    values = {
        "SETUP_HOSTNAME": socket.gethostname(),
        "IS_INTERACTIVE": sys.platform == "darwin"
        or bool(
            os.environ.get("DISPLAY")
            or os.environ.get("WAYLAND_DISPLAY")
            or has("kitty")
        ),
        "GIT_NAME": output_or_empty(["git", "config", "--global", "user.name"]),
        "GIT_EMAIL": output_or_empty(["git", "config", "--global", "user.email"]),
        "GPG_FINGERPRINT": next(iter(gpg_secret_fingerprints()), ""),
        "ZSH_AS_DEFAULT": os.environ.get("SHELL", "").endswith("/zsh"),
        "USE_UV": bool(has("uv")),
        "INSTALL_VSCODE": vscode_binary() is not None,
        "INSTALL_FONTS": fonts,
        "INSTALL_KITTY": bool(has("kitty")),
        "INSTALL_DOCKER": bool(has("docker")),
        "INSTALL_PODMAN": bool(has("podman")),
        "INSTALL_RUST": rust,
        "INSTALL_RUST_WASM": rust
        and "wasm32" in output_or_empty(["rustup", "target", "list", "--installed"]),
        "INSTALL_RUST_NIGHTLY": rust
        and "nightly" in output_or_empty(["rustup", "toolchain", "list"]),
        "INSTALL_CROSS": bool(has("cross")),
        "INSTALL_TYPST": bool(has("typst")),
        "INSTALL_NODEJS": bool(has("node") or (Path.home() / ".nvm").is_dir()),
        "INSTALL_TECTONIC": bool(has("tectonic")),
    }
    lines = [
        "# ubuntu-setup configuration",
        f"# Reconstructed by backup.py on {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
        "# (~/.setup.conf was absent; values detected from the installed tools)",
        "",
    ]
    for key, value in values.items():
        rendered = (
            ("true" if value else "false")
            if isinstance(value, bool)
            else shlex.quote(value)
        )
        lines.append(f"{key}={rendered}")
    return "\n".join(lines) + "\n"


# ── Items ──────────────────────────────────────────────────────────────────────


@dataclass
class Item:
    """One selectable part of the backup."""

    key: str
    label: str
    paths: list[str] = field(default_factory=list)  # Relative to $HOME
    private: bool = False  # Restored with chmod -R go-rwx
    checked: bool = True
    excludes: set[str] = field(default_factory=set)
    scan: ProjectScan | None = None  # For the project folder


def repo_config_entries() -> list[str]:
    """The entries of the repository's dotfiles/.config that are copied whole."""
    base = REPO / "dotfiles" / ".config"
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.name not in CONFIG_EXCLUDED)


def available_items(reinstall: bool, projects: ProjectScan | None) -> list[Item]:
    """The items that exist on this machine, in checklist order."""
    home = Path.home()
    items: list[Item] = []

    setup_conf = home / ".setup.conf"
    items.append(
        Item(
            "setup",
            "Install settings (~/.setup.conf)"
            if setup_conf.is_file()
            else "Install settings (reconstructed from the installed tools)",
        )
    )
    if gpg_secret_fingerprints():
        items.append(Item("gpg", "GPG secret keys and owner trust"))
    ssh = sorted(
        {
            str(p.relative_to(home))
            for pat in SSH_PATTERNS
            for p in (home / ".ssh").glob(pat)
            if p.is_file()
        }
    )
    if ssh:
        items.append(Item("ssh", "SSH keys, config and known hosts", ssh, private=True))

    dots = [d for d in DOTFILES if (home / d).is_file()]
    dots += [
        f".config/{e}" for e in repo_config_entries() if (home / ".config" / e).exists()
    ]
    if dots:
        items.append(Item("dotfiles", "Dotfiles of this repository", dots))

    for rel, label in CREDENTIALS:
        if (home / rel).exists() or (home / rel).is_symlink():
            items.append(Item(f"cred:{rel}", f"{label} (~/{rel})", [rel], private=True))

    for key, (label, base, prof, excludes) in APPS.items():
        if (home / base / prof).is_dir():
            items.append(
                Item(
                    key,
                    f"{label} profile: cookies, saved logins, history, add-ons",
                    [f"{base}/{prof}"],
                    private=True,
                    excludes=excludes,
                )
            )

    if vscode_binary():
        items.append(Item("vscode", "List of VS Code extensions"))
    if projects is not None and projects.entries:
        items.append(
            Item(
                "projects",
                f"Project folder ~/{projects.root.relative_to(home)}: "
                f"{human(projects.work_size + projects.git_size)} "
                f"({human(projects.work_size)} files not ignored by Git, "
                f"{human(projects.git_size)} .git, {len(projects.repositories)} repositories)",
                scan=projects,
            )
        )
    items.append(
        Item(
            "home",
            "Archive of the home folder, large and slow to create",
            checked=reinstall,
        )
    )
    return items


def is_special(path: Path) -> bool:
    """Whether a path is a socket, device or FIFO."""
    return not (path.is_symlink() or path.is_file() or path.is_dir())


def stage_path(src: Path, dst: Path, excludes: set[str]) -> None:
    """Copy a file or folder into the stage, keeping modes and symbolic links."""
    if src.is_symlink() or src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)
        return
    if src.is_dir():

        def ignore(folder: str, names: list[str]) -> set[str]:
            return {n for n in names if n in excludes or is_special(Path(folder) / n)}

        shutil.copytree(src, dst, symlinks=True, ignore=ignore, dirs_exist_ok=True)


# ── Project folder ─────────────────────────────────────────────────────────────


@dataclass
class ProjectScan:
    """The files of a project folder that a backup copies."""

    root: Path
    # (path, size in bytes, whether the file belongs to a .git folder)
    entries: list[tuple[Path, int, bool]] = field(default_factory=list)
    repositories: list[Path] = field(default_factory=list)

    @property
    def work_size(self) -> int:
        """The size of the working files, excluding .git folders."""
        return sum(s for _, s, git in self.entries if not git)

    @property
    def git_size(self) -> int:
        """The size of the .git folders."""
        return sum(s for _, s, git in self.entries if git)


def _is_repository(folder: Path) -> bool:
    return (folder / ".git").exists()


def scan_projects(root: Path) -> ProjectScan:
    """Return the files of a project folder that are not ignored by Git.

    In a Git repository, the scan takes the tracked and untracked files that
    .gitignore does not exclude, the .git folder, and nested repositories
    (submodules and untracked repositories). Outside repositories, every file
    is taken. Sockets, devices and FIFOs are skipped.
    """
    scan = ProjectScan(root)

    def add(path: Path, git: bool) -> None:
        try:
            st = path.lstat()
        except OSError:
            return
        if path.is_symlink() or path.is_file():
            scan.entries.append((path, st.st_size, git))

    def add_tree(folder: Path, git: bool) -> None:
        for cur, dirs, files in os.walk(folder):
            here = Path(cur)
            for name in files + [d for d in dirs if (here / d).is_symlink()]:
                add(here / name, git)

    def repository(repo: Path) -> None:
        scan.repositories.append(repo)
        listing = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            check=False,
        ).stdout
        for raw in listing.split(b"\0"):
            if not raw:
                continue
            path = repo / os.fsdecode(raw).rstrip("/")
            if path.is_dir() and not path.is_symlink():
                if _is_repository(path):
                    repository(path)  # Submodule or untracked nested repository
            else:
                add(path, git=False)
        git_dir = repo / ".git"
        if git_dir.is_dir():
            add_tree(git_dir, git=True)
        else:
            add(git_dir, git=True)  # A submodule's .git file; its data is in the parent

    def plain(folder: Path) -> None:
        for cur, dirs, files in os.walk(folder):
            here = Path(cur)
            if _is_repository(here):
                repository(here)
                dirs[:] = []
                continue
            for name in files + [d for d in dirs if (here / d).is_symlink()]:
                add(here / name, git=False)

    plain(root)
    return scan


def project_tree(scan: ProjectScan, depth: int) -> str:
    """Return a tree of the scan's sizes, down to a depth below its root."""
    totals: dict[tuple[str, ...], list[int]] = {}
    for path, size, git in scan.entries:
        parts = path.relative_to(scan.root).parts
        # A .git folder is counted in the .git column of its repository, not
        # shown as a node of its own.
        if ".git" in parts:
            parts = parts[: parts.index(".git") + 1]
        for level in range(min(depth, len(parts) - 1) + 1):
            node = totals.setdefault(parts[:level], [0, 0])
            node[1 if git else 0] += size
    repos = {r.relative_to(scan.root).parts for r in scan.repositories}

    def row(key: tuple[str, ...], prefix: str, name: str) -> str:
        work, git = totals[key]
        tag = "  [git]" if key in repos else ""
        label = f"{prefix}{name}{tag}"
        return (
            f"{label:<56} {human(work + git):>8}   files {human(work):>8}"
            f"   .git {human(git):>8}"
        )

    lines = [
        row(
            (),
            "",
            f"~/{scan.root.relative_to(Path.home())}"
            if scan.root.is_relative_to(Path.home())
            else str(scan.root),
        )
    ]

    def children(key: tuple[str, ...], prefix: str) -> None:
        kids = sorted(
            (k for k in totals if len(k) == len(key) + 1 and k[:-1] == key),
            key=lambda k: -sum(totals[k]),
        )
        for n, kid in enumerate(kids):
            last = n == len(kids) - 1
            lines.append(row(kid, prefix + ("└── " if last else "├── "), kid[-1]))
            children(kid, prefix + ("    " if last else "│   "))

    children((), "")
    return "\n".join(lines)


# ── Disks and destination ──────────────────────────────────────────────────────


def partition_choices(disks: list[dict], exclude_disk: str | None) -> list[Choice]:
    """The partitions that can hold a backup, as choices."""
    choices = []
    for d in disks:
        if d["path"] == exclude_disk:
            continue
        for p in d.get("children") or []:
            if (
                p.get("fstype") in BACKUP_FS
                and p["size"] >= MIN_BACKUP_SIZE
                and p.get("uuid")
            ):
                where = ("mounted at " + mounts(p)[0]) if mounts(p) else "not mounted"
                label = f"'{p['label']}' " if p.get("label") else ""
                choices.append(
                    Choice(
                        f"{p['path']:<16} {human(p['size']):>7} {p['fstype']:<5} {label}"
                        f"on {(d.get('model') or '').strip()} ({where})",
                        value=p,
                    )
                )
    return choices


def choose_target(disks: list[dict]) -> dict:
    """Ask for the install disk and confirm it by its serial number."""
    root_disk = next(
        (d["path"] for d in disks for p in d.get("children") or [] if "/" in mounts(p)),
        None,
    )
    choices = [
        Choice(
            describe_disk(d)
            + ("   (running system)" if d["path"] == root_disk else ""),
            value=d,
        )
        for d in disks
    ]
    disk = select(
        "Install disk (all data on it is erased):",
        choices,
        default=next(
            (c for c, d in zip(choices, disks, strict=True) if d["path"] == root_disk),
            None,
        ),
    )
    if not disk.get("serial"):
        say(
            f"{disk['path']} reports no serial number, so autoinstall cannot select it reliably.",
            "fg:red bold",
        )
        raise Cancelled
    parts = disk.get("children") or []
    say(f"\n  {describe_disk(disk)}\n{describe_parts(disk)}\n", "")
    if any(p.get("fstype") in ("ntfs", "BitLocker") for p in parts):
        say(
            "  Warning: this disk contains NTFS or BitLocker partitions, "
            "which may hold Windows or data.",
            "fg:red bold",
        )
    if disk["path"] == root_disk:
        say(
            "  This disk holds the running system, as expected for a reinstall.",
            "fg:yellow",
        )
    text(
        f"All data on {disk['path']} will be erased. Enter its serial number "
        f"({disk['serial']}) to confirm:",
        validate=lambda s: (
            True if s.strip() == disk["serial"] else "The serial number does not match"
        ),
    )
    return disk


@dataclass
class Destination:
    """Where the backup is written: a folder, or a folder on a partition."""

    partition: dict | None
    folder: Path | None  # Used when partition is None

    def describe(self, name: str) -> str:
        """A one-line description of the destination."""
        if self.partition:
            p = self.partition
            return f"{p['path']} ({p['fstype']}, {human(p['size'])}) /{name}"
        return str(self.folder)


def choose_destination(
    disks: list[dict], target: dict | None, name: str
) -> Destination:
    """Ask where the backup is written."""
    parts = partition_choices(disks, target["path"] if target else None)
    if target:
        if not parts:
            say(
                "No other disk has a suitable backup partition. A backup partition requires "
                f"at least 8 GiB and one of the file systems {', '.join(sorted(BACKUP_FS))}.",
                "fg:red bold",
            )
            raise Cancelled
        return Destination(
            select("Backup partition (the installer reads the backup from it):", parts),
            None,
        )
    folder_choice = Choice(f"A folder (default: ~/{name})", value="folder")
    chosen = select("Destination of the backup:", [folder_choice, *parts])
    if chosen == "folder":
        folder = Path(text("Folder:", str(Path.home() / name))).expanduser()
        return Destination(None, folder)
    return Destination(chosen, None)


# ── Configuration ──────────────────────────────────────────────────────────────


@dataclass
class Identity:
    """The identity and locale of the reinstalled system."""

    hostname: str
    username: str
    realname: str
    password_hash: str
    locale: str
    timezone: str
    keyboard: str


@dataclass
class Plan:
    """Everything the user chose, before anything is written."""

    items: list[Item]
    destination: Destination
    passphrase: str
    target: dict | None = None
    identity: Identity | None = None
    firmware: Path | None = None
    name: str = field(default_factory=lambda: f"{socket.gethostname()}-backup")
    stamp: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S"))

    def has(self, key: str) -> bool:
        """Whether an item with this key is selected."""
        return any(i.key == key for i in self.items)


def current_defaults() -> dict[str, str]:
    """The identity and locale of the running system."""
    user = getpass.getuser()
    gecos = pwd.getpwnam(user).pw_gecos.split(",")[0]
    loc = output_or_empty(["localectl", "status"])
    m = re.search(r"X11 Layout:\s*(\S+)", loc)
    return {
        "hostname": socket.gethostname(),
        "username": user,
        "realname": gecos or user,
        "locale": os.environ.get("LANG", "en_US.UTF-8"),
        "timezone": output_or_empty(
            ["timedatectl", "show", "-p", "Timezone", "--value"]
        )
        or "Etc/UTC",
        "keyboard": m.group(1).split(",")[0] if m else "us",
    }


def ask_identity() -> Identity:
    """Ask for the identity and locale of the reinstalled system."""
    d = current_defaults()
    hostname = text(
        "Hostname:",
        d["hostname"],
        regex_validator(
            r"[a-z0-9][a-z0-9-]{0,62}", "Use lowercase letters, digits and hyphens"
        ),
    )
    username = text(
        "User name:",
        d["username"],
        regex_validator(
            r"[a-z_][a-z0-9_-]{0,31}",
            "Use lowercase letters, digits, underscores and hyphens",
        ),
    )
    realname = text("Full name:", d["realname"])
    while True:
        pw = secret(
            f"Password for {username}:",
            validate=lambda s: True if s else "A password is required",
        )
        if secret("Confirm password:") == pw:
            break
        say("The passwords do not match.", "fg:red")
    locale = text("Locale:", d["locale"])
    timezone = text(
        "Time zone:",
        d["timezone"],
        lambda s: (
            True
            if Path("/usr/share/zoneinfo", s).is_file()
            else "Unknown time zone; timedatectl list-timezones lists the valid names"
        ),
    )
    keyboard = text("Keyboard layout:", d["keyboard"])
    return Identity(
        hostname, username, realname, sha512_crypt(pw), locale, timezone, keyboard
    )


def ask_passphrase() -> str:
    """Ask for the passphrase that encrypts the backup."""
    say(
        "The bundle and the home archive are encrypted with AES-256. "
        "Restoring them requires this passphrase.",
        "",
    )
    while True:
        p1 = secret(
            "Backup passphrase:",
            validate=lambda s: True if s else "A passphrase is required",
        )
        if secret("Confirm passphrase:") == p1:
            return p1
        say("The passphrases do not match.", "fg:red")


def gather(args: argparse.Namespace) -> Plan:
    """Ask for every choice of the backup."""
    say(
        "Backup of this machine. Nothing is written before the final confirmation. "
        "Ctrl+C cancels.\n",
        "bold fg:cyan",
    )
    disks = block_devices() if sys.platform.startswith("linux") else []
    reinstall = False
    if os_id() == "ubuntu":
        reinstall = confirm(
            "Also prepare an unattended reinstall of Ubuntu?", default=False
        )
    if args.firmware and not reinstall:
        say("--firmware applies only to a reinstall; it is ignored.", "fg:yellow")

    target = choose_target(disks) if reinstall else None
    name = f"{socket.gethostname()}-backup"
    destination = choose_destination(disks, target, name)
    identity = ask_identity() if reinstall else None

    projects = None
    root = args.projects.expanduser().resolve()
    if root.is_dir():
        if not root.is_relative_to(Path.home()):
            say(
                f"{root} is outside the home folder; the project folder is skipped.",
                "fg:yellow",
            )
        else:
            print(f"Scanning {root} (files not ignored by Git)...", flush=True)
            projects = scan_projects(root)
            say("\n" + project_tree(projects, args.tree_depth) + "\n", "")
    items = available_items(reinstall, projects)
    chosen = checkbox(
        "Items to back up:",
        [Choice(i.label, value=i.key, checked=i.checked) for i in items],
    )
    selected = [i for i in items if i.key in chosen]
    passphrase = ask_passphrase()
    return Plan(
        selected,
        destination,
        passphrase,
        target,
        identity,
        args.firmware if reinstall else None,
        name,
    )


def review(plan: Plan) -> bool:
    """Show the choices and ask for the final confirmation."""
    say("\nReview", "bold fg:cyan")
    lines = [f"  Destination      : {plan.destination.describe(plan.name)}"]
    if plan.target and plan.identity:
        lines += [
            f"  Install disk     : {describe_disk(plan.target)} (erased by the installer)",
            (
                f"  Hostname, user   : {plan.identity.hostname}, {plan.identity.username} "
                f"({plan.identity.realname})"
            ),
            f"  Locale, time zone: {plan.identity.locale}, {plan.identity.timezone}",
            f"  Keyboard layout  : {plan.identity.keyboard}",
        ]
    lines.append(f"  Items            : {len(plan.items)} selected")
    say("\n".join(lines), "")
    return confirm("Write the backup?", default=False)


# ── autoinstall.yaml ───────────────────────────────────────────────────────────

LATE_SCRIPT = """\
set -u
U={user}
SRC=/mnt/backup-src/{folder}
DST=/target/home/$U/ubuntu-setup-backup
mkdir -p /mnt/backup-src
if mount -t {fstype} -o ro UUID={uuid} /mnt/backup-src 2>/dev/null; then
  if [ -d "$SRC" ]; then
    mkdir -p "$DST"
    cp -v "$SRC"/*.bundle.gpg "$SRC"/*.codes.tar.zst.gpg "$SRC"/restore.sh "$DST"/ \
      2>/dev/null || true
    # Additional firmware: added only where the installed system lacks the file.
    if [ -d "$SRC/firmware" ]; then
      cp -rnv "$SRC"/firmware/. /target/usr/lib/firmware/
    fi
  fi
  umount /mnt/backup-src
fi
true
"""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(
    str,
    lambda d, s: d.represent_scalar(
        "tag:yaml.org,2002:str", s, style="|" if "\n" in s else None
    ),
)


def build_yaml(plan: Plan) -> str:
    """Return the autoinstall configuration of a reinstall plan."""
    t, ident, part = plan.target, plan.identity, plan.destination.partition
    if t is None or ident is None or part is None:
        raise ValueError("build_yaml requires a reinstall plan")
    late = LATE_SCRIPT.format(
        user=ident.username,
        folder=plan.name,
        uuid=part["uuid"],
        fstype=MOUNT_TYPE.get(part["fstype"], part["fstype"]),
    )
    doc = {
        "autoinstall": {
            "version": 1,
            "locale": ident.locale,
            "keyboard": {"layout": ident.keyboard},
            "timezone": ident.timezone,
            "identity": {
                "hostname": ident.hostname,
                "realname": ident.realname,
                "username": ident.username,
                "password": ident.password_hash,
            },
            # The disk is selected by serial number: if it is absent, the install
            # aborts instead of using another disk.
            "storage": {
                "layout": {"name": "direct", "match": {"serial": "*" + t["serial"]}}
            },
            "updates": "all",
            "drivers": {"install": True},
            "codecs": {"install": True},
            "packages": [
                "git",
                "curl",
                "gnupg",
                "dialog",
                "rsync",
                "zsh",
                "linux-firmware",
            ],
            "late-commands": [
                late,
                (
                    f"curtin in-target -- chown -R {ident.username}:{ident.username} "
                    f"/home/{ident.username}"
                ),
                f"curtin in-target -- chsh -s /usr/bin/zsh {ident.username}",
            ],
            "shutdown": "reboot",
        }
    }
    header = (
        "#cloud-config\n"
        f"# Generated by ubuntu-setup backup.py on {time.strftime('%Y-%m-%d %H:%M')}.\n"
        f"# Installs only to {(t.get('model') or '').strip()} (serial {t['serial']}).\n"
    )
    return header + yaml.dump(doc, Dumper=_Dumper, sort_keys=False, width=1000)


# ── Writing the backup ─────────────────────────────────────────────────────────


def mount_partition(part: dict) -> Path:
    """Mount a partition, unless it is mounted, and return its mount point."""
    if mounts(part):
        return Path(mounts(part)[0])
    fs = part["fstype"]
    opts = (
        ["-o", f"uid={os.getuid()},gid={os.getgid()}"]
        if fs in ("ntfs", "exfat", "vfat")
        else []
    )
    subprocess.run(["sudo", "mkdir", "-p", str(MOUNT_POINT)], check=True)
    subprocess.run(
        [
            "sudo",
            "mount",
            "-t",
            MOUNT_TYPE.get(fs, fs),
            *opts,
            part["path"],
            str(MOUNT_POINT),
        ],
        check=True,
    )
    return MOUNT_POINT


def make_folder(path: Path) -> Path:
    """Create a folder owned by the user, with sudo when required."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        subprocess.run(["sudo", "mkdir", "-p", str(path)], check=True)
        subprocess.run(
            ["sudo", "chown", f"{os.getuid()}:{os.getgid()}", str(path)], check=True
        )
    return path


def gpg_encrypt(out: Path, passphrase_fd: int) -> list[str]:
    """The gpg command that encrypts standard input symmetrically into a file."""
    return [
        "gpg",
        "--batch",
        "--yes",
        "--quiet",
        "--symmetric",
        "--cipher-algo",
        "AES256",
        "--s2k-digest-algo",
        "SHA512",
        "--s2k-mode",
        "3",
        "--compress-algo",
        "none",
        "--pinentry-mode",
        "loopback",
        "--passphrase-fd",
        str(passphrase_fd),
        "--output",
        str(out),
    ]


def encrypt_pipeline(stages: list[list[str]], out: Path, passphrase: str) -> None:
    """Run a pipeline of commands and encrypt its output into a file."""
    read_fd, write_fd = os.pipe()
    os.write(write_fd, passphrase.encode())
    os.close(write_fd)
    procs: list[subprocess.Popen] = []
    stream = None
    for cmd in stages:
        p = subprocess.Popen(cmd, stdin=stream, stdout=subprocess.PIPE)
        if stream is not None:
            stream.close()
        stream = p.stdout
        procs.append(p)
    gpg = subprocess.run(
        gpg_encrypt(out, read_fd), stdin=stream, pass_fds=(read_fd,), check=False
    )
    os.close(read_fd)
    codes = [p.wait() for p in procs]
    # tar exits 1 when files change while it reads them: only a warning.
    if any(c > 1 for c in codes[:1]) or any(codes[1:]) or gpg.returncode:
        out.unlink(missing_ok=True)  # A partial archive cannot be restored
        raise RuntimeError(
            f"Encryption pipeline failed (exit statuses {codes}, gpg {gpg.returncode})"
        )


def stage_items(plan: Plan, stage: Path) -> None:
    """Copy the selected items into the stage folder."""
    home = Path.home()
    files = stage / "home"
    restored: list[str] = []
    private: list[str] = []
    for item in plan.items:
        if item.key == "setup":
            conf = home / ".setup.conf"
            (stage / "setup.conf").write_text(
                conf.read_text() if conf.is_file() else reconstruct_setup_conf()
            )
        elif item.key == "gpg":
            fprs = gpg_secret_fingerprints()
            # gpg may ask for each key's passphrase; the export keeps it protected.
            with (stage / "gpg-secret.asc").open("wb") as fh:
                subprocess.run(
                    ["gpg", "--armor", "--export-secret-keys", *fprs],
                    stdout=fh,
                    check=True,
                )
            with (stage / "gpg-ownertrust.txt").open("wb") as fh:
                subprocess.run(["gpg", "--export-ownertrust"], stdout=fh, check=True)
        elif item.key == "vscode":
            binary = vscode_binary()
            if binary:
                (stage / "vscode-extensions.txt").write_text(
                    output_or_empty([binary, "--list-extensions"]) + "\n"
                )
        elif item.key in APPS:
            while is_running(item.key):
                input(
                    f"{APPS[item.key][0]} is running. Close it completely, then press Enter... "
                )
        if item.key in ("setup", "gpg", "vscode", "home", "projects"):
            continue
        for rel in item.paths:
            stage_path(home / rel, files / rel, item.excludes)
            restored.append(rel)
            if item.private:
                private.append(rel)
        print(f"  {item.label}")
    (stage / "home.list").write_text("".join(f"{r}\n" for r in restored))
    (stage / "private.list").write_text("".join(f"{r}\n" for r in private))
    (stage / "meta.txt").write_text(
        f"created={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
        f"host={socket.gethostname()}\nuser={getpass.getuser()}\n"
        f"platform={sys.platform}\n"
    )


def write_home_archive(plan: Plan, dest: Path) -> None:
    """Write the encrypted archive of the home folder."""
    home = Path.home()
    print("Measuring the home folder...", flush=True)
    size = int(run(["du", "-skx", str(home)]).split()[0]) * 1024
    free = shutil.disk_usage(dest).free
    print(f"Home folder: {human(size)} before compression.")
    print(f"Free space at the destination: {human(free)}.")
    if free < size and not confirm(
        "The archive may not fit, although compression reduces its size. Continue?"
    ):
        return
    out = dest / f"home-{home.name}-{plan.stamp}.tar.zst.gpg"
    stages = [
        [
            "tar",
            "--exclude=.cache",
            "--exclude=snap/*/common/.cache",
            "--exclude=.local/share/Trash",
            "-C",
            str(home.parent),
            "-cpf",
            "-",
            home.name,
        ],
        ["zstd", "-T0", "-3", "-q"],
    ]
    if shutil.which("pv"):
        stages.insert(1, ["pv", "-s", str(size)])
    encrypt_pipeline(stages, out, plan.passphrase)
    print(f"{out}  {human(out.stat().st_size)}")


def write_projects_archive(plan: Plan, scan: ProjectScan, dest: Path) -> None:
    """Write the encrypted archive of the project folder.

    The archive stores paths relative to the home folder, so restore.sh
    extracts the projects to the same paths, which Claude Code requires to
    resume their conversations.
    """
    home = Path.home()
    out = dest / f"{socket.gethostname()}-{plan.stamp}.codes.tar.zst.gpg"
    with tempfile.NamedTemporaryFile(
        "wb", prefix="ubuntu-setup-files-", delete=False
    ) as fh:
        for path, _, _ in scan.entries:
            fh.write(os.fsencode(path.relative_to(home)) + b"\0")
        listing = fh.name
    try:
        stages = [
            [
                "tar",
                "--null",
                "--no-recursion",
                "-C",
                str(home),
                "-T",
                listing,
                "-cpf",
                "-",
            ],
            ["zstd", "-T0", "-3", "-q"],
        ]
        if shutil.which("pv"):
            stages.insert(1, ["pv", "-s", str(scan.work_size + scan.git_size)])
        encrypt_pipeline(stages, out, plan.passphrase)
    finally:
        os.unlink(listing)
    print(f"{out}  {human(out.stat().st_size)}")


def copy_firmware(src: Path | None, dest: Path) -> None:
    """Copy the subdirectories of a linux-firmware-style directory into the backup.

    Top-level files, such as WHENCE or LICENCE.* in a linux-firmware checkout,
    are skipped. Nothing is copied when no firmware directory was given.
    """
    if src is None:
        return
    out = dest / "firmware"
    for sub in sorted(
        p for p in src.iterdir() if p.is_dir() and not p.name.startswith(".")
    ):
        shutil.copytree(sub, out / sub.name, dirs_exist_ok=True)
        print(f"{sub} -> {out / sub.name}")


def write_autoinstall(plan: Plan, dest: Path) -> None:
    """Write autoinstall.yaml for a reinstall plan."""
    path = dest / "autoinstall.yaml"
    path.write_text(build_yaml(plan))
    print(path)


def execute(plan: Plan) -> int:
    """Write the backup."""
    dest_part = plan.destination.partition
    mounted_here = dest_part is not None and not mounts(dest_part)
    if dest_part is not None:
        step(f"Mounting {dest_part['path']}")
        dest = make_folder(mount_partition(dest_part) / plan.name)
    elif plan.destination.folder is not None:
        dest = make_folder(plan.destination.folder)
    else:
        raise ValueError("The plan has no destination")
    print(dest)

    step("Bundle")
    bundle = dest / f"{socket.gethostname()}-{plan.stamp}.bundle.gpg"
    with tempfile.TemporaryDirectory(prefix="ubuntu-setup-backup-") as tmp:
        stage = Path(tmp)  # mkdtemp creates the folder with mode 0700
        stage_items(plan, stage)
        encrypt_pipeline(
            [["tar", "-czf", "-", "-C", str(stage), "."]], bundle, plan.passphrase
        )
    print(f"{bundle}  {human(bundle.stat().st_size)}")
    shutil.copy2(RESTORE_SH, dest / "restore.sh")

    failures = []
    actions: list[tuple[str, Callable[[], None]]] = []
    projects = next(
        (i.scan for i in plan.items if i.key == "projects" and i.scan), None
    )
    if projects is not None:
        actions.append(
            (
                "Project folder archive",
                lambda: write_projects_archive(plan, projects, dest),
            )
        )
    if plan.has("home"):
        actions.append(("Home folder archive", lambda: write_home_archive(plan, dest)))
    if plan.target:
        actions.append(
            ("Additional firmware", lambda: copy_firmware(plan.firmware, dest))
        )
        actions.append(("autoinstall.yaml", lambda: write_autoinstall(plan, dest)))
    for label, fn in actions:
        step(label)
        try:
            fn()
        except (subprocess.CalledProcessError, RuntimeError, OSError) as e:
            say(f"Failed: {e}", "fg:red bold")
            failures.append(label)

    subprocess.run(["sync"], check=False)
    step("Done")
    subprocess.run(["ls", "-la", str(dest)], check=False)
    if failures:
        say(f"\nFailed: {', '.join(failures)}", "fg:red bold")
    unmount = (
        f" Then unmount the partition with: sudo umount {MOUNT_POINT}"
        if mounted_here
        else ""
    )
    if plan.target:
        say(
            f"""
Next steps:
  1. Verify the files listed above.{unmount}
  2. Boot the Ubuntu installer image and mount {dest_part["path"] if dest_part else ""} read-only,
     for example at /mnt/b.
  3. On the "Automated installation" screen, enter:
       file:///mnt/b/{plan.name}/autoinstall.yaml
     If the installer accepts only HTTP addresses, run "python3 -m http.server" in that folder
     and enter http://127.0.0.1:8000/autoinstall.yaml instead.
  4. After the first login, run: bash ~/ubuntu-setup-backup/restore.sh
  5. Delete autoinstall.yaml after the installation; it holds the password hash.""",
            "",
        )
    else:
        say(
            f"""
Next steps:
  1. Verify the files listed above.{unmount}
  2. On the new machine, run: bash {dest}/restore.sh""",
            "",
        )
    return 1 if failures else 0


def main() -> int:
    """Run the backup."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument(
        "--firmware",
        type=Path,
        metavar="DIR",
        help="Directory laid out like linux-firmware; for a reinstall, its "
        "subdirectories are added to /usr/lib/firmware on the new system, "
        "and existing files are kept",
    )
    ap.add_argument(
        "--projects",
        type=Path,
        metavar="DIR",
        default=Path.home() / "Codes",
        help="Project folder offered as an item (default: ~/Codes)",
    )
    ap.add_argument(
        "--tree-depth",
        type=int,
        metavar="N",
        default=2,
        help="Depth of the size breakdown of the project folder (default: 2)",
    )
    args = ap.parse_args()
    if args.firmware and not args.firmware.is_dir():
        ap.error(f"--firmware: {args.firmware} is not a directory")
    if os.geteuid() == 0:
        print(
            "Run this script as a regular user. It uses sudo only to mount a partition.",
            file=sys.stderr,
        )
        return 1
    for tool in ("gpg", "tar", "openssl", "zstd"):
        if not shutil.which(tool):
            print(f"Required tool not found: {tool}", file=sys.stderr)
            return 1
    try:
        plan = gather(args)
        if not review(plan):
            raise Cancelled
    except (Cancelled, KeyboardInterrupt):
        print("\nCancelled. Nothing was written.")
        return 1
    return execute(plan)


if __name__ == "__main__":
    sys.exit(main())

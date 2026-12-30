#!/usr/bin/env python3
"""Backup of the personalisation of a machine, with optional Ubuntu reinstall preparation.

A text user interface selects the items, the folders of the project folder,
the destination and, on Ubuntu, the reinstall settings. The script then writes an encrypted bundle that restore.sh restores on a new machine.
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
import secrets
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
from typing import ClassVar

REPO = Path(__file__).resolve().parent
REQUIREMENTS = REPO / "requirements.txt"
RESTORE_SH = REPO / "restore.sh"


def _bootstrap() -> None:
    """Re-run this script with its dependencies when they cannot be imported."""
    if all(importlib.util.find_spec(m) for m in ("textual", "yaml")):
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

import yaml
from rich.console import Console
from rich.markup import escape
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import Screen
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    Select,
    SelectionList,
    Static,
    Switch,
    Tree,
)
from textual.widgets.tree import TreeNode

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


# ── Output helpers ─────────────────────────────────────────────────────────────

CONSOLE = Console(highlight=False)


def say(msg: str, style: str = "") -> None:
    """Print a message, optionally styled."""
    CONSOLE.print(msg, style=style or None, markup=False)


def step(msg: str) -> None:
    """Print the heading of an action."""
    say(f"\n== {msg}", "bold blue")


def ask_yes_no(msg: str) -> bool:
    """Ask a yes/no question on the terminal; the default answer is no."""
    return input(f"{msg} [y/N] ").strip().lower() in ("y", "yes")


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


def available_items() -> list[Item]:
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
    items.append(
        Item(
            "home",
            "Archive of the home folder, large and slow to create",
            checked=False,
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


# ── Disks and destination ──────────────────────────────────────────────────────


@dataclass
class PartitionOption:
    """A partition that can hold a backup."""

    part: dict
    disk: str  # The path of the disk that holds the partition
    label: str


def backup_partitions(disks: list[dict]) -> list[PartitionOption]:
    """The partitions that can hold a backup."""
    options = []
    for d in disks:
        for p in d.get("children") or []:
            if (
                p.get("fstype") in BACKUP_FS
                and p["size"] >= MIN_BACKUP_SIZE
                and p.get("uuid")
            ):
                where = ("mounted at " + mounts(p)[0]) if mounts(p) else "not mounted"
                label = f"'{p['label']}' " if p.get("label") else ""
                options.append(
                    PartitionOption(
                        p,
                        d["path"],
                        f"{p['path']}  {human(p['size'])}  {p['fstype']}  {label}"
                        f"on {(d.get('model') or '').strip()} ({where})",
                    )
                )
    return options


def running_disk(disks: list[dict]) -> str | None:
    """The disk that holds the root file system of the running system."""
    return next(
        (d["path"] for d in disks for p in d.get("children") or [] if "/" in mounts(p)),
        None,
    )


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


# ── Project selection ──────────────────────────────────────────────────────────


class ProjectSelection:
    """The folders of a project scan that the user selected.

    Every folder is selected by default. Toggling a folder sets its state and
    resets the states of the folders below it. A .git folder belongs to its
    repository and is not a folder of its own.
    """

    def __init__(self, scan: ProjectScan) -> None:
        self.scan = scan
        self.overrides: dict[tuple[str, ...], bool] = {}
        self.children: dict[tuple[str, ...], set[tuple[str, ...]]] = {}
        self.own: dict[tuple[str, ...], list[int]] = {}  # Files directly in a folder
        self.folder_of: list[tuple[str, ...]] = []  # The folder of each entry
        self.repos = {r.relative_to(scan.root).parts for r in scan.repositories}
        home = Path.home()
        self.root_name = (
            f"~/{scan.root.relative_to(home)}"
            if scan.root.is_relative_to(home)
            else str(scan.root)
        )
        for path, size, git in scan.entries:
            parts = path.relative_to(scan.root).parts
            folder = parts[: parts.index(".git")] if ".git" in parts else parts[:-1]
            self.folder_of.append(folder)
            self.own.setdefault(folder, [0, 0])[1 if git else 0] += size
            for i in range(len(folder)):
                self.children.setdefault(folder[:i], set()).add(folder[: i + 1])
        self.totals = self._sum(lambda _: True)
        self.selected = self._sum(self.is_selected)

    def _sum(
        self, include: Callable[[tuple[str, ...]], bool]
    ) -> dict[tuple[str, ...], list[int]]:
        sums: dict[tuple[str, ...], list[int]] = {}
        for folder, (work, git) in self.own.items():
            if not include(folder):
                continue
            for i in range(len(folder) + 1):
                node = sums.setdefault(folder[:i], [0, 0])
                node[0] += work
                node[1] += git
        return sums

    def is_selected(self, folder: tuple[str, ...]) -> bool:
        """Whether a folder is selected, from the nearest folder with a state."""
        for i in range(len(folder), -1, -1):
            state = self.overrides.get(folder[:i])
            if state is not None:
                return state
        return True

    def state(self, key: tuple[str, ...]) -> str:
        """The selection state of a folder: "all", "some" or "none"."""
        total = sum(self.totals.get(key, (0, 0)))
        chosen = sum(self.selected.get(key, (0, 0)))
        if total == 0:
            return "all" if self.is_selected(key) else "none"
        return "all" if chosen == total else "none" if chosen == 0 else "some"

    def toggle(self, key: tuple[str, ...]) -> None:
        """Select a folder that is not fully selected, and deselect it otherwise."""
        new = self.state(key) != "all"
        n = len(key)
        self.overrides = {
            k: v for k, v in self.overrides.items() if not (len(k) > n and k[:n] == key)
        }
        self.overrides[key] = new
        self.selected = self._sum(self.is_selected)

    def sorted_children(self, key: tuple[str, ...]) -> list[tuple[str, ...]]:
        """The subfolders of a folder, largest first."""
        return sorted(
            self.children.get(key, ()), key=lambda k: -sum(self.totals.get(k, (0, 0)))
        )

    def size(self, key: tuple[str, ...] = ()) -> tuple[int, int, int]:
        """The selected size, the total size and the selected .git size of a folder."""
        work, git = self.selected.get(key, (0, 0))
        return work + git, sum(self.totals.get(key, (0, 0))), git

    def label(self, key: tuple[str, ...]) -> Text:
        """The label of a folder in the tree."""
        state = self.state(key)
        work, git = self.totals.get(key, (0, 0))
        chosen, total, _ = self.size(key)
        mark, style = {
            "all": ("[x]", "bold green"),
            "some": ("[-]", "yellow"),
            "none": ("[ ]", "dim"),
        }[state]
        text = Text()
        text.append(f"{mark} ", style=style)
        text.append(
            key[-1] if key else self.root_name, style="" if state != "none" else "dim"
        )
        if key in self.repos:
            text.append(" [git]", style="cyan")
        size = human(total) if state != "some" else f"{human(chosen)} of {human(total)}"
        text.append(f"  {size}", style="bold" if state != "none" else "dim")
        text.append(f"  files {human(work)}, .git {human(git)}", style="dim")
        return text

    def selected_scan(self) -> ProjectScan:
        """The selected part of the scan."""
        entries = [
            e
            for e, f in zip(self.scan.entries, self.folder_of, strict=True)
            if self.is_selected(f)
        ]
        repos = [
            r
            for r in self.scan.repositories
            if self.is_selected(r.relative_to(self.scan.root).parts)
        ]
        return ProjectScan(self.scan.root, entries, repos)


# ── Text user interface ────────────────────────────────────────────────────────


class CodesTree(Tree[tuple[str, ...]]):
    """A tree of the project folder in which folders are selected for the backup."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "toggle_selected", "Select folder"),
    ]

    class Changed(Message):
        """The selection of folders changed."""

    def __init__(self, selection: ProjectSelection, **kwargs) -> None:
        super().__init__(selection.label(()), data=(), **kwargs)
        self.selection = selection

    def on_mount(self) -> None:
        """Show the first level below the project folder."""
        self._populate(self.root)
        self.root.expand()

    def _populate(self, node: TreeNode[tuple[str, ...]]) -> None:
        key = node.data
        if key is None or node.children:
            return
        for child in self.selection.sorted_children(key):
            node.add(
                self.selection.label(child),
                data=child,
                allow_expand=child in self.selection.children,
            )

    def on_tree_node_expanded(self, event: Tree.NodeExpanded) -> None:
        """Add the subfolders of a folder when it is first expanded."""
        self._populate(event.node)

    def action_toggle_selected(self) -> None:
        """Toggle the selection of the folder under the cursor."""
        node = self.cursor_node
        if node is None or node.data is None:
            return
        self.selection.toggle(node.data)
        self._relabel(self.root)
        self.post_message(self.Changed())

    def _relabel(self, node: TreeNode[tuple[str, ...]]) -> None:
        if node.data is not None:
            node.set_label(self.selection.label(node.data))
        for child in node.children:
            self._relabel(child)


class BackupScreen(Screen):
    """A screen of the backup application."""

    @property
    def state(self) -> BackupApp:
        """The application, which holds the choices."""
        app = self.app
        if not isinstance(app, BackupApp):
            raise TypeError("BackupScreen requires BackupApp")
        return app

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Map the Back and Next buttons to their actions."""
        if event.button.id == "back":
            self.app.pop_screen()
        elif event.button.id == "next":
            self.action_next()

    def action_next(self) -> None:
        """Open the next screen; each screen with a Next button overrides it."""


class MainScreen(BackupScreen):
    """Items, destination and project folders."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+n", "next", "Next"),
        Binding("ctrl+q", "app.quit", "Quit"),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the items and destination beside the project tree."""
        st = self.state
        yield Header(show_clock=False)
        with Horizontal():
            with Vertical(id="left"):
                yield Label("Items", classes="title")
                yield SelectionList[str](
                    *[(i.label, i.key, i.checked) for i in st.items], id="items"
                )
                yield Label("Destination", classes="title")
                yield Select(
                    [
                        ("A folder", "folder"),
                        *[(o.label, o.part["path"]) for o in st.partitions],
                    ],
                    value="folder",
                    allow_blank=False,
                    id="dest",
                )
                yield Input(str(st.default_folder), id="folder")
                if st.ubuntu:
                    with Horizontal(id="reinstall-row"):
                        yield Switch(value=False, id="reinstall")
                        yield Label("Prepare an unattended Ubuntu reinstall")
                yield Button("Next", variant="primary", id="next")
            with Vertical(id="right"):
                yield Label("", id="codes-title", classes="title")
                yield Static(
                    "Space selects or deselects a folder. Enter expands it.",
                    classes="hint",
                )
                if st.selection is not None:
                    yield CodesTree(st.selection, id="codes")
                else:
                    yield Static("No project folder was found.")
        yield Footer()

    def on_mount(self) -> None:
        """Show the size of the selected project folders."""
        self.update_codes_title()

    def update_codes_title(self) -> None:
        """Show the size of the selected project folders above the tree."""
        sel = self.state.selection
        if sel is None:
            self.query_one("#codes-title", Label).update("Project folder")
            return
        chosen, total, git = sel.size()
        self.query_one("#codes-title", Label).update(
            f"Project folder {sel.root_name}: {human(chosen)} of {human(total)} selected "
            f"(.git {human(git)})"
        )

    def on_codes_tree_changed(self, _: CodesTree.Changed) -> None:
        """Update the size above the tree."""
        self.update_codes_title()

    def on_select_changed(self, event: Select.Changed) -> None:
        """Show the folder field only for a folder destination."""
        if event.select.id == "dest":
            self.query_one("#folder", Input).display = event.value == "folder"

    def on_switch_changed(self, event: Switch.Changed) -> None:
        """Preselect the home folder archive for a reinstall."""
        if event.switch.id == "reinstall" and event.value:
            self.query_one("#items", SelectionList).select("home")

    def action_next(self) -> None:
        """Validate the choices and open the next screen."""
        st = self.state
        st.chosen = list(self.query_one("#items", SelectionList).selected)
        value = self.query_one("#dest", Select).value
        if value == "folder":
            folder = self.query_one("#folder", Input).value.strip()
            if not folder:
                self.notify("A destination folder is required.", severity="error")
                return
            st.destination = Destination(None, Path(folder).expanduser())
        else:
            option = next(o for o in st.partitions if o.part["path"] == value)
            st.destination = Destination(option.part, None)
        switches = self.query("#reinstall")
        st.reinstall = bool(switches) and self.query_one("#reinstall", Switch).value
        if st.reinstall and st.destination.partition is None:
            self.notify(
                "A reinstall requires a partition on another disk as the destination.",
                severity="error",
            )
            return
        self.app.push_screen(ReinstallScreen() if st.reinstall else PassphraseScreen())


IDENTITY_FIELDS = [
    ("hostname", "Hostname", False),
    ("username", "User name", False),
    ("realname", "Full name", False),
    ("password", "Password", True),
    ("password2", "Confirm password", True),
    ("locale", "Locale", False),
    ("timezone", "Time zone", False),
    ("keyboard", "Keyboard layout", False),
]


class ReinstallScreen(BackupScreen):
    """Install disk and identity of the reinstalled system."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+n", "next", "Next"),
        Binding("escape", "app.pop_screen", "Back"),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the disk selection and the identity fields."""
        st = self.state
        part = st.destination.partition if st.destination else None
        dest_disk = next(
            (o.disk for o in st.partitions if part and o.part is part), None
        )
        disks = [d for d in st.disks if d["path"] != dest_disk]
        defaults = current_defaults()
        yield Header(show_clock=False)
        with VerticalScroll():
            yield Label("Install disk (all data on it is erased)", classes="title")
            yield Select(
                [
                    (
                        describe_disk(d)
                        + ("  (running system)" if d["path"] == st.root_disk else ""),
                        d["path"],
                    )
                    for d in disks
                ],
                value=st.root_disk
                if any(d["path"] == st.root_disk for d in disks)
                else Select.NULL,
                id="disk",
            )
            yield Static("", id="parts")
            yield Label("", id="challenge-label")
            yield Input(placeholder="Confirmation code", max_length=6, id="challenge")
            yield Label("New system", classes="title")
            for field_id, label, password in IDENTITY_FIELDS:
                yield Label(label)
                yield Input(defaults.get(field_id, ""), password=password, id=field_id)
            with Horizontal(classes="buttons"):
                yield Button("Back", id="back")
                yield Button("Next", variant="primary", id="next")
        yield Footer()

    challenge = ""

    def on_mount(self) -> None:
        """Describe the preselected disk."""
        self.describe_selected_disk()

    def on_select_changed(self, _: Select.Changed) -> None:
        """Describe the selected disk."""
        self.describe_selected_disk()

    def new_challenge(self, disk: dict | None) -> None:
        """Generate a new confirmation code for the selected disk.

        A new code for every selection ensures that the code typed confirms the
        disk shown, not one selected earlier.
        """
        self.challenge = f"{secrets.randbelow(10**6):06d}"
        self.query_one("#challenge", Input).value = ""
        self.query_one("#challenge-label", Label).update(
            f"Type [b]{self.challenge}[/] to confirm that {escape(disk['path'])} is erased"
            if disk
            else "Select an install disk"
        )

    def selected_disk(self) -> dict | None:
        """The selected install disk."""
        value = self.query_one("#disk", Select).value
        return next((d for d in self.state.disks if d["path"] == value), None)

    def describe_selected_disk(self) -> None:
        """Show the partitions of the selected disk and the warnings for it."""
        disk = self.selected_disk()
        self.new_challenge(disk)
        if disk is None:
            self.query_one("#parts", Static).update("")
            return
        notes = [f"Serial number: [b]{escape(disk.get('serial') or 'none')}[/]"]
        if any(
            p.get("fstype") in ("ntfs", "BitLocker") for p in disk.get("children") or []
        ):
            notes.append(
                "[b red]Warning:[/] this disk contains NTFS or BitLocker partitions, "
                "which may hold Windows or data."
            )
        if disk["path"] == self.state.root_disk:
            notes.append(
                "[yellow]This disk holds the running system, as expected for a "
                "reinstall.[/]"
            )
        if not disk.get("serial"):
            notes.append(
                "[b red]This disk reports no serial number, so autoinstall cannot "
                "select it reliably.[/]"
            )
        self.query_one("#parts", Static).update(
            escape(describe_parts(disk)) + "\n" + "\n".join(notes)
        )

    def action_next(self) -> None:
        """Validate the fields and open the passphrase screen."""
        disk = self.selected_disk()
        values = {
            f: self.query_one(f"#{f}", Input).value.strip()
            for f, _, _ in IDENTITY_FIELDS
        }
        error = None
        if disk is None:
            error = "An install disk is required."
        elif not disk.get("serial"):
            error = "The install disk reports no serial number."
        elif self.query_one("#challenge", Input).value.strip() != self.challenge:
            error = f"The confirmation code for {disk['path']} does not match."
        elif not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", values["hostname"]):
            error = "The hostname permits lowercase letters, digits and hyphens."
        elif not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", values["username"]):
            error = "The user name permits lowercase letters, digits, underscores and hyphens."
        elif not values["password"]:
            error = "A password is required."
        elif values["password"] != values["password2"]:
            error = "The passwords do not match."
        elif not Path("/usr/share/zoneinfo", values["timezone"]).is_file():
            error = (
                "Unknown time zone; timedatectl list-timezones lists the valid names."
            )
        if error or disk is None:
            self.notify(error or "An install disk is required.", severity="error")
            return
        st = self.state
        st.target = disk
        st.identity = Identity(
            values["hostname"],
            values["username"],
            values["realname"],
            sha512_crypt(values["password"]),
            values["locale"],
            values["timezone"],
            values["keyboard"],
        )
        self.app.push_screen(PassphraseScreen())


class PassphraseScreen(BackupScreen):
    """The passphrase that encrypts the backup."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+n", "next", "Next"),
        Binding("escape", "app.pop_screen", "Back"),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the two passphrase fields."""
        yield Header(show_clock=False)
        with Vertical(id="narrow"):
            yield Label("Backup passphrase", classes="title")
            yield Static(
                "The bundle and the archives are encrypted with AES-256. "
                "Restoring them requires this passphrase."
            )
            yield Input(password=True, placeholder="Passphrase", id="pass1")
            yield Input(password=True, placeholder="Confirm passphrase", id="pass2")
            with Horizontal(classes="buttons"):
                yield Button("Back", id="back")
                yield Button("Next", variant="primary", id="next")
        yield Footer()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Move from the first field to the second, then continue."""
        if event.input.id == "pass1":
            self.query_one("#pass2", Input).focus()
        else:
            self.action_next()

    def action_next(self) -> None:
        """Validate the passphrase and open the review screen."""
        p1 = self.query_one("#pass1", Input).value
        if not p1:
            self.notify("A passphrase is required.", severity="error")
            return
        if p1 != self.query_one("#pass2", Input).value:
            self.notify("The passphrases do not match.", severity="error")
            return
        self.state.passphrase = p1
        self.app.push_screen(ReviewScreen())


class ReviewScreen(BackupScreen):
    """The summary of the choices and the final confirmation."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "app.pop_screen", "Back"),
    ]

    def compose(self) -> ComposeResult:
        """Lay out the summary and the buttons."""
        plan = self.state.build_plan()
        lines = [
            f"[b]Destination[/]       {escape(plan.destination.describe(plan.name))}"
        ]
        if plan.target and plan.identity:
            ident = plan.identity
            lines += [
                (
                    f"[b]Install disk[/]      {escape(describe_disk(plan.target))} "
                    "[red](erased by the installer)[/]"
                ),
                (
                    f"[b]Hostname, user[/]    {escape(ident.hostname)}, "
                    f"{escape(ident.username)} ({escape(ident.realname)})"
                ),
                f"[b]Locale, time zone[/] {escape(ident.locale)}, {escape(ident.timezone)}",
                f"[b]Keyboard layout[/]   {escape(ident.keyboard)}",
            ]
        lines.append("")
        lines.append("[b]Items[/]")
        lines += [f"  {escape(i.label)}" for i in plan.items]
        if not plan.items:
            lines.append("  [red]None[/]")
        lines.append("")
        lines.append(
            "The backup is written after this screen closes. Progress, and any "
            "prompt for a GPG key passphrase, appear in the terminal."
        )
        yield Header(show_clock=False)
        with VerticalScroll(id="narrow"):
            yield Label("Review", classes="title")
            yield Static("\n".join(lines))
            with Horizontal(classes="buttons"):
                yield Button("Back", id="back")
                yield Button(
                    "Write the backup",
                    variant="success",
                    id="write",
                    disabled=not plan.items,
                )
        yield Footer()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Return the plan, or go back."""
        if event.button.id == "write":
            self.app.exit(self.state.build_plan())
        else:
            super().on_button_pressed(event)


class BackupApp(App[Plan | None]):
    """The interactive selection of what to back up and where."""

    TITLE = "ubuntu-setup backup"
    CSS = """
    #left { width: 50%; padding: 0 1; }
    #right { width: 50%; padding: 0 1; }
    #narrow { padding: 0 2; }
    .title { text-style: bold; color: $accent; margin-top: 1; }
    .hint { color: $text-muted; }
    #items { height: 1fr; }
    #codes { height: 1fr; }
    #reinstall-row { height: auto; margin-top: 1; }
    #reinstall-row Label { padding: 1 1; }
    #next, .buttons { margin-top: 1; }
    .buttons { height: auto; }
    .buttons Button { margin-right: 2; }
    """

    def __init__(
        self,
        args: argparse.Namespace,
        disks: list[dict],
        items: list[Item],
        selection: ProjectSelection | None,
        ubuntu: bool,
    ) -> None:
        super().__init__()
        self.args = args
        self.disks = disks
        self.items = items
        self.selection = selection
        self.ubuntu = ubuntu
        self.partitions = backup_partitions(disks)
        self.root_disk = running_disk(disks)
        self.name_ = f"{socket.gethostname()}-backup"
        self.default_folder = Path.home() / self.name_
        self.chosen: list[str] = []
        self.destination: Destination | None = None
        self.reinstall = False
        self.target: dict | None = None
        self.identity: Identity | None = None
        self.passphrase = ""

    def on_mount(self) -> None:
        """Open the main screen."""
        self.push_screen(MainScreen())

    def build_plan(self) -> Plan:
        """The plan of the current choices."""
        items = [i for i in self.items if i.key in self.chosen]
        if self.selection is not None:
            chosen, _, _ = self.selection.size()
            if chosen:
                items.append(
                    Item(
                        "projects",
                        f"Project folder {self.selection.root_name} "
                        f"({human(chosen)} selected)",
                        scan=self.selection.selected_scan(),
                    )
                )
        if self.destination is None:
            raise ValueError("No destination was chosen")
        return Plan(
            items,
            self.destination,
            self.passphrase,
            self.target if self.reinstall else None,
            self.identity if self.reinstall else None,
            self.args.firmware if self.reinstall else None,
            self.name_,
        )


def run_tui(args: argparse.Namespace) -> Plan | None:
    """Ask for every choice in the text user interface, and return the plan."""
    disks = block_devices() if sys.platform.startswith("linux") else []
    selection = None
    root = args.projects.expanduser().resolve()
    if root.is_dir() and root.is_relative_to(Path.home()):
        print(f"Scanning {root} (files not ignored by Git)...", flush=True)
        selection = ProjectSelection(scan_projects(root))
    elif root.is_dir():
        print(f"{root} is outside the home folder; the project folder is not offered.")
    ubuntu = os_id() == "ubuntu"
    if args.firmware and not ubuntu:
        print("--firmware applies only to an Ubuntu reinstall; it is ignored.")
    return BackupApp(args, disks, available_items(), selection, ubuntu).run()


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
    if free < size and not ask_yes_no(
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
            say(f"Failed: {e}", "bold red")
            failures.append(label)

    subprocess.run(["sync"], check=False)
    step("Done")
    subprocess.run(["ls", "-la", str(dest)], check=False)
    if failures:
        say(f"\nFailed: {', '.join(failures)}", "bold red")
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
        help="Project folder shown as a tree on the main screen (default: ~/Codes)",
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
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("backup.py requires an interactive terminal.", file=sys.stderr)
        return 1
    plan = run_tui(args)
    if plan is None:
        print("Cancelled. Nothing was written.")
        return 1
    return execute(plan)


if __name__ == "__main__":
    sys.exit(main())

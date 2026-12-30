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
import fnmatch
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
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, TypeVar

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
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    RadioButton,
    RadioSet,
    Select,
    SelectionList,
    Static,
    Tree,
)
from textual.widgets.tree import TreeNode

WidgetT = TypeVar("WidgetT", bound=Widget)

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
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit in ("B", "KiB") else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def plural(n: int, one: str, many: str) -> str:
    """Return the singular or plural form of a noun for a count."""
    return one if n == 1 else many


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
    return f"{d['path']:<14} {human(d['size']):>9}  {model}  [{d.get('serial') or 'no serial'}]"


def describe_parts(d: dict) -> str:
    """A description of the partitions of a disk, one per line."""
    lines = []
    for p in d.get("children") or []:
        bits = [f"{p['name']:<12}", f"{human(p['size']):>9}", p.get("fstype") or "-"]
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


def point_pinentry_at_terminal() -> None:
    """Direct gpg-agent's passphrase prompts to the terminal of this script.

    A terminal pinentry draws on the terminal that GPG_TTY names. Without it,
    gpg-agent uses the terminal it was started from, which can be another one.
    A graphical pinentry, such as pinentry-gnome3, is not affected.
    """
    if not sys.stdin.isatty():
        return
    os.environ["GPG_TTY"] = os.ttyname(sys.stdin.fileno())
    subprocess.run(
        ["gpg-connect-agent", "updatestartuptty", "/bye"],
        capture_output=True,
        check=False,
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


# Copies of the repository's VS Code settings that install.sh writes.
REPO_SETTINGS_COPIES = {
    ".config/Code - OSS/User/settings.json",
    "Library/Application Support/Code/User/settings.json",
}


def repo_provided_files() -> set[str]:
    """The paths under $HOME that the repository's dotfiles provide.

    install.sh installs these from the latest release, so a restore saves the
    backed-up copies for comparison instead of installing them: installed in
    place, a copy newer than the release would block the repository's update,
    because the release installer skips files that are newer at the destination.
    """
    trees = [REPO / "dotfiles"]
    trees.append(
        REPO / ("dotfiles_macos" if sys.platform == "darwin" else "dotfiles_debian")
    )
    provided = set(REPO_SETTINGS_COPIES)
    for tree in trees:
        if tree.is_dir():
            provided |= {
                str(f.relative_to(tree))
                for f in tree.rglob("*")
                if f.is_file() or f.is_symlink()
            }
    return provided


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
            else "Install settings (reconstructed)",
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
        items.append(
            Item(
                "dotfiles",
                "Dotfiles of this repository and local additions to them",
                dots,
            )
        )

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
class RepoStatus:
    """The local work in a Git repository that its remote does not hold."""

    changed: int = 0  # Modified, staged, deleted or renamed files
    untracked: int = 0  # Untracked files that .gitignore does not exclude
    unpushed: int = 0  # Commits of local branches that their upstreams lack
    no_upstream: int = 0  # Local branches without an upstream
    stashes: int = 0
    submodule: bool = False

    @property
    def dirty(self) -> bool:
        """Whether the working tree has changed or untracked files."""
        return bool(self.changed or self.untracked)

    @property
    def recoverable(self) -> bool:
        """Whether a clone of the remote restores everything in the repository."""
        return not (self.dirty or self.unpushed or self.no_upstream or self.stashes)


def repo_status(repo: Path) -> RepoStatus:
    """Return the local work in a repository that its remote does not hold."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
        ).stdout

    status = RepoStatus(submodule=(repo / ".git").is_file())
    for entry in git("status", "--porcelain=v1", "-z").split("\0"):
        if entry.startswith("??"):
            status.untracked += 1
        elif entry.strip():
            status.changed += 1
    for line in git(
        "for-each-ref", "--format=%(upstream)%09%(upstream:track)", "refs/heads"
    ).splitlines():
        upstream, _, track = line.partition("\t")
        if not upstream:
            status.no_upstream += 1
        elif m := re.search(r"ahead (\d+)", track):
            status.unpushed += int(m.group(1))
    status.stashes = len(git("stash", "list").splitlines())
    return status


@dataclass
class ProjectScan:
    """The files of a project folder that a backup copies."""

    root: Path
    # (path, size in bytes, whether the file belongs to a .git folder)
    entries: list[tuple[Path, int, bool]] = field(default_factory=list)
    repositories: list[Path] = field(default_factory=list)
    status: dict[Path, RepoStatus] = field(default_factory=dict)

    @property
    def work_size(self) -> int:
        """The size of the working files, excluding .git folders."""
        return sum(s for _, s, git in self.entries if not git)

    @property
    def git_size(self) -> int:
        """The size of the .git folders."""
        return sum(s for _, s, git in self.entries if git)


# Folders under the scan root that are never copied: caches and the trash.
SCAN_EXCLUDED = (".cache", ".local/share/Trash", "snap/*/common/.cache")


def _excluded(rel: str) -> bool:
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in SCAN_EXCLUDED)


def _is_repository(folder: Path) -> bool:
    return (folder / ".git").exists()


def scan_projects(root: Path, progress: bool = False) -> ProjectScan:
    """Return the files of a project folder that are not ignored by Git.

    Caches and the trash (SCAN_EXCLUDED) are skipped.
    In a Git repository, the scan takes the tracked and untracked files that
    .gitignore does not exclude, the .git folder, and nested repositories
    (submodules and untracked repositories). Outside repositories, every file
    is taken. Sockets, devices and FIFOs are skipped.
    """
    scan = ProjectScan(root)

    def add(path: Path, git: bool) -> None:
        try:
            st = os.lstat(path)  # One system call: regular files and symbolic links
        except OSError:
            return
        if stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            scan.entries.append((path, st.st_size, git))
            if progress and len(scan.entries) % 20000 == 0:
                print(
                    f"\r  {len(scan.entries):,} files",
                    end="",
                    file=sys.stderr,
                    flush=True,
                )

    def add_tree(folder: Path, git: bool) -> None:
        for cur, dirs, files in os.walk(folder):
            here = Path(cur)
            for name in files + [d for d in dirs if (here / d).is_symlink()]:
                add(here / name, git)

    def repository(repo: Path) -> None:
        scan.repositories.append(repo)
        scan.status[repo] = repo_status(repo)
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
            dirs[:] = [
                d
                for d in dirs
                if not _excluded((here / d).relative_to(root).as_posix())
            ]
            if _is_repository(here):
                repository(here)
                dirs[:] = []
                continue
            for name in files + [d for d in dirs if (here / d).is_symlink()]:
                add(here / name, git=False)

    plain(root)
    if progress:
        print(f"\r  {len(scan.entries):,} files", file=sys.stderr)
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
        self.status = {
            r.relative_to(scan.root).parts: st for r, st in scan.status.items()
        }
        # For each folder: the repositories at or below it, and those with local work.
        self.repo_counts: dict[tuple[str, ...], list[int]] = {}
        for key, st in self.status.items():
            for i in range(len(key) + 1):
                counts = self.repo_counts.setdefault(key[:i], [0, 0])
                counts[0] += 1
                counts[1] += 0 if st.recoverable else 1
        home = Path.home()
        if scan.root == home:
            self.root_name = "~"
        elif scan.root.is_relative_to(home):
            self.root_name = f"~/{scan.root.relative_to(home)}"
        else:
            self.root_name = str(scan.root)
        # String slicing instead of Path.relative_to: the home folder holds about
        # a million files, and the hierarchy is built per folder, not per file.
        prefix = len(str(scan.root).rstrip("/")) + 1
        for path, size, git in scan.entries:
            parts = tuple(str(path)[prefix:].split("/"))
            folder = parts[: parts.index(".git")] if ".git" in parts else parts[:-1]
            self.folder_of.append(folder)
            own = self.own.get(folder)
            if own is None:
                own = self.own[folder] = [0, 0]
            own[1 if git else 0] += size
        for folder in self.own:
            for i in range(len(folder)):
                self.children.setdefault(folder[:i], set()).add(folder[: i + 1])
        self.totals = self._sum(lambda _: True)
        # Hidden folders and ~/snap start unticked: the item list covers the
        # credentials, browser profiles and Claude Code data in them.
        for child in self.children.get((), ()):
            if child[0].startswith(".") or child[0] == "snap":
                self.overrides[child] = False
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
        """The label of a folder in the tree: selection, name, size and Git state."""
        state = self.state(key)
        chosen, total, _ = self.size(key)
        mark, style = {
            "all": ("[x]", "bold green"),
            "some": ("[-]", "yellow"),
            "none": ("[ ]", "dim"),
        }[state]
        dim = state == "none"
        text = Text()
        text.append(f"{mark} ", style=style)
        text.append(key[-1] if key else self.root_name, style="dim" if dim else "bold")
        size = human(total) if state != "some" else f"{human(chosen)} of {human(total)}"
        text.append(f"  {size}", style="dim")
        repo = self.status.get(key)
        if repo is not None:
            text.append("  [submodule]" if repo.submodule else "  [git]", style="cyan")
            notes = []
            if repo.dirty:
                notes.append(f"{repo.changed + repo.untracked} changed")
            if repo.unpushed:
                notes.append(f"{repo.unpushed} unpushed")
            if repo.no_upstream:
                notes.append("no upstream")
            if repo.stashes:
                notes.append(f"{repo.stashes} stashed")
            if notes:
                text.append(" " + ", ".join(notes), style="dim" if dim else "yellow")
            else:
                text.append(" clean, pushed", style="dim green")
        elif key in self.repo_counts:
            repos, unsafe = self.repo_counts[key]
            if unsafe:
                text.append(
                    f"  {unsafe} of {repos} {plural(repos, 'repository', 'repositories')} with local work",
                    style="dim" if dim else "yellow",
                )
            else:
                text.append(
                    f"  {repos} {plural(repos, 'repository', 'repositories')}, clean and pushed",
                    style="dim green",
                )
        return text

    def untick_recoverable(self) -> int:
        """Untick every repository that a clone of its remote restores; return the count."""
        keys = [
            k for k, st in self.status.items() if st.recoverable and self.is_selected(k)
        ]
        for key in keys:
            self.overrides[key] = False
        self.selected = self._sum(self.is_selected)
        return len(keys)

    def selected_scan(self) -> ProjectScan:
        """The selected part of the scan."""
        chosen = {f: self.is_selected(f) for f in self.own}
        entries = [
            e
            for e, f in zip(self.scan.entries, self.folder_of, strict=True)
            if chosen[f]
        ]
        repos = [
            r
            for r in self.scan.repositories
            if self.is_selected(r.relative_to(self.scan.root).parts)
        ]
        return ProjectScan(
            self.scan.root,
            entries,
            repos,
            {r: self.scan.status[r] for r in repos if r in self.scan.status},
        )


# ── Text user interface ────────────────────────────────────────────────────────


class CodesTree(Tree[tuple[str, ...]]):
    """A tree of the project folder in which folders are selected for the backup."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "toggle_selected", "Tick Folder"),
        Binding("right", "open_folder", "Open Folder"),
        Binding("left", "close_folder", "Close Folder"),
        Binding("u", "untick_clean", "Untick Clean Repositories"),
    ]

    class Changed(Message):
        """The selection of folders changed."""

    def __init__(self, selection: ProjectSelection, **kwargs) -> None:
        super().__init__(selection.label(()), data=(), **kwargs)
        self.selection = selection
        # A click on a label (or Enter) ticks the folder; a click on the arrow
        # opens or closes it.
        self.auto_expand = False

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

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        """Tick or untick a folder that was clicked, or chosen with Enter."""
        self._toggle(event.node)

    def action_toggle_selected(self) -> None:
        """Tick or untick the folder under the cursor."""
        if self.cursor_node is not None:
            self._toggle(self.cursor_node)

    def action_untick_clean(self) -> None:
        """Untick the repositories whose remote holds everything."""
        count = self.selection.untick_recoverable()
        self._relabel(self.root)
        self.post_message(self.Changed())
        self.notify(
            f"{count} clean, pushed repositories were unticked."
            if count
            else "No ticked repository is clean and pushed."
        )

    def action_open_folder(self) -> None:
        """Open the folder under the cursor."""
        node = self.cursor_node
        if node is not None and node.allow_expand:
            node.expand()

    def action_close_folder(self) -> None:
        """Close the folder under the cursor, or move to its parent."""
        node = self.cursor_node
        if node is None:
            return
        if node.is_expanded:
            node.collapse()
        elif node.parent is not None:
            self.move_cursor(node.parent)

    def _toggle(self, node: TreeNode[tuple[str, ...]]) -> None:
        if node.data is None:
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

    STEP = ""  # The key of the screen in BackupApp.steps()

    def on_screen_resume(self) -> None:
        """Show the step of this screen in the header."""
        steps = self.state.steps()
        if self.STEP in steps:
            n = list(steps).index(self.STEP) + 1
            self.app.sub_title = f"Step {n} of {len(steps)}: {steps[self.STEP]}"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Map the Quit, Back and Next buttons to their actions."""
        if event.button.id == "quit":
            self.state.action_request_quit()
        elif event.button.id == "back":
            self.app.pop_screen()
        elif event.button.id == "next":
            self.action_next()

    def action_next(self) -> None:
        """Open the next screen; each screen with a Next button overrides it."""


def with_tooltip(widget: WidgetT, tooltip: str) -> WidgetT:
    """Return a widget with a tooltip, for widgets whose constructor lacks one."""
    widget.tooltip = tooltip
    return widget


def nav_buttons(first: bool = False, next_button: Button | None = None) -> Vertical:
    """The error line and the Quit, Back and Next buttons of a step.

    The first step has no Back. The error line shows validation errors in
    place, above the buttons.
    """
    buttons = [Button("Quit", variant="error", id="quit")]
    if not first:
        buttons.append(Button("Back", id="back"))
    buttons.append(next_button or Button("Next", variant="primary", id="next"))
    return Vertical(
        Static("", id="error", classes="error"),
        Horizontal(*buttons, classes="buttons"),
        classes="nav",
    )


class StepScreen(BackupScreen):
    """A step of the backup, with Next, Back and Quit."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+n", "next", "Next"),
        Binding("escape", "back", "Back"),
    ]

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Hide and disable Back on the first step."""
        if action == "back" and self.is_first():
            return False
        return not (action == "next" and self.STEP == "review")

    def action_back(self) -> None:
        """Return to the previous step."""
        self.app.pop_screen()

    def is_first(self) -> bool:
        """Whether this screen is the first step."""
        return self.STEP == next(iter(self.state.steps()))

    def show_error(self, message: str) -> None:
        """Show a validation error in place, above the buttons."""
        error = self.query_one("#error", Static)
        error.update(message)
        error.display = True


class StartScreen(StepScreen):
    """The purpose of the backup: a backup only, or also an Ubuntu reinstall."""

    STEP = "start"
    AUTO_FOCUS = "#purpose"  # The control that receives the keyboard first

    def compose(self) -> ComposeResult:
        """Lay out the two purposes."""
        yield Header(show_clock=False)
        with Vertical(classes="page"):
            yield Label("Purpose", classes="title")
            with RadioSet(id="purpose", tooltip="Purpose of the backup"):
                yield RadioButton(
                    "Back up this machine", value=not self.state.reinstall
                )
                yield RadioButton(
                    "Back up this machine and prepare an unattended Ubuntu reinstall",
                    value=self.state.reinstall,
                )
            yield nav_buttons(first=self.is_first())
        yield Footer()

    def action_next(self) -> None:
        """Record the purpose and open the item list."""
        st = self.state
        reinstall = self.query_one("#purpose", RadioSet).pressed_index == 1
        st.reinstall = reinstall
        st.go_next(self.STEP)


class ItemsScreen(StepScreen):
    """The items to back up."""

    STEP = "items"
    AUTO_FOCUS = "#items"  # The control that receives the keyboard first

    def compose(self) -> ComposeResult:
        """Lay out the item list."""
        st = self.state

        def checked(item: Item) -> bool:
            if st.chosen is not None:
                return item.key in st.chosen
            return item.checked

        yield Header(show_clock=False)
        with Vertical(classes="page"):
            yield Label("Items to back up", classes="title")
            yield with_tooltip(
                SelectionList[str](
                    *[(i.label, i.key, checked(i)) for i in st.items], id="items"
                ),
                "Items written to the encrypted bundle",
            )
            yield nav_buttons(first=self.is_first())
        yield Footer()

    def action_next(self) -> None:
        """Record the ticked items and open the next step."""
        self.state.chosen = list(self.query_one("#items", SelectionList).selected)
        self.state.go_next(self.STEP)


class ProjectsScreen(StepScreen):
    """The folders of the project folder to back up."""

    STEP = "projects"
    AUTO_FOCUS = "#codes"  # The control that receives the keyboard first

    def compose(self) -> ComposeResult:
        """Lay out the folder tree."""
        st = self.state
        yield Header(show_clock=False)
        with Vertical(classes="page"):
            yield Label("", id="codes-title", classes="title")
            if st.selection is not None:
                yield with_tooltip(
                    CodesTree(st.selection, id="codes"),
                    "Folders written to the folder archive; hidden folders start unticked",
                )
            yield nav_buttons(first=self.is_first())
        yield Footer()

    def on_mount(self) -> None:
        """Show the size of the selection."""
        self.update_codes_title()

    def update_codes_title(self) -> None:
        """Show the size of the selected project folders above the tree."""
        sel = self.state.selection
        if sel is None:
            return
        chosen, total, git = sel.size()
        self.query_one("#codes-title", Label).update(
            f"Folders in {sel.root_name}: {human(chosen)} of {human(total)} ticked "
            f"(.git {human(git)})"
        )

    def on_codes_tree_changed(self, _: CodesTree.Changed) -> None:
        """Update the size above the tree."""
        self.update_codes_title()

    def action_next(self) -> None:
        """Open the next step."""
        self.state.go_next(self.STEP)


class DestinationScreen(StepScreen):
    """Where the backup is written."""

    STEP = "destination"
    AUTO_FOCUS = "#dest"  # The control that receives the keyboard first

    def compose(self) -> ComposeResult:
        """Lay out the destination choice."""
        st = self.state
        options = [(o.label, o.part["path"]) for o in st.partitions]
        if not st.reinstall:
            options.insert(0, ("A folder", "folder"))
        current = "folder" if not st.reinstall else (options[0][1] if options else None)
        if st.destination is not None:
            if st.destination.partition is not None:
                current = st.destination.partition["path"]
            elif not st.reinstall:
                current = "folder"
        yield Header(show_clock=False)
        with Vertical(classes="page"):
            yield Label("Destination", classes="title")
            if options:
                yield Select(
                    options,
                    value=current,
                    allow_blank=False,
                    id="dest",
                    tooltip="Partition on another disk, from which the installer reads the backup"
                    if st.reinstall
                    else "Folder or partition that receives the backup; a partition is mounted with sudo",
                )
            else:
                yield Static("[b red]No partition can hold the backup.[/]")
            folder = st.destination.folder if st.destination else None
            yield Label("Folder", id="folder-label")
            yield Input(
                str(folder or st.default_folder),
                id="folder",
                tooltip="Folder that receives the backup",
            )
            yield nav_buttons(first=self.is_first())
        yield Footer()

    def on_mount(self) -> None:
        """Show the folder field only for a folder destination."""
        self.sync_folder_field()

    def on_select_changed(self, _: Select.Changed) -> None:
        """Show the folder field only for a folder destination."""
        self.sync_folder_field()

    def sync_folder_field(self) -> None:
        """Show the folder field only when "A folder" is selected."""
        selects = self.query("#dest")
        value = self.query_one("#dest", Select).value if selects else None
        shown = value == "folder"
        self.query_one("#folder", Input).display = shown
        self.query_one("#folder-label", Label).display = shown

    def action_next(self) -> None:
        """Record the destination and open the next step."""
        st = self.state
        if not self.query("#dest"):
            self.show_error("No partition can hold the backup.")
            return
        value = self.query_one("#dest", Select).value
        if value == "folder":
            folder = self.query_one("#folder", Input).value.strip()
            if not folder:
                self.show_error("A destination folder is required.")
                return
            st.destination = Destination(None, Path(folder).expanduser())
        else:
            option = next(o for o in st.partitions if o.part["path"] == value)
            st.destination = Destination(option.part, None)
        st.go_next(self.STEP)


SCREENS: dict[str, Callable[[], Screen]] = {}  # Filled after the classes are defined


# (field, label, hidden input, tooltip)
IDENTITY_FIELDS = [
    ("hostname", "Hostname", False, "Hostname of the new system"),
    ("username", "User name", False, "User name of the new system"),
    ("realname", "Full name", False, "Full name of the user"),
    ("password", "Password", True, "Password of the user, stored as a SHA-512 hash"),
    ("password2", "Confirm password", True, "The password, repeated"),
    ("locale", "Locale", False, "Locale, such as en_US.UTF-8"),
    ("timezone", "Time zone", False, "Time zone, such as America/New_York"),
    ("keyboard", "Keyboard layout", False, "Keyboard layout, such as us"),
]


class ReinstallScreen(StepScreen):
    """Install disk and identity of the reinstalled system."""

    STEP = "reinstall"
    AUTO_FOCUS = "#disk"  # The control that receives the keyboard first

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
            yield Input(
                placeholder="Confirmation code",
                max_length=6,
                id="challenge",
                tooltip="Code shown above, which confirms the install disk",
            )
            yield Label("New system", classes="title")
            for field_id, label, password, tip in IDENTITY_FIELDS:
                yield Label(label)
                yield Input(
                    defaults.get(field_id, ""),
                    password=password,
                    id=field_id,
                    tooltip=tip,
                )
            yield nav_buttons()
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
            f"Confirmation code [b]{self.challenge}[/] for erasing {escape(disk['path'])}"
            if disk
            else "No install disk is selected."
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
            for f, _, _, _ in IDENTITY_FIELDS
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
            self.show_error(error or "An install disk is required.")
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
        st.go_next(self.STEP)


class PassphraseScreen(StepScreen):
    """The passphrase that encrypts the backup."""

    STEP = "passphrase"
    AUTO_FOCUS = "#pass1"  # The control that receives the keyboard first

    def compose(self) -> ComposeResult:
        """Lay out the two passphrase fields."""
        yield Header(show_clock=False)
        with Vertical(id="narrow"):
            yield Label("Backup passphrase", classes="title")
            yield Label("Passphrase")
            yield Input(
                password=True,
                id="pass1",
                tooltip="Passphrase that encrypts the bundle and the folder archive with AES-256",
            )
            yield Label("Confirm passphrase")
            yield Input(
                password=True,
                id="pass2",
                tooltip="The passphrase, repeated",
            )
            yield nav_buttons()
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
            self.show_error("A passphrase is required.")
            return
        if p1 != self.query_one("#pass2", Input).value:
            self.show_error("The passphrases do not match.")
            return
        self.state.passphrase = p1
        self.state.go_next(self.STEP)


class ReviewScreen(StepScreen):
    """The summary of the choices and the final confirmation."""

    STEP = "review"
    AUTO_FOCUS = "#write"  # The control that receives the keyboard first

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
        yield Header(show_clock=False)
        with VerticalScroll(id="narrow"):
            yield Label("Review", classes="title")
            yield Static("\n".join(lines))
            yield nav_buttons(
                next_button=Button(
                    "Write Backup",
                    variant="success",
                    id="write",
                    disabled=not plan.items,
                    tooltip="Writes the backup; progress and any GPG key passphrase prompt "
                    "appear in the terminal",
                )
            )
        yield Footer()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Return the plan, or go back."""
        if event.button.id == "write":
            self.app.exit(self.state.build_plan())
        else:
            super().on_button_pressed(event)


SCREENS.update(
    start=StartScreen,
    items=ItemsScreen,
    projects=ProjectsScreen,
    destination=DestinationScreen,
    reinstall=ReinstallScreen,
    passphrase=PassphraseScreen,
    review=ReviewScreen,
)


class QuitScreen(ModalScreen[bool]):
    """The dialog that confirms quitting without writing the backup."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Continue"),
    ]
    DEFAULT_CSS = """
    QuitScreen { align: center middle; }
    #dialog { width: 64; height: auto; padding: 1 2; border: thick $error 60%;
              background: $surface; }
    #dialog .buttons { margin-top: 1; height: auto; }
    #dialog Button { margin-right: 2; }
    """

    def compose(self) -> ComposeResult:
        """Lay out the question and the two buttons."""
        with Vertical(id="dialog"):
            yield Label("[b]Quit Without Writing the Backup?[/]")
            yield Static("Nothing has been written.")
            with Horizontal(classes="buttons"):
                yield Button("Quit", variant="error", id="confirm-quit")
                yield Button("Continue", variant="primary", id="continue")

    def on_mount(self) -> None:
        """Focus the safe choice."""
        self.query_one("#continue", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Quit, or return to the backup."""
        self.dismiss(event.button.id == "confirm-quit")

    def action_cancel(self) -> None:
        """Return to the backup."""
        self.dismiss(False)


class BackupApp(App[Plan | None]):
    """The interactive selection of what to back up and where."""

    TITLE = "ubuntu-setup Backup"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+q", "request_quit", "Quit", priority=True),
        Binding("ctrl+c", "request_quit", "Quit", show=False, priority=True),
    ]
    CSS = """
    .page { padding: 0 2; height: 1fr; }
    .title { text-style: bold; color: $accent; margin-top: 1; }
    .error { color: $error; text-style: bold; display: none; height: auto; }
    .nav { height: auto; margin-top: 1; }
    #items, #codes { height: 1fr; }
    #purpose { margin-top: 1; }
    #narrow { padding: 0 2; }
    .buttons { margin-top: 1; height: auto; }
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
        self.chosen: list[str] | None = None  # None until the item step is left
        self.destination: Destination | None = None
        self.reinstall = False
        self.target: dict | None = None
        self.identity: Identity | None = None
        self.passphrase = ""

    def on_mount(self) -> None:
        """Open the first step."""
        self.push_screen(SCREENS[next(iter(self.steps()))]())

    def steps(self) -> dict[str, str]:
        """The steps of the current choices, in order, with their titles."""
        steps: dict[str, str] = {}
        if self.ubuntu:
            steps["start"] = "purpose"
        steps["items"] = "items to back up"
        if self.selection is not None:
            steps["projects"] = "folders"
        steps["destination"] = "destination"
        if self.reinstall:
            steps["reinstall"] = "install disk and new system"
        steps["passphrase"] = "passphrase"
        steps["review"] = "review"
        return steps

    def go_next(self, step: str) -> None:
        """Open the step after the given one."""
        keys = list(self.steps())
        self.push_screen(SCREENS[keys[keys.index(step) + 1]]())

    def action_request_quit(self) -> None:
        """Ask whether to quit without writing, and quit on confirmation."""
        if isinstance(self.screen, QuitScreen):
            return

        def done(quit_now: bool | None) -> None:
            if quit_now:
                self.exit(None)

        self.push_screen(QuitScreen(), done)

    def build_plan(self) -> Plan:
        """The plan of the current choices."""
        chosen = (
            self.chosen
            if self.chosen is not None
            else [i.key for i in self.items if i.checked]
        )
        items = [i for i in self.items if i.key in chosen]
        if self.selection is not None:
            chosen, _, _ = self.selection.size()
            if chosen:
                items.append(
                    Item(
                        "projects",
                        f"Folders in {self.selection.root_name} "
                        f"({human(chosen)} ticked)",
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
    root = args.root.expanduser().resolve()
    if root.is_dir() and root.is_relative_to(Path.home()):
        print(f"Scanning {root} (files that Git does not ignore)...", flush=True)
        selection = ProjectSelection(scan_projects(root, progress=True))
    elif root.is_dir():
        print(f"{root} is outside the home folder; the folder tree is not offered.")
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
    cp -v "$SRC"/*.bundle.gpg "$SRC"/*.files.tar.zst.gpg "$SRC"/restore.sh \
      "$SRC"/README.md "$DST"/ 2>/dev/null || true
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
            # gpg-agent requests each key's passphrase for the export, which
            # keeps the key protected by it.
            point_pinentry_at_terminal()
            say("gpg requests the passphrase of each GPG key for its export.", "bold")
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
        if item.key in ("setup", "gpg", "vscode", "projects"):
            continue
        for rel in item.paths:
            stage_path(home / rel, files / rel, item.excludes)
            restored.append(rel)
            if item.private:
                private.append(rel)
        print(f"  {item.label}")
    for rel in sorted(repo_provided_files()):
        staged = files / rel
        if staged.is_file() or staged.is_symlink():
            previous = stage / "previous-dotfiles" / rel
            previous.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(previous)
    (stage / "home.list").write_text("".join(f"{r}\n" for r in restored))
    (stage / "private.list").write_text("".join(f"{r}\n" for r in private))
    (stage / "meta.txt").write_text(
        f"created={time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
        f"host={socket.gethostname()}\nuser={getpass.getuser()}\n"
        f"platform={sys.platform}\n"
    )


def write_projects_archive(plan: Plan, scan: ProjectScan, dest: Path) -> None:
    """Write the encrypted archive of the project folder.

    The archive stores paths relative to the home folder, so restore.sh
    extracts the projects to the same paths, which Claude Code requires to
    resume their conversations.
    """
    home = Path.home()
    out = dest / f"{socket.gethostname()}-{plan.stamp}.files.tar.zst.gpg"
    dest_real = dest.resolve()
    with tempfile.NamedTemporaryFile(
        "wb", prefix="ubuntu-setup-files-", delete=False
    ) as fh:
        for path, _, _ in scan.entries:
            if path.resolve().is_relative_to(dest_real):
                continue  # The backup destination itself, when it is inside the folders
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


FS_NAMES = {
    "ntfs": "NTFS",
    "vfat": "VFAT",
    "exfat": "exFAT",
    "btrfs": "Btrfs",
    "xfs": "XFS",
}


def markdown_table(header: list[str], rows: list[list[str]]) -> list[str]:
    """Return the lines of a Markdown table with aligned columns."""
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header))]

    def line(cells: list[str]) -> str:
        return (
            "| "
            + " | ".join(c.ljust(w) for c, w in zip(cells, widths, strict=True))
            + " |"
        )

    return [
        line(header),
        "| " + " | ".join("-" * w for w in widths) + " |",
        *map(line, rows),
    ]


def write_readme(plan: Plan, dest: Path, failures: list[str]) -> Path:
    """Write README.md, which describes the backup and how to restore it, beside the backup.

    The README follows the documentation style of the repository: it states its
    audience first, uses one sentence per line, and lists procedures as steps.
    """
    host, user = socket.gethostname(), getpass.getuser()
    written = time.strftime("%Y-%m-%d %H:%M")
    roles = {
        ".bundle.gpg": "The items listed below, encrypted with AES-256",
        ".files.tar.zst.gpg": "The ticked folders, encrypted with the same passphrase",
        "restore.sh": "The restore script",
        "autoinstall.yaml": "The configuration of the unattended reinstall, with the "
        "password hash without encryption",
        "firmware": "Additional firmware for the reinstalled system",
    }

    def role(name: str) -> str:
        return next((r for suffix, r in roles.items() if name.endswith(suffix)), "")

    files: list[list[str]] = []
    for path in sorted(dest.iterdir()):
        if path.name == "README.md" or not role(path.name):
            continue
        size = human(path.stat().st_size) if path.is_file() else "Folder"
        files.append([f"`{path.name}`", size, role(path.name)])
    files.append(["`README.md`", "", "This document"])
    items = [f"- {i.label}" for i in plan.items if i.key != "projects"]
    folders = next((i for i in plan.items if i.key == "projects"), None)

    lines = [
        f"# Backup of `{host}`",
        "",
        "This document is intended for the person who restores this backup, "
        + (
            "after the unattended reinstall of Ubuntu that it prepares."
            if plan.target
            else "on a new machine or on the same machine."
        ),
        (
            f"The backup was written by `backup.py` of ubuntu-setup on {written}, "
            f"from the machine `{host}` and the user `{user}`."
        ),
        "Restoring it requires the passphrase that was set when it was written.",
        "",
        "## Contents",
        "",
        *markdown_table(["File", "Size", "Contents"], files),
        "",
        "The bundle holds the following items.",
        "",
        *(items or ["- None"]),
        "",
    ]
    if folders is not None and folders.scan is not None:
        repos = len(folders.scan.repositories)
        lines += [
            (
                f"The folder archive holds {len(folders.scan.entries):,} "
                f"{plural(len(folders.scan.entries), 'file', 'files')} "
                f"({human(folders.scan.work_size + folders.scan.git_size)} before compression) "
                f"from {repos} Git {plural(repos, 'repository', 'repositories')} and other folders."
            ),
            "It omits the files that Git ignores.",
            "",
        ]
    if failures:
        lines += [
            "> [!CAUTION]",
            f"> The following parts of the backup failed: {', '.join(failures)}.",
            "> They are absent from this folder.",
            "",
        ]
    if plan.target and plan.identity and plan.destination.partition:
        t, ident, part = plan.target, plan.identity, plan.destination.partition
        fstype = MOUNT_TYPE.get(part["fstype"], part["fstype"])
        lines += [
            "## Reinstalling Ubuntu",
            "",
            (
                f"The installer erases the disk {(t.get('model') or '').strip()} "
                f"(serial number `{t['serial']}`) and installs Ubuntu for the user `{ident.username}` "
                f"on the host `{ident.hostname}`."
            ),
            "It aborts when that disk is absent.",
            "",
            "1. Boot the Ubuntu installer image, for example from a Ventoy drive.",
            (
                f"2. Mount the partition that holds this folder read-only (file system "
                f"{FS_NAMES.get(part['fstype'], part['fstype'])}, UUID `{part['uuid']}`)."
            ),
            "",
            "   ```sh",
            "   sudo mkdir -p /mnt/b",
            f"   sudo mount -t {fstype} -o ro UUID={part['uuid']} /mnt/b",
            "   ```",
            "",
            (
                "3. On the **Automated installation** screen of the installer, enter "
                f"`file:///mnt/b/{plan.name}/autoinstall.yaml`."
            ),
            (
                "   If the installer accepts only HTTP or HTTPS addresses, run "
                f"`python3 -m http.server` in `/mnt/b/{plan.name}` and enter "
                "`http://127.0.0.1:8000/autoinstall.yaml` instead."
            ),
            "4. After the installation, log in.",
            (
                "   The installer has copied the bundle, the folder archive, `restore.sh` and "
                "this document to `~/ubuntu-setup-backup`."
            ),
            "5. Run the restore script, and enter the passphrase of the backup.",
            "",
            "   ```sh",
            "   bash ~/ubuntu-setup-backup/restore.sh",
            "   ```",
            "",
            "> [!WARNING]",
            "> `autoinstall.yaml` holds the password hash without encryption.",
            "> Delete it from this folder after the installation.",
            "",
        ]
    else:
        lines += [
            "## Restoring the Backup",
            "",
            "1. Copy this folder to the machine to restore, or connect the disk that holds it.",
            "2. Run the restore script in this folder, and enter the passphrase of the backup.",
            "",
            "   ```sh",
            "   bash restore.sh               # Restores, then runs the installation",
            "   bash restore.sh --no-install  # Restores only",
            "   ```",
            "",
        ]
    lines += [
        "## After the Restore",
        "",
        (
            "- `restore.sh` saves the backed-up copies of the dotfiles that the repository "
            "provides in `~/.local/share/ubuntu-setup/previous-dotfiles/`, and writes "
            "`COMPARISON.txt` there."
        ),
        "- A restored GNOME Keyring unlocks after the next login.",
        "- The GPG keys keep their passphrases, which gpg-agent requests at first use.",
        "",
    ]
    readme = dest / "README.md"
    readme.write_text("\n".join(lines))
    return readme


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
                "Folder archive",
                lambda: write_projects_archive(plan, projects, dest),
            )
        )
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

    step("README.md")
    readme = write_readme(plan, dest, failures)
    print(readme)
    subprocess.run(["sync"], check=False)
    step("Done")
    subprocess.run(["ls", "-la", str(dest)], check=False)
    if failures:
        say(f"\nFailed: {', '.join(failures)}", "bold red")
    if mounted_here:
        say(
            f"\nUnmount the partition after verifying the files: sudo umount {MOUNT_POINT}",
            "",
        )
    say(f"\nThe instructions for restoring the backup are in {readme}:\n", "bold")
    say(readme.read_text(), "")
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
        "--root",
        type=Path,
        metavar="DIR",
        default=Path.home(),
        help="Folder shown as a tree of folders to back up (default: the home folder)",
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

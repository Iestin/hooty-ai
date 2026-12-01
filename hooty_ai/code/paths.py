"""Where things live: credential folders, external programs, and safe paths."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

# Account and project names become folder names, so only allow plain ones (no "/" or "..").
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
# New accounts are stricter: lowercase, as Code Conductor created them.
_NEW_ACCOUNT = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class UnsafePathError(ValueError):
    """A path from a request or a model points outside the folder it must stay in."""


def is_valid_name(name: str) -> bool:
    """True for a plain account or project folder name."""
    return bool(_NAME.match(name)) and ".." not in name


def is_valid_new_account(name: str) -> bool:
    return bool(_NEW_ACCOUNT.match(name))


def resolve_inside(base: Path, relative: str) -> Path:
    """`base / relative`, fully resolved, or UnsafePathError if it would leave `base`.

    Resolving first means "..", absolute paths, and symlinks can't escape.
    """
    if not relative or "\0" in relative:
        raise UnsafePathError(f"Invalid path: {relative!r}")
    root = base.resolve()
    target = (root / relative).resolve()
    if target == root or not target.is_relative_to(root):
        raise UnsafePathError(f"{relative!r} is outside {root}")
    return target


# ── Credentials ──────────────────────────────────────────────────────
# Each account keeps its own Claude Code and source control logins, as in Code Conductor.


def claude_dir(account: str) -> Path:
    return Path.home() / f".claude-{account}"


def gh_dir(account: str) -> Path:
    return Path.home() / ".config" / f"gh-{account}"


def glab_dir(account: str) -> Path:
    return Path.home() / ".config" / f"glab-{account}"


# ── External programs ────────────────────────────────────────────────

# Services (launchd, systemd) start with a minimal PATH, so also look in the usual places.
_EXTRA_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")


def find_bin(name: str) -> str | None:
    """Full path of a program, or None if it isn't installed."""
    home = Path.home()
    candidates = [home / ".npm-global" / "bin" / name, home / ".local" / "bin" / name]
    candidates += [Path(d) / name for d in _EXTRA_BIN_DIRS]
    found = shutil.which(name)
    if found:
        return found
    return next((str(p) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


def command(name: str) -> str:
    """What to run for a program: its full path if found, else the bare name."""
    return find_bin(name) or name


def build_env(account: str) -> dict[str, str]:
    """Environment that points Claude Code and gh at the account's credential folders."""
    env = os.environ.copy()
    home = Path.home()
    extra = [str(home / ".npm-global" / "bin"), str(home / ".local" / "bin"), *_EXTRA_BIN_DIRS]
    current = env.get("PATH", "")
    missing = [p for p in extra if p not in current.split(":")]
    env["PATH"] = ":".join(missing) + (":" + current if current else "")
    env["CLAUDE_CONFIG_DIR"] = str(claude_dir(account))
    env["GH_CONFIG_DIR"] = str(gh_dir(account))
    return env

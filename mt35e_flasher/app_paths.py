"""Writable data directory for backups/logs/profiles (portable Windows build).

In a frozen PyInstaller package the current working directory can be anything
(desktop shortcut, C:\\Windows\\System32, Program Files).  The data root is
chosen in this order:

1. ``MT35E_DATA_DIR`` environment variable (if writable);
2. package root (parent of ``GUI``/``CLI``) when frozen, otherwise cwd;
3. executable directory when frozen;
4. ``%LOCALAPPDATA%\\MT35E-Flasher`` on Windows, ``~/.local/share/mt35e-flasher``
   elsewhere.

In a normal source checkout ``resolve_data_root()`` returns cwd, preserving
the documented relative ``backups/``/``logs/`` layout and tests.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

APP_DIR_NAME = "MT35E-Flasher"
DATA_DIR_ENV = "MT35E_DATA_DIR"


def is_writable_dir(path: Path) -> bool:
    """Return True if *path* exists/is creatable and accepts a probe file."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".mt35e_write_test_{os.getpid()}_{time.time_ns()}.tmp"
        try:
            probe.write_bytes(b"probe")
        finally:
            try:
                probe.unlink()
            except OSError:
                pass
        return True
    except OSError:
        return False


def _fallback_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_DIR_NAME
        return Path.home() / APP_DIR_NAME
    return Path.home() / ".local" / "share" / "mt35e-flasher"


def _candidate_roots() -> list[Path]:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        parent = exe.parent
        if parent.name.lower() in ("gui", "cli"):
            candidates.append(parent.parent)
        candidates.append(parent)
        candidates.append(Path.cwd())
    else:
        candidates.append(Path.cwd())
    return candidates


def resolve_data_root() -> Path:
    """Pick a writable root for backups/logs/profiles; create fallback if needed."""
    env = os.environ.get(DATA_DIR_ENV, "").strip()
    if env:
        candidate = Path(env).expanduser()
        if is_writable_dir(candidate):
            return candidate
    for candidate in _candidate_roots():
        if is_writable_dir(candidate):
            return candidate
    fallback = _fallback_root()
    try:
        fallback.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return fallback


def data_subdir(name: str, *, root: str | Path | None = None) -> Path:
    """Return (and create) ``<data_root>/<name>``."""
    base = Path(root).expanduser() if root is not None else resolve_data_root()
    path = base / name
    path.mkdir(parents=True, exist_ok=True)
    return path

def default_backups_dir() -> Path:
    """Default backup directory: ``backups`` in source, data root when frozen."""
    if getattr(sys, "frozen", False):
        return data_subdir("backups")
    return Path("backups")

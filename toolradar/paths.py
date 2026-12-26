"""Where ToolRadar keeps its data.

All mutable state lives under one root so backup/move is trivial.
Default: %LOCALAPPDATA%\\ToolRadar (Windows) or ~/.toolradar elsewhere.
Override with TOOLRADAR_HOME (used by tests and portable installs).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def home() -> Path:
    override = os.environ.get("TOOLRADAR_HOME")
    if override:
        root = Path(override).expanduser()
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        root = Path(base) / "ToolRadar"
    else:
        root = Path.home() / ".toolradar"
    root.mkdir(parents=True, exist_ok=True)
    return root


def config_file() -> Path:
    return home() / "config.json"


def db_file() -> Path:
    return home() / "toolradar.db"


def log_file() -> Path:
    return home() / "logs" / "toolradar.log"


def download_dir() -> Path:
    """Where downloaded release assets / cloned repos go.

    Kept outside the home root by default so tools live where users expect
    (Documents\\ToolRadar) and survive an app reinstall.
    """
    override = os.environ.get("TOOLRADAR_DOWNLOADS")
    if override:
        d = Path(override).expanduser()
    elif os.name == "nt":
        d = Path.home() / "Documents" / "ToolRadar"
    else:
        d = Path.home() / "ToolRadar"
    d.mkdir(parents=True, exist_ok=True)
    return d


def which(name: str) -> str | None:
    """Find an executable on PATH (Windows aware)."""
    exts = [""]
    if os.name == "nt":
        exts = [".exe", ".cmd", ".bat", ""]
    for p in os.environ.get("PATH", "").split(os.pathsep):
        for ext in exts:
            c = Path(p) / (name + ext)
            if c.is_file():
                return str(c)
    return None


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Directory that contains the app's read-only resources (ui, cli, assets)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent

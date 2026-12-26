"""Desktop launcher for ToolRadar.

The native window lives in apps/shell (C# WinForms + WebView2). This module
keeps the old CLI entry point (`python -m toolradar.cli desktop`) working:
it builds the shell if needed and starts it.

Why not PowerShell/WinForms anymore: the WebView2 SDK loaded from Office
add-ins failed controller creation with ERROR_BUSY (0x800700AA); a clean
.NET 8 project with the official NuGet package works with the same runtime.
See docs/DECISIONS.md ADR-002.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import paths

SHELL_DIR = "apps/shell"
EXE_REL = Path("bin") / "Debug" / "net8.0-windows" / "ToolRadar.exe"


def shell_exe() -> Path | None:
    root = paths.app_root() / SHELL_DIR
    for rel in (Path("bin/Debug/net8.0-windows/ToolRadar.exe"),
                Path("bin/Release/net8.0-windows/ToolRadar.exe")):
        cand = root / rel
        if cand.is_file():
            return cand
    return None


def build_shell() -> Path | None:
    root = paths.app_root() / SHELL_DIR
    csproj = root / "ToolRadarShell.csproj"
    if not csproj.is_file():
        return None
    dotnet = paths.which("dotnet") or "dotnet"
    print("ToolRadar 桌面壳尚未构建，正在 dotnet build（首次需要还原 WebView2 包）…")
    proc = subprocess.run([dotnet, "build", "-c", "Debug", "-v", "q"], cwd=str(root))
    if proc.returncode != 0:
        print("构建失败。请确认已安装 .NET 8 SDK。")
        return None
    return shell_exe()


def start_desktop(port: int = 8765) -> int:
    exe = shell_exe() or build_shell()
    if not exe:
        print("无法找到或构建桌面壳。可以改用网页界面：python -m toolradar.cli serve")
        return 1
    env = os.environ.copy()
    env["TOOLRADAR_ROOT"] = str(paths.app_root())
    # Port selection is handled inside the shell (it starts the API itself
    # with --port 0); the --port argument is kept for backwards compatibility.
    proc = subprocess.Popen([str(exe)], env=env)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        proc.kill()
        return 0

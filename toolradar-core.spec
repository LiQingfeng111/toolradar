# PyInstaller spec: one executable that serves both the UI (--serve) and MCP (--mcp).
# Build from the repo root:  pyinstaller --noconfirm --clean toolradar-core.spec
# Output: dist/toolradar-core.exe  (copied next to the C# shell by build.ps1)
import os
import sys

ROOT = os.path.abspath(os.getcwd())

a = Analysis(
    [os.path.join(ROOT, "toolradar", "daemon.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[
        (os.path.join(ROOT, "ui"), "ui"),
    ],
    hiddenimports=[
        "toolradar.server", "toolradar.db", "toolradar.config",
        "toolradar.collect", "toolradar.recommend", "toolradar.matcher",
        "toolradar.downloads", "toolradar.detail", "toolradar.github",
        "toolradar.scheduler", "toolradar.playbook", "toolradar.mcp",
        "toolradar.updates",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="toolradar-core",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,          # --serve/--mcp talk on stdio; the C# shell hides the window
)

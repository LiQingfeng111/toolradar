# ToolRadar desktop shell (C# WinForms + WebView2)

The native window that hosts the local UI (`ui/`). It does three things:

1. starts the Python backend (`python -m toolradar.cli serve --port 0`),
2. reads the port + per-launch token handshake (a JSON line on the child's
   stdout), and points WebView2 at `http://127.0.0.1:<port>/#token=<token>`,
3. adds the desktop-only affordances: back / reload / open download folder,
   and inherits the same database the CLI and MCP use.

Everything else (discovery, scoring, download, usage hints, matching) lives
in the Python core. Swapping this shell does not touch the UI or the core.

## Build

Requires .NET 8 SDK (Windows). NuGet restores `Microsoft.Web.WebView2`.

```bat
cd apps\shell
dotnet build -c Release
```

Output: `bin\Release\net8.0-windows\ToolRadar.exe`.

Run it from the repo root (the shell locates the repo by walking up to find
`toolradar/cli.py`; or set `TOOLRADAR_ROOT`).

## Why not Tauri

The machine has no Rust toolchain; installing one just to ship a shell would
slow down every iteration. WinForms + WebView2 reuses the Edge WebView2
runtime that Windows already ships and reaches the same end state (a single
native window around the web UI).

## Why not the earlier PowerShell/WinForms attempt

The first attempt used PowerShell to host WinForms. It could not create a
WebView2 controller (`ERROR_BUSY`, 0x800700AA) because the runtime was loaded
from an Office add-in SDK assembly and the PowerShell process chain left the
user-data folder busy. A clean .NET 8 project with the official NuGet package
and a dedicated `%LOCALAPPDATA%\ToolRadar\webview2-data` folder initializes
without trouble (verified with a minimal probe and then this shell).

## Notes

- The token is passed in the URL fragment (`#token=...`), which is not sent
  to servers or written to server logs. The local API also accepts the
  `X-ToolRadar-Token` header.
- `TOOLRADAR_HOME` / `TOOLRADAR_DOWNLOADS` / `TOOLRADAR_TOKEN` are inherited
  from the parent process; otherwise the defaults (`%LOCALAPPDATA%\ToolRadar`,
  `Documents\ToolRadar`) apply - identical to the CLI.
- The shell logs navigation results to `%TEMP%\toolradar-shell.log` for
  troubleshooting.

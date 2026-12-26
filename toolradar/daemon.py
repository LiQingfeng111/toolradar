"""Packaged sidecar entry point (PyInstaller).

We compile the Python core into one executable (``toolradar-core.exe``) and
ship it next to the C# shell. That removes the "user must install Python"
requirement for the packaged build (ADR-007).

This module plays two roles in one binary so the number of frozen
executables stays at one:

- ``--serve``: start the local API server (same as ``cli serve``), print the
  human URL line and the JSON handshake line, stay alive.
- ``--mcp``: stdio MCP server (same as ``cli mcp``).

Paths: when frozen, read-only resources (ui/, assets) live under
``sys._MEIPASS``; the spec collects the whole ``ui`` folder there. ``paths``
already points ``app_root()`` at ``sys._MEIPASS`` when frozen.
"""
from __future__ import annotations

import json
import os
import sys

# PyInstaller runs this file as a top-level script (not as a package module),
# so relative imports fail when frozen. Absolute imports of the package work
# in both modes because the repo root (or _MEIPASS) is on sys.path.
_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)


def _serve() -> int:
    from toolradar import server
    httpd = server.make_server(0)
    url = f"http://127.0.0.1:{server.STATE['port']}/#token={server.STATE['token']}"
    handshake = os.environ.get("TOOLRADAR_HANDSHAKE", "")
    if handshake:
        tmp = handshake + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"port": server.STATE["port"], "token": server.STATE["token"]}, f)
        os.replace(tmp, handshake)
    print(url, flush=True)
    print(json.dumps({"port": server.STATE["port"], "token": server.STATE["token"]}), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _mcp() -> int:
    from toolradar import mcp
    return mcp.main()


def _gui() -> int:
    # Running the frozen binary with no mode flag: be a no-op so a
    # double-click doesn't flash a console window.
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--serve" in argv:
        return _serve()
    if "--mcp" in argv:
        return _mcp()
    return _gui()


if __name__ == "__main__":
    sys.exit(main())

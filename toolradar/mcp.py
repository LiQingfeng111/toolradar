"""Minimal stdio MCP server (JSON-RPC 2.0, one message per line).

Why a home-grown MCP implementation instead of the official SDK:
- The official Python SDK would add a dependency chain; this server needs
  only two tools and no HTTP. The MCP stdio transport is newline-delimited
  JSON-RPC, simple enough to implement in ~100 lines.
- Keeping it dependency-free means it works with the same Python that
  runs the app, even in a frozen build.

Tools exposed:
- toolradar_search(text, limit): match local tool inventory against a task
- toolradar_download(full_name, kind): download a tool (release/source)
Protocol methods: initialize, tools/list, tools/call, ping.
"""
from __future__ import annotations

import json
import sys
from typing import Any

from . import db, downloads, matcher
from .config import Config

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "toolradar", "version": "0.1.0"}


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _ok(msg_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _err(msg_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


TOOLS = [
    {
        "name": "toolradar_search",
        "description": (
            "在本地 ToolRadar 工具库中按当前任务描述查找相关 GitHub 开源工具。"
            "当用户在任务中提到需要某种功能时调用，返回最相关的工具及理由。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "当前任务描述，可以中英文混用"},
                "limit": {"type": "integer", "default": 3},
            },
            "required": ["text"],
        },
    },
    {
        "name": "toolradar_download",
        "description": "下载一个 GitHub 工具到本机（release 安装包或 source 源码克隆），并生成使用说明。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "full_name": {"type": "string", "description": "owner/repo"},
                "kind": {"type": "string", "enum": ["release", "source"], "default": "source"},
            },
            "required": ["full_name"],
        },
    },
    {
        "name": "toolradar_list",
        "description": "列出本地工具库中当前排名最高的推荐工具。",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10}},
        },
    },
]


def _tool_text(payload: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
            "isError": False}


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    cfg = Config.load()
    if name == "toolradar_search":
        items = matcher.match(str(args.get("text") or ""), cfg.data,
                              limit=int(args.get("limit") or 3))
        return _tool_text({"items": items})
    if name == "toolradar_download":
        kind = args.get("kind") or "source"
        res = downloads.trigger(str(args.get("full_name") or ""), kind, cfg)
        return _tool_text(res)
    if name == "toolradar_list":
        conn = db.connect()
        try:
            rows = conn.execute("SELECT full_name, description, language, stars, score FROM repos WHERE dismissed=0 "
                                "ORDER BY score DESC LIMIT ?", (int(args.get("limit") or 10),)).fetchall()
            return _tool_text({"items": [dict(r) for r in rows]})
        finally:
            conn.close()
    raise ValueError(f"unknown tool: {name}")


def handle(msg: dict[str, Any]) -> None:
    method = msg.get("method", "")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        _ok(msg_id, {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                     "serverInfo": SERVER_INFO})
    elif method == "notifications/initialized" or method.startswith("notifications/"):
        return  # notifications get no reply
    elif method == "ping":
        _ok(msg_id, {})
    elif method == "tools/list":
        _ok(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        try:
            _ok(msg_id, call_tool(params.get("name", ""), params.get("arguments") or {}))
        except Exception as e:  # noqa: BLE001
            _ok(msg_id, {"content": [{"type": "text", "text": f"错误: {e}"}], "isError": True})
    else:
        if msg_id is not None:
            _err(msg_id, -32601, f"method not found: {method}")


def main() -> int:
    db.init()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            _err(None, -32700, "parse error")
            continue
        if isinstance(msg, dict):
            handle(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())

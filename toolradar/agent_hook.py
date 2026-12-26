"""Agent hook helper: "before you build it, check GitHub".

The idea: when an agent (Claude Code / Codex / any tool runner) starts a
task, it should be reminded that a similar tool may already exist. This
module prints a ready-to-paste hook configuration and implements the hook
body: read the task text from argv/stdin, ask the local index, print a short
reminder + the best matches.

No network, no API key, does not block the task: when nothing matches it
prints nothing and exits 0.
"""
from __future__ import annotations

import json
import sys


def _matches(text: str, limit: int = 3):
    from . import matcher
    return matcher.match(text, {"agent": {"min_score": 0.8}}, limit=limit)


def check_text(text: str, limit: int = 3) -> dict:
    """Pure function used by the CLI and tests: returns a non-blocking hint."""
    text = (text or "").strip()
    if not text:
        return {"hint": "", "matches": []}
    hits = _matches(text, limit)
    if not hits:
        return {"hint": "", "matches": []}
    lines = ["GitHub 上已有类似实现，可直接参考："]
    for h in hits:
        lines.append(f"- {h['full_name']} ★{h.get('stars', 0)} — {h.get('description') or ''} "
                     f"({h.get('html_url') or ''})")
    return {"hint": "\n".join(lines), "matches": hits}


def claude_code_hook_config() -> dict:
    """Hook snippet for Claude Code (runs `toolradar hook` on each prompt)."""
    return {
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [{"type": "command", "command": "python -m toolradar.cli hook"}]}
            ]
        }
    }


def codex_hook_config() -> dict:
    """Minimal config for Codex-style runners (pre-task command)."""
    return {
        "pre_task": {"command": "python -m toolradar.cli hook",
                     "env": {"TOOLRADAR_HOOK": "1"},
                     "on_error": "ignore"}
    }


def print_config(which: str = "all") -> int:
    which = (which or "all").lower()
    out = {}
    if which in ("all", "claude", "claude-code"):
        out["claude_code"] = claude_code_hook_config()
    if which in ("all", "codex"):
        out["codex"] = codex_hook_config()
    if which in ("all", "generic"):
        out["generic"] = {"command": "python -m toolradar.cli hook",
                          "stdin": "task description",
                          "exit_code": "0 always (never blocks the task)"}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--config" in argv:
        i = argv.index("--config")
        which = argv[i + 1] if i + 1 < len(argv) else "all"
        return print_config(which)
    # The hook is opt-in: without TOOLRADAR_HOOK=1 it prints nothing, so
    # installing the snippet never changes normal agent behavior.
    import os
    if os.environ.get("TOOLRADAR_HOOK") not in ("1", "true", "yes"):
        return 0
    text = " ".join(a for a in argv if not a.startswith("--"))
    if not text and not sys.stdin.isatty():
        try:
            text = sys.stdin.read(4000)
        except Exception:
            text = ""
    res = check_text(text)
    if res["hint"]:
        print(res["hint"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

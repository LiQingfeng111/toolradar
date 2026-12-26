"""Download playbook: pick between a release installer and source, run it,
and tell the user (or their agent) what to do next.

Why a separate module:
- The "download then use" promise has two halves. downloads.py *fetches*;
  this module *decides* what the user should run and records enough state
  that the agent hint and the detail view can point at one playbook.
- Keeping it pure-function makes it testable without network/disk.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Playbook:
    full_name: str
    kind: str                      # "release" | "source"
    path: str                      # downloaded file or cloned directory
    hints_path: str = ""
    stacks: list[dict[str, Any]] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    archive: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "full_name": self.full_name, "kind": self.kind, "path": self.path,
            "hints_path": self.hints_path, "stacks": self.stacks,
            "commands": self.commands, "archive": self.archive, "notes": self.notes,
        }

    def first_steps(self) -> list[str]:
        """Up to 3 concrete commands, most specific first."""
        out: list[str] = []
        arch = self.archive or {}
        run = arch.get("run") or []
        if arch.get("kind") == "exe" and run:
            out.append(f"直接运行：{self.path}")
        elif run:
            # a zip with a single obvious executable
            exe = next((r for r in run if r.lower().endswith(".exe")), None)
            if exe:
                out.append(f"解压后运行：{exe}")
        for st in self.stacks[:2]:
            if st.get("install"):
                out.append(f"{st['name']} 安装：{st['install']}")
            if st.get("run"):
                out.append(f"{st['name']} 运行：{st['run']}")
        # README-extracted commands are a fallback only when no direct run
        # target exists; otherwise they'd show build-from-source commands to
        # someone who just downloaded a ready-made .exe.
        if not out:
            for c in self.commands[:2]:
                out.append(c)
        seen, uniq = set(), []
        for s in out:
            if s not in seen:
                seen.add(s)
                uniq.append(s)
        return uniq[:3]


def from_trigger_result(res: dict[str, Any]) -> Playbook | None:
    """Build a Playbook from the dict returned by downloads.trigger."""
    if not res or not res.get("ok"):
        return None
    h = res.get("hints") or {}
    return Playbook(
        full_name=h.get("full_name", ""),
        kind=res.get("kind") or ("source" if "stacks" in h else "release"),
        path=res.get("path") or h.get("root", ""),
        hints_path=h.get("hints_path", ""),
        stacks=h.get("stacks") or [],
        commands=h.get("commands") or [],
        archive=h.get("archive"),
    )

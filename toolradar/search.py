"""Search the local index with the BM25 matcher.

Lightweight wrapper so the UI's search box and the agent hook share one code
path (`matcher.match`). No network, no model.
"""
from __future__ import annotations

from typing import Any

from . import db, matcher


def search(q: str, limit: int = 30, conn=None) -> list[dict[str, Any]]:
    if not (q or "").strip():
        return []
    own = conn is None
    conn = conn or db.connect()
    try:
        return matcher.match(q, {"agent": {"min_score": 0}}, limit=limit, conn=conn)
    finally:
        if own:
            conn.close()

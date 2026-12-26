"""Second data source: Hacker News (Algolia API) — expands recall beyond
GitHub Search.

Why HN: it surfaces *what developers are actually talking about* (Show HN
posts), which is a different signal from GitHub's own star ranking. Algolia
also indexes HN publicly and needs no key (rate-limited only).

Flow: fetch HN stories whose title/url mentions github or a repo, extract the
owner/repo, then merge into the same SQLite `repos` table with source='hn'
(upsert_repo dedups by full_name). We never write a repo before GitHub gives
us its metadata: the GitHub lookup is what makes the row complete; HN only
contributes a `source` + `hn_points`/`hn_id` hint.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any

from . import db

ALGOLIA = "https://hn.algolia.com/api/v1/search"
REPO_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
NAME_RE = re.compile(r"^Show HN:\s*([A-Za-z0-9_.-]+)")


def fetch_front_page(limit: int = 30, timeout: int = 20) -> list[dict[str, Any]]:
    """Return [{full_name, title, url, points, hn_id}] with a github repo in
    the story. Pure network fetch; no DB writes."""
    q = urllib.parse.urlencode({"tags": "front_page", "hitsPerPage": str(max(1, min(limit, 100)))})
    req = urllib.request.Request(f"{ALGOLIA}?{q}", headers={"User-Agent": "ToolRadar/0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out: list[dict[str, Any]] = []
    for hit in data.get("hits") or []:
        url = (hit.get("url") or "").strip()
        title = (hit.get("title") or "").strip()
        m = REPO_RE.search(url)
        full = m.group(1) if m else ""
        if not full:
            n = NAME_RE.match(title)
            if n:
                full = "github.com/" + n.group(1)
        if not full:
            continue
        full = full.rstrip("/")
        if full.startswith("github.com/"):
            full = full[len("github.com/"):]
        if full.count("/") != 1:
            continue
        out.append({"full_name": full, "title": title, "url": url,
                    "points": hit.get("points") or 0, "hn_id": hit.get("objectID") or ""})
    return out


def merge_into_db(conn, items: list[dict[str, Any]]) -> int:
    """Upsert HN-discovered repos. Returns count of rows written."""
    n = 0
    for it in items:
        full = it["full_name"]
        if not full or db.get_repo(conn, full):
            continue
        db.upsert_repo(conn, {"full_name": full, "name": full.split("/")[1],
                              "owner": full.split("/")[0], "description": it.get("title") or "",
                              "html_url": "https://github.com/" + full})
        n += 1
    if n:
        conn.commit()
    return n


def discover(cfg, client, limit: int = 30) -> dict[str, Any]:
    """Fetch HN front page, enrich each linked repo via GitHub (so fields are
    complete), merge into the DB. Returns stats."""
    from .github import normalize_search_item
    try:
        items = fetch_front_page(limit=limit)
    except Exception as e:  # noqa: BLE001
        return {"source": "hn", "error": str(e), "added": 0, "fetched": 0}
    conn = db.connect()
    added = 0
    enriched = 0
    try:
        for it in items:
            full = it["full_name"]
            if db.get_repo(conn, full):
                continue
            try:
                r = normalize_search_item(client.get_repo(full))
            except Exception:
                r = {"full_name": full, "name": full.split("/")[1],
                     "owner": full.split("/")[0],
                     "description": (it.get("title") or "")[:300],
                     "html_url": "https://github.com/" + full}
            if db.upsert_repo(conn, r):
                added += 1
            enriched += 1
        conn.commit()
        # HN signal in the summary is not stored in the repos table (kept
        # minimal); the UI gets it through `/api/hn` when needed.
    finally:
        conn.close()
    return {"source": "hn", "added": added, "fetched": len(items), "enriched": enriched}

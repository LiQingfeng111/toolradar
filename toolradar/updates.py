"""Update inbox: for every tool the user downloaded, check whether a newer
version exists, and fetch the release announcements (notes).

Why a separate module:
- The "update" tab is about *installed* tools, not the discovery feed. It has
  its own state (installed table), its own polling (GitHub releases), and its
  own notion of "already seen".
- Installed state is recorded at download time (downloads.trigger); this
  module only reads it and refreshes against the release feed.

Semantics:
- release-downloaded tools: compare latest tag against the tag at download
  time (installed.tag). A different latest tag -> update available.
- source-cloned tools: compare the latest commit sha of the default branch
  against the recorded `source_sha` (git rev-parse HEAD at clone time).
  If the repo has releases, the release tag alone isn't enough for source
  users (their code is a git checkout), so we compare commit sha first and
  fall back to tag.
- Announcements: the release body of the latest (and the previous) releases,
  trimmed to a readable length, stored as JSON.
"""
from __future__ import annotations

import json
import subprocess
import time
from typing import Any

from . import db, paths
from .config import Config
from .github import GitHubClient, GitHubError

NOTES_MAX = 2000


def record_installed(full_name: str, kind: str, asset_name: str = "", tag: str = "",
                     local_path: str = "", source_sha: str = "") -> None:
    """Called by downloads.trigger after a successful download (same connection
    is NOT shared: record_installed opens its own — callers are at the end of
    the transaction, a short SQLite write is fine)."""
    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO installed(full_name, kind, asset_name, tag, local_path,
                   installed_at, last_checked, latest_tag, announcements, update_seen)
               VALUES(?,?,?,?,?,?,?,?,?,0)
               ON CONFLICT(full_name) DO UPDATE SET
                   kind=excluded.kind, asset_name=excluded.asset_name, tag=excluded.tag,
                   local_path=excluded.local_path, installed_at=excluded.installed_at,
                   last_checked='', latest_tag='', announcements='', update_seen=0""",
            (full_name, kind, asset_name, tag, local_path, db.now_iso(), "", "", ""),
        )
        if source_sha:
            db.set_meta(conn, f"source_sha:{full_name}", source_sha)
        conn.commit()
    finally:
        conn.close()


def _git_head(repo_dir: str) -> str:
    try:
        out = subprocess.run(["git", "-C", repo_dir, "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=15)
        return out.stdout.strip()[:40] if out.returncode == 0 else ""
    except Exception:
        return ""


def _trim_notes(text: str) -> str:
    """Keep release notes readable in the UI.

    Release bodies are Markdown with badges, images and long links; raw
    Markdown in a <pre> looks like noise. We strip images, badge links,
    HTML comments, collapse whitespace, and keep plain bullet text.
    """
    import re
    t = (text or "").strip()
    t = re.sub(r"<img[^>]*>", "", t)
    # Any Markdown link (with optional title): keep its label if any.
    # This must run BEFORE the generic [text](url) rule below, otherwise
    # `[x](url "title")` leaves the title fragment behind.
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[\]\([^)]*\)", "", t)                # links with empty text (badges)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)          # ![alt](url)
    t = re.sub(r"\[([^\]]+)\]\((?:https?://)[^)]*\)", r"\1", t)  # [text](url) -> text
    t = re.sub(r"<[^>]+>", "", t)                        # html tags
    t = re.sub(r"^\s*\[!\[.*$", "", t, flags=re.M)      # badge lines
    t = re.sub(r"\n{3,}", "\n\n", t)
    t = "\n".join(line.strip() for line in t.splitlines() if line.strip())
    if len(t) > NOTES_MAX:
        t = t[:NOTES_MAX].rstrip() + "\n…（已截断）"
    return t


def check_one(row: dict[str, Any], cfg: Config, client: GitHubClient | None = None) -> dict[str, Any]:
    """Refresh one installed tool. Returns the updated row fields."""
    client = client or GitHubClient(cfg)
    full = row["full_name"]
    out: dict[str, Any] = {"full_name": full, "last_checked": db.now_iso(),
                           "had_update": False}
    try:
        if row["kind"] == "source":
            conn = db.connect()
            try:
                recorded = db.get_meta(conn, f"source_sha:{full}")
            finally:
                conn.close()
            remote = client._request(f"https://api.github.com/repos/{full}/commits?per_page=1", cache_ttl=300)
            latest_sha = ""
            if isinstance(remote, list) and remote:
                latest_sha = str(remote[0].get("sha") or "")[:40]
            if latest_sha and recorded and latest_sha != recorded:
                out["had_update"] = True
                out["source_sha_latest"] = latest_sha
                out["source_sha_at_download"] = recorded
        # Release-based update and announcements (both kinds: a source user
        # still wants the announcement text).
        releases = client._request(f"https://api.github.com/repos/{full}/releases?per_page=3", cache_ttl=300)
        if isinstance(releases, list) and releases:
            latest = releases[0]
            latest_tag = str(latest.get("tag_name") or "")
            body = _trim_notes(str(latest.get("body") or ""))
            anns = []
            for r in releases[:2]:
                anns.append({
                    "tag": str(r.get("tag_name") or ""),
                    "name": str(r.get("name") or ""),
                    "published_at": str(r.get("published_at") or ""),
                    "url": str(r.get("html_url") or ""),
                    "body": _trim_notes(str(r.get("body") or "")),
                })
            out["latest_tag"] = latest_tag
            out["announcements"] = json.dumps(anns, ensure_ascii=False)
            if row["kind"] == "release" and row.get("tag") and latest_tag and latest_tag != row["tag"]:
                out["had_update"] = True
            if not row.get("tag") and latest_tag:
                out["had_update"] = True
        return out
    except GitHubError as e:
        out["error"] = str(e)[:300]
        return out
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        return out


def check_all(cfg: Config | None = None) -> dict[str, Any]:
    cfg = cfg or Config.load()
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM installed")]
    finally:
        conn.close()
    client = GitHubClient(cfg)
    updated = 0
    checked = 0
    errors = 0
    for row in rows:
        res = check_one(row, cfg, client)
        checked += 1
        if res.get("error"):
            errors += 1
        conn = db.connect()
        try:
            conn.execute(
                """UPDATE installed SET last_checked=?, latest_tag=?, announcements=?, update_seen=?
                   WHERE full_name=?""",
                (res.get("last_checked", db.now_iso()),
                 res.get("latest_tag", row.get("latest_tag") or ""),
                 res.get("announcements", row.get("announcements") or ""),
                 0 if res.get("had_update") else row.get("update_seen", 0),
                 row["full_name"]),
            )
            conn.commit()
        finally:
            conn.close()
        if res.get("had_update"):
            updated += 1
    return {"checked": checked, "updated": updated, "errors": errors}


def inbox(cfg: Config | None = None) -> dict[str, Any]:
    """Return the update inbox: installed tools with update/announcement state."""
    conn = db.connect()
    try:
        rows = [dict(r) for r in conn.execute(
            """SELECT i.*, r.description, r.language, r.html_url, r.stars, r.score
               FROM installed i LEFT JOIN repos r ON r.full_name=i.full_name
               ORDER BY i.update_seen ASC, i.installed_at DESC""")]
        for r in rows:
            try:
                r["announcements"] = json.loads(r.get("announcements") or "[]")
            except Exception:
                r["announcements"] = []
            r["has_update"] = bool(
                (r.get("latest_tag") and r.get("kind") == "release" and r.get("tag")
                 and r["latest_tag"] != r["tag"])
                or (r.get("kind") == "source" and r.get("latest_tag") and r.get("tag")
                    and r["latest_tag"] != r["tag"])
            )
            try:
                r["update_seen"] = bool(r.get("update_seen"))
            except Exception:
                pass
        new_count = sum(1 for r in rows if r["has_update"] and not r["update_seen"])
        return {"items": rows, "new_count": new_count, "total": len(rows)}
    finally:
        conn.close()


def mark_seen(full_name: str) -> None:
    conn = db.connect()
    try:
        conn.execute("UPDATE installed SET update_seen=1 WHERE full_name=?", (full_name,))
        conn.commit()
    finally:
        conn.close()


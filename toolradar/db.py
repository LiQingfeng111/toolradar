"""SQLite storage. Single writer, WAL, short transactions.

Why WAL: the collector writes in the background while the HTTP API reads
on the UI thread. WAL lets readers proceed during a write, and it is the
same choice starpick made (their collector is the only writer).
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Iterable

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    description TEXT DEFAULT '',
    language TEXT DEFAULT '',
    html_url TEXT DEFAULT '',
    stars INTEGER DEFAULT 0,
    forks INTEGER DEFAULT 0,
    open_issues INTEGER DEFAULT 0,
    topics TEXT DEFAULT '[]',
    license TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    pushed_at TEXT DEFAULT '',
    updated_at TEXT DEFAULT '',
    archived INTEGER DEFAULT 0,
    fork INTEGER DEFAULT 0,
    homepage TEXT DEFAULT '',
    default_branch TEXT DEFAULT 'main',
    score REAL DEFAULT 0,
    score_reason TEXT DEFAULT '[]',
    first_seen TEXT DEFAULT '',
    last_seen TEXT DEFAULT '',
    rec_date TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    readme_cached TEXT DEFAULT '',
    readme_fetched_at TEXT DEFAULT '',
    readme_lang TEXT DEFAULT '',
    release_cached TEXT DEFAULT '',
    release_fetched_at TEXT DEFAULT '',
    downloaded_at TEXT DEFAULT '',
    download_path TEXT DEFAULT '',
    hints TEXT DEFAULT '[]',       -- serialized hints.json when downloaded
    dismissed INTEGER DEFAULT 0,
    metadata_refreshed_at TEXT DEFAULT '', -- last star/activity refresh from GitHub
    avatar_url TEXT DEFAULT '',            -- owner avatar from GitHub
    preview_image TEXT DEFAULT ''          -- og:image / social preview (nullable)
);
CREATE INDEX IF NOT EXISTS idx_repos_rec ON repos(rec_date);
CREATE INDEX IF NOT EXISTS idx_repos_score ON repos(score);
CREATE TABLE IF NOT EXISTS favorites (
    full_name TEXT PRIMARY KEY,
    added_at TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_repo ON feedback(full_name);
-- impressions: what the user actually saw (one row per repo per day).
-- Used for weak negative signal: seen-but-never-clicked means "less useful".
CREATE TABLE IF NOT EXISTS impressions (
    full_name TEXT NOT NULL,
    day TEXT NOT NULL,
    shown_at TEXT NOT NULL,
    PRIMARY KEY (full_name, day)
);
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    asset_name TEXT NOT NULL,
    url TEXT NOT NULL,
    size INTEGER DEFAULT 0,
    sha256 TEXT DEFAULT '',
    tag TEXT DEFAULT '',
    status TEXT NOT NULL,          -- queued|done|failed|cancelled
    error TEXT DEFAULT '',
    local_path TEXT DEFAULT '',
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    queries_sent INTEGER DEFAULT 0,
    fetched INTEGER DEFAULT 0,
    added INTEGER DEFAULT 0,
    error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
-- installed tools = the ones the user actually downloaded, tracked for
-- "has a newer version" (update inbox). One row per downloaded tool.
CREATE TABLE IF NOT EXISTS installed (
    full_name TEXT PRIMARY KEY,
    kind TEXT DEFAULT '',              -- release | source
    asset_name TEXT DEFAULT '',
    tag TEXT DEFAULT '',               -- release tag at download time
    local_path TEXT DEFAULT '',
    installed_at TEXT DEFAULT '',
    last_checked TEXT DEFAULT '',
    latest_tag TEXT DEFAULT '',
    announcements TEXT DEFAULT '',     -- cached JSON list of release announcements
    update_seen INTEGER DEFAULT 0      -- 1 = user already saw this update
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(paths.db_file()), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        # Lightweight migration for DBs created before newer columns existed.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(repos)")}
        if "metadata_refreshed_at" not in cols:
            conn.execute("ALTER TABLE repos ADD COLUMN metadata_refreshed_at TEXT DEFAULT ''")
        if "avatar_url" not in cols:
            conn.execute("ALTER TABLE repos ADD COLUMN avatar_url TEXT DEFAULT ''")
        if "preview_image" not in cols:
            conn.execute("ALTER TABLE repos ADD COLUMN preview_image TEXT DEFAULT ''")
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def upsert_repo(conn: sqlite3.Connection, r: dict[str, Any]) -> bool:
    """Insert a repo if new. Returns True if it was newly added.

    On conflict we refresh metadata (stars, pushed_at, topics) but never
    touch user state (dismissed, downloaded_at, summary).
    """
    full = r["full_name"]
    cur = conn.execute("SELECT id, first_seen FROM repos WHERE full_name=?", (full,))
    row = cur.fetchone()
    topics = r.get("topics") or []
    if isinstance(topics, str):
        topics_json = topics
    else:
        topics_json = json.dumps(topics, ensure_ascii=False)
    if row:
        conn.execute(
            """UPDATE repos SET description=?, language=?, stars=?, forks=?, open_issues=?,
                   topics=?, license=?, pushed_at=?, updated_at=?, archived=?, fork=?,
                   homepage=?, last_seen=?,
                   avatar_url=CASE WHEN ?<>'' THEN ? ELSE avatar_url END,
                   preview_image=CASE WHEN ?<>'' THEN ? ELSE preview_image END
               WHERE full_name=?""",
            (
                r.get("description") or "", r.get("language") or "",
                r.get("stars", 0), r.get("forks", 0), r.get("open_issues", 0),
                topics_json, r.get("license", ""), r.get("pushed_at", ""),
                r.get("updated_at", ""), int(bool(r.get("archived"))),
                int(bool(r.get("fork"))), r.get("homepage") or "",
                now_iso(),
                r.get("avatar_url") or "", r.get("avatar_url") or "",
                r.get("preview_image") or "", r.get("preview_image") or "",
                full,
            ),
        )
        return False
    conn.execute(
        """INSERT INTO repos (full_name, name, owner, description, language, html_url, stars,
               forks, open_issues, topics, license, created_at, pushed_at, updated_at,
               archived, fork, homepage, default_branch, first_seen, last_seen,
               avatar_url, preview_image)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            full, r.get("name") or full.split("/")[-1], r.get("owner") or full.split("/")[0],
            r.get("description") or "", r.get("language") or "", r.get("html_url") or "",
            r.get("stars", 0), r.get("forks", 0), r.get("open_issues", 0), topics_json,
            r.get("license", ""), r.get("created_at", ""), r.get("pushed_at", ""),
            r.get("updated_at", ""), int(bool(r.get("archived"))), int(bool(r.get("fork"))),
            r.get("homepage") or "", r.get("default_branch") or "main", now_iso(), now_iso(),
            r.get("avatar_url") or "", r.get("preview_image") or "",
        ),
    )
    return True


def get_repo(conn: sqlite3.Connection, full_name: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM repos WHERE full_name=?", (full_name,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["topics"] = _json(d.get("topics")) or []
    d["score_reason"] = _json(d.get("score_reason")) or []
    d["hints"] = _json(d.get("hints")) or []
    d["summary"] = d.get("summary") or ""
    d["archived"] = bool(d.get("archived"))
    d["fork"] = bool(d.get("fork"))
    d["dismissed"] = bool(d.get("dismissed"))
    return d


def _json(s: Any) -> Any:
    if isinstance(s, (list, dict)):
        return s
    try:
        return json.loads(s or "null")
    except Exception:
        return None


def get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row["v"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))


def is_favorite(conn: sqlite3.Connection, full_name: str) -> bool:
    return conn.execute("SELECT 1 FROM favorites WHERE full_name=?", (full_name,)).fetchone() is not None


def toggle_favorite(conn: sqlite3.Connection, full_name: str, on: bool) -> None:
    if on:
        conn.execute("INSERT OR IGNORE INTO favorites(full_name, added_at) VALUES(?,?)", (full_name, now_iso()))
    else:
        conn.execute("DELETE FROM favorites WHERE full_name=?", (full_name,))


def record_feedback(conn: sqlite3.Connection, full_name: str, action: str) -> None:
    conn.execute(
        "INSERT INTO feedback(full_name, action, created_at) VALUES(?,?,?)",
        (full_name, action, now_iso()),
    )


def feedback_counts(conn: sqlite3.Connection, days: int = 60) -> dict[str, dict[str, int]]:
    """full_name -> {action: count} within the recent window."""
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - days * 86400))
    out: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        "SELECT full_name, action, COUNT(*) c FROM feedback WHERE created_at >= ? GROUP BY full_name, action",
        (cutoff,),
    ):
        out.setdefault(row["full_name"], {})[row["action"]] = row["c"]
    return out


def all_repos(conn: sqlite3.Connection, limit: int | None = None) -> list[dict[str, Any]]:
    q = "SELECT * FROM repos"
    args: tuple = ()
    if limit:
        q += " LIMIT ?"
        args = (limit,)
    return [dict(r) for r in conn.execute(q, args)]


def iter_favorites(conn: sqlite3.Connection) -> Iterable[str]:
    for row in conn.execute("SELECT full_name FROM favorites"):
        yield row["full_name"]

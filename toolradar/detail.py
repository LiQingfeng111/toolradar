"""Project detail: lazy-load README + release assets, cache in SQLite.

Why cache in DB (not disk files): README text for 2000 repos is only a few
MB, and having it in the same row makes the matcher's README-based matching
work without extra I/O. We cap README size to keep the DB small.
"""
from __future__ import annotations

import json
import time
from typing import Any

from . import db, downloads
from .config import Config
from .github import GitHubClient, GitHubError

README_CAP = 120_000


def refresh_detail(full_name: str, cfg: Config, force: bool = False) -> dict[str, Any]:
    conn = db.connect()
    try:
        repo = db.get_repo(conn, full_name)
        if not repo:
            return {"error": "not found"}
        now = time.time()
        try:
            fetched_at = float(repo.get("readme_fetched_at") or 0)
        except ValueError:
            fetched_at = 0.0
        if not force and repo.get("readme_cached") and now - fetched_at < 3600:
            readme = repo["readme_cached"]
            readme_error = ""
        else:
            client = GitHubClient(cfg)
            try:
                readme = client.get_readme(full_name)[:README_CAP]
                readme_error = ""
            except GitHubError as e:
                readme = repo.get("readme_cached") or ""
                readme_error = str(e)
            if readme or not repo.get("readme_cached"):
                conn.execute("UPDATE repos SET readme_cached=?, readme_fetched_at=? WHERE full_name=?",
                             (readme, db.now_iso(), full_name))
                conn.commit()
                repo["readme_cached"] = readme

        # social preview image (og:image) — fetched at most once per repo
        if not repo.get("preview_image"):
            try:
                img = _fetch_preview_image(full_name)
                if img:
                    conn.execute("UPDATE repos SET preview_image=? WHERE full_name=?",
                                 (img, full_name))
                    conn.commit()
                    repo["preview_image"] = img
            except Exception:
                pass

        # release assets (cached ~10 min)
        rel = None
        if repo.get("release_cached"):
            try:
                rel = json.loads(repo["release_cached"])
            except Exception:
                rel = None
        if force or rel is None or now - (_epoch(repo.get("release_fetched_at"))) > 600:
            rel = downloads.list_assets(full_name, cfg)
            conn.execute("UPDATE repos SET release_cached=?, release_fetched_at=? WHERE full_name=?",
                         (json.dumps(rel, ensure_ascii=False), db.now_iso(), full_name))
            conn.commit()
        repo = db.get_repo(conn, full_name)
        summary = (repo or {}).get("summary") or ""
        if not summary and _summary_enabled(cfg) and readme:
            summary = _translate_summary(readme, cfg) or ""
            if summary:
                conn.execute("UPDATE repos SET summary=? WHERE full_name=?", (summary, full_name))
                conn.commit()
                repo["summary"] = summary
        return {"repo": repo, "readme": readme,
                "readme_error": readme_error, "release": rel, "fetched_at": db.now_iso(),
                "summary": summary}
    finally:
        conn.close()


def _fetch_preview_image(full_name: str) -> str:
    """GitHub renders a social preview image per repo; read og:image from the
    public repo page (no API quota). Returns "" on failure."""
    import re
    import urllib.request
    try:
        req = urllib.request.Request(f"https://github.com/{full_name}",
                                     headers={"User-Agent": "ToolRadar/0.8"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            html = resp.read(200_000).decode("utf-8", "ignore")
        m = re.search(r'<meta\s+property="og:image"\s+content="([^"]+)"', html)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def _epoch(iso: str | None) -> float:
    if not iso:
        return 0.0
    try:
        return time.mktime(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# Optional Chinese summary (issue #6). Off unless an endpoint is configured:
#   translate.url    e.g. https://<your-endpoint>/v1/chat/completions
#   translate.model
#   translate.api_key
# The summary is written to repos.summary so cards and the matcher can reuse
# it; with no config nothing happens (the "no API" guarantee holds).
# ---------------------------------------------------------------------------

def _summary_enabled(cfg: Config) -> bool:
    c = cfg.data.get("translate") or {}
    return bool((c.get("url") or "").strip() and (c.get("model") or "").strip())


def _translate_summary(readme: str, cfg: Config, limit: int = 1000) -> str:
    import json as _json
    import urllib.request
    c = cfg.data.get("translate") or {}
    url = (c.get("url") or "").strip()
    model = (c.get("model") or "").strip()
    if not url or not model:
        return ""
    text = (readme or "").strip()[:limit]
    if not text:
        return ""
    payload = _json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": "用简洁的中文概括这个 GitHub 项目是做什么的、适合谁用，120 字以内。"},
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
        "max_tokens": 300,
    }).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=payload, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + (c.get("api_key") or ""),
        })
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if choices:
            msg = (choices[0].get("message") or {}).get("content") or ""
            return msg.strip()[:600]
        # OpenAI-compatible /embeddings style? fall back to a raw "summary" field
        if isinstance(data.get("summary"), str):
            return data["summary"].strip()[:600]
    except Exception:
        return ""
    return ""


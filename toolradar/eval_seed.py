"""Build the evaluation corpus: make sure every repo named in
eval.MATCH_TASKS / eval.RANK_TASKS exists in the local DB (and has a README).

Run once before `python -m toolradar.eval`:
    python -m toolradar.cli eval-seed

Network is used here on purpose: this is what makes the evaluation meaningful.
It is the same GitHub API the app already uses (token from the normal config).
"""
from __future__ import annotations

import json
from typing import Any

from . import db, detail, eval as _eval
from .config import Config
from .github import GitHubClient, normalize_search_item


def targets() -> dict[str, dict[str, Any]]:
    """full_name -> {"topics": [...]} for the repos we need in the corpus."""
    out: dict[str, dict[str, Any]] = {}
    for text, full in _eval.MATCH_TASKS:
        out.setdefault(full, {"topics": []})
    for task in _eval.RANK_TASKS:
        for full in task.get("relevant") or []:
            out.setdefault(full, {"topics": [task["query"]]})
    return out


def seed(cfg: Config | None = None, verbose: bool = True) -> dict[str, Any]:
    cfg = cfg or Config.load()
    client = GitHubClient(cfg)
    conn = db.connect()
    added = 0
    readme = 0
    errors: list[str] = []
    try:
        for full, meta in targets().items():
            if not db.get_repo(conn, full):
                try:
                    r = normalize_search_item(client.get_repo(full))
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{full}: {e}")
                    continue
                if db.upsert_repo(conn, r):
                    added += 1
            repo = db.get_repo(conn, full)
            if repo and not repo.get("readme_cached"):
                try:
                    txt = client.get_readme(full)[:120_000]
                    if txt:
                        conn.execute("UPDATE repos SET readme_cached=?, readme_fetched_at=? WHERE full_name=?",
                                     (txt, db.now_iso(), full))
                        conn.commit()
                        readme += 1
                except Exception as e:  # noqa: BLE001
                    errors.append(f"readme {full}: {e}")
        # also refresh search-derived fields for existing rows
        conn.commit()
    finally:
        conn.close()
    if verbose:
        print(json.dumps({"added": added, "readme": readme, "errors": errors[:10]}, ensure_ascii=False))
    return {"added": added, "readme": readme, "errors": errors}

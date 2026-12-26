"""Daily discovery: run a set of GitHub search queries, dedupe, score, store.

Query templates are intentionally broad (entertainment + utility) and each
one is cheap (one search call). With a token, 30 searches/minute and
5000 core/hour mean a daily run of ~8 queries is negligible.
Without a token, 10 searches/minute. We default to 6 queries.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from . import db, recommend
from .config import Config
from .github import GitHubClient, GitHubError, normalize_search_item


def default_queries(cfg: Config, round_no: int = 0) -> list[dict[str, str]]:
    """Build the daily query list from user prefs + broad defaults.

    Preference-driven on purpose: selected interests (24 categories) are
    expanded into their GitHub topics, and each becomes a real search query —
    so saving a preference actually changes *what gets fetched next*, not
    just how the existing pool is re-ranked.

    `round_no` rotates the *filters* between pulls (stars window / created
    window / sort direction) so "换一批" keeps returning genuinely new items
    instead of the same 30 results of the same query.
    """
    from . import recommend as _rec  # local import: avoid cycle at module load
    prefs = cfg.prefs
    min_stars = int(prefs.get("min_stars") or 20)
    max_age = int(prefs.get("max_age_days") or 30)
    # Rotate the window/star band by round so the same query does not return
    # the same 30 results every time.
    r = max(0, int(round_no or 0))
    bands = [
        "",                      # no extra star filter (broadest)
        f" stars:>={max(min_stars, 100)}",
        f" stars:>={max(min_stars, 500)}",
        " stars:<100",
    ]
    band = bands[r % len(bands)]
    # Rotate the created window too: recent-push / any.
    window = ""
    if r % 3 == 1:
        window = f" pushed:>{_iso_days_ago(max(max_age, 7))}"
    elif r % 3 == 2:
        window = f" created:>{_iso_days_ago(max(max_age, 180))}"

    since_base = _iso_days_ago(max_age)
    base = [
        {"q": f"created:>{since_base} stars:>{min_stars} pushed:>{since_base}{band}",
         "label": f"新项目 · 第{r + 1}轮"},
        {"q": f"created:>{since_base} stars:>{min_stars} sort:updated{band}",
         "label": f"活跃新项目 · 第{r + 1}轮"},
    ]
    langs = [str(x) for x in (prefs.get("languages") or []) if str(x).strip()]
    for lang in langs[:3]:
        base.append({"q": f"language:{lang}{window} stars:>{min_stars}{band} sort:stars",
                     "label": f"{lang} · 第{r + 1}轮"})
    topics = [str(x) for x in (prefs.get("topics") or []) if str(x).strip()]
    for t in topics[:3]:
        base.append({"q": f"topic:{t}{window} stars:>{min_stars}{band} sort:stars",
                     "label": f"#{t} · 第{r + 1}轮"})

    # Chosen interest categories -> their GitHub topics as queries.
    for iid in (prefs.get("interests") or [])[:3]:
        it = _rec.INTEREST_BY_ID.get(str(iid))
        if not it:
            continue
        t = (it["topics"] or [None])[0]
        if t:
            base.append({"q": f"topic:{t}{window} stars:>{min_stars}{band} sort:stars",
                         "label": f"兴趣：{it['label']} · 第{r + 1}轮"})
    # Drop duplicated queries (round rotation can collapse onto the same text
    # when every prefs field is empty).
    seen_q: set[str] = set()
    out = []
    for q in base:
        if q["q"] in seen_q:
            continue
        seen_q.add(q["q"])
        out.append(q)
    return out


def _iso_days_ago(days: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))


def run_discovery(cfg: Config | None = None, progress: dict | None = None) -> dict[str, Any]:
    """Run one discovery round synchronously. Returns stats."""
    cfg = cfg or Config.load()
    client = GitHubClient(cfg)
    queries = default_queries(cfg)
    added = 0
    fetched = 0
    errors: list[str] = []
    conn = db.connect()
    try:
        conn.execute("INSERT INTO runs(started_at) VALUES(?)", (db.now_iso(),))
        run_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        conn.commit()
        for i, q in enumerate(queries):
            if progress is not None:
                progress["stage"] = f"搜索: {q['label']} ({i + 1}/{len(queries)})"
            try:
                res = client.search_repositories(q["q"], per_page=30)
            except GitHubError as e:
                errors.append(f"{q['label']}: {e}")
                if e.status in (403, 429):
                    # Quota exhausted — stop early instead of hammering.
                    break
                continue
            items = res.get("items") or []
            fetched += len(items)
            for it in items:
                repo = normalize_search_item(it)
                if not repo["full_name"]:
                    continue
                if db.upsert_repo(conn, repo):
                    added += 1
        # Second source: Hacker News front page links to GitHub repos. One
        # extra HTTP call (no key), merged into the same table with dedupe.
        if progress is not None:
            progress["stage"] = "Hacker News 补充"
        try:
            from . import hn as _hn
            hn_res = _hn.discover(cfg, client, limit=30)
            added += hn_res.get("added", 0)
            fetched += hn_res.get("fetched", 0)
        except Exception as e:  # noqa: BLE001
            errors.append(f"hn: {e}")
            conn.commit()
        scored = recommend.recompute(conn, cfg.data)
        today = time.strftime("%Y-%m-%d")
        # mark today's recommendation batch: top N by score that are not dismissed
        limit = int(cfg.data.get("daily_limit") or 60)
        rows = conn.execute(
            "SELECT id FROM repos WHERE dismissed=0 ORDER BY score DESC LIMIT ?", (limit,)
        ).fetchall()
        conn.execute("DELETE FROM repos WHERE rec_date=?", (today,))
        conn.executemany("UPDATE repos SET rec_date=? WHERE id=?", [(today, r["id"]) for r in rows])
        conn.execute(
            "UPDATE runs SET finished_at=?, queries_sent=?, fetched=?, added=?, error=? WHERE id=?",
            (db.now_iso(), len(queries), fetched, added, "; ".join(errors)[:1000], run_id),
        )
        db.set_meta(conn, "last_discover_date", today)
        db.set_meta(conn, "last_discover_at", db.now_iso())
        conn.commit()
        try:
            from . import cache as _cache
            _cache.FEED_CACHE.invalidate()
        except Exception:
            pass
        return {"added": added, "fetched": fetched, "scored": scored, "queries": len(queries),
                "errors": errors, "run_id": run_id, "today": today}
    finally:
        conn.close()


def quota_status(cfg: Config) -> list[dict[str, Any]]:
    """One record per search query telling whether it worked or hit the quota.

    Exposed in the UI so when a run returns 0 new items the user can tell
    "nothing new today" from "no token / rate-limited".
    """
    client = GitHubClient(cfg)
    out = []
    for q in default_queries(cfg)[:3]:
        try:
            res = client.search_repositories(q["q"], per_page=1)
            out.append({"label": q["label"], "ok": True,
                        "total": res.get("total_count", 0)})
        except GitHubError as e:
            out.append({"label": q["label"], "ok": False,
                        "status": e.status, "error": str(e)[:200]})
    return out


class DiscoveryRunner:
    """Background runner with a single-flight guard."""

    def __init__(self, cfg: Config | None = None):
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"running": False, "stage": "", "last_result": None,
                                      "last_error": "", "started_at": 0.0}

    def start(self, cfg: Config | None = None) -> bool:
        if not self._lock.acquire(blocking=False):
            return False
        try:
            cfg = cfg or Config.load()
            self.state.update(running=True, stage="准备中", last_error="",
                              started_at=time.time())
            t = threading.Thread(target=self._work, args=(cfg,), daemon=True)
            self._thread = t
            t.start()
            return True
        except Exception:
            self._lock.release()
            raise

    def _work(self, cfg: Config) -> None:
        try:
            res = run_discovery(cfg, progress=self.state)
            self.state["last_result"] = res
            self.state["last_error"] = "; ".join(res.get("errors") or [])
        except Exception as e:  # noqa: BLE001 - surface to UI
            self.state["last_error"] = f"{type(e).__name__}: {e}"
        finally:
            self.state["running"] = False
            self.state["stage"] = ""
            self.state["last_finished_at"] = time.time()
            self._lock.release()

    def status(self) -> dict[str, Any]:
        s = dict(self.state)
        s.pop("lock", None)
        return s

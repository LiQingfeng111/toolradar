"""Scoring & preference model.

Signals (all cheap, no LLM required):
- popularity: log(stars) — a floor, not the main driver
- velocity: stars/day since creation — "rising stars" is the point of a radar
- freshness: recency of push
- user taste: explicit prefs (languages/topics/categories) + implicit feedback
  learned from favorites (3x), downloads (5x), views (1x), ignores (-1)

The output includes human-readable reasons ("因为你收藏了 X" / "本周涨星最快")
so the UI can explain every recommendation. This is the differentiator from
a plain trending list.
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from typing import Any

from . import db

# Weight of each positive feedback action when building the taste profile.
ACTION_WEIGHT = {
    "favorite": 3.0,
    "download": 5.0,
    "view": 1.0,
    "ignore": -1.0,
    "dismiss": -1.0,
}


def _parse(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def _age_days(created: str, now: datetime) -> float:
    dt = _parse(created)
    if not dt:
        return 9999.0
    return max((now - dt).total_seconds() / 86400.0, 0.05)


def build_taste(conn, cfg_data: dict[str, Any]) -> dict[str, Any]:
    """Aggregate language/topic/category affinity from explicit+implicit signals."""
    prefs = cfg_data.get("prefs") or {}
    weights: dict[str, float] = {}
    lang_w: dict[str, float] = {}
    topic_w: dict[str, float] = {}
    sources: dict[str, set[str]] = {}

    explicit_langs = [str(x).lower() for x in (prefs.get("languages") or [])]
    for l in explicit_langs:
        lang_w[l] = lang_w.get(l, 0.0) + 3.0
        sources[l] = sources.get(l, set()) | {"explicit"}
    for t in (prefs.get("topics") or []):
        t = str(t).lower().strip()
        if t:
            topic_w[t] = topic_w.get(t, 0.0) + 2.0
            sources[t] = sources.get(t, set()) | {"explicit"}

    counts = db.feedback_counts(conn, days=120)
    repos = {r["full_name"]: r for r in db.all_repos(conn)}
    for full, acts in counts.items():
        r = repos.get(full)
        if not r:
            continue
        w = sum(ACTION_WEIGHT.get(a, 0.0) * c for a, c in acts.items())
        if w == 0:
            continue
        lang = (r.get("language") or "").lower()
        if lang:
            lang_w[lang] = lang_w.get(lang, 0.0) + w * 0.5
        for t in r.get("topics") or []:
            t = str(t).lower()
            topic_w[t] = topic_w.get(t, 0.0) + w * 0.4
        weights[full] = w

    def top(d: dict[str, float], n: int) -> list[tuple[str, float]]:
        return sorted(d.items(), key=lambda kv: -kv[1])[:n]

    return {
        "languages": top(lang_w, 6),
        "topics": top(topic_w, 10),
        "repo_weights": weights,
        "sources": sources,
    }


def score_repo(r: dict[str, Any], taste: dict[str, Any], now: datetime | None = None) -> tuple[float, list[str]]:
    now = now or datetime.now(timezone.utc)
    reasons: list[str] = []
    score = 0.0
    stars = r.get("stars", 0) or 0
    created = r.get("created_at", "")
    age = _age_days(created, now)
    velocity = stars / age  # stars per day
    arch = r.get("archived") or r.get("fork") or r.get("dismissed")

    # popularity floor (log scale so a 50k-star giant doesn't dwarf everything)
    pop = math.log10(stars + 1) * 1.2
    score += pop
    if stars >= 500:
        reasons.append(f"高星 {stars}")

    # velocity — cap so a 1-day-old project with 2000 stars doesn't dominate
    vel_score = min(velocity, 300.0) / 60.0
    score += vel_score * 2.0
    if velocity >= 30:
        reasons.append(f"新星增速 {velocity:.0f} 星/天")

    # freshness of activity
    pushed = _parse(r.get("pushed_at", ""))
    if pushed:
        idle = (now - pushed).total_seconds() / 86400.0
        if idle <= 7:
            score += 0.8
        elif idle <= 30:
            score += 0.4
        if idle > 180:
            score -= 0.5
            reasons.append("半年未更新")

    if age <= 14:
        score += 0.6
        reasons.append("新项目")

    # explicit topic/language match
    lang = (r.get("language") or "").lower()
    topics = [str(t).lower() for t in (r.get("topics") or [])]
    desc = (r.get("description") or "").lower() + " " + " ".join(topics)
    best_lang = dict(taste.get("languages") or {})
    if lang in best_lang:
        w = best_lang[lang]
        score += min(w, 6.0) * 0.5
        if any("explicit" in (taste.get("sources", {}).get(lang, set())) for _ in [0]):
            reasons.append(f"偏好语言 {r.get('language')}")
    for t, w in (taste.get("topics") or []):
        if t in topics or (len(t) >= 4 and t in desc):
            score += min(w, 6.0) * 0.5
            if any("explicit" in (taste.get("sources", {}).get(t, set())) for _ in [0]):
                reasons.append(f"偏好领域 {t}")
            break

    if arch:
        score -= 10.0
    return round(score, 3), reasons


def recompute(conn, cfg_data: dict[str, Any]) -> int:
    """Recompute scores for all repos; returns how many were scored.

    Prefs are persisted to the DB meta table so the matcher (which runs
    from the CLI / MCP with its own config read) can blend in the same
    topic/language preference the UI shows.
    """
    import json as _json
    try:
        db.set_meta(conn, "prefs", _json.dumps(cfg_data.get("prefs") or {}, ensure_ascii=False))
    except Exception:
        pass
    taste = build_taste(conn, cfg_data)
    now = datetime.now(timezone.utc)
    rows = list(conn.execute("SELECT * FROM repos"))
    for row in rows:
        r = dict(row)
        r["topics"] = _safe_list(r.get("topics"))
        score, reasons = score_repo(r, taste, now)
        conn.execute(
            "UPDATE repos SET score=?, score_reason=? WHERE id=?",
            (score, _json.dumps(reasons, ensure_ascii=False), r["id"]),
        )
    conn.commit()
    return len(rows)


def _safe_list(v: Any) -> list:
    if isinstance(v, list):
        return v
    try:
        import json
        x = json.loads(v or "[]")
        return x if isinstance(x, list) else []
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Gitube-style profile engine (ported from Andy7016/Gitube, MIT license).
# Differences from the original are noted at the point of change.
# ---------------------------------------------------------------------------

# Event weights and decay (same shape as Gitube's EVENT_WEIGHT).
EVENT_WEIGHT = {
    "favorite": 2.5,
    "download": 3.0,
    "view": 0.6,
    "dwell": 0.3,
    "ignore": -3.0,
    "dismiss": -3.0,
}
HALF_LIFE_DAYS = 30.0
TOPIC_STOPLIST = {
    "hacktoberfest", "hacktoberfest2020", "hacktoberfest2021", "hacktoberfest2022",
    "hacktoberfest2023", "hacktoberfest2024", "hacktoberfest2025", "open-source",
    "opensource", "github", "good-first-issue", "free", "hacktober",
}

# Interest categories: same 24 as Gitube's interests.ts (labels are ours).
INTERESTS = [
    {"id": "llm", "label": "大模型 / LLM", "topics": ["llm", "large-language-models", "ai-agents"]},
    {"id": "ml", "label": "机器学习", "topics": ["machine-learning", "deep-learning", "pytorch"]},
    {"id": "cv", "label": "计算机视觉", "topics": ["computer-vision", "image-processing"]},
    {"id": "nlp", "label": "自然语言处理", "topics": ["nlp", "natural-language-processing"]},
    {"id": "bioinfo", "label": "生物信息", "topics": ["bioinformatics", "genomics", "computational-biology"]},
    {"id": "chem", "label": "药物发现 / 化学信息", "topics": ["drug-discovery", "cheminformatics", "molecular-dynamics"]},
    {"id": "protein", "label": "蛋白质结构", "topics": ["protein-structure", "protein-design", "alphafold"]},
    {"id": "datasci", "label": "数据科学", "topics": ["data-science", "data-visualization", "jupyter"]},
    {"id": "frontend", "label": "前端", "topics": ["frontend", "react", "vue"]},
    {"id": "backend", "label": "后端", "topics": ["backend", "api", "microservices"]},
    {"id": "python", "label": "Python", "topics": ["python"]},
    {"id": "rust", "label": "Rust", "topics": ["rust"]},
    {"id": "go", "label": "Go", "topics": ["golang", "go"]},
    {"id": "cpp", "label": "C / C++", "topics": ["cpp", "c"]},
    {"id": "cli", "label": "命令行工具", "topics": ["cli", "terminal"]},
    {"id": "devtools", "label": "开发者工具", "topics": ["developer-tools", "productivity"]},
    {"id": "selfhosted", "label": "自托管", "topics": ["self-hosted", "homelab"]},
    {"id": "database", "label": "数据库", "topics": ["database", "sql"]},
    {"id": "devops", "label": "运维 / 云原生", "topics": ["kubernetes", "devops", "docker"]},
    {"id": "security", "label": "网络安全", "topics": ["security", "cybersecurity"]},
    {"id": "mobile", "label": "移动开发", "topics": ["android", "ios", "flutter"]},
    {"id": "game", "label": "游戏开发", "topics": ["game-development", "game-engine"]},
    {"id": "learning", "label": "学习资源", "topics": ["awesome", "tutorial", "interview"]},
    {"id": "chinese", "label": "中文社区", "topics": ["chinese"]},
]
INTEREST_BY_ID = {i["id"]: i for i in INTERESTS}


def _decay(at_iso: str, now_ts: float) -> float:
    """Half-life decay: 30 days -> 0.5."""
    dt = _parse(at_iso)
    if not dt:
        return 0.0
    days = max((now_ts - dt.timestamp()) / 86400.0, 0.0)
    return 0.5 ** (days / HALF_LIFE_DAYS)


def build_profile(conn, cfg_data: dict[str, Any]) -> dict[str, Any]:
    """Weighted topic/language profile with time decay (Gitube model).

    Also used by the matcher / semantic search. Improvement over Gitube:
    feedback events are read from SQLite with their timestamps (Gitube keeps
    them in browser localStorage), so the profile survives restarts anywhere.
    """
    import json as _json
    now_ts = time.time()
    prefs = cfg_data.get("prefs") or {}
    topic_w: dict[str, float] = {}
    lang_w: dict[str, float] = {}

    # explicit interests (config `prefs.interests` = list of interest ids, plus
    # optional free-form topics/languages). Interests are the strongest signal:
    # first topic 5, others 3 (same as Gitube's interest picker).
    for iid in prefs.get("interests") or []:
        it = INTEREST_BY_ID.get(str(iid))
        if not it:
            continue
        for n, t in enumerate(it["topics"]):
            topic_w[t] = topic_w.get(t, 0.0) + (5.0 if n == 0 else 3.0)
    for t in prefs.get("topics") or []:
        t = str(t).lower().strip()
        if t:
            topic_w[t] = topic_w.get(t, 0.0) + 2.0
    for l in prefs.get("languages") or []:
        l = str(l).lower().strip()
        if l:
            lang_w[l] = lang_w.get(l, 0.0) + 3.0

    # implicit events from the feedback table, with 30-day half-life decay
    try:
        rows = list(conn.execute("SELECT full_name, action, created_at FROM feedback"))
    except Exception:
        rows = []
    repo_cache: dict[str, dict[str, Any] | None] = {}

    def repo_of(full: str):
        if full not in repo_cache:
            repo_cache[full] = db.get_repo(conn, full)
        return repo_cache[full]

    for ev in rows:
        w = EVENT_WEIGHT.get(ev["action"], 0.0) * _decay(ev["created_at"], now_ts)
        if w == 0.0:
            continue
        r = repo_of(ev["full_name"])
        if not r:
            continue
        topics = [t for t in (r.get("topics") or []) if t not in TOPIC_STOPLIST] or []
        n = max(1, len(topics)) ** 0.5
        for t in topics:
            topic_w[t] = topic_w.get(t, 0.0) + w / n
        lang = (r.get("language") or "").lower()
        if lang:
            lang_w[lang] = lang_w.get(lang, 0.0) + w * 0.5

    # favorites count as a strong signal too (already in feedback as favorite)
    blocked_topics = set(str(x).lower() for x in (prefs.get("blocked_topics") or []))
    blocked_langs = set(str(x).lower() for x in (prefs.get("blocked_languages") or []))
    for t in blocked_topics:
        topic_w.pop(t, None)
    for l in blocked_langs:
        lang_w.pop(l, None)

    # Weak negative signal: a repo shown in the feed that the user never
    # clicked/favorited/downloaded is slightly less useful. This is the
    # impression-based counterpart to KuaiRand's "exposed but not clicked"
    # negative, kept weak (0.05) because exposure is noisy (the user may
    # simply not have scrolled that far).
    impressions: dict[str, int] = {}
    try:
        for row in conn.execute("SELECT full_name, COUNT(*) c FROM impressions GROUP BY full_name"):
            impressions[row["full_name"]] = row["c"]
    except Exception:
        pass
    engaged = {r["full_name"] for r in conn.execute(
        "SELECT DISTINCT full_name FROM feedback WHERE action IN ('favorite','download','view','dwell')")}
    for full, cnt in impressions.items():
        if full in engaged:
            continue
        r = repo_of(full)
        if not r:
            continue
        w = -0.05 * min(cnt, 5)
        topics = [t for t in (r.get("topics") or []) if t not in TOPIC_STOPLIST]
        n = max(1, len(topics)) ** 0.5
        for t in topics:
            topic_w[t] = topic_w.get(t, 0.0) + w / n

    max_t = max([1.0] + [v for v in topic_w.values() if v > 0])
    max_l = max([1.0] + [v for v in lang_w.values() if v > 0])
    return {
        "topic_w": topic_w, "lang_w": lang_w, "max_t": max_t, "max_l": max_l,
        "blocked_topics": blocked_topics, "blocked_langs": blocked_langs,
        "impressions": impressions,
    }


def affinity_score(r: dict[str, Any], profile: dict[str, Any], now: datetime | None = None) -> tuple[float, list[str]]:
    """Gitube-style score: 0.5*affinity + 0.25*popularity + 0.15*freshness + jitter."""
    import random as _random
    now = now or datetime.now(timezone.utc)
    topics = [str(t).lower() for t in (r.get("topics") or []) if t not in TOPIC_STOPLIST]
    t = 0.0
    for tp in topics:
        t += max(-2.0, profile["topic_w"].get(tp, 0.0))
    t = t / profile["max_t"] / max(1.0, len(topics)) ** 0.5 * 2.0
    lang = (r.get("language") or "").lower()
    l = (profile["lang_w"].get(lang, 0.0) / profile["max_l"]) if lang else 0.0
    affinity = max(-1.0, min(1.5, t + 0.5 * l))
    stars = r.get("stars") or 0
    pop = min(1.0, math.log10(stars + 1) / 5.0)
    pushed = _parse(r.get("pushed_at") or "")
    idle = ((now - pushed).total_seconds() / 86400.0) if pushed else 9999.0
    fresh = math.exp(-idle / 45.0)
    no_desc = -0.15 if not (r.get("description") or "").strip() else 0.0
    # Score mix: affinity 55% + star popularity 20% + freshness 12% + jitter.
    # Stars are a first-class signal (user requirement), not a tie-breaker:
    # a 50k-star project stays visible even when the profile is cold.
    score = 0.55 * affinity + 0.20 * pop + 0.12 * fresh + no_desc + 0.10 * _random.random()
    reasons = []
    if affinity > 0.2:
        hit = [tp for tp in topics if profile["topic_w"].get(tp, 0) > 0][:2]
        if hit:
            reasons.append("你感兴趣：" + ", ".join(hit))
    if pop >= 0.8:
        reasons.append(f"高星 {stars}")
    if fresh > 0.7:
        reasons.append("最近活跃")
    return round(score, 4), reasons


def diversify(cands: list[dict[str, Any]], size: int) -> list[dict[str, Any]]:
    """Reorder so the same owner / language / source is not adjacent.

    Gitube's penalty approach (owner -0.35, language -0.08, source -0.12)
    still lets the same owner repeat if their score is much higher (a test
    with 5 candidates / 4 same owner caught two adjacent). We add a hard
    rule: while another owner is available, never place the same owner
    twice in a row or three times in the recent five.

    Why not MMR (the diversity method in synthesis/OpenFeed): MMR needs a
    similarity matrix over every candidate item and is O(n²); this list is
    small and the goal here is *presentation* diversity (no wall of one
    author), not topic coverage, so a cheap penalty is the right tool.
    """
    pool = list(cands)
    picked: list[dict[str, Any]] = []
    while len(picked) < size and pool:
        best_i = 0
        best = -1e9
        recent = picked[-4:]
        last = picked[-1] if picked else None
        owner_counts: dict[str, int] = {}
        for x in picked[-5:]:
            owner_counts[x.get("owner")] = owner_counts.get(x.get("owner"), 0) + 1
        for i, c in enumerate(pool):
            s = c.get("_score", 0.0)
            own = c.get("owner")
            if last is not None and own == last.get("owner"):
                s -= 2.0  # hard: don't put the same owner back-to-back
            elif any(x.get("owner") == own for x in recent):
                s -= 0.35
            if owner_counts.get(own, 0) >= 2:
                s -= 1.0
            if any(x.get("language") and x.get("language") == c.get("language") for x in recent[-2:]):
                s -= 0.08
            if last is not None and last.get("src") == c.get("src"):
                s -= 0.12
            elif any(x.get("src") == c.get("src") for x in recent[-3:]):
                s -= 0.06
            if s > best:
                best = s
                best_i = i
        picked.append(pool.pop(best_i))
    return picked


def ensure_fresh(conn, cfg_data: dict[str, Any], now_ts: float | None = None) -> bool:
    """Background-safe: refresh stale repo metadata from GitHub, capped.

    Feed ranking reads the local DB; if a repo's stars / pushed_at is older
    than 24h and we haven't checked it today, a cheap background pass
    refreshes a small batch (N=8). That is how the feed stays current
    without hitting GitHub on every request.
    """
    import threading
    from . import db as _db
    from .config import Config
    from .github import GitHubClient

    if ensure_fresh._lock.acquire(blocking=False) is False:
        return False

    def _run():
        try:
            cfg = Config.load()
            client = GitHubClient(cfg)
            c2 = _db.connect()
            try:
                import time as _t
                cutoff = _t.strftime("%Y-%m-%dT%H:%M:%S%z", _t.localtime(_t.time() - 86400))
                rows = c2.execute(
                    "SELECT full_name FROM repos WHERE dismissed=0 AND archived=0 AND fork=0 "
                    "AND (metadata_refreshed_at IS NULL OR metadata_refreshed_at = '' "
                    "OR metadata_refreshed_at < ?) ORDER BY stars DESC LIMIT 8",
                    (cutoff,)).fetchall()
                for row in rows:
                    try:
                        r = client.get_repo(row["full_name"])
                        data = {
                            "full_name": r.get("full_name", row["full_name"]),
                            "name": r.get("name"),
                            "owner": (r.get("owner") or {}).get("login"),
                            "description": r.get("description"),
                            "language": r.get("language"),
                            "topics": r.get("topics") or [],
                            "stars": r.get("stargazers_count") or 0,
                            "forks": r.get("forks_count") or 0,
                            "created_at": r.get("created_at"),
                            "pushed_at": r.get("pushed_at"),
                            "html_url": r.get("html_url"),
                            "archived": r.get("archived") or 0,
                            "fork": r.get("fork") or 0,
                        }
                        _db.upsert_repo(c2, data)
                        c2.execute("UPDATE repos SET metadata_refreshed_at=? WHERE full_name=?",
                                   (_db.now_iso(), data["full_name"]))
                        c2.commit()
                    except Exception:
                        continue
            finally:
                c2.close()
        except Exception:
            pass
        finally:
            ensure_fresh._lock.release()

    threading.Thread(target=_run, daemon=True).start()
    return True


ensure_fresh._lock = __import__("threading").Lock()


def recommend_feed(conn, cfg_data: dict[str, Any], sort: str = "rising",
                   limit: int = 24, offset: int = 0, seen: set[str] | None = None,
                   search: str = "", exclude_dismissed: bool = True) -> dict[str, Any]:
    """The feed: profile-affinity ranking + hard-signal sorts + diversification.

    sort:
      - profile: Gitube-style personal feed (affinity 50% + popularity 25% +
        freshness 15% + jitter), then diversified.
      - rising:  star velocity (unchanged, best for "what is hot right now")
      - new:     newest created_at
      - stars:   most stars
      - random:  shuffled pool (exploration)
      - daily / weekly / monthly: **special columns** — curated slices that do
        NOT depend on the profile: daily = the day's hottest new repos,
        weekly = "本周新星" (created in 7 days, sorted by velocity),
        monthly = "本月热门" (created in 30 days, sorted by stars + velocity).
      - classic: hall of fame — star-weighted all-time, deliberately not
        profile-personalized.
    """
    import random as _random
    seen = seen or set()
    profile = build_profile(conn, cfg_data)
    sql = "SELECT * FROM repos WHERE dismissed=0 AND archived=0 AND fork=0"
    args: list[Any] = []
    if search:
        sql += " AND (full_name LIKE ? OR description LIKE ?)"
        like = f"%{search}%"
        args += [like, like]
    rows = [dict(r) for r in conn.execute(sql, args)]
    now = datetime.now(timezone.utc)

    def days(ts: str) -> float:
        dt = _parse(ts)
        return max((now - dt).total_seconds() / 86400.0, 0.05) if dt else 9999.0

    def heat(r: dict[str, Any]) -> float:
        stars = r.get("stars") or 0
        age = days(r.get("created_at") or "")
        vel = min(stars / age, 400.0)
        idle = days(r.get("pushed_at") or "")
        fresh = 1.0 if idle <= 7 else 0.6 if idle <= 30 else 0.3
        return vel * 1.0 + math.log10(stars + 1) * 2.0 + fresh

    if sort == "profile":
        for r in rows:
            r["_score"], r["_reasons"] = affinity_score(r, profile, now)
        rows.sort(key=lambda r: -r["_score"])
        rows = diversify(rows, len(rows))
    elif sort == "new":
        rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    elif sort == "stars":
        rows.sort(key=lambda r: -(r.get("stars") or 0))
    elif sort == "random":
        _random.shuffle(rows)
    elif sort in ("daily", "weekly", "monthly", "classic"):
        # Special columns: hard-signal slices that ignore personalization so
        # a new user (cold start) still gets something meaningful, and a
        # heavy user can always see "the raw hot list" without profile bias.
        window = {"daily": 1, "weekly": 7, "monthly": 30}.get(sort, 0)
        if window:
            rows = [r for r in rows if days(r.get("created_at") or "") <= window]
            # Channel meaning: stars is the primary signal, velocity is the
            # tie-breaker. On a star-dominant channel the order must be
            # explainable ("biggest/newest first"), not an opaque blend.
            rows.sort(key=lambda r: (-(r.get("stars") or 0), -heat(r)))
        else:  # classic: all-time hall of fame (stars dominate)
            rows.sort(key=lambda r: -((r.get("stars") or 0)
                                      + 50.0 * math.log10(1 + (r.get("forks") or 0))))
    else:  # rising
        rows.sort(key=heat, reverse=True)
    rows = [r for r in rows if r["full_name"] not in seen]
    page = rows[offset:offset + limit]
    for r in page:
        r.pop("_score", None)
        r["_reasons"] = r.get("_reasons") or []
    return {
        "items": page, "offset": offset + len(page), "total": len(rows), "sort": sort,
        "has_more": offset + len(page) < len(rows),
        "profile": {"interests": (cfg_data.get("prefs") or {}).get("interests") or [],
                    "top_topics": sorted(profile["topic_w"].items(), key=lambda kv: -kv[1])[:8]},
    }


def cover_seed(full_name: str) -> dict[str, Any]:
    """Deterministic cover design inputs: the UI renders the color from these.

    Language color + activity-driven grid (same idea as Gitube's cover.ts):
    we ship a language->color map rather than fetching GitHub's colour.
    """
    colors = {
        "python": "#3572A5", "javascript": "#f1e05a", "typescript": "#3178c6",
        "rust": "#dea584", "go": "#00ADD8", "java": "#b07219", "c": "#555555",
        "c++": "#f34b7d", "c#": "#178600", "ruby": "#701516", "php": "#4F5D95",
        "swift": "#F05138", "kotlin": "#A97BFF", "shell": "#89e051", "html": "#e34c26",
        "css": "#563d7c", "vue": "#41b883", "dart": "#00B4AB", "scala": "#c22d40",
    }
    seed = 0
    for ch in full_name:
        seed = (seed * 31 + ord(ch)) & 0xFFFFFFFF
    return {"seed": seed, "colors": colors}


# ---------------------------------------------------------------------------
# Optional semantic search (AI layer). Off by default; no key -> no call.
# ---------------------------------------------------------------------------

def semantic_scores(conn, cfg_data: dict[str, Any], text: str, top_k: int = 50) -> dict[str, float]:
    """Embedding-based similarity, if an embedding endpoint is configured.

    Design (ADR-004): this is an *optional enhancement*, never a dependency.
    Config keys:
      embeddings.url   e.g. http://localhost:11434/v1/embeddings
      embeddings.model e.g. nomic-embed-text
      embeddings.api_key （可选）
    Returns {"owner/repo": cosine_sim} for the top_k best matches, or {} when
    not configured / on any error (caller falls back to lexical matching).
    """
    import json as _json
    import urllib.request
    emb = (cfg_data.get("embeddings") or {})
    url = (emb.get("url") or "").strip()
    model = (emb.get("model") or "").strip()
    if not url or not model or not text.strip():
        return {}

    def _embed(inputs: list[str]) -> list[list[float]]:
        payload = _json.dumps({"model": model, "input": inputs}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + (emb.get("api_key") or ""),
        })
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
        return [d["embedding"] for d in data.get("data", [])]

    def _cos(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(y * y for y in b) ** 0.5
        return dot / (na * nb + 1e-9)

    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT full_name, description, topics FROM repos WHERE dismissed=0 LIMIT 2000")]
        if not rows:
            return {}
        docs = [f"{r['full_name']} {r.get('description') or ''} {r.get('topics') or ''}"[:500] for r in rows]
        qvec = _embed([text[:500]])[0]
        vecs = _embed(docs)
        scored = sorted(((r["full_name"], _cos(qvec, v)) for r, v in zip(rows, vecs)),
                        key=lambda kv: -kv[1])
        return dict(scored[:top_k])
    except Exception:
        return {}

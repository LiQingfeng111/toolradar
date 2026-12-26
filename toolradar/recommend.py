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

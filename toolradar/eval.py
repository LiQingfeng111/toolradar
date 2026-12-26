"""Evaluation harness for the two things that matter:
  1. Agent matching quality (`matcher.match`) — given a task description,
     did the expected repo show up in the top-K?
  2. Ranking quality on a labelled set — does the profile-aware ranker put
     the "relevant" repos above the "not relevant" ones?

No network needed: the tasks point at repos already in the local DB.

Usage:
    python -m toolradar.cli eval            # run the default evaluation set
    python -m toolradar.cli eval --json     # machine-readable

Metrics:
    - Top-1 / Top-3 accuracy (matcher): expected repo in first / first-3.
    - MRR (mean reciprocal rank) for the matcher.
    - NDCG@10 for ranking: relevance graded 2 = relevant, 0 = unrelated.
    - Precision@10 for ranking.

Why this exists (docs/SEARCH_AND_AI.md): the recommended ranker is rule-based;
the only way to know a rule change helps is a fixed labelled set and a number
that moves. Keep this list small and honest — it is a regression net, not a
benchmark.
"""
from __future__ import annotations

import json
import math
from typing import Any

from . import db, matcher, recommend
from .config import Config

# Tasks: (task description, expected repo full_name).
# Chosen to span Chinese / English / mixed and different intents.
MATCH_TASKS: list[tuple[str, str]] = [
    ("把网页转成 PDF 并合并", "Stirling-Tools/Stirling-PDF"),
    ("download video from youtube", "yt-dlp/yt-dlp"),
    ("markdown editor with vim keys", "markserv/markserv"),
    ("把视频转成 GIF", "yt-dlp/yt-dlp"),
    ("命令行搜索文件内容", "BurntSushi/ripgrep"),
    ("ocr screenshot text extraction", "tesseract-ocr/tesseract"),
    ("a sqlite database viewer", "sqlitebrowser/sqlitebrowser"),
    ("terminal file manager", "ranger/ranger"),
    ("python http api framework", "fastapi/fastapi"),
    ("代码格式化的工具", "prettier/prettier"),
    ("desktop markdown notes app", "obsidianmd/obsidian-releases"),
    ("screenshot and annotate image", "flameshot-org/flameshot"),
    ("json viewer and formatter", "jqlang/jq"),
    ("password manager cli", "gopasspw/gopass"),
    ("web browser automation for testing", "microsoft/playwright"),
    ("用 Go 写的 web 框架", "gin-gonic/gin"),
    ("self hosted photo gallery", "immich-app/immich"),
    ("RSS reader for terminal", "newsboat/newsboat"),
    ("kubernetes dashboard", "kubernetes-retired/dashboard"),
    ("database admin gui", "dbeaver/dbeaver"),
    ("a fast terminal downloader for websites", "iawia002/lux"),
]

# Ranking evaluation: (query, relevant repos, unrelated repos, field to query)
# The "query" is a topic/language the profile would be configured with.
RANK_TASKS: list[dict[str, Any]] = [
    {"query": "pdf", "relevant": ["Stirling-Tools/Stirling-PDF", "py-pdf/pypdf", "dompdf/dompdf"]},
    {"query": "video", "relevant": ["yt-dlp/yt-dlp", "ffmpeg/FFmpeg"]},
    {"query": "cli", "relevant": ["BurntSushi/ripgrep", "jqlang/jq", "sharkdp/bat"]},
    {"query": "database", "relevant": ["sqlitebrowser/sqlitebrowser", "dbeaver/dbeaver"]},
    {"query": "llm", "relevant": ["ollama/ollama", "langchain-ai/langchain"]},
]


def _stable_scores():
    """Make ranking evaluation deterministic: freeze the jitter seed.

    The profile ranker adds a small `0.12 * random()` jitter per repo. For an
    evaluation that must be comparable run-to-run we seed the stdlib RNG
    around the ranking call and restore it afterwards.
    """
    import contextlib
    import random

    @contextlib.contextmanager
    def _ctx():
        state = random.getstate()
        random.seed(1234)
        try:
            yield
        finally:
            random.setstate(state)
    return _ctx()


def _dcg(rels: list[float]) -> float:
    return sum(r / math.log2(i + 2) for i, r in enumerate(rels))


def ndcg_at(ranked_rels: list[float], k: int = 10) -> float:
    dcg = _dcg(ranked_rels[:k])
    ideal = _dcg(sorted(ranked_rels, reverse=True)[:k])
    return dcg / ideal if ideal > 0 else 0.0


def eval_matcher(conn, cfg_data: dict[str, Any] | None = None, k: int = 3) -> dict[str, Any]:
    """Run MATCH_TASKS through matcher.match and report Top-1/Top-3/MRR.

    Tasks whose expected repo is missing or archived in the local corpus are
    counted as "skipped" (a corpus gap, not a matcher failure); they are
    still listed so the gap stays visible.
    """
    cfg_data = cfg_data or {"agent": {"min_score": 0.2}}
    rows = {r["full_name"]: dict(r) for r in conn.execute("SELECT * FROM repos")}
    top1 = top3 = evaluated = 0
    rr = 0.0
    details = []
    for text, expected in MATCH_TASKS:
        row = rows.get(expected)
        if not row or row.get("archived"):
            details.append({"text": text, "expected": expected, "rank": 0,
                            "skipped": True, "top3": []})
            continue
        evaluated += 1
        res = matcher.match(text, cfg_data, limit=10, conn=conn)
        names = [r["full_name"] for r in res]
        rank = names.index(expected) + 1 if expected in names else 0
        if rank == 1:
            top1 += 1
        if 1 <= rank <= k:
            top3 += 1
        if rank:
            rr += 1.0 / rank
        details.append({"text": text, "expected": expected, "rank": rank,
                        "top3": names[:3]})
    n = max(evaluated, 1)
    return {"tasks": len(MATCH_TASKS), "evaluated": evaluated,
            "skipped": len(MATCH_TASKS) - evaluated,
            "top1": round(top1 / n, 4), "top3": round(top3 / n, 4),
            "mrr": round(rr / n, 4), "details": details}


def eval_ranking(conn, cfg_data: dict[str, Any] | None = None, k: int = 10) -> dict[str, Any]:
    """Profile-aware ranking: does the ranker put relevant repos high?

    Precision@k / NDCG@k over the *whole* candidate pool would be dominated
    by the pool size (70 repos, 3 relevant -> precision can never exceed
    0.3). We therefore report the rank of the relevant repos (mean reciprocal
    rank) plus precision over "top 10% of the pool" as a fairer number.
    """
    cfg_data = cfg_data or {}
    precisions = []
    ndcgs = []
    mrrs = []
    cutoff = max(k, 1)
    for task in RANK_TASKS:
        query = task["query"]
        relevant = set(task.get("relevant") or [])
        cfg = json.loads(json.dumps(cfg_data))
        cfg.setdefault("prefs", {})["topics"] = [query]
        cfg["prefs"]["languages"] = []
        cfg["prefs"]["interests"] = []
        with _stable_scores():
            res = recommend.recommend_feed(conn, cfg, sort="profile", limit=200)
        ranked = [r["full_name"] for r in res["items"]]
        rels = [1.0 if n in relevant else 0.0 for n in ranked[:cutoff]]
        precisions.append(sum(rels) / cutoff)
        ndcgs.append(ndcg_at(rels, cutoff))
        # reciprocal rank of the first relevant repo (0 if none in the list)
        rr = 0.0
        for i, n in enumerate(ranked):
            if n in relevant:
                rr = 1.0 / (i + 1)
                break
        mrrs.append(rr)
    n = max(len(RANK_TASKS), 1)
    return {"tasks": len(RANK_TASKS),
            "mrr": round(sum(mrrs) / n, 4),
            "precision@10": round(sum(precisions) / len(precisions), 4),
            "ndcg@10": round(sum(ndcgs) / len(ndcgs), 4),
            "pool": "dynamic (all active repos)"}


def run(conn=None, cfg: Config | None = None) -> dict[str, Any]:
    cfg = cfg or Config.load()
    own = conn is None
    conn = conn or db.connect()
    try:
        match = eval_matcher(conn, cfg.data)
        rank = eval_ranking(conn, cfg.data)
        return {"matcher": match, "ranking": rank,
                "note": "top1/top3/mrr for matcher; precision@10 / ndcg@10 for ranking"}
    finally:
        if own:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    import sys
    out = run()
    if "--json" in (argv or sys.argv[1:]):
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        m, r = out["matcher"], out["ranking"]
        print(f"matcher  tasks={m['tasks']} evaluated={m['evaluated']} skipped={m['skipped']} "
              f"top1={m['top1']} top3={m['top3']} mrr={m['mrr']}")
        print(f"ranking  tasks={r['tasks']} mrr={r['mrr']} precision@10={r['precision@10']} ndcg@10={r['ndcg@10']}")
        print("matcher misses:")
        for d in m["details"]:
            if d["rank"] == 0 and not d.get("skipped"):
                print("  ", d["text"], "-> expected", d["expected"], "got", d["top3"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


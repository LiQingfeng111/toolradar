"""Match an agent's current task description against local tool inventory.

Why not pure keyword search: a task says "把网页转成 PDF" while the repo is
described as "convert HTML to PDF". We combine:
- token overlap with name / description / topics / README excerpts
- synonyms via a small bilingual glossary (cheap, deterministic, no model)
- optional bonus if a repo was favorited/downloaded (user already trusts it)

Output is ranked with a "why" so the agent / UI can show a short reason.
"""
from __future__ import annotations

import re
from typing import Any

from . import db

STOPWORDS = set("""
a an the and or of to for with in on at by from as is are be this that it
i you we they he she my our your their please help me make create build write
implement add fix use using create 我 你 的 了 请 帮 帮我 把 一个 这个 用 做 写 实现 需要 可以 然后
""".split())

# task-language -> repo vocabulary (both directions). Index side adds these
# terms to the document so Chinese tasks match English repos.
SYNONYMS: dict[str, list[str]] = {
    "pdf": ["pdf", "文档", "报告"],
    "网页": ["html", "web", "website", "网页"],
    "爬虫": ["crawler", "scrape", "scraper", "crawl", "spider"],
    "抓取": ["scrape", "crawl", "fetch", "crawler"],
    "下载": ["download", "downloader", "fetch"],
    "翻译": ["translate", "translation", "translator"],
    "视频": ["video", "ffmpeg", "player"],
    "音频": ["audio", "sound", "music"],
    "图片": ["image", "picture", "photo", "图像"],
    "截图": ["screenshot", "capture"],
    "压缩": ["zip", "compress", "archive", "压缩"],
    "加密": ["encrypt", "crypto", "cipher"],
    "终端": ["terminal", "cli", "shell", "命令行"],
    "命令行": ["cli", "terminal", "command"],
    "数据库": ["database", "sql", "sqlite", "数据库"],
    "笔记": ["note", "notes", "markdown", "笔记"],
    "文档": ["document", "docs", "markdown", "文档"],
    "搜索": ["search", "grep", "find"],
    "编辑器": ["editor", "ide", "text"],
    "聊天": ["chat", "llm", "assistant"],
    "大模型": ["llm", "ai", "gpt", "模型"],
    "模型": ["llm", "model", "ai"],
    "游戏": ["game", "gamedev", "游戏"],
    "音乐": ["music", "audio", "player"],
    "日历": ["calendar", "schedule"],
    "备份": ["backup", "sync"],
    "同步": ["sync", "backup"],
    "格式化": ["format", "formatter", "pretty"],
    "测试": ["test", "testing", "pytest"],
    "部署": ["deploy", "deployment", "docker", "k8s"],
    "容器": ["docker", "container", "k8s"],
    "监控": ["monitor", "monitoring", "metrics"],
    "图表": ["chart", "plot", "graph", "visualization"],
    "图表": ["chart", "plot", "graph"],
    "文件": ["file", "files", "fs"],
    "代理": ["proxy", "http"],
    "转换": ["convert", "converter", "transform"],
    "自动": ["automation", "auto", "automate"],
    "自动化": ["automation", "auto", "automate"],
}

_EN_WORDS = re.compile(r"[a-zA-Z][a-zA-Z0-9_+-]{1,}")
_ZH_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")


def _tokens(text: str) -> set[str]:
    text = (text or "").lower()
    out: set[str] = set()
    for w in _EN_WORDS.findall(text):
        w = w.strip("+-")
        if w and w not in STOPWORDS and len(w) > 1:
            out.add(w)
    for run in _ZH_RUN.findall(text):
        # "网页转成PDF并合并" is ONE run: substring-first, don't turn it
        # into meaningless bigrams that accidentally hit unrelated words.
        for k in SYNONYMS:
            if k in run:
                out.add(k)
        for i in range(len(run) - 1):
            out.add(run[i:i + 2])
    return out


def _task_pairs(text: str) -> list[tuple[str, set[str]]]:
    """Legible pairs of (Chinese keyword, English synonyms) found in the task.

    The matcher scores documents on these pairs, not on individual words:
    "网页转成 PDF" makes ("网页" → {html, web, website}) and ("pdf" → {pdf})
    but not a free-for-all bag where "web" alone counts as a hit.
    """
    lower = (text or "").lower()
    en = {w.strip("+-") for w in _EN_WORDS.findall(lower)}
    pairs: list[tuple[str, set[str]]] = []
    for zh, ens in SYNONYMS.items():
        if zh in lower or any(e in en for e in ens):
            pairs.append((zh, set(ens) | {zh}))
    return pairs


def expand(tokens: set[str], doc_side: bool) -> set[str]:
    out = set(tokens)
    if doc_side:
        # if doc contains an English word, add Chinese keys whose synonym list contains it
        for zh, ens in SYNONYMS.items():
            if any(e in tokens for e in ens):
                out.add(zh)
                out.update(ens)
    else:
        for t in list(tokens):
            out.update(SYNONYMS.get(t, []))
            # English token that appears in a synonym list -> its Chinese key + siblings
            for zh, ens in SYNONYMS.items():
                if t in ens:
                    out.add(zh)
                    out.update(ens)
    return out


def _doc_for(repo: dict[str, Any]) -> set[str]:
    parts = [repo.get("name", ""), repo.get("description", ""),
             " ".join(repo.get("topics") or []),
             (repo.get("readme_cached") or "")[:6000],
             repo.get("summary", "")]
    return _tokens(" ".join(parts))


def _doc_weighted(repo: dict[str, Any]) -> dict[str, float]:
    """Field-weighted document terms.

    Why: a README mentions "HTML" and "PDF" in passing while the repo name
    says what it actually is. Name/description/topics must dominate and the
    README should only contribute topical evidence, not outvote the title.
    """
    strong: dict[str, float] = {}

    def add(text: str, weight: float) -> None:
        for t in _tokens(text):
            strong[t] = strong.get(t, 0.0) + weight

    add(repo.get("name", ""), 3.0)
    add(repo.get("description", ""), 2.0)
    add(" ".join(repo.get("topics") or []), 1.5)
    add(repo.get("summary", ""), 1.0)
    add((repo.get("readme_cached") or "")[:6000], 0.4)
    return strong


def match(text: str, cfg_data: dict[str, Any], limit: int = 3,
          conn=None) -> list[dict[str, Any]]:
    own = conn is None
    if own:
        conn = db.connect()
    try:
        pairs = _task_pairs(text)
        plain = _tokens(text)
        if not pairs and not plain:
            return []
        favs = set(db.iter_favorites(conn))
        counts = db.feedback_counts(conn, days=180)
        rows = list(conn.execute("SELECT * FROM repos WHERE dismissed=0 AND archived=0 AND fork=0"))
        # keep it fast: only the top 3000 by score matter for suggestions
        rows.sort(key=lambda r: -(r["score"] or 0))
        rows = rows[:3000]
        results = []
        for row in rows:
            r = dict(row)
            doc_w = _doc_weighted(r)
            doc_tokens = set(doc_w)
            # Score each task pair independently: a repo earns the pair's
            # points only if the repo talks about THAT concept (any of its
            # synonyms in name/description/topics/README). This is what
            # stops a generic "web" mention from satisfying "网页".
            hit_pairs: list[str] = []
            raw = 0.0
            core = max(float(doc_w.get(t, 0.0)) for t in doc_tokens) if doc_tokens else 0.0
            for zh, syn in pairs:
                overlap = doc_tokens & syn
                if not overlap:
                    continue
                w = max(doc_w.get(t, 0.0) for t in overlap)
                # Identity relevance: the concept has to show up in the
                # repo's name/description/topics, not just once in a README.
                if w >= 0.8:
                    raw += w * 0.8 + 0.5
                    hit_pairs.append(zh)
            if not hit_pairs:
                continue
            # literal task words not covered by the glossary (names, tools)
            leftover = plain - set().union(*(syn for _, syn in pairs)) if pairs else plain
            for t in leftover:
                if len(t) >= 3 and t in doc_tokens and doc_w.get(t, 0.0) >= 0.8:
                    raw += doc_w.get(t, 0.0) * 0.5
                    hit_pairs.append(t)
            if not hit_pairs:
                continue
            denom = (len(pairs) if pairs else 1) * 1.3
            score = (raw / denom) * 2.0
            if r["full_name"] in favs:
                score += 1.0
            if r["full_name"] in counts:
                score += 0.3
            score += min(max(r["score"] or 0, 0) / 20.0, 0.5)
            results.append({"full_name": r["full_name"], "description": r["description"],
                            "html_url": r["html_url"], "stars": r["stars"],
                            "language": r["language"], "score": round(score, 3),
                            "downloaded": bool(r.get("downloaded_at")),
                            "local_path": r.get("download_path") or "",
                            "reason": "匹配：" + ", ".join(hit_pairs[:5]),
                            "matched": hit_pairs[:6]})
        results.sort(key=lambda x: (-x["score"], -x["stars"]))
        min_score = float((cfg_data.get("agent") or {}).get("min_score", 0.35))
        return [x for x in results if x["score"] >= min_score][:limit]
    finally:
        if own:
            conn.close()

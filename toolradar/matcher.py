"""Match an agent's current task description against the local tool inventory.

Approach (deterministic, no API / no model):
  1. Tokenise the task (English words + Chinese n-grams + a bilingual glossary).
  2. Build a BM25 index over each repo's text: name, description, topics and
     README. Field weights let "name" dominate ("ripgrep is a search tool"),
     README only adds topical evidence.
  3. Score = BM25-like lexical score + concept-pair coverage (the glossary
     pairs let a Chinese task match English repo vocabulary).
  4. Small popularity/feedback priors, then rank.

Why BM25-like instead of naive overlap: a long README that mentions "search"
once must not outrank a repo literally called "ripgrep — file search".
"""
from __future__ import annotations

import math
import re
from typing import Any

from . import db

STOPWORDS = set("""
a an the and or of to for with in on at by from as is are be this that it
i you we they he she my our your their please help me make create build write
implement add fix use using create a
""".split())

# Bilingual glossary. The pair "zh -> [en...]" is a *concept*: a repo matches
# the concept if any synonym appears in its text. This is the cheap, offline
# replacement for cross-lingual embeddings.
SYNONYMS: dict[str, list[str]] = {
    "pdf": ["pdf"],
    "网页": ["html", "web", "website", "网页"],
    "爬虫": ["crawler", "scrape", "scraper", "crawl", "spider"],
    "抓取": ["scrape", "crawl", "fetch", "crawler"],
    "下载": ["download", "downloader", "dl", "fetch"],
    "翻译": ["translate", "translation", "translator"],
    "视频": ["video", "ffmpeg", "player", "movie"],
    "音频": ["audio", "sound", "music"],
    "图片": ["image", "picture", "photo", "图像"],
    "截图": ["screenshot", "capture", "snip"],
    "压缩": ["zip", "compress", "archive"],
    "加密": ["encrypt", "crypto", "cipher"],
    "终端": ["terminal", "cli", "shell", "tui"],
    "命令行": ["cli", "terminal", "command"],
    "数据库": ["database", "sql", "sqlite", "db"],
    "笔记": ["note", "notes", "markdown", "obsidian"],
    "文档": ["document", "docs", "markdown", "readme"],
    "搜索": ["search", "grep", "find", "ripgrep", "ag"],
    "编辑器": ["editor", "ide", "vim", "neovim"],
    "聊天": ["chat", "llm", "assistant", "gpt"],
    "大模型": ["llm", "ai", "gpt", "model"],
    "模型": ["llm", "model", "ai"],
    "游戏": ["game", "gamedev", "godot"],
    "音乐": ["music", "audio", "player"],
    "日历": ["calendar", "schedule"],
    "备份": ["backup", "sync"],
    "同步": ["sync", "backup"],
    "格式化": ["format", "formatter", "prettier"],
    "测试": ["test", "testing", "pytest", "e2e"],
    "部署": ["deploy", "deployment", "docker", "kubernetes"],
    "容器": ["docker", "container", "kubernetes", "k8s"],
    "监控": ["monitor", "monitoring", "metrics", "dashboard"],
    "图表": ["chart", "plot", "graph", "visualization"],
    "文件": ["file", "files", "fs"],
    "代理": ["proxy", "http"],
    "转换": ["convert", "converter", "transform"],
    "自动": ["automation", "auto", "automate"],
    "自动化": ["automation", "auto", "automate"],
    "标记": ["markdown", "annotate", "annotation"],
    "照片": ["photo", "gallery", "image"],
    "浏览器": ["browser", "chrome", "firefox", "playwright"],
    "自动化测试": ["playwright", "selenium", "testing", "e2e"],
    "框架": ["framework", "library", "sdk"],
    "http": ["http", "api", "rest", "web"],
    "api": ["api", "rest", "http", "endpoint"],
    "密码": ["password", "passwd", "secret", "vault"],
    "密码管理": ["password", "manager", "gopass", "vault"],
    "rss": ["rss", "feed", "reader", "atom"],
    "阅读器": ["reader", "read"],
    "文件管理器": ["file manager", "fm", "ranger", "files"],
    "字幕": ["subtitle", "srt", "caption"],
    "ocr": ["ocr", "optical", "tesseract", "text recognition"],
    "文字识别": ["ocr", "tesseract", "text recognition"],
    "笔记软件": ["notes", "obsidian", "markdown", "app"],
    "json": ["json", "formatter", "jq", "viewer"],
    "viewer": ["viewer", "view", "display"],
    "sqlite": ["sqlite", "sqlitebrowser", "database"],
    "dashboard": ["dashboard", "ui", "admin"],
    "k8s": ["kubernetes", "k8s", "cluster"],
    "kubernetes": ["kubernetes", "k8s", "cluster"],
}

_EN_WORDS = re.compile(r"[a-zA-Z][a-zA-Z0-9_+.-]{1,}")
_ZH_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")

# BM25 parameters and field weights.
_K1 = 1.2
_B = 0.75
_FIELD_WEIGHT = {"name": 3.0, "desc": 2.0, "topics": 1.5, "readme": 0.4}


def _stem(w: str) -> str:
    """Tiny, deterministic suffix stripper (enough for plural/s-form cases).

    Only strips a trailing 's' when it is not part of a known ending like
    '-ss' / '-us' / '-is' / '-es' (so "kubernetes" stays "kubernetes").
    """
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is", "as", "os", "es")):
        return w[:-1]
    return w


def _tokenize(text: str) -> list[str]:
    """Token list (keeps duplicates: BM25 wants term frequency)."""
    text = (text or "").lower()
    out: list[str] = []
    for w in _EN_WORDS.findall(text):
        w = w.strip("+-.")
        if w and len(w) > 1 and w not in STOPWORDS:
            out.append(_stem(w))
    for run in _ZH_RUN.findall(text):
        # Chinese: add known glossary keys present in the run + bigrams.
        for k in SYNONYMS:
            if k in run:
                out.append(k)
        for i in range(len(run) - 1):
            out.append(run[i:i + 2])
    return out


def _task_concepts(text: str) -> list[tuple[str, set[str]]]:
    """Concept pairs (zh -> {all synonyms + zh}) present in the task.

    Only *distinct* concepts are kept: "kubernetes dashboard" should produce
    {kubernetes, dashboard}, not six overlapping groups that all match the
    same word. Overlap is dropped by keeping the first concept whose words
    are a subset of another matched concept.
    """
    lower = (text or "").lower()
    en = {_stem(w.strip("+-")) for w in _EN_WORDS.findall(lower)}
    matched: list[tuple[str, set[str]]] = []
    for zh, ens in SYNONYMS.items():
        synonyms = {_stem(e) for e in ens} | {zh}
        if zh in lower or (en & synonyms):
            matched.append((zh, synonyms))
    # Drop a concept if all its words are already covered by an earlier one.
    out: list[tuple[str, set[str]]] = []
    covered: set[str] = set()
    for zh, syn in matched:
        if syn <= covered:
            continue
        out.append((zh, syn))
        covered |= syn
    return out


def _doc_fields(repo: dict[str, Any]) -> dict[str, list[str]]:
    return {
        "name": _tokenize(repo.get("name", "")),
        "desc": _tokenize(repo.get("description", "")),
        "topics": _tokenize(" ".join(repo.get("topics") or [])),
        "readme": _tokenize((repo.get("readme_cached") or "")[:6000]),
    }


def _index(rows: list[dict[str, Any]]) -> tuple[dict[str, dict[str, list[str]]], dict[str, float], float]:
    """Build per-doc term lists + corpus document frequency + avg doc length."""
    docs: dict[str, dict[str, list[str]]] = {}
    df: dict[str, int] = {}
    total_len = 0
    for r in rows:
        fields = _doc_fields(r)
        docs[r["full_name"]] = fields
        toks = set()
        for fl in fields.values():
            toks.update(fl)
        for t in toks:
            df[t] = df.get(t, 0) + 1
        total_len += sum(len(v) for v in fields.values())
    n = max(len(rows), 1)
    return docs, df, total_len / n


def _bm25(doc_fields: dict[str, list[str]], df: dict[str, int], avgdl: float,
          query_tokens: list[str], n_docs: int) -> float:
    """Sum over query terms of weighted BM25 term scores."""
    score = 0.0
    qset = list(dict.fromkeys(query_tokens))
    if not qset:
        return 0.0
    for term in qset:
        n_qi = df.get(term, 0)
        if not n_qi:
            continue
        # IDF with a floor so very common words still contribute a little
        idf = math.log(1 + (n_docs - n_qi + 0.5) / (n_qi + 0.5))
        weighted_tf = 0.0
        for field, weight in _FIELD_WEIGHT.items():
            tf = doc_fields[field].count(term)
            if tf:
                weighted_tf += weight * tf
        dl = sum(len(v) for v in doc_fields.values()) or 1
        score += idf * (weighted_tf * (_K1 + 1)) / (weighted_tf + _K1 * (1 - _B + _B * dl / max(avgdl, 1)))
    return score


def match(text: str, cfg_data: dict[str, Any], limit: int = 3,
          conn=None) -> list[dict[str, Any]]:
    own = conn is None
    if own:
        conn = db.connect()
    try:
        q_tokens = _tokenize(text)
        concepts = _task_concepts(text)
        if not q_tokens and not concepts:
            return []
        favs = set(db.iter_favorites(conn))
        counts = db.feedback_counts(conn, days=180)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM repos WHERE dismissed=0 AND archived=0 AND fork=0")]
        if not rows:
            return []
        docs, df, avgdl = _index(rows)
        results = []
        for r in rows:
            full = r["full_name"]
            fields = docs[full]
            lexical = _bm25(fields, df, avgdl, q_tokens, len(rows))
            # Concept coverage: how many task concepts the repo talks about,
            # and whether the concept shows up in identity fields (name/desc/
            # topics) rather than only the README.
            all_tokens = set().union(*[set(v) for v in fields.values()])
            ident_tokens = set(fields["name"]) | set(fields["desc"]) | set(fields["topics"])
            hit = 0
            ident_hit = 0
            reasons = []
            for zh, syn in concepts:
                if all_tokens & syn:
                    hit += 1
                    reasons.append(zh)
                    if ident_tokens & syn:
                        ident_hit += 1
            coverage = (hit / max(len(concepts), 1)) * 4.0
            identity = (ident_hit / max(len(concepts), 1)) * 3.0
            score = lexical * 0.15 + coverage + identity
            if full in favs:
                score += 0.8
            if full in counts:
                score += 0.3
            score += min(max(r.get("stars") or 0, 0), 50000) / 50000.0 * 0.4
            if hit == 0 and lexical == 0:
                continue
            results.append({"full_name": full, "description": r["description"],
                            "html_url": r["html_url"], "stars": r["stars"],
                            "language": r["language"], "score": round(score, 3),
                            "downloaded": bool(r.get("downloaded_at")),
                            "local_path": r.get("download_path") or "",
                            "reason": "匹配：" + ", ".join(reasons[:5]) if reasons else "匹配关键词",
                            "matched": reasons[:6]})
        results.sort(key=lambda x: (-x["score"], -x["stars"]))
        min_score = float((cfg_data.get("agent") or {}).get("min_score", 0.35))
        return [x for x in results if x["score"] >= min_score][:limit]
    finally:
        if own:
            conn.close()


def expand(tokens: set[str], doc_side: bool = False) -> set[str]:
    """Back-compat helper: expand a token set through the glossary."""
    out = set(tokens)
    for t in list(tokens):
        out.update(SYNONYMS.get(t, []))
        for zh, ens in SYNONYMS.items():
            if t in ens:
                out.add(zh)
                out.update(ens)
    return out


def _doc_weighted(repo: dict[str, Any]) -> dict[str, float]:
    """Back-compat view of field weights (used by tests/old callers)."""
    out: dict[str, float] = {}
    for field, weight in _FIELD_WEIGHT.items():
        for t in _doc_fields(repo)[field]:
            out[t] = out.get(t, 0.0) + weight
    return out

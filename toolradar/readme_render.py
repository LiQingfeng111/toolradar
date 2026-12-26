"""Render a README (Markdown) into safe HTML for the detail modal.

Why not a Markdown library: stdlib-only project; the subset used by GitHub
READMEs is small (headings, lists, code fences, inline code, links, images,
tables, blockquotes). We do it ourselves and *sanitize* by construction:
everything is HTML-escaped first, then a small whitelist of tags is emitted.
No raw HTML from the README ever reaches the page.

GitHub-relative image URLs (/docs/x.png, ./x.png) are rewritten to the raw
URL so the browser can actually load them.
"""
from __future__ import annotations

import html
import re

_BASE = "https://raw.githubusercontent.com"


def _rewrite_url(url: str, full_name: str, branch: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith(("http://", "https://", "data:")):
        return u
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return f"{_BASE}/{full_name}/{branch}{u}"
    u = re.sub(r"^\./", "", u)
    return f"{_BASE}/{full_name}/{branch}/{u}"


def _inline(text: str, full_name: str, branch: str) -> str:
    """Inline markdown -> HTML.

    Safe by construction: the text is HTML-escaped FIRST (so any raw HTML in
    the README becomes visible text, never an element), then a small set of
    our own tags is introduced by the regexes below.
    """
    out = html.escape(text, quote=True)

    def _un(m):
        # undo escaping inside a captured URL/label, but only for safe chars
        return html.unescape(m).replace('"', "&quot;")

    # images ![alt](url)
    def _img(m):
        alt = m.group(1)
        url = _rewrite_url(m.group(2).split(" ")[0], full_name, branch)
        return f'<img src="{html.escape(html.unescape(url))}" alt="{alt}" loading="lazy">'
    out = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _img, out)
    # links [text](url)
    def _a(m):
        label, url = m.group(1), m.group(2).split(" ")[0]
        u = _rewrite_url(html.unescape(url), full_name, branch)
        return (f'<a href="{html.escape(u)}" target="_blank" '
                f'rel="noopener noreferrer">{label}</a>')
    out = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _a, out)
    # inline code `x`
    out = re.sub(r"`([^`]+)`", lambda m: f'<code>{m.group(1)}</code>', out)
    # bold / italic
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", out)
    # drop raw HTML-ish tags the README may have contained (they were escaped
    # to &lt;...&gt; above and remain plain text - keep them readable)
    return out


def _table(rows: list[str], full_name: str, branch: str) -> str:
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    if not cells:
        return ""
    head = "".join(f"<th>{_inline(c, full_name, branch)}</th>" for c in cells[0])
    body = "".join(
        "<tr>" + "".join(f"<td>{_inline(c, full_name, branch)}</td>" for c in row) + "</tr>"
        for row in cells[2:] if row)
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def render_markdown(md: str, full_name: str, branch: str = "main") -> str:
    """Markdown subset -> HTML. Safe by construction."""
    md = (md or "").replace("\r\n", "\n")
    # Strip raw HTML block tags GitHub READMEs commonly start with
    # (<p align="center">, <div align="center">, <img ...>); we do not parse
    # HTML, so leaving them shows escaped garbage. Markdown inside the block
    # (images, links) is still processed below.
    md = re.sub(r"</?(?:p|div|center|details|summary|br|hr|table|thead|tbody|tr|td|th|"
                r"a|img|b|i|strong|em|code|pre|span|h[1-6]|picture|source)\b[^>]*>", "", md)
    # <picture><source media=... srcset=...>...</picture> — the source tags are
    # stripped above; the inner <img> was stripped too, but if the README used
    # Markdown images inside it they survive. Empty lines left over are fine.
    lines = md.split("\n")
    out: list[str] = []
    i = 0
    in_code = False
    code_lang = ""
    code_buf: list[str] = []
    list_buf: list[str] = []
    list_type = ""

    def flush():
        nonlocal list_buf, list_type
        if list_buf:
            tag = "ol" if list_type == "ol" else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{x}</li>" for x in list_buf) + f"</{tag}>")
            list_buf = []

    while i < len(lines):
        line = lines[i]
        # code fence
        if line.strip().startswith("```"):
            if in_code:
                lang = html.escape(code_lang)
                body = html.escape("\n".join(code_buf))
                out.append(f'<pre><code class="lang-{lang}">{body}</code></pre>')
                in_code = False
                code_buf = []
                code_lang = ""
            else:
                in_code = True
                code_lang = line.strip()[3:].strip()
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue
        # table
        if (line.strip().startswith("|") and i + 1 < len(lines)
                and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[i + 1])):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.append(_table(rows, full_name, branch))
            continue
        # heading
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            flush()
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{_inline(m.group(2), full_name, branch)}</h{lvl}>")
            i += 1
            continue
        # blockquote
        if line.strip().startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            out.append("<blockquote>" + _inline(" ".join(quote), full_name, branch) + "</blockquote>")
            continue
        # lists
        mm = re.match(r"^\s*([-*+]|\d+\.)\s+(.*)$", line)
        if mm:
            typ = "ol" if mm.group(1)[0].isdigit() else "ul"
            if list_type and list_type != typ:
                flush()
            list_type = typ
            list_buf.append(_inline(mm.group(2), full_name, branch))
            i += 1
            continue
        # blank
        if not line.strip():
            flush()
            i += 1
            continue
        # paragraph
        para = [line]
        i += 1
        while (i < len(lines) and lines[i].strip()
               and not re.match(r"^(#{1,6})\s", lines[i])
               and not lines[i].strip().startswith(("```", ">", "|"))
               and not re.match(r"^\s*([-*+]|\d+\.)\s+", lines[i])):
            para.append(lines[i])
            i += 1
        flush()
        out.append("<p>" + _inline(" ".join(para), full_name, branch) + "</p>")
    flush()
    if in_code and code_buf:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
    return "\n".join(out)

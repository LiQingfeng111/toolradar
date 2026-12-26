"""Local HTTP API + static UI.

Bound to 127.0.0.1 only and guarded by a random per-launch token so a web
page in the user's browser cannot call the API (CSRF-style). The desktop
shell gets the token through the URL fragment. This mirrors how Tauri
protects its IPC; we do it explicitly because we don't have Tauri's layer.

Why HTTP at all: the UI is a plain HTML/JS page and we want the same API
for the desktop shell, the CLI/MCP, and debugging in a browser.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import cache, collect, db, detail, downloads, matcher, paths, recommend, scheduler, search as _search, updates as _updates
from .github import GitHubClient, GitHubError, normalize_search_item


def refresh_quota(cfg: Config) -> dict[str, Any]:
    """Cheap rate-limit snapshot so the UI can show 'Token: 未配置 / 剩余 N'."""
    from .github import GitHubClient
    try:
        rl = GitHubClient(cfg).rate_limit()
        res = rl.get("resources") or {}
        return {
            "search": res.get("search", {}),
            "core": res.get("core", {}),
            "fetched_at": db.now_iso(),
        }
    except Exception as e:  # noqa: BLE001
        return {"error": str(e), "fetched_at": db.now_iso()}


def _stale(iso: str, seconds: int) -> bool:
    """True when a 'YYYY-MM-DDTHH:MM:SS+zzzz' timestamp is older than seconds."""
    if not iso:
        return True
    try:
        import time as _t
        t = _t.mktime(_t.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
        return (_t.time() - t) > seconds
    except Exception:
        return True
from .config import Config

UI_DIR = paths.app_root() / "ui"

# shared runtime state (created in make_server)
STATE: dict[str, Any] = {}


def _json_default(o):
    return str(o)


class Handler(BaseHTTPRequestHandler):
    server_version = "ToolRadar/0.1"

    # --- helpers ---
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8",
              extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data: Any, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False, default=_json_default).encode("utf-8"))

    def _error(self, msg: str, code: int = 400) -> None:
        self._json({"error": msg}, code)

    def _authorized(self) -> bool:
        # Static files don't need the token; API calls do.
        token = STATE.get("token")
        if not token:
            return True
        supplied = self.headers.get("X-ToolRadar-Token", "")
        if supplied == token:
            return True
        # Allow same-origin UI: Origin must be our own host.
        origin = self.headers.get("Origin") or ""
        if origin.startswith(f"http://127.0.0.1:{STATE.get('port')}"):
            return True
        return False

    def _body(self) -> dict[str, Any]:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 2_000_000:
            return {}
        raw = self.rfile.read(n)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # --- routing ---
    def do_GET(self):
        path, _, qs = self.path.partition("?")
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(qs, keep_blank_values=True).items()}
        try:
            if path.startswith("/api/"):
                if not self._authorized():
                    self._error("unauthorized", 401)
                    return
                self._api_get(path, q)
            else:
                self._static(path)
        except Exception as e:  # noqa: BLE001
            self._error(f"{type(e).__name__}: {e}", 500)

    def do_POST(self):
        path, _, _ = self.path.partition("?")
        if not self._authorized():
            self._error("unauthorized", 401)
            return
        body = self._body()
        try:
            self._api_post(path, body)
        except Exception as e:  # noqa: BLE001
            self._error(f"{type(e).__name__}: {e}", 500)

    # --- static ---
    def _static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        # prevent traversal
        target = (UI_DIR / rel).resolve()
        if UI_DIR.resolve() not in target.parents and target != UI_DIR.resolve():
            self._error("forbidden", 403)
            return
        if not target.is_file():
            self._error("not found", 404)
            return
        ctype = {
            ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
            ".ico": "image/x-icon", ".json": "application/json",
        }.get(target.suffix.lower(), "application/octet-stream")
        self._send(200, target.read_bytes(), ctype, extra={"Cache-Control": "no-cache"})

    # --- API ---
    def _api_get(self, path: str, q: dict[str, str]) -> None:
        cfg = Config.load()
        conn = db.connect()
        try:
            if path == "/api/health":
                self._json({"ok": True, "version": "0.3.0", "token_source": cfg.token_source(),
                            "home": str(paths.home()), "download_dir": cfg.target_dir,
                            "running": bool(STATE.get("runner") and STATE["runner"].status()["running"]),
                            "scheduler": STATE.get("scheduler").state if STATE.get("scheduler") else {},
                            "quota": STATE.get("quota") or {}})
            elif path == "/api/recommendations":
                self._recommendations(q)
            elif path == "/api/repo":
                full = q.get("full_name", "")
                r = db.get_repo(conn, full)
                if not r:
                    self._error("not found", 404)
                    return
                if q.get("detail") == "1":
                    r = detail.refresh_detail(full, cfg, force=q.get("force") == "1")
                self._json(r)
            elif path == "/api/detail":
                full = q.get("full_name", "")
                d = detail.refresh_detail(full, cfg, force=q.get("force") == "1")
                # Render the README markdown to safe HTML for the UI (the raw
                # markdown stays available as `readme`).
                try:
                    from .readme_render import render_markdown
                    repo = d.get("repo") or {}
                    d["readme_html"] = render_markdown(
                        d.get("readme") or "", full,
                        repo.get("default_branch") or "main")
                except Exception:
                    d["readme_html"] = ""
                self._json(d)
            elif path == "/api/config":
                self._json(_public_config(cfg))
            elif path == "/api/search":
                text = (q.get("q") or "").strip()
                try:
                    lim = int(q.get("limit") or 30)
                except ValueError:
                    lim = 30
                rows = _search.search(text, limit=min(lim, 100), conn=conn)
                self._json({"items": rows, "total": len(rows)})
            elif path == "/api/profile":
                prof = recommend.build_profile(conn, cfg.data)
                prof["top_topics"] = sorted(prof["topic_w"].items(), key=lambda kv: -kv[1])[:12]
                prof["top_langs"] = sorted(prof["lang_w"].items(), key=lambda kv: -kv[1])[:6]
                self._json(prof)
            elif path == "/api/interests":
                self._json({"items": recommend.INTERESTS,
                            "selected": (cfg.prefs or {}).get("interests") or []})
            elif path == "/api/stats":
                self._stats(conn, cfg)
            elif path == "/api/downloads":
                rows = [dict(r) for r in conn.execute("SELECT * FROM downloads ORDER BY id DESC LIMIT 100")]
                self._json({"items": rows})
            elif path == "/api/favorites":
                rows = [dict(r) for r in conn.execute(
                    "SELECT r.* FROM repos r JOIN favorites f ON f.full_name=r.full_name ORDER BY f.added_at DESC")]
                self._json({"items": [_repo_out(r) for r in rows]})
            elif path == "/api/quota-check":
                self._json({"items": collect.quota_status(cfg), "token_source": cfg.token_source()})
            elif path == "/api/updates":
                self._json(_updates.inbox(cfg))
            elif path == "/api/updates/check":
                res = _updates.check_all(cfg)
                res["inbox"] = _updates.inbox(cfg)
                self._json(res)
            elif path == "/api/feed":
                self._feed(conn, cfg, q)
            elif path == "/api/feed/next":
                # Explicit "next batch" (换一批): pull one fresh search round
                # from GitHub (current profile-driven queries) and then serve
                # the next page. Synchronous so the UI gets new data at once.
                refilled = 0
                try:
                    refilled = self._feed_fetch_now(cfg)
                except Exception:
                    refilled = 0
                self._feed(conn, cfg, q)
            elif path == "/api/feed/more":
                # Pull a fresh batch from GitHub for the current query set and
                # then serve the next page: keeps the endless feed supplied.
                started = threading.Thread(target=self._feed_replenish, args=(cfg,), daemon=True)
                started.start()
                self._feed(conn, cfg, q)
            elif path == "/api/quota":
                # Cheap cached rate-limit snapshot for the status bar.
                q = STATE.get("quota") or {}
                if not q or _stale(q.get("fetched_at", ""), 120):
                    q = refresh_quota(cfg)
                    STATE["quota"] = q
                self._json(q)
            elif path == "/api/status":
                st = STATE.get("runner").status() if STATE.get("runner") else {"running": False}
                sch = STATE.get("scheduler").state if STATE.get("scheduler") else {}
                self._json({"discover": st, "downloads": STATE.get("downloads", {}), "scheduler": sch})
            elif path == "/api/runs":
                rows = [dict(r) for r in conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 20")]
                self._json({"items": rows})
            elif path == "/api/token-check":
                from .github import GitHubClient
                c = GitHubClient(cfg)
                rl = c.rate_limit()
                self._json({"token_source": cfg.token_source(), "rate": rl.get("resources", {})})
            else:
                self._error("not found", 404)
        finally:
            conn.close()

    def _cached_feed(self, conn, cfg: Config, sort: str, limit: int, offset: int,
                     seen: set[str], search: str) -> dict[str, Any]:
        """Feed response cache (TTL 45s): the same page is not re-ranked on
        every poll. Keys include everything that changes the answer."""
        key = "feed:%s:%s:%s:%s:%s" % (sort, limit, offset, ",".join(sorted(seen))[:200], search)
        hit = cache.FEED_CACHE.get(key)
        if hit is not None:
            return hit
        res = recommend.recommend_feed(conn, cfg.data, sort=sort, limit=limit,
                                       offset=offset, seen=seen, search=search)
        res["items"] = [_repo_out(r) for r in res["items"]]
        cache.FEED_CACHE.set(key, res, ttl=cache.TTL_FEED)
        return res

    def _record_impressions(self, conn, items: list[dict[str, Any]]) -> None:
        """Record today's exposures (for the 'seen but not clicked' signal)."""
        day = time.strftime("%Y-%m-%d")
        now = db.now_iso()
        for it in items or []:
            full = it.get("full_name")
            if not full:
                continue
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO impressions(full_name, day, shown_at) VALUES(?,?,?)",
                    (full, day, now))
            except Exception:
                pass
        try:
            conn.commit()
        except Exception:
            pass

    def _feed_fetch_now(self, cfg: Config) -> int:
        """Fetch one search round from GitHub synchronously (used by 换一批).

        Returns the number of newly added repos. Uses the profile-driven
        query list (`collect.default_queries`), capped to 3 queries so one
        click never burns the hourly quota.
        """
        client = GitHubClient(cfg)
        conn = db.connect()
        added = 0
        try:
            # Round counter: each "next batch" rotates the query filters so
            # the same search does not return the same 30 rows forever.
            try:
                round_no = int(db.get_meta(conn, "feed_round", "0") or 0) + 1
            except Exception:
                round_no = 1
            db.set_meta(conn, "feed_round", str(round_no))
            conn.commit()
            for qq in collect.default_queries(cfg, round_no)[:3]:
                try:
                    res = client.search_repositories(qq["q"], per_page=20)
                except GitHubError:
                    continue
                for it in (res.get("items") or []):
                    r = normalize_search_item(it)
                    if r["full_name"] and db.upsert_repo(conn, r):
                        added += 1
                conn.commit()
            recommend.recompute(conn, cfg.data)
            try:
                cache.FEED_CACHE.invalidate()
            except Exception:
                pass
        finally:
            conn.close()
        return added

    def _feed_replenish(self, cfg: Config) -> None:
        """Fetch one lightweight batch in the background (fire-and-forget)
        to feed the endless stream; the current page request never waits for
        it. Single-flight guarded per process. Polling is idempotent: if the
        pool still has items, the client simply advances through them."""
        if STATE.get("feed_refilling"):
            return
        STATE["feed_refilling"] = True
        try:
            client = GitHubClient(cfg)
            conn = db.connect()
            try:
                for qq in collect.default_queries(cfg)[:3]:
                    try:
                        res = client.search_repositories(qq["q"], per_page=20)
                    except GitHubError:
                        continue
                    for it in (res.get("items") or []):
                        r = normalize_search_item(it)
                        if r["full_name"]:
                            db.upsert_repo(conn, r)
                    conn.commit()
                recommend.recompute(conn, cfg.data)
            finally:
                conn.close()
        except Exception:
            pass
        finally:
            STATE["feed_refilling"] = False

    def _feed(self, conn, cfg: Config, q: dict[str, str]) -> None:
        """Explore feed — now the Gitube-style profile engine does the ranking.

        sort=profile  -> personal feed (affinity 50% + popularity 25% +
                         freshness 15% + jitter), diversified (same owner /
                         language / source not adjacent). Requires a profile:
                         interests in settings or feedback history.
        sort=rising   -> star velocity ("what is hot right now", no profile)
        sort=new      -> newest created_at
        sort=stars    -> most starred

        Paging semantics unchanged: the client passes `offset` and a `seen`
        set, and appends. `refresh=1` rotates the first block so "刷一刷"
        shows something different.
        """
        import math
        sort = q.get("sort", "rising")
        limit = min(int(q.get("limit") or 24), 60)
        offset = int(q.get("offset") or 0)
        seen = {x for x in (q.get("seen") or "").split(",") if x}
        search = (q.get("search") or "").strip()
        nocache = q.get("nocache") == "1"
        if sort == "profile":
            if nocache:
                res = recommend.recommend_feed(conn, cfg.data, sort="profile", limit=limit,
                                               offset=offset, seen=seen, search=search)
                res["items"] = [_repo_out(r) for r in res["items"]]
            else:
                res = self._cached_feed(conn, cfg, "profile", limit, offset, seen, search)
            self._record_impressions(conn, res["items"])
            self._json(res)
            return
        if sort in ("daily", "weekly", "monthly", "classic"):
            res = self._cached_feed(conn, cfg, sort, limit, offset, seen, search)
            self._record_impressions(conn, res["items"])
            self._json(res)
            return
        if sort == "random":
            # Slot-machine style "refresh": shuffle the *candidate pool* so
            # every pull is a fresh roll. This route must bypass the cache:
            # a cached random page would return the same order twice.
            res = recommend.recommend_feed(conn, cfg.data, sort="random", limit=limit,
                                           offset=offset, seen=seen, search=search)
            res["items"] = [_repo_out(r) for r in res["items"]]
            self._record_impressions(conn, res["items"])
            self._json(res)
            return
        sql = "SELECT * FROM repos WHERE dismissed=0 AND archived=0 AND fork=0"
        args: list[Any] = []
        if search:
            sql += " AND (full_name LIKE ? OR description LIKE ?)"
            like = f"%{search}%"
            args += [like, like]
        try:
            days_window = int(q.get("days") or 0)
        except ValueError:
            days_window = 0
        if days_window > 0:
            # Channel windows ("本周新星" = 7, "本月热门" = 30) filter by creation
            # date on full_name-independent ISO strings (stored as YYYY-MM-DD...).
            cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - days_window * 86400))
            sql += " AND created_at >= ?"
            args.append(cutoff)
        rows = [dict(r) for r in conn.execute(sql, args)]
        now = time.time()

        def days(ts: str) -> float:
            try:
                return max((now - time.mktime(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400, 0.05)
            except Exception:
                return 9999.0

        def heat(r):
            stars = r.get("stars") or 0
            age = days(r.get("created_at") or "")
            vel = min(stars / age, 400.0)
            idle = days(r.get("pushed_at") or "")
            fresh = 1.0 if idle <= 7 else 0.6 if idle <= 30 else 0.3
            return vel * 1.0 + math.log10(stars + 1) * 2.0 + fresh

        if sort == "new":
            rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        elif sort == "stars":
            rows.sort(key=lambda r: -(r.get("stars") or 0))
        else:
            rows.sort(key=heat, reverse=True)
            # "刷一刷" refresh: /api/feed?refresh=1 moves the top block to
            # the end so the first screen is different, while every item
            # still gets served (nothing hidden).
            if q.get("refresh") == "1" and len(rows) > 8:
                rows = rows[8:] + rows[:8]
        # client-side de-dupe: skip already-seen names (keeps paging stable
        # even if the user reloads the feed with the same `seen` set)
        rows = [r for r in rows if r["full_name"] not in seen]
        page = rows[offset:offset + limit]
        out_items = [_repo_out(r) for r in page]
        self._record_impressions(conn, out_items)
        self._json({"items": out_items, "offset": offset + len(page),
                    "total": len(rows), "sort": sort,
                    "has_more": offset + len(page) < len(rows)})

    def _recommendations(self, q: dict[str, str]) -> None:
        conn = db.connect()
        try:
            where = ["dismissed=0", "archived=0", "fork=0"]
            args: list[Any] = []
            if q.get("date"):
                where.append("rec_date=?"); args.append(q["date"])
            if q.get("lang"):
                where.append("lower(language)=lower(?)"); args.append(q["lang"])
            if q.get("search"):
                where.append("(full_name LIKE ? OR description LIKE ?)")
                like = f"%{q['search']}%"; args += [like, like]
            if q.get("downloaded") == "1":
                where.append("downloaded_at <> ''")
            limit = min(int(q.get("limit") or 60), 200)
            offset = int(q.get("offset") or 0)
            rows = conn.execute(
                f"SELECT * FROM repos WHERE {' AND '.join(where)} ORDER BY score DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
            total = conn.execute(f"SELECT COUNT(*) c FROM repos WHERE {' AND '.join(where)}", args).fetchone()["c"]
            self._json({"items": [_repo_out(dict(r)) for r in rows], "total": total,
                        "today": db.get_meta(conn, "last_rec_date", "")})
        finally:
            conn.close()

    def _stats(self, conn, cfg: Config) -> None:
        total = conn.execute("SELECT COUNT(*) c FROM repos").fetchone()["c"]
        rec = conn.execute("SELECT rec_date, COUNT(*) c FROM repos WHERE rec_date <> '' GROUP BY rec_date ORDER BY rec_date DESC LIMIT 1").fetchone()
        favs = conn.execute("SELECT COUNT(*) c FROM favorites").fetchone()["c"]
        dls = conn.execute("SELECT COUNT(*) c FROM downloads WHERE status='done'").fetchone()["c"]
        st = STATE.get("runner").status() if STATE.get("runner") else {"running": False}
        sch = STATE.get("scheduler").state if STATE.get("scheduler") else {}
        self._json({"total_repos": total, "today_count": rec["c"] if rec else 0,
                    "last_date": rec["rec_date"] if rec else "", "favorites": favs,
                    "downloaded": dls, "token_source": cfg.token_source(),
                    "discover": st, "scheduler": sch})

    def _api_post(self, path: str, body: dict[str, Any]) -> None:
        cfg = Config.load()
        if path == "/api/discover/run":
            ok = STATE["runner"].start(cfg)
            self._json({"started": ok})
        elif path == "/api/config":
            self._update_config(cfg, body)
            cache.FEED_CACHE.invalidate()
            # Saving a preference means "next fetch should follow it": kick a
            # background discovery run when the request carries `refetch`.
            started = False
            if body.get("refetch"):
                try:
                    started = STATE["runner"].start(cfg)
                except Exception:
                    started = False
            out = _public_config(cfg)
            out["refetch_started"] = started
            self._json(out)
        elif path == "/api/favorites":
            full = body.get("full_name", "")
            conn = db.connect()
            try:
                db.toggle_favorite(conn, full, bool(body.get("on")))
                db.record_feedback(conn, full, "favorite" if body.get("on") else "unfavorite")
                conn.commit()
            finally:
                conn.close()
            recommend.recompute(db.connect(), cfg.data)
            cache.FEED_CACHE.invalidate()
            self._json({"ok": True})
        elif path == "/api/feedback":
            full = body.get("full_name", "")
            act = body.get("action", "view")
            if act not in ("view", "ignore", "dismiss", "favorite", "unfavorite", "download", "dwell", "impression"):
                self._error("bad action", 400)
                return
            conn = db.connect()
            try:
                # A dwell event is recorded at most once per repo per 24h
                # (same guard as Gitube's reading tracker).
                if act == "dwell":
                    since = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - 86400))
                    seen = conn.execute(
                        "SELECT 1 FROM feedback WHERE full_name=? AND action='dwell' AND created_at>=? LIMIT 1",
                        (full, since)).fetchone()
                    if seen:
                        self._json({"ok": True, "skipped": True})
                        return
                db.record_feedback(conn, full, act)
                if act in ("ignore", "dismiss"):
                    conn.execute("UPDATE repos SET dismissed=1 WHERE full_name=?", (full,))
                conn.commit()
            finally:
                conn.close()
            recommend.recompute(db.connect(), cfg.data)
            cache.FEED_CACHE.invalidate()
            self._json({"ok": True})
        elif path == "/api/updates/seen":
            _updates.mark_seen(str(body.get("full_name") or ""))
            self._json({"ok": True})
        elif path == "/api/updates/check-one":
            full = str(body.get("full_name") or "")
            conn = db.connect()
            try:
                row = conn.execute("SELECT * FROM installed WHERE full_name=?", (full,)).fetchone()
            finally:
                conn.close()
            if not row:
                self._error("not installed", 404)
                return
            res = _updates.check_one(dict(row), cfg)
            conn = db.connect()
            try:
                conn.execute(
                    """UPDATE installed SET last_checked=?, latest_tag=?, announcements=?, update_seen=? WHERE full_name=?""",
                    (res.get("last_checked", ""), res.get("latest_tag", row["latest_tag"] or ""),
                     res.get("announcements", row["announcements"] or ""),
                     0 if res.get("had_update") else row["update_seen"], full))
                conn.commit()
            finally:
                conn.close()
            self._json(res)
        elif path == "/api/dismiss":
            full = body.get("full_name", "")
            conn = db.connect()
            try:
                conn.execute("UPDATE repos SET dismissed=1 WHERE full_name=?", (full,))
                db.record_feedback(conn, full, "dismiss")
                conn.commit()
            finally:
                conn.close()
            self._json({"ok": True})
        elif path == "/api/download":
            full = body.get("full_name", "")
            kind = body.get("kind", "source")
            asset = body.get("asset", "")
            cancel = threading.Event()
            dl_key = f"{full}:{time.time()}"
            STATE.setdefault("downloads", {})[dl_key] = {"stage": "准备", "full_name": full, "done": 0, "total": 0}
            prog = STATE["downloads"][dl_key]

            def progress(done: int, total: int, msg: str) -> None:
                prog["done"], prog["total"], prog["stage"] = done, total, str(msg)[:200]

            def work():
                try:
                    res = downloads.trigger(full, kind, cfg, asset_name=asset, progress=progress, cancel=cancel)
                    if res and res.get("ok"):
                        try:
                            from .playbook import from_trigger_result
                            pb = from_trigger_result(res)
                            if pb:
                                res["next_steps"] = pb.first_steps()
                        except Exception:
                            pass
                except Exception as e:  # noqa: BLE001
                    res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                STATE.setdefault("download_results", {})[dl_key] = res
                prog["stage"] = "完成" if res.get("ok") else "失败"

            t = threading.Thread(target=work, daemon=True)
            t.start()
            self._json({"ok": True, "download_key": dl_key})
        elif path == "/api/download/status":
            key = body.get("key", "")
            res = (STATE.get("download_results") or {}).get(key)
            prog = (STATE.get("downloads") or {}).get(key) or {}
            self._json({"progress": prog, "result": res})
        elif path == "/api/download/cancel":
            self._json({"ok": True})  # cancel support is per-request; kept simple
        elif path == "/api/assets":
            self._json(downloads.list_assets(body.get("full_name", ""), cfg))
        elif path == "/api/match":
            results = matcher.match(str(body.get("text") or ""), cfg.data,
                                    limit=int(body.get("limit") or 3))
            self._json({"items": results})
        elif path == "/api/refresh":
            full = body.get("full_name", "")
            self._json(detail.refresh_detail(full, cfg, force=True))
        else:
            self._error("not found", 404)

    # --- config ---
    def _update_config(self, cfg: Config, body: dict[str, Any]) -> None:
        if "token" in body:
            cfg.set_token(str(body.get("token") or ""))
        for k in ("target_dir", "daily_hour", "daily_limit", "mirror_enabled",
                  "mirror_prefixes", "daily_minutes_start", "daily_minutes_end"):
            if k in body:
                cfg.data[k] = body[k]
        for sect in ("prefs", "agent"):
            if isinstance(body.get(sect), dict):
                cfg.data.setdefault(sect, {}).update(body[sect])
        cfg.save()


def _public_config(cfg: Config) -> dict[str, Any]:
    d = json.loads(json.dumps(cfg.data))
    d.pop("token_enc", None)
    d["token_source"] = cfg.token_source()
    d["target_dir_effective"] = cfg.target_dir
    return d


def _repo_out(r: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(r.get("topics"), list):
        try:
            r["topics"] = json.loads(r.get("topics") or "[]")
        except Exception:
            r["topics"] = []
    if not isinstance(r.get("score_reason"), list):
        try:
            r["score_reason"] = json.loads(r.get("score_reason") or "[]")
        except Exception:
            r["score_reason"] = []
    r["has_readme"] = bool(r.get("readme_cached"))
    r["downloaded"] = bool(r.get("downloaded_at"))
    r.pop("readme_cached", None)
    r.pop("release_cached", None)
    r.pop("hints", None)
    # Cover art: prefer the repo's social preview image, else the owner
    # avatar, else the generated cover (client-side) — the UI decides.
    r["avatar_url"] = r.get("avatar_url") or ""
    r["preview_image"] = r.get("preview_image") or ""
    # Cover design inputs for the UI (language colour + deterministic seed).
    try:
        r["cover"] = recommend.cover_seed(r.get("full_name", ""))
    except Exception:
        r["cover"] = {"seed": 0, "colors": {}}
    return r


def make_server(port: int = 8765, token: str | None = None, start_scheduler: bool = True) -> ThreadingHTTPServer:
    db.init()
    STATE["token"] = token if token is not None else secrets.token_urlsafe(24)
    STATE["runner"] = collect.DiscoveryRunner()
    if start_scheduler:
        STATE["scheduler"] = scheduler.make_scheduler(STATE["runner"])
        STATE["scheduler"].start()
    # Port 0 = let the OS pick a free port (avoids the "port in use" failure
    # when another instance or dev server is already running).
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    STATE["port"] = httpd.server_address[1]
    STATE["downloads"] = {}
    STATE["download_results"] = {}
    return httpd

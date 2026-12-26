"""CLI: same core as the desktop, for scripts, tests and agents.

Usage:
  python -m toolradar.cli init
  python -m toolradar.cli discover           # one discovery run
  python -m toolradar.cli list [--limit N]   # top recommendations
  python -m toolradar.cli match "task text"  # what to show an agent
  python -m toolradar.cli download <owner/repo> [--source | --release]
  python -m toolradar.cli serve [--port 8765]
  python -m toolradar.cli desktop
  python -m toolradar.cli mcp               # stdio MCP server
"""
from __future__ import annotations

import argparse
import json
import sys

from . import collect, db, downloads, matcher, recommend
from .config import Config


def _out(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def cmd_init(args) -> int:
    db.init()
    print(json.dumps({"ok": True, "home": str(db.paths.home()), "db": str(db.paths.db_file())}, ensure_ascii=False))
    return 0


def cmd_discover(args) -> int:
    cfg = Config.load()
    res = collect.run_discovery(cfg)
    _out(res)
    return 0 if not res.get("errors") or res.get("added") else 1


def cmd_list(args) -> int:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT full_name, description, language, stars, score, score_reason, rec_date FROM repos "
            "WHERE dismissed=0 ORDER BY score DESC LIMIT ?", (args.limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["score_reason"] = json.loads(d["score_reason"] or "[]")
            except Exception:
                d["score_reason"] = []
            out.append(d)
        _out(out)
    finally:
        conn.close()
    return 0


def cmd_favorite(args) -> int:
    cfg = Config.load()
    conn = db.connect()
    try:
        on = not db.is_favorite(conn, args.full_name)
        db.toggle_favorite(conn, args.full_name, on)
        db.record_feedback(conn, args.full_name, "favorite" if on else "unfavorite")
        conn.commit()
    finally:
        conn.close()
    recommend.recompute(db.connect(), cfg.data)
    _out({"ok": True, "favorite": on})
    return 0


def cmd_dismiss(args) -> int:
    cfg = Config.load()
    conn = db.connect()
    try:
        conn.execute("UPDATE repos SET dismissed=1 WHERE full_name=?", (args.full_name,))
        db.record_feedback(conn, args.full_name, "dismiss")
        conn.commit()
    finally:
        conn.close()
    _out({"ok": True})
    return 0


def cmd_config_save(args) -> int:
    """Save token (env var, never argv) and/or download directory."""
    import os
    cfg = Config.load()
    tok = os.environ.get("TOOLRADAR_SET_TOKEN", "")
    d = os.environ.get("TOOLRADAR_SET_DIR", "")
    if tok:
        cfg.set_token(tok)
    if d:
        cfg.data["target_dir"] = d
    cfg.save()
    _out({"ok": True, "token_set": bool(tok), "dir": d or None})
    return 0


def cmd_detail(args) -> int:
    """Human-readable detail for the native shell (first line = title)."""
    from . import detail
    cfg = Config.load()
    d = detail.refresh_detail(args.full_name, cfg)
    repo = d.get("repo") or {}
    rel = d.get("release") or {}
    lines = [f"{repo.get('full_name', args.full_name)} — {repo.get('description', '')}"]
    lines.append(f"语言: {repo.get('language', '')} | Star: {repo.get('stars', 0)} | "
                 f"更新: {(repo.get('pushed_at') or '')[:10]}")
    lines.append(f"链接: {repo.get('html_url', '')}")
    lines.append("")
    if rel and rel.get("has_release"):
        lines.append(f"Releases: {rel.get('tag', '')}")
        for a in (rel.get("assets") or []):
            if a.get("meta"):
                continue
            mark = " [当前平台推荐]" if a.get("recommended") else ""
            lines.append(f"  - {a['name']}  ({a.get('platform') or '通用'} {a.get('arch') or ''}){mark}")
    else:
        lines.append("没有可用的 Release 安装包，可下载源码。")
    lines.append("")
    lines.append("README:")
    lines.append((d.get("readme") or "（无 README）")[:20000])
    print("\n".join(lines))
    return 0


def cmd_assets(args) -> int:
    cfg = Config.load()
    _out(downloads.list_assets(args.full_name, cfg))
    return 0


def cmd_match(args) -> int:
    cfg = Config.load()
    _out({"items": matcher.match(args.text, cfg.data, limit=args.limit)})
    return 0


def cmd_download(args) -> int:
    cfg = Config.load()
    kind = "source" if args.source else "release"
    if args.source and args.release:
        print("choose one of --source / --release", file=sys.stderr)
        return 2
    if not args.release and not args.source:
        # auto: use release if one exists, else source
        assets = downloads.list_assets(args.full_name, cfg)
        kind = "release" if assets.get("has_release") else "source"
    res = downloads.trigger(args.full_name, kind, cfg, asset_name=args.asset or "")
    if args.json:
        _out(res)
    else:
        if res.get("ok"):
            from .playbook import from_trigger_result
            pb = from_trigger_result(res)
            print(f"已下载: {res.get('path')}")
            if pb:
                steps = pb.first_steps()
                if steps:
                    print("下一步:")
                    for s in steps:
                        print("  - " + s)
                if pb.hints_path:
                    print(f"使用说明: {pb.hints_path}")
        else:
            print(f"下载失败: {res.get('error')}")
    return 0 if res.get("ok") else 1


def cmd_serve(args) -> int:
    import json as _json
    import os as _os
    from . import server
    httpd = server.make_server(port=args.port)
    url = f"http://127.0.0.1:{server.STATE['port']}/#token={server.STATE['token']}"
    handshake = _os.environ.get("TOOLRADAR_HANDSHAKE", "")
    if handshake:
        # Desktop shell handshake: write {port, token} to a file atomically so
        # the shell never has to block on our stdout (packaged exe, pipes, ...).
        tmp = handshake + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump({"port": server.STATE["port"], "token": server.STATE["token"]}, f)
        _os.replace(tmp, handshake)
    print(url, flush=True)
    print(_json.dumps({"port": server.STATE["port"], "token": server.STATE["token"]}), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_desktop(args) -> int:
    from . import desktop
    return desktop.start_desktop(port=args.port)


def cmd_mcp(args) -> int:
    from . import mcp
    return mcp.main()


def cmd_hook(args) -> int:
    from . import agent_hook
    return agent_hook.main(args.rest)


def cmd_eval(args) -> int:
    from . import eval as _eval
    return _eval.main(["--json"] if args.json else [])


def cmd_eval_seed(args) -> int:
    from .eval_seed import seed
    seed()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="toolradar")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(func=cmd_init)
    sub.add_parser("discover").set_defaults(func=cmd_discover)
    a = sub.add_parser("list"); a.add_argument("--limit", type=int, default=20); a.set_defaults(func=cmd_list)
    a = sub.add_parser("favorite"); a.add_argument("full_name"); a.set_defaults(func=cmd_favorite)
    a = sub.add_parser("dismiss"); a.add_argument("full_name"); a.set_defaults(func=cmd_dismiss)
    sub.add_parser("config-save").set_defaults(func=cmd_config_save)
    a = sub.add_parser("detail"); a.add_argument("full_name"); a.set_defaults(func=cmd_detail)
    a = sub.add_parser("assets"); a.add_argument("full_name"); a.set_defaults(func=cmd_assets)
    a = sub.add_parser("match"); a.add_argument("text"); a.add_argument("--limit", type=int, default=3); a.set_defaults(func=cmd_match)
    a = sub.add_parser("download"); a.add_argument("full_name"); a.add_argument("--source", action="store_true")
    a.add_argument("--release", action="store_true"); a.add_argument("--asset", default="")
    a.add_argument("--json", action="store_true"); a.set_defaults(func=cmd_download)
    a = sub.add_parser("serve"); a.add_argument("--port", type=int, default=8765); a.set_defaults(func=cmd_serve)
    a = sub.add_parser("desktop"); a.add_argument("--port", type=int, default=8765); a.set_defaults(func=cmd_desktop)
    sub.add_parser("mcp").set_defaults(func=cmd_mcp)
    a = sub.add_parser("hook"); a.add_argument("rest", nargs="*"); a.set_defaults(func=cmd_hook)
    a = sub.add_parser("eval"); a.add_argument("--json", action="store_true"); a.set_defaults(func=cmd_eval)
    sub.add_parser("eval-seed").set_defaults(func=cmd_eval_seed)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

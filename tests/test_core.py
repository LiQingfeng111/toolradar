"""Headless unit tests for the parts that don't need the network.

Run:  python -m unittest discover -s tests -v
Uses a throwaway TOOLRADAR_HOME so the user's real data is untouched.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="toolradar_test_")
os.environ["TOOLRADAR_HOME"] = _tmp
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import db, downloads, matcher, recommend  # noqa: E402
from toolradar.config import Config  # noqa: E402


class AssetTests(unittest.TestCase):
    def test_x86_64_not_misclassified_as_32bit(self):
        c = downloads.classify_asset("ripgrep-16.0.0-x86_64-pc-windows-msvc.zip")
        self.assertEqual(c["platform"], "windows")
        self.assertEqual(c["arch"], "x64")
        self.assertFalse(c["meta"])

    def test_i686_is_32bit(self):
        c = downloads.classify_asset("ripgrep-16.0.0-i686-pc-windows-msvc.zip")
        self.assertEqual(c["arch"], "x86")

    def test_meta_files_skipped(self):
        for n in ("freefall-sbom.spdx.json", "SHA256SUMS", "latest.yml", "x.sha256"):
            self.assertTrue(downloads.classify_asset(n)["meta"], n)

    def test_recommend_prefers_platform_and_arch(self):
        assets = [
            {"name": "tool-1.0-i686-pc-windows-msvc.zip", "size": 1, "meta": False},
            {"name": "tool-1.0-x86_64-pc-windows-msvc.zip", "size": 1, "meta": False},
            {"name": "tool-1.0-aarch64-apple-darwin.tar.gz", "size": 1, "meta": False},
        ]
        for a in assets:
            a.update({k: v for k, v in downloads.classify_asset(a["name"]).items() if k != "meta"})
        best = downloads.pick_best_asset(assets)
        self.assertEqual(best["name"], "tool-1.0-x86_64-pc-windows-msvc.zip")


class MatcherTests(unittest.TestCase):
    def _seed(self):
        conn = db.connect()
        db.init()
        repos = [
            ("acme/pdf-forge", "pdf", "HTML to PDF converter and merge tool", ["pdf", "html"]),
            ("acme/video-grab", "python", "download video from youtube and other sites", ["video"]),
            ("acme/generic-web", "js", "a web framework for building websites", ["web"]),
        ]
        for full, lang, desc, topics in repos:
            db.upsert_repo(conn, {"full_name": full, "name": full.split("/")[1],
                                  "owner": full.split("/")[0], "description": desc,
                                  "language": lang, "topics": topics, "stars": 500,
                                  "html_url": "https://github.com/" + full})
        conn.commit()
        return conn

    def test_chinese_task_matches_english_repo(self):
        conn = self._seed()
        try:
            res = matcher.match("把网页转成 PDF 并合并", Config.load().data, 3, conn)
            self.assertTrue(res)
            self.assertEqual(res[0]["full_name"], "acme/pdf-forge")
        finally:
            conn.close()

    def test_video_download(self):
        conn = self._seed()
        try:
            res = matcher.match("download video from youtube", Config.load().data, 3, conn)
            self.assertEqual(res[0]["full_name"], "acme/video-grab")
        finally:
            conn.close()

    def test_irrelevant_task_returns_nothing(self):
        conn = self._seed()
        try:
            res = matcher.match("将音乐文件重新编码为无损格式", Config.load().data, 3, conn)
            self.assertEqual([x["full_name"] for x in res if x["score"] > 1.0], [])
        finally:
            conn.close()


class ScoringTests(unittest.TestCase):
    def test_new_repo_beats_stale_repo(self):
        taste = {"languages": [], "topics": [], "sources": {}}
        fresh = {"stars": 300, "created_at": "2026-12-20T00:00:00Z",
                 "pushed_at": "2026-12-25T00:00:00Z", "topics": []}
        stale = {"stars": 300, "created_at": "2026-11-01T00:00:00Z",
                 "pushed_at": "2026-12-24T00:00:00Z", "topics": []}
        from datetime import datetime, timezone
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        sf, _ = recommend.score_repo(fresh, taste, now)
        ss, _ = recommend.score_repo(stale, taste, now)
        self.assertGreater(sf, ss)

    def test_explicit_pref_boosts_language(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        r = {"stars": 300, "created_at": "2026-12-20T00:00:00Z",
             "pushed_at": "2026-12-25T00:00:00Z", "language": "Python", "topics": []}
        no_pref = {"languages": [], "topics": [], "sources": {}}
        with_pref = {"languages": [("python", 3.0)], "topics": [], "sources": {"python": {"explicit"}}}
        s_no, _ = recommend.score_repo(r, no_pref, now)
        s_yes, reasons = recommend.score_repo(r, with_pref, now)
        self.assertGreater(s_yes, s_no)
        self.assertTrue(any("Python" in x for x in reasons))


class PlaybookTests(unittest.TestCase):
    def test_exe_playbook_says_run_directly(self):
        from toolradar.playbook import from_trigger_result
        pb = from_trigger_result({
            "ok": True, "path": r"C:\x\yt-dlp.exe",
            "hints": {"full_name": "yt-dlp/yt-dlp", "stacks": [], "commands": ["python -m pip install x"],
                      "archive": {"kind": "exe", "run": ["yt-dlp.exe"]}, "hints_path": "C:/x/使用说明.md"},
        })
        self.assertIsNotNone(pb)
        steps = pb.first_steps()
        self.assertTrue(steps and "yt-dlp.exe" in steps[0])
        # Build-from-source README command should not displace "run this exe"
        self.assertFalse(any("pip install" in s for s in steps))

    def test_source_playbook_shows_install_then_run(self):
        from toolradar.playbook import from_trigger_result
        pb = from_trigger_result({
            "ok": True, "path": "C:/x/repo",
            "hints": {"full_name": "a/b", "stacks": [{"name": "Node.js", "install": "npm install", "run": "npm start"}],
                      "commands": [], "archive": None},
        })
        steps = pb.first_steps()
        self.assertIn("npm install", steps[0])
        self.assertIn("npm start", steps[1])


class SchedulerTests(unittest.TestCase):
    def _fresh(self):
        db.init()
        conn = db.connect()
        conn.execute("DELETE FROM meta WHERE k IN ('last_discover_date','last_discover_at')")
        conn.commit()
        conn.close()

    def test_not_due_before_hour_and_due_after(self):
        import time
        from toolradar.config import Config
        from toolradar.scheduler import DailyScheduler
        from toolradar.collect import DiscoveryRunner
        self._fresh()
        cfg = Config.load()
        cfg.data["daily_hour"] = 9
        cfg.data["daily_minutes_start"] = 9 * 60
        s = DailyScheduler(DiscoveryRunner())
        before = time.strptime("2026-12-26 08:00", "%Y-%m-%d %H:%M")
        at = time.strptime("2026-12-26 09:05", "%Y-%m-%d %H:%M")
        self.assertFalse(s.is_due(cfg, before, "2026-12-26"))
        self.assertTrue(s.is_due(cfg, at, "2026-12-26"))

    def test_not_due_after_run_today(self):
        import time
        from toolradar.config import Config
        from toolradar.scheduler import DailyScheduler
        from toolradar.collect import DiscoveryRunner
        cfg = Config.load()
        conn = db.connect()
        db.set_meta(conn, "last_discover_date", "2026-12-26")
        conn.commit(); conn.close()
        s = DailyScheduler(DiscoveryRunner())
        at = time.strptime("2026-12-26 10:00", "%Y-%m-%d %H:%M")
        self.assertFalse(s.is_due(cfg, at, "2026-12-26"))

    def test_minute_follows_configured_hour(self):
        import time
        from toolradar.config import Config
        from toolradar.scheduler import DailyScheduler
        from toolradar.collect import DiscoveryRunner
        self._fresh()
        cfg = Config.load()
        cfg.data["daily_hour"] = 15
        cfg.data.pop("daily_minutes_start", None)
        s = DailyScheduler(DiscoveryRunner())
        t = time.strptime("2026-12-26 15:01", "%Y-%m-%d %H:%M")
        self.assertTrue(s.is_due(cfg, t, "2026-12-26"))


class ConfigTests(unittest.TestCase):
    def test_token_saved_encrypted(self):
        cfg = Config.load()
        cfg.set_token("super-secret-token")
        cfg.save()
        raw = Path(_tmp, "config.json").read_text(encoding="utf-8")
        self.assertNotIn("super-secret-token", raw)
        cfg2 = Config.load()
        self.assertEqual(cfg2.get_token(), "super-secret-token")


if __name__ == "__main__":
    unittest.main()

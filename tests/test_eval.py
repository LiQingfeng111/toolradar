"""Tests for the matcher rewrite (BM25 + concept coverage) and eval metrics."""
from __future__ import annotations

import os
import tempfile
import unittest

_tmp = os.environ.get("TOOLRADAR_HOME") or tempfile.mkdtemp(prefix="toolradar_eval_")
os.environ["TOOLRADAR_HOME"] = _tmp
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import db, eval as ev, matcher  # noqa: E402
from toolradar.config import Config  # noqa: E402


class MatcherV2Tests(unittest.TestCase):
    def setUp(self):
        db.init()
        self.conn = db.connect()
        self.conn.execute("DELETE FROM repos")
        for full, desc, topics, readme in [
            ("acme/ripgrep-like", "A fast file search tool in the terminal", ["search", "grep", "cli"], ""),
            ("acme/long-readme", "unrelated helper", [], "search " * 200),
            ("acme/k8s-ui", "General-purpose web UI for Kubernetes clusters", ["kubernetes", "dashboard"], ""),
        ]:
            db.upsert_repo(self.conn, {"full_name": full, "name": full.split("/")[1],
                                       "owner": full.split("/")[0], "description": desc,
                                       "language": "Rust", "topics": topics, "stars": 500,
                                       "html_url": "https://github.com/" + full})
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_name_and_topic_dominate_a_readme_flood(self):
        res = matcher.match("file search cli", {"agent": {"min_score": 0}}, 3, conn=self.conn)
        names = [r["full_name"] for r in res]
        self.assertEqual(names[0], "acme/ripgrep-like")

    def test_short_task_still_matches_concept(self):
        res = matcher.match("kubernetes dashboard", {"agent": {"min_score": 0}}, 3, conn=self.conn)
        self.assertEqual([r["full_name"] for r in res][0], "acme/k8s-ui")

    def test_no_signal_returns_empty_with_default_threshold(self):
        res = matcher.match("把音频转成无损格式", Config.load().data, 3, conn=self.conn)
        self.assertEqual(res, [])


class EvalMetricTests(unittest.TestCase):
    def test_ndcg_perfect_and_ordered(self):
        self.assertAlmostEqual(ev.ndcg_at([1, 1, 1], 3), 1.0)
        self.assertLess(ev.ndcg_at([0, 1, 0], 3), 1.0)
        self.assertEqual(ev.ndcg_at([0, 0, 0], 3), 0.0)

    def test_matcher_metrics_shape(self):
        db.init()
        conn = db.connect()
        conn.execute("DELETE FROM repos")
        for text, expected in ev.MATCH_TASKS[:3]:
            db.upsert_repo(conn, {"full_name": expected, "name": expected.split("/")[1],
                                  "owner": expected.split("/")[0],
                                  "description": text, "language": "Python",
                                  "topics": [], "stars": 100,
                                  "html_url": "https://github.com/" + expected})
        conn.commit()
        out = ev.eval_matcher(conn, {"agent": {"min_score": 0}}, k=3)
        self.assertEqual(out["tasks"], len(ev.MATCH_TASKS))
        self.assertGreaterEqual(out["top1"], 0.0)
        self.assertLessEqual(out["top3"], 1.0)
        conn.close()


if __name__ == "__main__":
    unittest.main()

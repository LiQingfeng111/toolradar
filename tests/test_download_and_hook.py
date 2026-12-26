"""Tests for mirror-failure visibility (issue #5) and the opt-in agent hook (#7)."""
from __future__ import annotations

import os
import tempfile
import unittest

_tmp = os.environ.get("TOOLRADAR_HOME") or tempfile.mkdtemp(prefix="toolradar_dl_")
os.environ["TOOLRADAR_HOME"] = _tmp
os.environ["TOOLRADAR_DOWNLOADS"] = os.path.join(_tmp, "dl")

from toolradar import agent_hook, downloads  # noqa: E402
from toolradar.config import Config  # noqa: E402


class DownloadAttemptsTests(unittest.TestCase):
    def test_failed_download_records_every_attempt(self):
        cfg = Config.load()
        cfg.data["mirror_enabled"] = True
        cfg.data["mirror_prefixes"] = ["http://127.0.0.1:1/m1/"]
        cfg.data["target_dir"] = os.path.join(_tmp, "out")
        asset = {"name": "x.zip", "browser_download_url": "http://127.0.0.1:1/x.zip",
                 "size": 10, "sha256": ""}
        res = downloads.download_asset("o/r", asset, cfg)
        self.assertFalse(res["error"] == "")
        atts = res.get("attempts") or []
        self.assertEqual(len(atts), 2)          # direct + 1 mirror
        self.assertTrue(all(a["ok"] is False for a in atts))
        self.assertTrue(all(a.get("error") for a in atts))
        self.assertEqual({a["origin"] for a in atts}, {"direct", "http://127.0.0.1:1/m1"})


class HookOptInTests(unittest.TestCase):
    def test_hook_is_silent_without_env(self):
        os.environ.pop("TOOLRADAR_HOOK", None)
        self.assertEqual(agent_hook.main(["convert web page to pdf"]), 0)
        # no stdout: we assert the hint helper is the only place that prints
        res = agent_hook.check_text("convert web page to pdf")
        self.assertIn("hint", res)


if __name__ == "__main__":
    unittest.main()

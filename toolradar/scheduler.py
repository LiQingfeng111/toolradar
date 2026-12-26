"""Daily scheduler: run discovery once a day at the configured hour.

Design notes:
- The scheduler lives in the Python backend, not in the desktop shell, so
  `serve` (browser shell), MCP sidecar, and the C# shell all get it for free.
- It is a single daemon thread that checks every 30 seconds. Firing goes
  through the existing DiscoveryRunner, which has a single-flight lock, so
  a manual "立即抓取" and the schedule never overlap.
- "Already ran today" is persisted in the DB meta table (last_discover_date),
  so restarting the app doesn't re-run, and a failed run stops instead of
  hammering GitHub in a loop.
- Only runs while the app is open. A missed day is not backfilled; the
  condition is "now >= scheduled AND not yet run today" so opening the app
  later in the day still triggers today's run.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from . import db
from .collect import DiscoveryRunner
from .config import Config


class DailyScheduler:
    def __init__(self, runner: DiscoveryRunner):
        self.runner = runner
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"started": False, "last_check": 0.0,
                                      "last_fire": 0.0, "last_skip": ""}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="toolradar-scheduler",
                                        daemon=True)
        self._thread.start()
        self.state["started"] = True

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check_now()
            except Exception as e:  # noqa: BLE001 - never kill the thread
                self.state["last_skip"] = f"{type(e).__name__}: {e}"
            self._stop.wait(30.0)

    def is_due(self, cfg: Config, now_struct: time.struct_time | None = None,
               today: str | None = None, force: bool = False) -> bool:
        """Pure decision function (also used by tests)."""
        cfg_data = cfg.data
        hour = int(cfg_data.get("daily_hour") or 9)
        # Fallback follows the configured hour (was: hourly default masked
        # when daily_hour changed but daily_minutes_start stayed at 9*60).
        minute = int(cfg_data.get("daily_minutes_start", hour * 60)) % 60
        t = now_struct or time.localtime()
        today = today or time.strftime("%Y-%m-%d", t)
        if not force:
            if t.tm_hour < hour or (t.tm_hour == hour and t.tm_min < minute):
                return False
        conn = db.connect()
        try:
            if db.get_meta(conn, "last_discover_date") == today and not force:
                return False
        finally:
            conn.close()
        return True

    def check_now(self) -> bool:
        self.state["last_check"] = time.time()
        cfg = Config.load()
        if not self.is_due(cfg):
            self.state["last_skip"] = "not_due_or_done_today"
            return False
        started = self.runner.start(cfg)
        if started:
            self.state["last_fire"] = time.time()
            self.state["last_skip"] = ""
        return started


def make_scheduler(runner: DiscoveryRunner) -> DailyScheduler:
    return DailyScheduler(runner)

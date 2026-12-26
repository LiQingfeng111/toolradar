"""In-process cache with Redis-like semantics (single process, no server).

What we borrow from Redis:
  - TTL: every entry has a lifetime (the feed is cheap to rebuild, but why
    rebuild it on every page request?).
  - LRU eviction: a byte/entry budget so the cache cannot grow forever.
  - Explicit invalidation on writes (favorite, config, new discovery).
  - Key namespacing: feed reads/seen offsets are different keys.

Why not a real Redis: ToolRadar is one local process with a ~1 MB SQLite
database. A network service would add a dependency and a failure mode for
zero gain. The interesting parts of Redis are the *semantics* (TTL + bounded
size + invalidation), and those are ~60 lines here.
"""
from __future__ import annotations

import collections
import threading
import time
from typing import Any


class TTLCache:
    """Bounded TTL+LRU cache (thread-safe)."""

    def __init__(self, max_entries: int = 512, default_ttl: float = 60.0):
        self._data: collections.OrderedDict[str, tuple[float, Any]] = collections.OrderedDict()
        self._lock = threading.Lock()
        self._max = max_entries
        self._ttl = default_ttl
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    def get(self, key: str) -> Any:
        now = time.time()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self.misses += 1
                return None
            expire_at, value = item
            if expire_at and now >= expire_at:
                del self._data[key]
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return value

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        expire_at = time.time() + (self._ttl if ttl is None else ttl) if (ttl is None or ttl > 0) else 0
        with self._lock:
            self._data.pop(key, None)
            self._data[key] = (expire_at, value)
            while len(self._data) > self._max:
                self._data.popitem(last=False)
                self.evictions += 1

    def invalidate(self, prefix: str = "") -> int:
        """Drop all keys (or those starting with prefix). Returns count."""
        with self._lock:
            if not prefix:
                n = len(self._data)
                self._data.clear()
                return n
            keys = [k for k in self._data if k.startswith(prefix)]
            for k in keys:
                del self._data[k]
            return len(keys)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {"entries": len(self._data), "max": self._max, "ttl": self._ttl,
                    "hits": self.hits, "misses": self.misses, "evictions": self.evictions}


# One shared instance for the whole process. The server wraps feed responses
# in it; invalidation happens on favorites / config / discovery writes.
FEED_CACHE = TTLCache(max_entries=64, default_ttl=45.0)

# Suggested TTLs (documented for the reader):
#   feed pages       45s  (cheap to rebuild; 45s hides double loads and tabs)
#   repo detail      10min (README is slow, data rarely changes)
#   profile scoring  10s  (user feedback changes it; short so it feels instant)
TTL_FEED = 45.0
TTL_DETAIL = 600.0
TTL_PROFILE = 10.0

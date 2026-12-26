"""GitHub REST client.

Design notes:
- Uses only urllib (stdlib) so the app has no third-party runtime dependency.
- Reads the token from config; unauthenticated mode works but is slow and
  limited (search: 10/min, core: 60/h). The UI surfaces rate-limit state.
- Retries once on 403/429 rate limit using X-RateLimit-Reset (bounded),
  and honors Retry-After.
- Search results are cached per query in-process to avoid burning quota
  when the user switches tabs.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Config

API = "https://api.github.com"
UA = "ToolRadar/0.1 (+https://github.com/toolradar)"
_UA_HEADERS = {"User-Agent": UA, "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}


class GitHubError(Exception):
    def __init__(self, message: str, status: int = 0, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class GitHubClient:
    def __init__(self, cfg: Config | None = None, timeout: int = 25):
        self._cfg = cfg
        self._timeout = timeout
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}
        self._created = time.time()
        self.last_rate: dict[str, Any] = {}

    # ---- low level ----
    def _headers(self) -> dict[str, str]:
        h = dict(_UA_HEADERS)
        if self._cfg is not None:
            tok = self._cfg.get_token()
            if tok:
                h["Authorization"] = f"Bearer {tok}"
        return h

    def _request(self, url: str, accept: str | None = None, cache_ttl: float = 0.0,
                 retry: int = 1) -> Any:
        key = url + "|" + (accept or "")
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.time() - hit[0] < cache_ttl:
            return hit[1]
        headers = self._headers()
        if accept:
            headers["Accept"] = accept
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                self._record_rate(resp.headers)
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                wants_raw = bool(accept and "+raw" in accept)
                if wants_raw:
                    # GitHub returns the file body as text even though the
                    # Accept header says ...raw+json (the +json is only the
                    # media-type suffix). Decoding as JSON would crash.
                    data = raw.decode("utf-8", errors="replace")
                elif "application/json" in ctype:
                    data = json.loads(raw.decode("utf-8"))
                else:
                    data = raw.decode("utf-8", errors="replace")
                if cache_ttl > 0:
                    with self._lock:
                        self._cache[key] = (time.time(), data)
                return data
        except urllib.error.HTTPError as e:
            self._record_rate(e.headers)
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            if e.code in (403, 429) and retry > 0:
                wait = 0.0
                ra = e.headers.get("Retry-After") if e.headers else None
                reset = e.headers.get("X-RateLimit-Reset") if e.headers else None
                if ra:
                    try:
                        wait = min(float(ra), 30.0)
                    except ValueError:
                        wait = 0.0
                elif reset and (e.headers.get("X-RateLimit-Remaining") == "0"):
                    try:
                        wait = min(max(float(reset) - time.time(), 0.0), 30.0)
                    except ValueError:
                        wait = 0.0
                if wait > 0:
                    time.sleep(wait)
                    return self._request(url, accept=accept, cache_ttl=cache_ttl, retry=retry - 1)
            raise GitHubError(f"GitHub HTTP {e.code}: {body or e.reason}", e.code,
                              retryable=e.code >= 500 or e.code == 429)
        except urllib.error.URLError as e:
            raise GitHubError(f"GitHub network error: {e.reason}", 0, retryable=True)
        except TimeoutError:
            raise GitHubError("GitHub request timed out", 0, retryable=True)

    def _record_rate(self, headers) -> None:
        if not headers:
            return
        try:
            self.last_rate = {
                "limit": int(headers.get("X-RateLimit-Limit", 0)),
                "remaining": int(headers.get("X-RateLimit-Remaining", 0)),
                "reset": int(headers.get("X-RateLimit-Reset", 0)),
                "resource": headers.get("X-RateLimit-Resource", ""),
            }
        except Exception:
            pass

    # ---- high level ----
    def search_repositories(self, q: str, per_page: int = 30, sort: str = "stars",
                            order: str = "desc", ttl: float = 300) -> dict[str, Any]:
        url = (f"{API}/search/repositories?q={urllib.parse.quote(q)}"
               f"&sort={sort}&order={order}&per_page={per_page}")
        return self._request(url, cache_ttl=ttl)

    def get_repo(self, full_name: str, ttl: float = 300) -> dict[str, Any]:
        return self._request(f"{API}/repos/{full_name}", cache_ttl=ttl)

    def get_latest_release(self, full_name: str, ttl: float = 300) -> dict[str, Any] | None:
        try:
            return self._request(f"{API}/repos/{full_name}/releases/latest", cache_ttl=ttl)
        except GitHubError as e:
            if e.status == 404:
                return None
            raise

    def get_readme(self, full_name: str, ttl: float = 900) -> str:
        """Return README as raw text (prefers Chinese variant when present)."""
        # GitHub returns JSON with base64 content for both markdown and raw media types.
        try:
            data = self._request(f"{API}/repos/{full_name}/readme", accept="application/vnd.github.raw+json",
                                 cache_ttl=ttl)
            if isinstance(data, str):
                return data
        except GitHubError as e:
            if e.status != 404:
                raise
        return ""

    def rate_limit(self) -> dict[str, Any]:
        try:
            return self._request(f"{API}/rate_limit", cache_ttl=0)
        except GitHubError:
            return {}


def normalize_search_item(item: dict[str, Any]) -> dict[str, Any]:
    lic = item.get("license")
    if isinstance(lic, dict):
        lic = lic.get("spdx_id") or lic.get("name") or ""
    owner = (item.get("owner") or {}).get("login", "") or (item.get("full_name") or "").split("/")[0]
    return {
        "id": item.get("id"),
        "full_name": item.get("full_name", ""),
        "name": item.get("name", ""),
        "owner": owner,
        "avatar_url": (item.get("owner") or {}).get("avatar_url") or "",
        "description": item.get("description") or "",
        "language": item.get("language") or "",
        "html_url": item.get("html_url") or "",
        "stars": item.get("stargazers_count", 0) or 0,
        "forks": item.get("forks_count", 0) or 0,
        "open_issues": item.get("open_issues_count", 0) or 0,
        "topics": item.get("topics") or [],
        "license": lic or "",
        "created_at": item.get("created_at") or "",
        "pushed_at": item.get("pushed_at") or "",
        "updated_at": item.get("updated_at") or "",
        "archived": bool(item.get("archived")),
        "fork": bool(item.get("fork")),
        "homepage": item.get("homepage") or "",
        "default_branch": item.get("default_branch") or "main",
    }

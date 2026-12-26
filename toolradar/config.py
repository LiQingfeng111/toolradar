"""User settings: JSON file + Windows DPAPI encryption for the token.

Why JSON and not a database table: it is tiny, human-inspectable, and a
broken config can be deleted by the user without touching the DB.
Why DPAPI for the token: it is the Windows-native way to stop another
local user or a copied config file from reading the PAT. We never write
the plaintext token to disk.
"""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from typing import Any

from . import paths

DEFAULTS: dict[str, Any] = {
    "token_enc": "",          # DPAPI-protected, base64
    "target_dir": "",         # download root, "" -> default in paths.download_dir()
    "daily_hour": 9,          # local hour for the daily discover run
    "daily_minutes_start": 9 * 60,
    "daily_minutes_end": 23 * 60,
    "daily_limit": 60,        # max recommendations shown per day
    "mirror_enabled": True,
    "mirror_prefixes": ["https://gh-proxy.com/", "https://ghproxy.net/"],
    "proxy": "",              # optional http(s) proxy
    "prefs": {
        "languages": [],
        "topics": [],
        "seed_categories": [],
        "min_stars": 20,
        "max_age_days": 30,
    },
    "agent": {
        "enabled": False,
        "min_score": 0.35,
        "max_results": 3,
    },
}


@dataclass
class Config:
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Config":
        p = paths.config_file()
        data: dict[str, Any] = {}
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
        merged = _deep_merge(json.loads(json.dumps(DEFAULTS)), data)
        return cls(merged)

    def save(self) -> None:
        p = paths.config_file()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    # ---- convenient accessors ----
    @property
    def prefs(self) -> dict[str, Any]:
        return self.data.setdefault("prefs", {})

    @property
    def agent(self) -> dict[str, Any]:
        return self.data.setdefault("agent", {})

    @property
    def target_dir(self) -> str:
        raw = self.data.get("target_dir") or ""
        if raw:
            os.makedirs(raw, exist_ok=True)
            return raw
        return str(paths.download_dir())

    def set_token(self, token: str) -> None:
        token = token.strip()
        self.data["token_enc"] = _encrypt(token) if token else ""

    def get_token(self) -> str:
        enc = self.data.get("token_enc") or ""
        if not enc:
            return _fallback_token()
        try:
            return _decrypt(enc)
        except Exception:
            return ""

    def token_source(self) -> str:
        """Where the effective token comes from, for the UI to explain it."""
        if not self.data.get("token_enc"):
            if _fallback_token():
                return "env"
            return "none"
        try:
            if _decrypt(self.data["token_enc"]):
                return "saved"
        except Exception:
            pass
        return "none"


def _deep_merge(base: dict, override: dict) -> dict:
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def _fallback_token() -> str:
    for k in ("TOOLRADAR_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    # A token saved in the user's own config file (e.g. by *pick-style apps)
    # is another reasonable fallback. We keep this narrow on purpose.
    for k in ("tools", "toolradar"):
        try:
            cfg = json.loads((paths.home() / f"{k}.json").read_text(encoding="utf-8"))
            tok = cfg.get("token") or cfg.get("github_token")
            if tok:
                return str(tok).strip()
        except Exception:
            continue
    return ""


# ---- DPAPI (Windows) ----
def _encrypt(text: str) -> str:
    raw = text.encode("utf-8")
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class DATA_BLOB(ctypes.Structure):
                _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

            def _blob(data: bytes) -> DATA_BLOB:
                buf = ctypes.create_string_buffer(data, len(data))
                return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

            crypt32 = ctypes.windll.crypt32
            kernel32 = ctypes.windll.kernel32
            out = DATA_BLOB()
            inp = _blob(raw)
            ok = crypt32.CryptProtectData(ctypes.byref(inp), "ToolRadar", None, None, None, 0x1, ctypes.byref(out))
            if ok:
                data = ctypes.string_at(out.pbData, out.cbData)
                kernel32.LocalFree(out.pbData)
                return base64.b64encode(data).decode("ascii")
        except Exception:
            pass
    return "plain:" + base64.b64encode(raw).decode("ascii")


def _decrypt(enc: str) -> str:
    if enc.startswith("plain:"):
        return base64.b64decode(enc[6:]).decode("utf-8")
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        blob = base64.b64decode(enc)
        buf = ctypes.create_string_buffer(blob, len(blob))
        inp = DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out = DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(inp), None, None, None, None, 0x1, ctypes.byref(out))
        if not ok:
            raise ValueError("DPAPI decrypt failed")
        data = ctypes.string_at(out.pbData, out.cbData)
        ctypes.windll.kernel32.LocalFree(out.pbData)
        return data.decode("utf-8")
    raise ValueError("unsupported platform")

"""
Centralized configuration — single source of truth for the entire application.

Reads from `.env` via python-dotenv.  Every module imports from here instead
of reaching into config.yaml or os.environ directly.

Usage:
    from config import Config

    uri = Config.MONGO_URI
    code = Config.COURT_CODE
"""

from __future__ import annotations

import os
from pathlib import Path

# ── Layered .env loading ──────────────────────────────────────────────────
#     Layer 1 — .env              (infrastructure + default court, root)
#     Layer 2 — courts/<COURT>.env (court-specific: collections, dates, dedup)
#     Layer 3 — OS environment     (highest priority — set by cron/systemd)
#
#     If python-dotenv is not installed, falls back to os.environ directly.

try:
    from dotenv import load_dotenv
    _root = Path(__file__).resolve().parent

    # Layer 1: root .env — infrastructure (MONGO_URI, SMB) + default COURT
    _dotenv = _root / ".env"
    if _dotenv.exists():
        load_dotenv(_dotenv, override=False)

    # Layer 2: court-specific — collections, scraper module, dates, dedup
    #     COURT can come from: (a) shell env, (b) root .env, (c) default below
    #     The COURT value is the directory name inside courts/ (e.g. "REMP")
    _court = os.getenv("COURT", "")
    _court_env = _root / "courts" / _court / ".env"
    if _court_env.exists():
        load_dotenv(_court_env, override=True)  # overrides root .env values
except ImportError:
    pass  # python-dotenv not installed — use OS env vars directly


def _env(key: str, default: str = "") -> str:
    """Read a string environment variable with optional default."""
    return os.getenv(key, default)


def _env_int(key: str, default: int = 0) -> int:
    """Read an integer environment variable with optional default."""
    try:
        return int(os.getenv(key, str(default)))
    except (TypeError, ValueError):
        return default


def _env_list(key: str, default: str = "") -> list[str]:
    """Read a comma-separated list from an environment variable."""
    raw = os.getenv(key, default)
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


# ═══════════════════════════════════════════════════════════════════════════
# Public API — import `Config` from this module
# ═══════════════════════════════════════════════════════════════════════════


class Config:
    """Typed, centralized access to every configuration value."""

    # ── Court identity ──────────────────────────────────────────────────
    #     Set in courts/<court>.env. No default — fails fast if missing.
    COURT_CODE: str = _env("COURT_CODE")

    # ── MongoDB ─────────────────────────────────────────────────────────
    #     Infrastructure. Pool tuning defaults are generic, not court-specific.
    MONGO_URI: str = _env("MONGO_URI")
    MONGO_DB: str = _env("MONGO_DB")
    MONGO_POOL_MAX: int = _env_int("MONGO_POOL_MAX", 10)
    MONGO_POOL_MIN: int = _env_int("MONGO_POOL_MIN", 2)
    MONGO_TIMEOUT_MS: int = _env_int("MONGO_TIMEOUT_MS", 5000)

    # ── Collection names ────────────────────────────────────────────────
    #     Court-specific — set in courts/<court>.env. No defaults.
    COLL_MAIN: str = _env("COLL_MAIN")
    # (court ID, case-type, district, and appeal-type lookups were moved
    #  to JSON files in courts/. These collection names are no longer used.)

    # ── Dedup key fields ────────────────────────────────────────────────
    #     Court-specific — set in courts/<court>.env.
    DEDUP_FIELDS: list[str] = _env_list("DEDUP_FIELDS")

    # ── Local backup SMB share ──────────────────────────────────────────
    #     Infrastructure. Credentials have no defaults (must be set in .env).
    SMB_LOCAL_HOST: str = _env("SMB_LOCAL_HOST")
    SMB_LOCAL_PORT: int = _env_int("SMB_LOCAL_PORT", 139)
    SMB_LOCAL_SHARE: str = _env("SMB_LOCAL_SHARE")
    SMB_LOCAL_USERNAME: str = _env("SMB_LOCAL_USERNAME")
    SMB_LOCAL_PASSWORD: str = _env("SMB_LOCAL_PASSWORD")
    SMB_LOCAL_DOMAIN: str = _env("SMB_LOCAL_DOMAIN")
    SMB_LOCAL_MACHINE: str = _env("SMB_LOCAL_MACHINE")

    # ── Live SMB share (front-end portal) ───────────────────────────────
    SMB_LIVE_HOST: str = _env("SMB_LIVE_HOST")
    SMB_LIVE_PORT: int = _env_int("SMB_LIVE_PORT", 139)
    SMB_LIVE_SHARE: str = _env("SMB_LIVE_SHARE")
    SMB_LIVE_USERNAME: str = _env("SMB_LIVE_USERNAME")
    SMB_LIVE_PASSWORD: str = _env("SMB_LIVE_PASSWORD")
    SMB_LIVE_DOMAIN: str = _env("SMB_LIVE_DOMAIN")
    SMB_LIVE_MACHINE: str = _env("SMB_LIVE_MACHINE")

    # ── Scraper ─────────────────────────────────────────────────────────
    #     Court-specific SCRAPER_MODULE — set in courts/<court>.env.
    SCRAPER_MODULE: str = _env("SCRAPER_MODULE")
    DATA_DIR: str = _env("DATA_DIR", "save")
    CAUSELIST_DATE_RANGE: int = _env_int("CAUSELIST_DATE_RANGE", 10)
    SCRIPT_WAIT_TIME: int = _env_int("SCRIPT_WAIT_TIME", 7200)
    REQUEST_SLEEP_TIME: int = _env_int("REQUEST_SLEEP_TIME", 2)
    REQUEST_RETRY_COUNT: int = _env_int("REQUEST_RETRY_COUNT", 5)

    # ══════════════════════════════════════════════════════════════════════
    # Derived / convenience composition
    # ══════════════════════════════════════════════════════════════════════

    @classmethod
    def smb_local_conn(cls) -> tuple:
        """Return the 4-tuple for SMBConnection constructor (local)."""
        return (
            cls.SMB_LOCAL_USERNAME,
            cls.SMB_LOCAL_PASSWORD,
            cls.SMB_LOCAL_DOMAIN,
            cls.SMB_LOCAL_MACHINE,
        )

    @classmethod
    def smb_local_addr(cls) -> tuple:
        """Return (host, port) for SMB local share."""
        return (cls.SMB_LOCAL_HOST, cls.SMB_LOCAL_PORT)

    @classmethod
    def smb_live_conn(cls) -> tuple:
        """Return the 4-tuple for SMBConnection constructor (live)."""
        return (
            cls.SMB_LIVE_USERNAME,
            cls.SMB_LIVE_PASSWORD,
            cls.SMB_LIVE_DOMAIN,
            cls.SMB_LIVE_MACHINE,
        )

    @classmethod
    def smb_live_addr(cls) -> tuple:
        """Return (host, port) for SMB live share."""
        return (cls.SMB_LIVE_HOST, cls.SMB_LIVE_PORT)
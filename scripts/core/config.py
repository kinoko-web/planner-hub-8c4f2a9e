"""Configuration and environment helpers (Asia/Tokyo fixed)."""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
DATA_DIR = REPO_ROOT / "data"
BACKUPS_DIR = DATA_DIR / "backups"
EXPORTS_DIR = DATA_DIR / "exports"

JST = ZoneInfo("Asia/Tokyo")

_ENV_LOADED = False


def load_env(env_path: Path | None = None, force: bool = False) -> dict[str, str]:
    """Load key=value pairs from .env without overriding already-set OS env vars."""
    global _ENV_LOADED
    path = env_path or (REPO_ROOT / ".env")
    loaded: dict[str, str] = {}
    if _ENV_LOADED and not force and env_path is None:
        return dict(os.environ)

    if path.exists():
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            loaded[key] = value
            if key not in os.environ:
                os.environ[key] = value

    if env_path is None:
        _ENV_LOADED = True
    return loaded


def get_env(key: str, default: str = "") -> str:
    """Return an environment variable after loading .env."""
    load_env()
    return os.environ.get(key, default).strip()


def get_db_path(override: str | Path | None = None) -> Path:
    """Resolve the SQLite database path."""
    if override:
        p = Path(override)
        return p if p.is_absolute() else (REPO_ROOT / p)
    configured = get_env("LOCAL_DB_PATH", "data/planner.db")
    p = Path(configured)
    return p if p.is_absolute() else (REPO_ROOT / p)


def load_json_config(filename: str) -> dict[str, Any]:
    """Load a JSON config file from config/."""
    path = CONFIG_DIR / filename
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_categories_config() -> dict[str, Any]:
    return load_json_config("categories.json")


def load_schedule_rules() -> dict[str, Any]:
    return load_json_config("schedule_rules.json")


def load_study_methods_config() -> dict[str, Any]:
    return load_json_config("study_methods.json")


def load_roadmap_rules() -> dict[str, Any]:
    return load_json_config("roadmap_rules.json")


def load_notebook_prompts_config() -> dict[str, Any]:
    return load_json_config("notebook_prompts.json")


def now_jst() -> datetime:
    """Return current timezone-aware datetime in Asia/Tokyo."""
    return datetime.now(JST)


def today_jst() -> date:
    """Return current date in Asia/Tokyo."""
    return now_jst().date()


def parse_iso_jst(value: str | None) -> datetime | None:
    """Parse an ISO-8601 datetime or date string into an Asia/Tokyo datetime."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        d = date.fromisoformat(text)
        return datetime(d.year, d.month, d.day, 23, 59, tzinfo=JST)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=JST)
    return dt.astimezone(JST)


def ensure_dirs() -> None:
    """Ensure local data directories exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

#!/usr/bin/env python3
"""
CLI entrypoint for READ-ONLY iPhone / iCloud calendar synchronization
and daily free-time (pomodoro capacity) calculation.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.calendar_readonly import (
    fetch_caldav_readonly,
    fetch_ics_url_readonly,
    fetch_local_ics_readonly,
)
from scripts.core.config import get_env, today_jst
from scripts.core.db import PlannerDB
from scripts.core.planner import refresh_availability_horizon


def sync_calendars_readonly(
    db: PlannerDB,
    start_date: date,
    days: int = 14,
    ics_files: list[str] | None = None,
    ics_urls: list[str] | None = None,
    use_caldav: bool = False,
) -> dict[str, Any]:
    """Fetch read-only calendar events from configured sources and compute availability."""
    end_date = start_date + timedelta(days=max(1, days) - 1)
    synced_sources: list[dict[str, Any]] = []
    errors: list[str] = []

    # 1. Explicit local .ics files (offline/demo)
    files_to_load = list(ics_files or [])
    fallback_file = get_env("LOCAL_ICS_FALLBACK_PATH")
    if not files_to_load and not ics_urls and not use_caldav and fallback_file:
        files_to_load.append(fallback_file)

    for fp in files_to_load:
        try:
            source_key, events = fetch_local_ics_readonly(fp, start_date, end_date)
            count = db.replace_calendar_events(events, source_key, start_date, end_date)
            synced_sources.append({"source": source_key, "mode": "ics_file", "events_synced": count})
        except Exception as exc:
            errors.append(f"ics_file({fp}): {exc}")

    # 2. Shared iCloud webcal:// / https:// .ics URLs
    urls_to_load = list(ics_urls or [])
    if not urls_to_load and not ics_files:
        env_urls = get_env("ICLOUD_ICS_URLS")
        if env_urls:
            urls_to_load = [u.strip() for u in env_urls.split(",") if u.strip()]

    for url in urls_to_load:
        try:
            source_key, events = fetch_ics_url_readonly(url, start_date, end_date)
            count = db.replace_calendar_events(events, source_key, start_date, end_date)
            synced_sources.append({"source": source_key, "mode": "ics_url", "events_synced": count})
        except Exception as exc:
            errors.append(f"ics_url: {exc}")

    # 3. iCloud CalDAV (PROPFIND/REPORT read-only)
    caldav_configured = bool(get_env("ICLOUD_CALDAV_USERNAME") and get_env("ICLOUD_CALDAV_APP_PASSWORD"))
    if (use_caldav or (caldav_configured and not ics_files)) and caldav_configured:
        include_raw = get_env("ICLOUD_CALDAV_CALENDARS")
        include_names = [x.strip() for x in include_raw.split(",") if x.strip()] if include_raw else None
        try:
            source_key, events = fetch_caldav_readonly(
                window_start=start_date,
                window_end=end_date,
                include_names=include_names,
            )
            count = db.replace_calendar_events(events, source_key, start_date, end_date)
            synced_sources.append({"source": source_key, "mode": "caldav_readonly", "events_synced": count})
        except Exception as exc:
            errors.append(f"caldav_readonly: {exc}")

    avails = refresh_availability_horizon(db, start_date, horizon_days=days)
    db.export_dashboard_snapshot()

    return {
        "window_start": start_date.isoformat(),
        "window_end": end_date.isoformat(),
        "sources": synced_sources,
        "errors": errors,
        "today_availability": avails[start_date],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only sync from iPhone/iCloud Calendar.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--start-date", help="Start date YYYY-MM-DD (default: today JST)")
    parser.add_argument("--days", type=int, default=14, help="Number of days to sync (default: 14)")
    parser.add_argument("--ics-file", action="append", help="Local .ics file path (repeatable)")
    parser.add_argument("--ics-url", action="append", help="Shared webcal:// or https:// .ics URL (repeatable)")
    parser.add_argument("--caldav", action="store_true", help="Enable iCloud CalDAV read-only fetch")
    args = parser.parse_args()

    db = PlannerDB(args.db)
    start = date.fromisoformat(args.start_date) if args.start_date else today_jst()
    result = sync_calendars_readonly(
        db,
        start_date=start,
        days=args.days,
        ics_files=args.ics_file,
        ics_urls=args.ics_url,
        use_caldav=args.caldav,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

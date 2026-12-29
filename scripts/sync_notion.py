#!/usr/bin/env python3
"""
CLI entrypoint for safe bidirectional diff sync with Notion 2-database setup:
  - DB 1: タスク＆勉強マスター
  - DB 2: 日別ミッション＆ログ

Always creates a timestamped backup in data/backups/ before mutating local state.
Never deletes or archives existing Notion pages.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.notion_client import (
    pull_daily_plans_from_notion,
    pull_tasks_from_notion,
    push_daily_plans_to_notion,
    push_tasks_to_notion,
)
from scripts.core.config import today_jst
from scripts.core.db import PlannerDB


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe Notion 2DB sync (pull / push / sync).")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--mode", default="sync", choices=["pull", "push", "sync"])
    parser.add_argument("--start-date", help="Daily plans sync start date YYYY-MM-DD (default: today JST)")
    parser.add_argument("--days", type=int, default=7, help="Number of daily plan days to push (default: 7)")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without calling write APIs")
    args = parser.parse_args()

    db = PlannerDB(args.db)
    start = date.fromisoformat(args.date) if hasattr(args, "date") and args.date else (date.fromisoformat(args.start_date) if args.start_date else today_jst())
    end = start + timedelta(days=max(1, args.days) - 1)

    report: dict[str, object] = {"mode": args.mode, "dry_run": args.dry_run}

    if not args.dry_run:
        report["backup"] = db.backup(reason=f"notion_{args.mode}")

    if args.mode in ("pull", "sync"):
        report["pull_tasks"] = pull_tasks_from_notion(db, dry_run=args.dry_run)
        report["pull_daily_plans"] = pull_daily_plans_from_notion(db, start_date=start - timedelta(days=2), end_date=end, dry_run=args.dry_run)

    if args.mode in ("push", "sync"):
        report["push_tasks"] = push_tasks_to_notion(db, dry_run=args.dry_run)
        report["push_daily_plans"] = push_daily_plans_to_notion(db, start, end, dry_run=args.dry_run)

    db.export_dashboard_snapshot()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

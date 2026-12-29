#!/usr/bin/env python3
"""
CLI entrypoint for backward study planning (minute-based), progress logging,
18:00 adjustment proposals, and 23:00 automatic rollover.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.config import today_jst
from scripts.core.db import PlannerDB
from scripts.core.planner import (
    build_evening_check,
    generate_study_plan,
    refresh_all_active_reminders,
    run_night_rollover,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backward study planner & progress adjuster (minute-based).")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate", help="Generate backward study plan from start date")
    p_gen.add_argument("--date", help="Start date YYYY-MM-DD (default: today JST)")
    p_gen.add_argument("--days", type=int, default=14, help="Planning horizon in days")

    p_prog = sub.add_parser("log-progress", help="Record completed minutes for a task on a date")
    p_prog.add_argument("--task-id", required=True, help="Local task ID")
    p_prog.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")
    p_prog.add_argument("--done-minutes", type=int, help="Minutes completed today")
    p_prog.add_argument("--done-pomodoros", type=int, help=argparse.SUPPRESS)

    p_eve = sub.add_parser("evening-check", help="Run 18:00 deadline/progress check and defer proposal")
    p_eve.add_argument("--date", help="Target date YYYY-MM-DD (default: today JST)")

    p_night = sub.add_parser("night-rollover", help="Run 23:00 wrap-up and automatic next-day carryover")
    p_night.add_argument("--date", help="Target date YYYY-MM-DD (default: today JST)")

    sub.add_parser("refresh-reminders", help="Recalculate reminders for all active tasks from config")

    args = parser.parse_args()
    db = PlannerDB(args.db)
    target = date.fromisoformat(args.date) if getattr(args, "date", None) else today_jst()

    if args.command == "generate":
        res = generate_study_plan(db, start_date=target, horizon_days=args.days)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "log-progress":
        done_min = args.done_minutes
        if done_min is None and args.done_pomodoros is not None:
            done_min = args.done_pomodoros * 25
        if done_min is None:
            parser.error("--done-minutes is required")
        db.backup(reason="log_progress")
        plan_row = db.update_daily_plan_progress(
            plan_date=target,
            task_id=args.task_id,
            completed_minutes=done_min,
        )
        task_row = db.update_task_progress(
            task_id=args.task_id,
            add_completed_minutes=done_min,
        )
        db.export_dashboard_snapshot()
        print(json.dumps({"task": task_row, "daily_plan": plan_row}, ensure_ascii=False, indent=2))
    elif args.command == "evening-check":
        res = build_evening_check(db, target_date=target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "night-rollover":
        res = run_night_rollover(db, target_date=target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "refresh-reminders":
        db.backup(reason="refresh_reminders")
        count = refresh_all_active_reminders(db)
        print(json.dumps({"updated_tasks": count}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

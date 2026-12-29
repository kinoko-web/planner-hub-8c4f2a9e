#!/usr/bin/env python3
"""CLI entrypoint for inspecting or overriding the 4-tier daily capacity mode."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.capacity import apply_capacity_override, detect_and_handle_capacity_override
from scripts.core.config import parse_iso_jst, today_jst
from scripts.core.db import PlannerDB
from scripts.core.planner import generate_study_plan, refresh_availability_horizon


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect or override 4-tier flexible daily capacity mode.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    sub = parser.add_subparsers(dest="command", required=True)

    p_show = sub.add_parser("show", help="Show estimated/overridden capacity mode for a date")
    p_show.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")

    p_set = sub.add_parser("set", help="Set manual capacity level (1..4) and immediately replan")
    p_set.add_argument("--level", type=int, required=True, choices=[1, 2, 3, 4])
    p_set.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")
    p_set.add_argument("--note", default="")

    p_clear = sub.add_parser("clear", help="Clear manual override and revert to calendar estimate")
    p_clear.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")

    p_rep = sub.add_parser("reply", help="Test a Discord 1-char or short capacity reply (e.g. '1', '明日2', '今日ムリ')")
    p_rep.add_argument("--text", required=True)
    p_rep.add_argument("--now", help="Optional reference ISO datetime in JST")

    args = parser.parse_args()
    db = PlannerDB(args.db)

    if args.command == "show":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        avails = refresh_availability_horizon(db, d, horizon_days=1)
        print(json.dumps(avails[d], ensure_ascii=False, indent=2))
    elif args.command == "set":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        res = apply_capacity_override(db, target_date=d, level=args.level, source="Antigravity", note=args.note)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "clear":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        db.backup(reason="capacity_override_clear")
        cleared = db.clear_capacity_override(d)
        avails = refresh_availability_horizon(db, d, horizon_days=7)
        generate_study_plan(db, start_date=d, create_backup=False)
        print(json.dumps({"cleared": cleared, "availability": avails[d]}, ensure_ascii=False, indent=2))
    elif args.command == "reply":
        ref_now = parse_iso_jst(args.now) if args.now else None
        res = detect_and_handle_capacity_override(db, args.text, now=ref_now)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

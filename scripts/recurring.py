#!/usr/bin/env python3
"""CLI entrypoint for managing recurring task rules (`data/recurring_rules.json`) and generating due tasks."""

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
from scripts.core.recurring import (
    detect_and_handle_recurring_command,
    generate_due_recurring_tasks,
    load_recurring_rules,
    set_recurring_rule_active,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage recurring task rules and generate due tasks.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--rules", help="Optional recurring rules JSON path override")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate", help="Generate due recurring tasks for a target date")
    p_gen.add_argument("--date", help="Target date YYYY-MM-DD (default: today JST)")

    p_cmd = sub.add_parser("command", help="Run a natural-language recurring rule command (add/stop/list)")
    p_cmd.add_argument("--text", required=True, help="e.g. '毎月20日にシフト提出を追加'")
    p_cmd.add_argument("--date", help="Reference date YYYY-MM-DD (default: today JST)")

    p_stop = sub.add_parser("stop", help="Pause/stop a recurring rule by ID or title")
    p_stop.add_argument("--query", required=True)

    p_resume = sub.add_parser("resume", help="Resume a stopped recurring rule by ID or title")
    p_resume.add_argument("--query", required=True)

    sub.add_parser("list", help="List all recurring rules")

    args = parser.parse_args()
    db = PlannerDB(args.db)
    rules_path = Path(args.rules) if args.rules else None

    if args.command == "list":
        print(json.dumps(load_recurring_rules(rules_path), ensure_ascii=False, indent=2))
    elif args.command == "generate":
        target = date.fromisoformat(args.date) if args.date else today_jst()
        res = generate_due_recurring_tasks(db, target_date=target, rules_path=rules_path)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "command":
        target = date.fromisoformat(args.date) if args.date else today_jst()
        res = detect_and_handle_recurring_command(db, args.text, target_date=target, rules_path=rules_path)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "stop":
        res = set_recurring_rule_active(args.query, active=False, rules_path=rules_path)
        print(json.dumps({"updated": res}, ensure_ascii=False, indent=2))
    elif args.command == "resume":
        res = set_recurring_rule_active(args.query, active=True, rules_path=rules_path)
        print(json.dumps({"updated": res}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

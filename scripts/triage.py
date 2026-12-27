#!/usr/bin/env python3
"""CLI entrypoint for chronic postponement (>=3 carryovers) detection and 3-option triage."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.db import PlannerDB
from scripts.core.triage import (
    apply_triage_option,
    detect_and_handle_triage_reply,
    find_chronic_postponed_tasks,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Detect and triage chronically postponed tasks (>=3 carryovers).")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List tasks carried over >= N times")
    p_list.add_argument("--min-carryover", type=int, default=3)

    p_apply = sub.add_parser("apply", help="Apply option 1 (split), 2 (reschedule), or 3 (drop/hold/delete)")
    p_apply.add_argument("--task-id", required=True)
    p_apply.add_argument("--option", required=True, choices=["1", "2", "3"])
    p_apply.add_argument("--due-text", help="New deadline expression when option=2")
    p_apply.add_argument("--priority", choices=["高", "中", "低"], help="Optional new priority when option=2")
    p_apply.add_argument("--confirm-delete", action="store_true", help="Explicitly delete locally after backup (option=3)")

    p_reply = sub.add_parser("reply", help="Handle a natural-language triage reply (e.g. '〇〇は①で')")
    p_reply.add_argument("--text", required=True)

    args = parser.parse_args()
    db = PlannerDB(args.db)

    if args.command == "list":
        res = find_chronic_postponed_tasks(db, min_carryover=args.min_carryover)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "apply":
        res = apply_triage_option(
            db,
            task_id=args.task_id,
            option=args.option,
            new_due_text=args.due_text,
            new_priority=args.priority,
            confirm_delete=args.confirm_delete,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "reply":
        res = detect_and_handle_triage_reply(db, args.text)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""CLI entrypoint for semi-automatic daily goal declarations (本人指定・固定)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.config import parse_iso_jst, today_jst
from scripts.core.daily_declaration import (
    clear_declaration_and_replan,
    detect_and_handle_daily_declaration,
)
from scripts.core.db import PlannerDB


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage user-declared locked daily goals.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("reply", help="Parse and apply a natural-language declaration/update/cancel message")
    p_rep.add_argument("--text", required=True, help="e.g. '今日は音響レポートを60分だけやる'")
    p_rep.add_argument("--now", help="Optional reference ISO datetime in JST")

    p_show = sub.add_parser("show", help="Show current declaration & locked/optional plans for a date")
    p_show.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")

    p_clear = sub.add_parser("clear", help="Cancel declaration and restore automatic draft")
    p_clear.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")

    args = parser.parse_args()
    db = PlannerDB(args.db)

    if args.command == "reply":
        ref_now = parse_iso_jst(args.now) if args.now else None
        res = detect_and_handle_daily_declaration(db, args.text, now=ref_now)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "show":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        decl = db.get_daily_declaration(d)
        plans = db.list_daily_plans(d, d)
        print(
            json.dumps(
                {
                    "date": d.isoformat(),
                    "declaration": decl,
                    "locked_plans": [p for p in plans if p["plan_origin"] == "user_locked"],
                    "auto_plans": [p for p in plans if p["plan_origin"] == "auto"],
                    "optional_plans": [p for p in plans if p["plan_origin"] == "optional"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.command == "clear":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        res = clear_declaration_and_replan(db, d)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
CLI entrypoint for 07:30 (morning), 18:00 (evening), and 23:00 (night) notifications
to Discord (Webhook) and LINE Messaging API (Push).
Supports `--dry-run` for local preview without sending external API calls.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.discord_client import send_webhook
from scripts.adapters.line_client import send_push_message
from scripts.core.config import today_jst
from scripts.core.db import PlannerDB
from scripts.core.notifier import (
    build_evening_messages,
    build_morning_messages,
    build_night_messages,
)
from scripts.core.planner import (
    build_evening_check,
    collect_deadline_reminders,
    generate_study_plan,
    run_night_rollover,
)
from scripts.core.roadmap_planner import build_today_roadmap_overlays


def prepare_and_send_notification(
    db: PlannerDB,
    slot: str,
    target_date: date,
    channel: str = "both",
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Generate slot messages and optionally dispatch to Discord and/or LINE."""
    if slot == "morning":
        plan_result = generate_study_plan(db, start_date=target_date, create_backup=not dry_run)
        reminders = collect_deadline_reminders(db, target_date=target_date)
        overlays = build_today_roadmap_overlays(db, target_date=target_date)
        messages = build_morning_messages(
            target_date=target_date,
            availability=plan_result["today_availability"],
            missions=plan_result["today_plans"],
            overload_warnings=plan_result["overload_warnings"],
            deadline_reminders=reminders,
            roadmap_overlays=overlays,
        )
    elif slot == "evening":
        check_data = build_evening_check(db, target_date=target_date)
        messages = build_evening_messages(check_data)
    elif slot == "night":
        rollover = run_night_rollover(db, target_date=target_date)
        messages = build_night_messages(rollover)
    else:
        raise ValueError(f"Unsupported notification slot: {slot}")

    targets = ["discord", "line"] if channel == "both" else [channel]
    delivery: dict[str, Any] = {}

    for ch in targets:
        text = messages[ch]
        if dry_run:
            db.record_notification(slot, target_date, ch, text, dry_run=True)
            delivery[ch] = {"status": "dry_run", "chars": len(text)}
            continue

        if not force and db.has_sent_notification(slot, target_date, ch):
            delivery[ch] = {"status": "skipped_already_sent"}
            continue

        if ch == "discord":
            res = send_webhook(text)
            db.record_notification(slot, target_date, ch, text, dry_run=False)
            delivery[ch] = {"status": "sent", "detail": res}
        elif ch == "line":
            res = send_push_message(text)
            db.record_notification(slot, target_date, ch, text, dry_run=False)
            delivery[ch] = {"status": "sent", "detail": res}

    return {
        "slot": slot,
        "target_date": target_date.isoformat(),
        "dry_run": dry_run,
        "delivery": delivery,
        "messages": messages,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and send 07:30 / 18:00 / 23:00 notifications.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--slot", required=True, choices=["morning", "evening", "night"])
    parser.add_argument("--date", help="Target date YYYY-MM-DD (default: today JST)")
    parser.add_argument("--channel", default="both", choices=["discord", "line", "both"])
    parser.add_argument("--dry-run", action="store_true", help="Preview messages without calling external APIs")
    parser.add_argument("--force", action="store_true", help="Send even if already logged for today")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON payload")
    args = parser.parse_args()

    db = PlannerDB(args.db)
    target = date.fromisoformat(args.date) if args.date else today_jst()
    result = prepare_and_send_notification(
        db,
        slot=args.slot,
        target_date=target,
        channel=args.channel,
        dry_run=args.dry_run,
        force=args.force,
    )

    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"=== [{args.slot.upper()}] {target.isoformat()} (dry_run={args.dry_run}) ===")
        if args.channel in ("discord", "both"):
            print("\n--- Discord ---")
            print(result["messages"]["discord"])
        if args.channel in ("line", "both"):
            print("\n--- LINE Messaging API ---")
            print(result["messages"]["line"])
        print("\n--- Delivery Status ---")
        print(json.dumps(result["delivery"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

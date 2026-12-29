#!/usr/bin/env python3
"""
Unified scheduled job runner for Mac launchd / cron / Antigravity /automation.

Runs the full daily pipeline safely in Asia/Tokyo:
  - morning (07:30): calendar sync -> discord catch-up -> notion pull -> notify -> notion push
  - evening (18:00): notion pull -> notify
  - night   (23:00): calendar sync -> notion pull -> rollover & notify -> notion push

Each external adapter checks whether its credentials are actually configured
(not empty and not placeholder `xxxx...`), so an unused service never breaks the run.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.discord_client import fetch_channel_messages, send_channel_reply
from scripts.adapters.notion_client import (
    pull_daily_plans_from_notion,
    pull_tasks_from_notion,
    push_daily_plans_to_notion,
    push_tasks_to_notion,
)
from scripts.core.config import DATA_DIR, get_env, now_jst, today_jst
from scripts.core.db import PlannerDB
from scripts.intake import intake_memo, resolve_pending_due
from scripts.notify import prepare_and_send_notification
from scripts.sync_calendar import sync_calendars_readonly

POLL_STATE_FILE = DATA_DIR / "state" / "discord_poll_state.json"


def _is_configured(key: str) -> bool:
    val = get_env(key)
    if not val:
        return False
    lower = val.lower()
    return not (lower.startswith("xxxx") or lower.startswith("0000") or "xxxxxxxx" in lower)


def _run_discord_catchup(db: PlannerDB, dry_run: bool) -> dict[str, Any]:
    if not (_is_configured("DISCORD_BOT_TOKEN") and _is_configured("DISCORD_INTAKE_CHANNEL_ID")):
        return {"skipped": "discord_bot_not_configured"}

    last_id = None
    if POLL_STATE_FILE.exists():
        try:
            last_id = json.loads(POLL_STATE_FILE.read_text(encoding="utf-8")).get("last_message_id")
        except Exception:
            last_id = None

    messages = fetch_channel_messages(after_id=last_id, limit=20)
    processed = 0
    for msg in messages:
        msg_id = str(msg["id"])
        if msg.get("author", {}).get("bot"):
            _save_poll_state(msg_id)
            continue
        content = (msg.get("content") or "").strip()
        if not content or db.has_processed_source_ref("Discord", msg_id):
            _save_poll_state(msg_id)
            continue

        ref_msg = msg.get("referenced_message") or {}
        ref_content = ref_msg.get("content") or None
        ref_msg_id = str(ref_msg.get("id") or "") or None
        from scripts.discord_bot import _process_text_sync

        res = _process_text_sync(
            db,
            message_id=msg_id,
            content=content,
            ref_content=ref_content,
            ref_message_id=ref_msg_id,
        )

        if not dry_run and res.get("reply") and res.get("status") != "already_processed":
            send_channel_reply(str(res["reply"]), reply_to_message_id=msg_id)
        processed += 1
        _save_poll_state(msg_id)

    return {"polled": len(messages), "processed": processed}


def _save_poll_state(msg_id: str) -> None:
    POLL_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    prev = 0
    if POLL_STATE_FILE.exists():
        try:
            prev = int(json.loads(POLL_STATE_FILE.read_text(encoding="utf-8")).get("last_message_id") or 0)
        except Exception:
            prev = 0
    if int(msg_id) > prev:
        POLL_STATE_FILE.write_text(json.dumps({"last_message_id": msg_id}, indent=2), encoding="utf-8")


def _select_notify_channel(dry_run: bool) -> str | None:
    if dry_run:
        return "both"
    has_discord = _is_configured("DISCORD_WEBHOOK_URL")
    has_line = _is_configured("LINE_CHANNEL_ACCESS_TOKEN") and _is_configured("LINE_USER_ID")
    if has_discord and has_line:
        return "both"
    if has_discord:
        return "discord"
    if has_line:
        return "line"
    return None


def run_slot(
    slot: str,
    target_date: date,
    db_path: str | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    db = PlannerDB(db_path)
    report: dict[str, Any] = {
        "slot": slot,
        "target_date": target_date.isoformat(),
        "started_at": now_jst().isoformat(),
        "dry_run": dry_run,
        "steps": {},
        "warnings": [],
    }

    # 1. Read-only iPhone Calendar Sync (morning & night)
    if slot in ("morning", "night"):
        has_cal = (
            _is_configured("ICLOUD_ICS_URLS")
            or (_is_configured("ICLOUD_CALDAV_USERNAME") and _is_configured("ICLOUD_CALDAV_APP_PASSWORD"))
            or _is_configured("LOCAL_ICS_FALLBACK_PATH")
        )
        if has_cal:
            try:
                cal_res = sync_calendars_readonly(db, start_date=target_date, days=14)
                report["steps"]["calendar_sync"] = {
                    "sources": cal_res["sources"],
                    "errors": cal_res["errors"],
                    "available_pomodoros": cal_res["today_availability"]["available_pomodoros"],
                }
            except Exception as exc:
                report["warnings"].append(f"calendar_sync: {exc}")
        else:
            report["steps"]["calendar_sync"] = {"skipped": "calendar_not_configured"}

    # 2. Recurring Tasks Auto-Generation & Discord Catch-up Poll (morning)
    if slot == "morning":
        try:
            from scripts.core.recurring import generate_due_recurring_tasks

            report["steps"]["recurring_generate"] = generate_due_recurring_tasks(db, target_date=target_date)
        except Exception as exc:
            report["warnings"].append(f"recurring_generate: {exc}")
        try:
            report["steps"]["discord_catchup"] = _run_discord_catchup(db, dry_run=dry_run)
        except Exception as exc:
            report["warnings"].append(f"discord_catchup: {exc}")

    # 3. Notion Pull (all slots if configured)
    notion_tasks_ready = _is_configured("NOTION_API_TOKEN") and _is_configured("NOTION_TASKS_DB_ID")
    notion_daily_ready = notion_tasks_ready and _is_configured("NOTION_DAILY_DB_ID")

    if notion_tasks_ready:
        try:
            report["steps"]["notion_pull"] = pull_tasks_from_notion(db, dry_run=dry_run)
        except Exception as exc:
            report["warnings"].append(f"notion_pull: {exc}")
        if notion_daily_ready:
            try:
                report["steps"]["notion_pull_daily"] = pull_daily_plans_from_notion(
                    db,
                    start_date=target_date - timedelta(days=2),
                    end_date=target_date + timedelta(days=6),
                    dry_run=dry_run,
                )
            except Exception as exc:
                report["warnings"].append(f"notion_pull_daily: {exc}")
    else:
        report["steps"]["notion_pull"] = {"skipped": "notion_not_configured"}

    # 4. Plan / Check / Rollover & Send Notification
    channel = _select_notify_channel(dry_run=dry_run)
    if channel:
        try:
            notif = prepare_and_send_notification(
                db,
                slot=slot,
                target_date=target_date,
                channel=channel,
                dry_run=dry_run,
                force=force,
            )
            report["steps"]["notify"] = {
                "channel": channel,
                "delivery": notif["delivery"],
            }
        except Exception as exc:
            report["warnings"].append(f"notify: {exc}")
    else:
        report["steps"]["notify"] = {"skipped": "no_notification_channel_configured"}

    # 5. Notion Push (morning & night if configured)
    if slot in ("morning", "night") and notion_tasks_ready:
        try:
            push_t = push_tasks_to_notion(db, dry_run=dry_run)
            push_d = (
                push_daily_plans_to_notion(db, target_date, target_date + timedelta(days=6), dry_run=dry_run)
                if notion_daily_ready
                else {"skipped": "daily_db_not_configured"}
            )
            report["steps"]["notion_push"] = {"tasks": push_t, "daily_plans": push_d}
        except Exception as exc:
            report["warnings"].append(f"notion_push: {exc}")

    db.export_dashboard_snapshot()
    report["finished_at"] = now_jst().isoformat()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full scheduled slot (morning / evening / night).")
    parser.add_argument("--slot", required=True, choices=["morning", "evening", "night"])
    parser.add_argument("--date", help="Target date YYYY-MM-DD (default: today JST)")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--dry-run", action="store_true", help="Preview without external writes/notifications")
    parser.add_argument("--force", action="store_true", help="Resend notification even if already sent today")
    args = parser.parse_args()

    target = date.fromisoformat(args.date) if args.date else today_jst()
    result = run_slot(
        slot=args.slot,
        target_date=target,
        db_path=args.db,
        dry_run=args.dry_run,
        force=args.force,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Unified task & study intake entrypoint.
Shared across Discord, Notion direct-add, Antigravity chat, and future Phase-2 Web UI.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.config import JST, now_jst, parse_iso_jst
from scripts.core.db import PlannerDB
from scripts.core.parser import (
    build_default_reminders,
    compute_dedupe_hash,
    format_intake_reply,
    parse_due_expression,
    parse_memo,
)


def intake_memo(
    db: PlannerDB,
    raw_text: str,
    source: str = "Antigravity",
    source_ref: str | None = None,
    now: datetime | None = None,
    overrides: dict[str, Any] | None = None,
    allow_no_due: bool = False,
) -> dict[str, Any]:
    """
    Parse, classify, deduplicate, and persist a natural-language task/study memo.
    If the deadline is ambiguous (and allow_no_due is False), holds it in
    `pending_clarification` without fabricating a date.
    """
    base_now = (now or now_jst()).astimezone(JST)

    if source_ref and db.has_processed_source_ref(source, source_ref):
        return {
            "status": "already_processed",
            "reply": "このメッセージはすでに処理済みです。",
        }

    payload = parse_memo(raw_text, now=base_now, source=source, overrides=overrides)
    if source_ref:
        payload["source_ref"] = source_ref

    from scripts.core.estimation_calibrator import calibrate_pomodoros

    raw_pomos = int(payload["estimated_pomodoros"])
    cal = calibrate_pomodoros(db, raw_pomos, payload["category"], payload["item_type"])
    if cal["applied"]:
        payload["estimated_pomodoros"] = cal["calibrated_pomodoros"]
        payload["estimated_minutes"] = cal["calibrated_pomodoros"] * 25
        payload["calibration_note"] = cal["note"]
        payload["calibration_factor"] = cal["factor"]
        payload["raw_estimated_pomodoros"] = raw_pomos
    else:
        payload["calibration_note"] = ""
        payload["calibration_factor"] = 1.0
        payload["raw_estimated_pomodoros"] = raw_pomos

    if payload["due_ambiguous"] and not allow_no_due:
        intake_id = db.record_intake(
            source=source,
            source_ref=source_ref,
            raw_text=raw_text,
            status="pending_clarification",
            parsed_payload=payload,
            clarification_question=payload["clarification_question"],
        )
        result = {
            "status": "pending_clarification",
            "intake_id": intake_id,
            "payload": payload,
            "clarification_question": payload["clarification_question"],
        }
        result["reply"] = format_intake_reply(result)
        return result

    existing = db.find_task_by_dedupe_hash(payload["dedupe_hash"])
    if existing:
        intake_id = db.record_intake(
            source=source,
            source_ref=source_ref,
            raw_text=raw_text,
            status="duplicate",
            parsed_payload=payload,
            task_id=existing["id"],
        )
        result = {
            "status": "duplicate",
            "intake_id": intake_id,
            "payload": payload,
            "task": existing,
        }
        result["reply"] = format_intake_reply(result)
        return result

    task, _ = db.upsert_task(payload)
    db.save_task_estimation_meta(
        task_id=task["id"],
        raw_estimated_pomodoros=raw_pomos,
        calibrated_estimated_pomodoros=task["estimated_pomodoros"],
        calibration_factor=cal["factor"],
        calibration_basis=cal["basis"],
    )
    intake_id = db.record_intake(
        source=source,
        source_ref=source_ref,
        raw_text=raw_text,
        status="registered",
        parsed_payload=payload,
        task_id=task["id"],
    )
    db.export_dashboard_snapshot()
    result = {
        "status": "registered",
        "intake_id": intake_id,
        "payload": payload,
        "task": task,
        "calibration": cal,
    }
    result["reply"] = format_intake_reply(result)
    return result


def resolve_pending_due(
    db: PlannerDB,
    intake_id: str,
    due_text: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve a pending_clarification item once the user provides a concrete date."""
    base_now = (now or now_jst()).astimezone(JST)
    entry = db.get_intake(intake_id)
    if not entry:
        raise KeyError(f"Intake ID not found: {intake_id}")
    if entry["status"] != "pending_clarification":
        raise ValueError(f"Intake {intake_id} is not pending clarification (status={entry['status']}).")

    due_info = parse_due_expression(due_text, base_now)
    if due_info["due_ambiguous"] or not due_info["due_at"]:
        return {
            "status": "still_ambiguous",
            "intake_id": intake_id,
            "reply": (
                f"まだ日付が確定できませんでした（入力: `{due_text}`）。"
                f"`12/30 23:59` や `2026-12-30` のように具体的な日付を教えてください。"
            ),
        }

    payload = dict(entry["parsed_payload"])
    payload["due_at"] = due_info["due_at"]
    payload["due_ambiguous"] = False
    payload["reminders"] = build_default_reminders(payload["due_at"], payload["item_type"], base_now)
    payload["dedupe_hash"] = compute_dedupe_hash(payload["title"], payload["category"], payload["due_at"])

    task, created = db.upsert_task(payload)
    db.resolve_clarification(intake_id, task["id"], payload)
    db.export_dashboard_snapshot()
    status = "registered" if created else "duplicate"
    result = {
        "status": status,
        "intake_id": intake_id,
        "payload": payload,
        "task": task,
    }
    result["reply"] = format_intake_reply(result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Register or clarify a natural-language task/study memo.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--text", help="Raw 1-line memo text to parse and register")
    parser.add_argument("--source", default="Antigravity", choices=["Discord", "Notion", "Antigravity", "Web"])
    parser.add_argument("--source-ref", help="External message/page ID for idempotency")
    parser.add_argument("--now", help="Reference ISO datetime in JST (for testing)")
    parser.add_argument("--allow-no-due", action="store_true", help="Register even if due date is unspecified")
    parser.add_argument("--resolve-id", help="Pending intake ID to resolve with --due-text")
    parser.add_argument("--due-text", help="Concrete date string to resolve a pending clarification")
    parser.add_argument("--list-pending", action="store_true", help="List all pending ambiguous-date items")
    parser.add_argument("--list-tasks", action="store_true", help="List all tasks currently in SQLite")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    args = parser.parse_args()

    db = PlannerDB(args.db)
    base_now = parse_iso_jst(args.now) if args.now else now_jst()

    if args.list_pending:
        pending = db.list_pending_clarifications()
        print(json.dumps(pending, ensure_ascii=False, indent=2))
        return

    if args.list_tasks:
        tasks = db.list_tasks()
        print(json.dumps(tasks, ensure_ascii=False, indent=2))
        return

    if args.resolve_id:
        if not args.due_text:
            parser.error("--due-text is required when using --resolve-id")
        res = resolve_pending_due(db, args.resolve_id, args.due_text, now=base_now)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.as_json else res["reply"])
        return

    if not args.text:
        parser.error("Provide --text, --resolve-id, --list-pending, or --list-tasks.")

    res = intake_memo(
        db,
        raw_text=args.text,
        source=args.source,
        source_ref=args.source_ref,
        now=base_now,
        allow_no_due=args.allow_no_due,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.as_json else res["reply"])


if __name__ == "__main__":
    main()

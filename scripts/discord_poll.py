#!/usr/bin/env python3
"""
Non-daemon Discord intake poller.
Reads new 1-line memos from DISCORD_INTAKE_CHANNEL_ID via Bot REST API,
runs the unified intake pipeline, and replies in Discord.
Also handles replies to pending ambiguous-date clarifications (format: `<intake_id> <date>`).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.discord_client import fetch_channel_messages, send_channel_reply
from scripts.core.config import DATA_DIR, today_jst
from scripts.core.db import PlannerDB
from scripts.core.planner import generate_study_plan
from scripts.intake import intake_memo, resolve_pending_due

STATE_FILE = DATA_DIR / "state" / "discord_poll_state.json"


def _load_last_id() -> str | None:
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")).get("last_message_id")
    except Exception:
        return None


def _save_last_id(message_id: str) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"last_message_id": message_id}, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Poll Discord intake channel and register 1-line memos.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true", help="Do not post replies back to Discord")
    parser.add_argument("--replan", action="store_true", help="Automatically regenerate study plan after new registrations")
    args = parser.parse_args()

    db = PlannerDB(args.db)
    last_id = _load_last_id()
    messages = fetch_channel_messages(after_id=last_id, limit=args.limit)

    processed = []
    registered_any = False

    for msg in messages:
        msg_id = str(msg["id"])
        author = msg.get("author", {})
        if author.get("bot"):
            _save_last_id(msg_id)
            continue

        content = (msg.get("content") or "").strip()
        if not content:
            _save_last_id(msg_id)
            continue

        # Check if user is replying to clarify an ambiguous due date: e.g. `in_abcdef1234 12/30 23:59`
        clarify_match = re.match(r"^(in_[a-f0-9]{10})\s+(.+)$", content)
        if clarify_match:
            res = resolve_pending_due(db, clarify_match.group(1), clarify_match.group(2))
        else:
            # Also check if message is a direct Discord reply to a bot clarification prompt containing `in_...`
            ref_msg = msg.get("referenced_message") or {}
            ref_content = ref_msg.get("content") or ""
            ref_msg_id = str(ref_msg.get("id") or "") or None
            ref_match = re.search(r"(in_[a-f0-9]{10})", ref_content)
            if ref_match:
                res = resolve_pending_due(db, ref_match.group(1), content)
            else:
                from scripts.core.capacity import detect_and_handle_capacity_override
                from scripts.core.daily_declaration import detect_and_handle_daily_declaration
                from scripts.core.nightly_checkin import detect_and_handle_nightly_checkin_reply
                from scripts.core.recurring import detect_and_handle_recurring_command
                from scripts.core.roadmap_feedback import detect_and_handle_feedback
                from scripts.core.triage import detect_and_handle_triage_reply

                chk = detect_and_handle_nightly_checkin_reply(
                    db,
                    content,
                    ref_message_id=ref_msg_id,
                    ref_content=ref_content,
                )
                if chk.get("matched"):
                    res = {"status": f"nightly_checkin_{chk.get('action')}", "reply": chk.get("reply")}
                else:
                    cap = detect_and_handle_capacity_override(db, content)
                    if cap.get("matched"):
                        res = {"status": f"capacity_{cap.get('action')}", "reply": cap.get("reply")}
                    else:
                        decl = detect_and_handle_daily_declaration(db, content)
                        if decl.get("matched"):
                            res = {"status": f"declaration_{decl.get('action')}", "reply": decl.get("reply")}
                        else:
                            tri = detect_and_handle_triage_reply(db, content)
                            if tri.get("matched"):
                                res = {"status": f"triage_{tri.get('status')}", "reply": tri.get("reply")}
                                registered_any = True
                            else:
                                rec = detect_and_handle_recurring_command(db, content)
                                if rec.get("matched"):
                                    res = {"status": f"recurring_{rec.get('action')}", "reply": rec.get("reply")}
                                    if rec.get("generated"):
                                        registered_any = True
                                else:
                                    fb = detect_and_handle_feedback(db, content)
                                    if fb.get("matched"):
                                        res = {"status": f"roadmap_{fb.get('action')}", "reply": fb.get("reply")}
                                        registered_any = True
                                    else:
                                        from scripts.core.daily_declaration import detect_and_handle_task_completion

                                        done_res = detect_and_handle_task_completion(db, content)
                                        if done_res.get("matched"):
                                            res = {"status": "task_completed", "reply": done_res.get("reply")}
                                            registered_any = True
                                        else:
                                            res = intake_memo(db, raw_text=content, source="Discord", source_ref=msg_id)

        if res.get("status") == "registered":
            registered_any = True

        if not args.dry_run and res.get("reply"):
            send_channel_reply(res["reply"], reply_to_message_id=msg_id)

        processed.append({"message_id": msg_id, "status": res.get("status"), "reply": res.get("reply")})
        _save_last_id(msg_id)

    if args.replan and registered_any:
        generate_study_plan(db, start_date=today_jst())

    print(json.dumps({"polled": len(messages), "processed": processed}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

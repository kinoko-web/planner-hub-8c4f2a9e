"""
Chronic procrastination (繰越3回以上) detection and 3-option interactive triage engine.

Options presented at 18:00 / 23:00:
  ① さらに小さく割る (break down into 2-min starter + 25-min micro-task)
  ② 締切を見直す     (revise deadline / priority realistically)
  ③ 思い切って捨てる (move safely to 保留, or explicit backup-first delete confirmation)
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .config import JST, now_jst, today_jst
from .db import PlannerDB
from .parser import build_default_reminders, compute_dedupe_hash, parse_due_expression


def find_chronic_postponed_tasks(
    db: PlannerDB,
    min_carryover: int = 3,
) -> list[dict[str, Any]]:
    """Detect active tasks carried over >= `min_carryover` times and ensure pending triage sessions."""
    active_tasks = db.list_tasks(statuses=["未着手", "進行中"])
    flagged: list[dict[str, Any]] = []

    with db.connect() as conn:
        for t in active_tasks:
            row = conn.execute(
                """
                SELECT
                    COALESCE(MAX(carryover_count), 0) AS max_carry,
                    SUM(CASE WHEN status IN ('翌日繰越', '一部残し') THEN 1 ELSE 0 END) AS carry_days
                FROM daily_plans
                WHERE task_id = ?
                """,
                (t["id"],),
            ).fetchone()
            carry_cnt = max(int(row["max_carry"] or 0), int(row["carry_days"] or 0)) if row else 0
            if carry_cnt < min_carryover:
                continue

            existing = db.get_active_triage_session(t["id"])
            status = existing["status"] if existing else "pending"
            session = db.upsert_triage_session(t["id"], carryover_count=carry_cnt, status=status)
            flagged.append(
                {
                    "session_id": session["id"],
                    "task_id": t["id"],
                    "title": t["title"],
                    "category": t["category"],
                    "due_at": t.get("due_at"),
                    "priority": t["priority"],
                    "remaining_pomodoros": t["remaining_pomodoros"],
                    "remaining_minutes": t["remaining_minutes"],
                    "carryover_count": carry_cnt,
                    "session_status": session["status"],
                }
            )

    flagged.sort(key=lambda x: (-x["carryover_count"], x["due_at"] or "9999"))
    return flagged


def apply_triage_option(
    db: PlannerDB,
    task_id: str,
    option: str,
    new_due_text: str | None = None,
    new_priority: str | None = None,
    confirm_delete: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply option 1 (split), 2 (reschedule), or 3 (drop/hold/delete) safely with backup."""
    from .planner import generate_study_plan

    base_now = (now or now_jst()).astimezone(JST)
    task = db.get_task(task_id)
    if not task:
        raise KeyError(f"Task not found: {task_id}")

    carry = max(3, db.get_task_carryover_count(task_id))

    # Option ①: Split into an ultra-low-friction 2-min -> 25-min micro-task
    if option in ("1", "①", "1_split", "split"):
        db.backup(reason="triage_split")
        micro_title = f"【最初の25分】{task['title']}（まず2分だけ着手）"
        micro_payload = {
            "dedupe_hash": compute_dedupe_hash(micro_title, task["category"], task.get("due_at")),
            "title": micro_title,
            "item_type": task["item_type"],
            "category": task["category"],
            "subcategory": task.get("subcategory"),
            "due_at": task.get("due_at"),
            "due_ambiguous": False,
            "estimated_pomodoros": 1,
            "completed_pomodoros": 0,
            "volume_note": "最初の2分でファイル/教材を開き、1ポモ(25分)だけ進める",
            "priority": "高",
            "status": "未着手",
            "study_method": "【2分着手ルール】完璧を目指さず、最初の2分で作業画面を開いて1行目・1問目だけ触る。25分経ったら区切ってOK。",
            "reminders": build_default_reminders(task.get("due_at"), task["item_type"], base_now),
            "source": "Antigravity",
            "raw_input": f"triage_split:{task_id}",
        }
        micro_task, _ = db.upsert_task(micro_payload)
        db.save_task_estimation_meta(micro_task["id"], 1, 1, 1.0, "triage_split")

        # Keep original task on hold until the micro-task breaks inertia (or shrink remaining by 1 pomo)
        rem_after = max(1, int(task["estimated_pomodoros"]) - 1)
        db.upsert_task(
            {
                "id": task_id,
                "estimated_pomodoros": rem_after,
                "status": "保留",
                "volume_note": (task.get("volume_note", "") + " / 小分割済み（まず最初の一歩から着手）").strip(" /"),
            }
        )
        db.upsert_triage_session(
            task_id,
            carryover_count=carry,
            status="applied",
            chosen_option="1_split",
            note=f"小タスク {micro_task['id']} へ分解",
        )
        generate_study_plan(db, start_date=today_jst(), create_backup=False)
        return {
            "status": "applied",
            "option": "1_split",
            "task": db.get_task(task_id),
            "micro_task": micro_task,
            "reply": (
                f"✂️ **① さらに小さく割りました！**\n"
                f"・新規ミニタスク: **{micro_task['title']}**（1ポモ＝25分 / `{micro_task['id']}`）\n"
                f"・元のタスク「{task['title']}」は一時 `保留` に退避し、計画を再計算しました。"
            ),
        }

    # Option ②: Revise deadline / priority realistically
    if option in ("2", "②", "2_reschedule", "reschedule"):
        if not new_due_text:
            db.upsert_triage_session(
                task_id,
                carryover_count=carry,
                status="awaiting_deadline",
                chosen_option="2_reschedule",
                note="新期限の返信待ち",
            )
            return {
                "status": "awaiting_deadline",
                "option": "2_reschedule",
                "task": task,
                "reply": (
                    f"📅 **②「{task['title']}」の新しい締切を教えてください**\n"
                    f"例：`1/10 23:59` や `来週金曜` のように返信すれば、期限と計画を自動で組み直します。"
                ),
            }

        due_info = parse_due_expression(new_due_text, base_now)
        if due_info["due_ambiguous"] or not due_info["due_at"]:
            db.upsert_triage_session(
                task_id,
                carryover_count=carry,
                status="awaiting_deadline",
                chosen_option="2_reschedule",
                note=f"曖昧期限再確認: {new_due_text}",
            )
            return {
                "status": "awaiting_deadline",
                "option": "2_reschedule",
                "task": task,
                "reply": (
                    f"❓ 新しい期限（`{new_due_text}`）が特定できませんでした。"
                    f"`1/10 23:59` のように具体的な日付で返信してください。"
                ),
            }

        db.backup(reason="triage_reschedule")
        new_due = due_info["due_at"]
        prio = new_priority or ("中" if task["priority"] == "高" else task["priority"])
        updated_task, _ = db.upsert_task(
            {
                "id": task_id,
                "due_at": new_due,
                "due_ambiguous": False,
                "priority": prio,
                "reminders": build_default_reminders(new_due, task["item_type"], base_now),
            }
        )
        # Reset carryover counter on future/active rows so task gets a clean slate
        with db.connect() as conn:
            conn.execute("UPDATE daily_plans SET carryover_count = 0 WHERE task_id = ?", (task_id,))
        db.upsert_triage_session(
            task_id,
            carryover_count=carry,
            status="applied",
            chosen_option="2_reschedule",
            note=f"新期限: {new_due}",
        )
        generate_study_plan(db, start_date=today_jst(), create_backup=False)
        return {
            "status": "applied",
            "option": "2_reschedule",
            "task": updated_task,
            "reply": (
                f"📅 **② 締切を見直して計画を再計算しました！**\n"
                f"・**{updated_task['title']}**: 新期限 `{new_due[:16].replace('T', ' ')}`｜優先度 `{updated_task['priority']}`"
            ),
        }

    # Option ③: Drop (default safely moves to 保留; explicit confirm_delete deletes locally AFTER backup)
    if option in ("3", "③", "3_drop", "drop"):
        if confirm_delete:
            del_res = db.delete_task_safely(task_id, reason="triage_delete_confirmed")
            generate_study_plan(db, start_date=today_jst(), create_backup=False)
            return {
                "status": "deleted",
                "option": "3_drop",
                "deleted_task": del_res["deleted_task"],
                "backup": del_res["backup"],
                "reply": (
                    f"🗑️ **③ バックアップ保存のうえローカルから削除しました**\n"
                    f"・削除対象: **{task['title']}**（`{task_id}`）\n"
                    f"・バックアップ先: `{del_res['backup']['db_backup']}`\n"
                    f"（※安全ルールにより、Notion上の既存ページは自動削除していません）"
                ),
            }

        db.backup(reason="triage_hold")
        updated_task, _ = db.upsert_task({"id": task_id, "status": "保留"})
        db.upsert_triage_session(
            task_id,
            carryover_count=carry,
            status="awaiting_delete_confirm",
            chosen_option="3_drop",
            note="安全のため保留へ移動済み（削除希望なら明示確認）",
        )
        generate_study_plan(db, start_date=today_jst(), create_backup=False)
        return {
            "status": "held",
            "option": "3_drop",
            "task": updated_task,
            "reply": (
                f"🧘 **③ 思い切って手放しました（安全のため `保留` へ移動）**\n"
                f"・対象: **{task['title']}**（今日の計画から除外し再計算済み）\n"
                f"・ローカルDBからも完全削除したい場合のみ `削除確定 {task_id}` と返信してください（削除前に自動バックアップを取ります）。"
            ),
        }

    raise ValueError(f"Unknown triage option: {option}")


def _match_pending_session(
    sessions: list[dict[str, Any]],
    text: str,
) -> dict[str, Any] | None:
    for s in sorted(sessions, key=lambda x: -len(x["task_title"])):
        if s["task_id"] in text or s["task_title"] in text:
            return s
        # Partial keyword match (first 4+ chars of title)
        short = s["task_title"][:6].strip()
        if len(short) >= 4 and short in text:
            return s
    if len(sessions) == 1:
        return sessions[0]
    return None


def detect_and_handle_triage_reply(
    db: PlannerDB,
    raw_text: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Detect and execute Discord/chat triage replies like 'タスク〇〇は①で' or '削除確定 task_xxx'."""
    text = raw_text.strip()
    if not text:
        return {"matched": False}

    # 1. Explicit delete confirmation: `削除確定 task_xxxxxxxxxx`
    m_del = re.match(r"^削除確定\s+(task_[a-f0-9]+)$", text)
    if m_del:
        tid = m_del.group(1)
        if db.get_task(tid):
            res = apply_triage_option(db, tid, option="3", confirm_delete=True, now=now)
            return {"matched": True, **res}

    active_sessions = db.list_triage_sessions(statuses=["pending", "awaiting_deadline", "awaiting_delete_confirm"])
    if not active_sessions:
        return {"matched": False}

    # 2. Follow-up deadline reply for an awaiting_deadline session
    awaiting_due = [s for s in active_sessions if s["status"] == "awaiting_deadline"]
    if len(awaiting_due) == 1:
        base_now = (now or now_jst()).astimezone(JST)
        due_check = parse_due_expression(text, base_now)
        if not due_check["due_ambiguous"] and due_check["due_at"] and len(text) <= 30:
            res = apply_triage_option(db, awaiting_due[0]["task_id"], option="2", new_due_text=text, now=now)
            return {"matched": True, **res}

    # 3. Choice reply: `〇〇は①で`, `〇〇 ② 1/10`, `①で`, `3番で`
    m_opt = re.search(r"(?:^|[\sはを、])([①②③123])(?:番)?(?:で|にする|お願い|にして)?(?:\s+(.*))?$", text)
    if not m_opt:
        return {"matched": False}

    # Guard against matching normal memos like "12/28 レポート 3" unless explicit triage cue or circled digit
    raw_opt = m_opt.group(1)
    extra = (m_opt.group(2) or "").strip()
    is_explicit_choice = raw_opt in ("①", "②", "③") or bool(re.search(r"(?:は|を)?[123](?:番)?(?:で|にする|にして)", text))
    if not is_explicit_choice:
        return {"matched": False}

    norm_opt = {"①": "1", "②": "2", "③": "3"}.get(raw_opt, raw_opt)
    matched_session = _match_pending_session(active_sessions, text)
    if not matched_session:
        names = " / ".join(f"`{s['task_title']}`" for s in active_sessions)
        return {
            "matched": True,
            "status": "clarify_task",
            "reply": f"❓ どの先延ばしタスクに対する仕分けですか？タスク名を添えて送ってください（対象：{names}）",
        }

    # Also allow date anywhere in text when option 2 is chosen
    new_due_text = extra or None
    if norm_opt == "2" and not new_due_text:
        m_d = re.search(r"(\d{1,2}[/月]\d{1,2}日?(?:\s*\d{1,2}:\d{2})?|来週[月火水木金土日]|今週[月火水木金土日]|明日|明後日|\d+日後)", text)
        if m_d:
            new_due_text = m_d.group(1)

    res = apply_triage_option(
        db,
        task_id=matched_session["task_id"],
        option=norm_opt,
        new_due_text=new_due_text,
        now=now,
    )
    return {"matched": True, **res}

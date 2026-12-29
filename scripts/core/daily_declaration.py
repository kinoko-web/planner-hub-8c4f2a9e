"""
Semi-automatic Daily Declaration (今日の宣言・手動ロック) parser & manager.

Allows the user to declare today's or tomorrow's own goals via natural Japanese on Discord/chat:
  - Standard (locked + up to 1-2 modest '余裕があれば' recommendations if capacity remains):
      "今日は音響レポートの構成まで終わらせる（45分）"
      "今日は音響信号処理をP.20までやる"
  - Exclusive ('これだけやる' -> NO extra recommendations added):
      "今日は音響レポートを60分だけやる"
      "今日はこれとこれだけやる：IDレポートと3研機材リスト"
      "明日は過去問1年分だけやる"
  - Update / modify existing declaration:
      "やっぱり今日はP.15までに変更"
      "今日の目標をIDレポート45分に変更"
  - Append to existing declaration:
      "今日の目標に3研連絡30分を追加"
  - Cancel / revert to automatic draft:
      "今日の宣言を取消" / "今日の宣言リセット" / "やっぱり自動にお任せ"

Locked items (`plan_origin = 'user_locked'`) are strictly protected from being replaced,
resized, or removed by automatic priority/carryover/capacity replanning.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .config import JST, load_schedule_rules, now_jst
from .db import PlannerDB, format_minutes_detail, format_minutes_ja
from .parser import parse_memo
from .roadmap_planner import format_unit_range, replan_remaining_days
from .study_advisor import recommend_study_method

FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９：（）", "0123456789:()")

# Past-tense progress reports belong to roadmap_feedback, NOT declarations
PROGRESS_PAST_PAT = re.compile(r"(?:終わった|完了した|完了|終了|やった|進んだ|済んだ|済|無理だった|わからん|分からない|解けない)\s*$")

CANCEL_PAT = re.compile(
    r"^(?:やっぱり)?(今日|本日|明日|あした|明後日|あさって)?(?:の)?"
    r"(?:宣言|目標|固定|予定固定)(?:を)?(?:取消|取り消し|キャンセル|解除|リセット|消して|やめる|やめて)$"
    r"|^(?:やっぱり)?(今日|本日|明日|あした|明後日|あさって)?(?:は)?(?:自動|お任せ|おまかせ)(?:に戻す|に戻して|にする|にして|でいい|で)$"
)

UPDATE_PAT = re.compile(
    r"^(?:やっぱり)?\s*(今日|本日|明日|あした|明後日|あさって)?(?:の)?(?:宣言|目標|予定)?(?:は|を)?\s*"
    r"(.+?)\s*(?:に|へ)?(?:変更|変える|変えて|修正|訂正|にする|にして)(?:したい|お願い)?$"
)

APPEND_PAT = re.compile(
    r"^(今日|本日|明日|あした|明後日|あさって)(?:の)?(?:宣言|目標)(?:に|へ)\s*(.+?)\s*(?:を)?(?:追加|足す|足して)$"
)

MULTI_EXCLUSIVE_PAT = re.compile(
    r"^(?:やっぱり)?\s*(今日|本日|明日|あした|明後日|あさって)(?:は|の目標は?)?\s*"
    r"(?:これとこれ|これら|次|以下)?(?:だけ|のみ)(?:やる|やります|にする|にして|でいい)?\s*[:：]\s*(.+)$"
)

SINGLE_DECLARATION_PAT = re.compile(
    r"^(?:やっぱり)?\s*(今日|本日|明日|あした|明後日|あさって)(?:は|の目標は?)?\s*(.+)$"
)

DECLARATION_INTENT_PAT = re.compile(
    r"(?:だけやる|のみやる|だけやります|だけにする|だけにして|だけ進める|だけ終わらせる"
    r"|まで終わらせる|までおわらせる|を終わらせる|をおわらせる"
    r"|までやる|をやる|やるよ|やります|やる$|進める$|取り組む$|仕上げる$)"
)

EXCLUSIVE_CUE_PAT = re.compile(
    r"(?:だけやる|のみやる|だけやります|だけにする|だけにして|だけ進める|だけ終わらせる|これとこれだけ|これだけ)"
)


def _resolve_date(day_word: str | None, base_now: datetime) -> date:
    today = base_now.date()
    if day_word in ("明後日", "あさって"):
        return today + timedelta(days=2)
    if day_word in ("明日", "あした"):
        return today + timedelta(days=1)
    if day_word in ("今日", "本日"):
        return today
    return (today + timedelta(days=1)) if base_now.hour >= 21 else today


def _round_15(minutes: float) -> int:
    return max(15, int(round(minutes / 15.0)) * 15)


def _extract_explicit_minutes(text: str) -> tuple[int | None, str]:
    """Extract explicit duration like `(45分)`, `60分`, `1.5時間`, `1時間半` and return (minutes, stripped_text)."""
    cleaned = text
    # Hours first
    m_h = re.search(r"[（(]?\s*(\d+(?:\.\d+)?)\s*(?:時間|h|hr)(?:\s*(半|\d{1,2}\s*分))?\s*[）)]?", cleaned, flags=re.IGNORECASE)
    if m_h:
        mins = float(m_h.group(1)) * 60.0
        tail = m_h.group(2) or ""
        if tail == "半":
            mins += 30.0
        elif tail:
            mins += float(re.sub(r"\D", "", tail))
        cleaned = (cleaned[: m_h.start()] + " " + cleaned[m_h.end() :]).strip()
        return _round_15(mins), cleaned

    m_m = re.search(r"[（(]?\s*(\d{1,3})\s*(?:分|min)\s*[）)]?", cleaned, flags=re.IGNORECASE)
    if m_m:
        start_pos = m_m.start()
        if start_pos == 0 or cleaned[start_pos - 1] != "時":
            mins = int(m_m.group(1))
            cleaned = (cleaned[: m_m.start()] + " " + cleaned[m_m.end() :]).strip()
            return _round_15(mins), cleaned

    return None, cleaned


def _extract_unit_target(text: str) -> tuple[str | None, int | None, str]:
    """Extract roadmap unit target like `P.20まで` / `問15まで` / `第3章まで`."""
    patterns = [
        (r"(?:P\.?|p\.?|ページ)\s*(\d{1,4})\s*まで", "page"),
        (r"(\d{1,4})\s*(?:ページ|頁)\s*まで", "page"),
        (r"問\s*(\d{1,4})\s*まで", "problem"),
        (r"第?\s*(\d{1,3})\s*章\s*まで", "chapter"),
    ]
    for pat, u_type in patterns:
        m = re.search(pat, text)
        if m:
            return u_type, int(m.group(1)), m.group(0)
    return None, None, ""


def _strip_declaration_verbs(text: str) -> str:
    s = text.strip()
    s = re.sub(
        r"(?:だけ|のみ)?(?:やる|やります|やるよ|やろう|終わらせる|おわらせる|進める|取り組む|仕上げる|にする|にして)\s*$",
        "",
        s,
    )
    s = re.sub(r"(?:だけ|のみ)\s*$", "", s)
    return s.strip(" ・、。:：()（）をにへ")


def _split_multi_items(body: str) -> list[str]:
    """Split 'AとB', 'A、B', 'A / B' into distinct declared items."""
    parts = re.split(r"[、,/\n]|(?<=[^\s])と(?=[^\s])", body)
    return [p.strip(" ・、。:：") for p in parts if p.strip(" ・、。:：")]


def _find_matching_task(db: PlannerDB, query_text: str) -> dict[str, Any] | None:
    """Match a declared item against existing active tasks (longest/strongest overlap)."""
    active = db.list_tasks(statuses=["未着手", "進行中"])
    if not active:
        return None
    q_norm = re.sub(r"[\s　]+", "", query_text).lower()
    best: tuple[int, dict[str, Any]] | None = None
    for t in active:
        t_norm = re.sub(r"[\s　]+", "", t["title"]).lower()
        score = 0
        if t_norm == q_norm:
            score = 100
        elif t_norm in q_norm or q_norm in t_norm:
            score = 60 + min(len(t_norm), len(q_norm))
        else:
            # Check meaningful Japanese / alphanumeric chunks (length >= 2)
            chunks = [c for c in re.findall(r"[a-z0-9]{2,}|[一-龥ァ-ヶー]{2,}", q_norm) if c not in ("構成", "まで", "だけ", "今日", "明日", "復習", "対策", "終わら")]
            hits = sum(len(c) for c in chunks if c in t_norm)
            if hits >= 2:
                score = hits * 5
        if score >= 10 and (best is None or score > best[0]):
            best = (score, t)
    return best[1] if best else None


def _find_matching_roadmap(db: PlannerDB, query_text: str) -> dict[str, Any] | None:
    roadmaps = db.list_roadmaps(statuses=["未着手", "進行中"])
    if not roadmaps:
        return None
    for rm in sorted(roadmaps, key=lambda r: -len(r["subject_name"])):
        if rm["subject_name"] in query_text:
            return rm
    if len(roadmaps) == 1:
        return roadmaps[0]
    return None


def _sync_roadmap_unit_target(
    db: PlannerDB,
    target_date: date,
    roadmap: dict[str, Any],
    target_end_unit: int,
) -> dict[str, Any] | None:
    """Adjust today's roadmap row end unit when user declares e.g. 'P.20までやる' / 'P.15までに変更'."""
    total_units = int(roadmap["total_units"])
    clamped_end = max(1, min(total_units, int(target_end_unit)))
    rows = db.list_roadmap_days(roadmap_id=roadmap["id"], plan_date=target_date)
    if not rows:
        return None
    row = rows[0]
    r_start = row.get("range_start")
    if r_start is None:
        r_start = max(1, int(roadmap.get("current_unit", 0)) + 1)
    if r_start > clamped_end:
        r_start = 1
    new_label = f"[本人指定] {format_unit_range(roadmap['unit_type'], r_start, clamped_end)}"
    unit_cnt = max(1, clamped_end - r_start + 1)
    est_min = max(15, min(180, _round_15(unit_cnt * 4)))
    updated = db.update_roadmap_day(
        roadmap["id"],
        target_date,
        {
            "range_start": r_start,
            "range_end": clamped_end,
            "range_label": new_label,
            "estimated_minutes": est_min,
            "note": f"本人指定で {format_unit_range(roadmap['unit_type'], r_start, clamped_end)} に固定",
        },
    )
    replan_remaining_days(
        db,
        roadmap_id=roadmap["id"],
        from_date=target_date + timedelta(days=1),
        create_backup=False,
        assumed_completed_unit=clamped_end,
    )
    return updated


def apply_daily_declaration(
    db: PlannerDB,
    target_date: date,
    items: list[dict[str, Any]],
    exclusive_only: bool = False,
    replace_existing: bool = True,
    raw_text: str = "",
    source: str = "Discord",
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Persist user-declared locked goals for `target_date` and recalculate the rest of the plan
    WITHOUT overwriting or replacing any `user_locked` items.
    """
    from .planner import generate_study_plan, refresh_availability_horizon

    base_now = (now or now_jst()).astimezone(JST)
    db.backup(reason=f"daily_declaration_{target_date.isoformat()}")

    existing_decl = db.get_daily_declaration(target_date)
    if not replace_existing and existing_decl:
        exclusive_only = bool(existing_decl["exclusive_only"]) or exclusive_only

    db.save_daily_declaration(
        plan_date=target_date,
        exclusive_only=exclusive_only,
        raw_text=raw_text or (existing_decl["raw_text"] if existing_decl else ""),
        source=source,
    )

    avails = refresh_availability_horizon(db, target_date, horizon_days=14)
    day_avail = avails[target_date]
    day_cap_min = int(day_avail["available_minutes"])

    existing_locked = [
        p for p in db.list_daily_plans(target_date, target_date) if p["plan_origin"] == "user_locked"
    ]
    start_order = 1 if replace_existing else (len(existing_locked) + 1)

    locked_payloads: list[dict[str, Any]] = []
    roadmap_updates: list[dict[str, Any]] = []
    created_tasks: list[dict[str, Any]] = []

    default_each = _round_15(min(60, max(30, day_cap_min / max(1, len(items)))))

    for idx, item in enumerate(items):
        raw_item = item["raw_item"].strip()
        goal_note = item.get("goal_note") or raw_item
        explicit_min: int | None = item.get("minutes")
        unit_type: str | None = item.get("unit_type")
        unit_end: int | None = item.get("unit_end")

        matched_task: dict[str, Any] | None = None
        if item.get("task_id"):
            matched_task = db.get_task(item["task_id"])
        if not matched_task:
            matched_task = _find_matching_task(db, raw_item)

        # If this is a pure unit-range modification (e.g. "P.15まで") with no task name, reuse prior locked task or roadmap task
        if not matched_task and unit_end is not None:
            rm_hit = _find_matching_roadmap(db, raw_item)
            if rm_hit and rm_hit.get("task_id"):
                matched_task = db.get_task(rm_hit["task_id"])
            elif existing_locked:
                matched_task = db.get_task(existing_locked[0]["task_id"])

        if matched_task:
            task = matched_task
            alloc_min = explicit_min or min(max(30, int(task["remaining_minutes"]) or int(task["estimated_minutes"])), default_each)
            alloc_min = _round_15(alloc_min)
        else:
            # Auto-register a lightweight task for today's declared goal so DB①/DB② & streaks stay consistent
            due_dt = datetime(target_date.year, target_date.month, target_date.day, 23, 59, tzinfo=JST)
            alloc_min = _round_15(explicit_min or default_each)
            parsed = parse_memo(
                raw_item,
                now=base_now,
                source=source,
                overrides={
                    "due_at": due_dt.isoformat(),
                    "due_ambiguous": False,
                    "estimated_minutes": alloc_min,
                    "title": item.get("clean_title") or raw_item,
                },
            )
            task, created = db.upsert_task(parsed)
            if created:
                db.save_task_estimation_meta(
                    task_id=task["id"],
                    raw_estimated_minutes=alloc_min,
                    calibrated_estimated_minutes=alloc_min,
                    calibration_factor=1.0,
                    calibration_basis="daily_declaration",
                )
                created_tasks.append(task)

        # Optional roadmap day sync when unit_end ("P.20まで" / "P.15まで") is specified
        if unit_end is not None:
            rm = _find_matching_roadmap(db, raw_item + " " + task["title"])
            if rm:
                upd_day = _sync_roadmap_unit_target(db, target_date, rm, unit_end)
                if upd_day:
                    roadmap_updates.append(
                        {
                            "roadmap_id": rm["id"],
                            "subject_name": rm["subject_name"],
                            "range_label": upd_day["range_label"],
                            "estimated_minutes": upd_day["estimated_minutes"],
                        }
                    )
                    if explicit_min is None:
                        alloc_min = _round_15(int(upd_day["estimated_minutes"]))

        advice = recommend_study_method(
            title=task["title"],
            category=task["category"],
            item_type=task["item_type"],
            subcategory=task.get("subcategory"),
            volume_note=task.get("volume_note", ""),
            raw_input=raw_item,
        )
        guide_text = f"[本人指定・固定] 目標: {goal_note}｜{advice['phases']['early']}（{format_minutes_ja(alloc_min)}）"
        locked_payloads.append(
            {
                "mission_key": f"{target_date.isoformat()}::{task['id']}",
                "plan_date": target_date.isoformat(),
                "task_id": task["id"],
                "allocated_minutes": alloc_min,
                "is_first_step": (start_order + idx) == 1,
                "study_guide": guide_text,
                "carryover_count": db.get_task_carryover_count(task["id"]),
                "adjustment_reason": "本人指定（固定）",
                "plan_origin": "user_locked",
                "user_goal_note": goal_note,
                "lock_order": start_order + idx,
            }
        )

    db.save_user_locked_plans(target_date, locked_payloads, replace_existing=replace_existing)

    # Re-run planner: strictly preserves user_locked rows and adds 0 (exclusive) or 1-2 optional candidates
    plan_res = generate_study_plan(db, start_date=target_date, create_backup=False)
    day_plans = plan_res["today_plans"]
    locked_rows = [p for p in day_plans if p["plan_origin"] == "user_locked"]
    optional_rows = [p for p in day_plans if p["plan_origin"] == "optional"]

    d_label = f"{target_date.month}/{target_date.day}"
    mode_tag = "（これだけ集中モード・他のおすすめなし）" if exclusive_only else "（固定・余り枠に控えめ候補のみ）"
    locked_lines = [
        f"- 🔒 **{p['task_title']}**（{format_minutes_detail(p['allocated_minutes'])}）"
        + (f"｜目標: {p['user_goal_note']}" if p.get("user_goal_note") and p["user_goal_note"] != p["task_title"] else "")
        for p in locked_rows
    ]
    opt_block = ""
    if optional_rows:
        opt_lines = [
            f"- 🌱 {p['task_title']}（{format_minutes_ja(p['allocated_minutes'])}）"
            for p in optional_rows
        ]
        opt_block = "\n\n**余裕があれば（余り時間のおすすめ候補）**\n" + "\n".join(opt_lines)
    rm_block = ""
    if roadmap_updates:
        rm_lines = [f"- 📖 **{u['subject_name']}**: {u['range_label']}（目安 {format_minutes_ja(u['estimated_minutes'])}）" for u in roadmap_updates]
        rm_block = "\n\n**テスト勉強ハブも連動更新**\n" + "\n".join(rm_lines)

    total_locked_min = sum(int(p["allocated_minutes"]) for p in locked_rows)
    reply = (
        f"📌 **{d_label} の『自分で決めたこと』を固定しました！** {mode_tag}\n"
        f"（自動再計算でも勝手に差し替えません｜本人指定合計: {format_minutes_detail(total_locked_min)}）\n\n"
        f"**今日自分で決めたこと（固定）**\n"
        + "\n".join(locked_lines)
        + opt_block
        + rm_block
        + "\n\n（※変更は「やっぱり今日はP.15までに変更」、取消は「今日の宣言を取消」でいつでもOK）"
    )

    return {
        "target_date": target_date.isoformat(),
        "exclusive_only": exclusive_only,
        "locked_plans": locked_rows,
        "optional_plans": optional_rows,
        "created_tasks": created_tasks,
        "roadmap_updates": roadmap_updates,
        "roadmap_ids": [u["roadmap_id"] for u in roadmap_updates],
        "reply": reply,
    }


def clear_declaration_and_replan(db: PlannerDB, target_date: date) -> dict[str, Any]:
    """Cancel user declaration for `target_date` and restore automatic draft planning."""
    from .planner import generate_study_plan

    db.backup(reason=f"declaration_clear_{target_date.isoformat()}")
    had_decl = db.clear_daily_declaration(target_date)
    plan_res = generate_study_plan(db, start_date=target_date, create_backup=False)
    d_label = f"{target_date.month}/{target_date.day}"
    missions = plan_res["today_plans"]
    m_lines = [
        f"- {'⭐ ' if m.get('is_first_step') else ''}**{m['task_title']}**（{format_minutes_ja(m['allocated_minutes'])}）"
        for m in missions
    ] or ["- 割当タスクなし"]

    reply = (
        f"🔄 **{d_label} の本人指定を解除し、自動のたたき台（おすすめ案）に戻しました！**\n\n"
        f"**自動たたき台**\n" + "\n".join(m_lines)
    )
    return {
        "cleared": had_decl,
        "target_date": target_date.isoformat(),
        "missions": missions,
        "roadmap_ids": [],
        "reply": reply,
    }


def _parse_item_fragment(fragment: str) -> dict[str, Any]:
    minutes, without_min = _extract_explicit_minutes(fragment)
    unit_type, unit_end, unit_phrase = _extract_unit_target(without_min)
    goal_note = _strip_declaration_verbs(without_min)
    clean_title = goal_note
    if unit_phrase:
        clean_title = goal_note.replace(unit_phrase, "").strip(" をにへ・、。") or goal_note
    # Extract core task subject before "の...まで" if verbose
    clean_title = re.sub(r"(?:まで|だけ|のみ)$", "", clean_title).strip(" をにへ") or goal_note
    return {
        "raw_item": goal_note or fragment.strip(),
        "clean_title": clean_title or fragment.strip(),
        "goal_note": goal_note or fragment.strip(),
        "minutes": minutes,
        "unit_type": unit_type,
        "unit_end": unit_end,
    }


def detect_and_handle_daily_declaration(
    db: PlannerDB,
    raw_text: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Detect natural-language Discord/chat daily declarations, modifications, additions, or cancellations.
    Returns `{"matched": False}` if the message should fall through to triage/recurring/roadmap/intake.
    """
    base_now = (now or now_jst()).astimezone(JST)
    text = raw_text.strip().translate(FULLWIDTH_TRANS)
    if not text or len(text) > 160:
        return {"matched": False}

    # Never hijack past-tense progress or weak-point reports
    if PROGRESS_PAST_PAT.search(text):
        return {"matched": False}

    # 1. Cancel / revert to automatic draft
    m_cancel = CANCEL_PAT.match(text)
    if m_cancel:
        day_word = m_cancel.group(1) or m_cancel.group(2)
        target_date = _resolve_date(day_word, base_now)
        res = clear_declaration_and_replan(db, target_date)
        return {"matched": True, "action": "cleared", **res}

    # 2. Append to existing declaration ("今日の目標に3研連絡30分を追加")
    m_append = APPEND_PAT.match(text)
    if m_append:
        target_date = _resolve_date(m_append.group(1), base_now)
        body = m_append.group(2).strip()
        parsed_items = [_parse_item_fragment(frag) for frag in _split_multi_items(body)]
        res = apply_daily_declaration(
            db,
            target_date=target_date,
            items=parsed_items,
            exclusive_only=False,
            replace_existing=False,
            raw_text=raw_text.strip(),
            source="Discord",
            now=base_now,
        )
        return {"matched": True, "action": "appended", **res}

    # 3. Modify / update existing declaration ("やっぱり今日はP.15までに変更", "今日の目標をIDレポート45分に変更")
    m_upd = UPDATE_PAT.match(text)
    if m_upd:
        day_word = m_upd.group(1)
        body = m_upd.group(2).strip()
        target_date = _resolve_date(day_word, base_now)
        existing_decl = db.get_daily_declaration(target_date)
        existing_locked = [
            p for p in db.list_daily_plans(target_date, target_date) if p["plan_origin"] == "user_locked"
        ]
        # Guard: only treat bare "〇〇に変更" without 今日/明日 as declaration update if a declaration/locked item exists
        if day_word or existing_decl or existing_locked:
            exclusive = bool(EXCLUSIVE_CUE_PAT.search(text)) or (bool(existing_decl["exclusive_only"]) if existing_decl else False)
            raw_frags = _split_multi_items(body) if ("：" in body or ":" in body or "と" in body and len(body) > 10 and "と" not in body[:2]) else [body]
            parsed_items = [_parse_item_fragment(f) for f in raw_frags]
            # If user said "やっぱり今日はP.15までに変更" (only a unit/minute update, no task name), preserve existing locked task_id!
            if len(parsed_items) == 1 and existing_locked:
                it = parsed_items[0]
                has_explicit_task = _find_matching_task(db, it["raw_item"]) is not None
                if not has_explicit_task and (it["unit_end"] is not None or it["minutes"] is not None):
                    only_unit_or_min = re.sub(r"(?:P\.?|p\.?|ページ|問|第|章|\d+|分|時間|まで|だけ|のみ|半|\s)", "", it["raw_item"])
                    if len(only_unit_or_min) <= 1:
                        it["task_id"] = existing_locked[0]["task_id"]
                        if it["minutes"] is None and it["unit_end"] is None:
                            it["minutes"] = int(existing_locked[0]["allocated_minutes"])
            res = apply_daily_declaration(
                db,
                target_date=target_date,
                items=parsed_items,
                exclusive_only=exclusive,
                replace_existing=True,
                raw_text=raw_text.strip(),
                source="Discord",
                now=base_now,
            )
            return {"matched": True, "action": "updated", **res}

    # 4. Multi-item exclusive declaration ("今日はこれとこれだけやる：AとB")
    m_multi = MULTI_EXCLUSIVE_PAT.match(text)
    if m_multi:
        target_date = _resolve_date(m_multi.group(1), base_now)
        body = m_multi.group(2).strip()
        frags = _split_multi_items(body)
        if not frags:
            return {"matched": False}
        parsed_items = [_parse_item_fragment(f) for f in frags]
        res = apply_daily_declaration(
            db,
            target_date=target_date,
            items=parsed_items,
            exclusive_only=True,
            replace_existing=True,
            raw_text=raw_text.strip(),
            source="Discord",
            now=base_now,
        )
        return {"matched": True, "action": "declared", **res}

    # 5. Single/natural declaration ("今日は音響レポートの構成まで終わらせる（45分）", "明日は過去問1年分だけやる")
    m_single = SINGLE_DECLARATION_PAT.match(text)
    if m_single and DECLARATION_INTENT_PAT.search(text):
        target_date = _resolve_date(m_single.group(1), base_now)
        body = m_single.group(2).strip()
        exclusive = bool(EXCLUSIVE_CUE_PAT.search(text))
        # Handle "AとBだけやる" inline too
        stripped_body = _strip_declaration_verbs(body)
        if exclusive and re.search(r"、|/", stripped_body):
            frags = _split_multi_items(stripped_body)
        else:
            frags = [body]
        parsed_items = [_parse_item_fragment(f) for f in frags]
        res = apply_daily_declaration(
            db,
            target_date=target_date,
            items=parsed_items,
            exclusive_only=exclusive,
            replace_existing=True,
            raw_text=raw_text.strip(),
            source="Discord",
            now=base_now,
        )
        return {"matched": True, "action": "declared", **res}

    return {"matched": False}


TASK_DONE_PAT = re.compile(
    r"^(.+?)(?:が|を|は)?\s*(?:終わった|おわった|終わったよ|完了|完了した|できた|片付いた|済んだ)[！!。〜~]*$"
)


def detect_and_handle_task_completion(
    db: PlannerDB,
    raw_text: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Detect casual Discord completion reports like '音響レポート終わった' or '3研機材リスト完了'
    (only matches existing active tasks; runs after roadmap_feedback so page progress isn't hijacked).
    """
    base_now = (now or now_jst()).astimezone(JST)
    text = raw_text.strip().translate(FULLWIDTH_TRANS)
    if not text or len(text) > 80:
        return {"matched": False}
    m = TASK_DONE_PAT.match(text)
    if not m:
        return {"matched": False}
    body = m.group(1).strip(" ・、。")
    if not body or re.search(r"(?:P\.?\d+|問\d+|第\d+章)", body):
        return {"matched": False}

    # Optional explicit actual minutes like "音響レポート 45分で終わった"
    actual_min, cleaned_body = _extract_explicit_minutes(body)
    cleaned_body = re.sub(r"で$", "", cleaned_body).strip()
    matched = _find_matching_task(db, cleaned_body)
    if not matched:
        return {"matched": False}

    db.backup(reason=f"discord_complete_{matched['id']}")
    updated = db.mark_task_completed_from_notion(
        matched["id"],
        notion_archived=False,
        completed_minutes=actual_min,
        completed_date=base_now.date(),
    )
    from .streak import compute_streak, record_daily_achievement

    record_daily_achievement(db, base_now.date())
    streak = compute_streak(db, base_now.date())
    return {
        "matched": True,
        "action": "completed",
        "task": updated,
        "reply": (
            f"🎉 **「{updated['title']}」を完了にしました！**（実績 {format_minutes_detail(updated['completed_minutes'])}）\n"
            f"{streak['one_line']}"
        ),
    }

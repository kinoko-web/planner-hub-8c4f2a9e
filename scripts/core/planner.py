"""Deterministic availability calculator, backward study planner (minute-based & semi-auto lock aware), and carryover engine."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

from .config import JST, load_schedule_rules, parse_iso_jst
from .db import PlannerDB, format_minutes_ja
from .study_advisor import build_daily_study_guide

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PRIORITY_WEIGHT = {"高": 3.0, "中": 2.0, "低": 1.0}
MAX_OPTIONAL_SUGGESTIONS = 2
MAX_OPTIONAL_ITEM_MINUTES = 45


def compute_availability_for_date(
    target_date: date,
    events: list[dict[str, Any]],
    rules: dict[str, Any] | None = None,
    window_start_override: datetime | None = None,
    window_end_override: datetime | None = None,
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate flexible 5-tier daily capacity in minutes (30/90/150/210/240m + smart all-day + override)."""
    from .capacity import estimate_daily_capacity

    return estimate_daily_capacity(
        target_date=target_date,
        events=events,
        rules=rules,
        override=override,
        window_start_override=window_start_override,
        window_end_override=window_end_override,
    )


def refresh_availability_horizon(
    db: PlannerDB,
    start_date: date,
    horizon_days: int = 14,
) -> dict[date, dict[str, Any]]:
    """Compute and cache 5-tier daily availability for [start_date, start_date + horizon_days - 1]."""
    rules = load_schedule_rules()
    end_date = start_date + timedelta(days=horizon_days - 1)
    events = db.list_calendar_events(start_date, end_date)
    result: dict[date, dict[str, Any]] = {}
    for offset in range(horizon_days):
        d = start_date + timedelta(days=offset)
        ov = db.get_capacity_override(d)
        avail = compute_availability_for_date(d, events, rules, override=ov)
        db.save_daily_availability(avail)
        result[d] = avail
    return result


def _round_up_unit(minutes: int, unit: int) -> int:
    if minutes <= 0:
        return 0
    return int(math.ceil(minutes / float(unit))) * unit


def _score_task_for_day(
    task: dict[str, Any],
    remaining_minutes: int,
    day: date,
    carryover_count: int,
    horizon_days: int,
) -> tuple[float, int | None]:
    """Deterministic backward-scheduling urgency & pace score (minute-based)."""
    due_dt = parse_iso_jst(task.get("due_at"))
    if due_dt is not None:
        due_date = due_dt.date()
        delta_days = (due_date - day).days
        remaining_days = max(1, delta_days + 1)
        if delta_days < 0:
            urgency = 160.0
        elif delta_days == 0:
            urgency = 115.0
        elif delta_days == 1:
            urgency = 55.0
        elif delta_days <= 3:
            urgency = 28.0
        elif delta_days <= 7:
            urgency = 14.0
        else:
            urgency = 4.0
    else:
        remaining_days = None
        urgency = 2.0

    denom = remaining_days if remaining_days is not None else horizon_days
    required_pace_hours = (remaining_minutes / 60.0) / max(1, denom)
    p_weight = PRIORITY_WEIGHT.get(task.get("priority", "中"), 2.0)
    study_bonus = 2.0 if task.get("item_type") == "勉強テーマ" else 0.0
    carry_bonus = carryover_count * 4.5

    score = urgency + (required_pace_hours * 36.0) + (p_weight * 6.0) + study_bonus + carry_bonus
    return round(score, 2), remaining_days


def generate_study_plan(
    db: PlannerDB,
    start_date: date,
    horizon_days: int | None = None,
    create_backup: bool = True,
) -> dict[str, Any]:
    """
    Backward-schedule all active tasks across the planning horizon in minutes (15-min increments).

    Semi-auto declaration lock rules:
      - Days with `user_locked` missions strictly preserve them without overriding or resizing.
      - If `daily_declarations.exclusive_only == True` ('これだけやる'), NO extra tasks are added.
      - If `exclusive_only == False`, at most 1-2 modest '余裕があれば' (`optional`) items are
        suggested in remaining spare capacity (<= 45 min each, never crowding the user).
      - Days without declarations run full automatic draft (`auto`) scheduling as usual.
    """
    rules = load_schedule_rules()
    horizon = horizon_days or int(rules.get("planning_horizon_days", 14))
    unit = int(rules.get("allocation_unit_minutes", 15))
    min_chunk = int(rules.get("min_task_chunk_minutes", 15))
    max_per_task_day = int(rules.get("max_task_minutes_per_day", 120))

    if create_backup:
        db.backup(reason="plan_generate")

    avails = refresh_availability_horizon(db, start_date, horizon)
    active_tasks = [
        t
        for t in db.list_tasks(statuses=["未着手", "進行中"])
        if int(t["remaining_minutes"]) > 0
    ]

    remaining_map = {t["id"]: int(t["remaining_minutes"]) for t in active_tasks}
    carryover_map = {t["id"]: db.get_task_carryover_count(t["id"]) for t in active_tasks}
    task_by_id = {t["id"]: t for t in active_tasks}

    generated_plans: list[dict[str, Any]] = []
    overload_warnings: list[dict[str, Any]] = []

    from .roadmap_planner import build_today_roadmap_overlays

    for offset in range(horizon):
        day = start_date + timedelta(days=offset)
        day_cap = int(avails[day]["available_minutes"])
        decl = db.get_daily_declaration(day)
        existing_day_plans = db.list_daily_plans(day, day)
        locked_rows = [p for p in existing_day_plans if p["plan_origin"] == "user_locked"]

        # Preserve user-locked items verbatim and subtract their allocated time
        locked_task_ids: set[str] = set()
        locked_total_min = 0
        for lp in locked_rows:
            tid = lp["task_id"]
            alloc_min = int(lp["allocated_minutes"])
            locked_task_ids.add(tid)
            locked_total_min += alloc_min
            if tid in remaining_map:
                remaining_map[tid] = max(0, remaining_map[tid] - alloc_min)
            generated_plans.append(
                {
                    "mission_key": lp["mission_key"],
                    "plan_date": day.isoformat(),
                    "task_id": tid,
                    "allocated_minutes": alloc_min,
                    "allocated_pomodoros": max(1, (alloc_min + 24) // 25),
                    "is_first_step": bool(lp.get("is_first_step")),
                    "study_guide": lp.get("study_guide", ""),
                    "carryover_count": int(lp.get("carryover_count", 0)),
                    "adjustment_reason": lp.get("adjustment_reason", "本人指定（固定）"),
                    "plan_origin": "user_locked",
                    "user_goal_note": lp.get("user_goal_note", ""),
                    "lock_order": int(lp.get("lock_order", 1)),
                }
            )

        # Exclusive declaration ("これだけやる") -> add ZERO extra items!
        if locked_rows and decl and decl.get("exclusive_only"):
            continue

        left_cap = max(0, day_cap - locked_total_min) if locked_rows else day_cap
        if left_cap < min_chunk:
            continue

        # Score eligible non-locked tasks with remaining minutes
        scored: list[tuple[float, int | None, dict[str, Any]]] = []
        for t in active_tasks:
            if t["id"] in locked_task_ids:
                continue
            rem = remaining_map[t["id"]]
            if rem <= 0:
                continue
            score, rem_days = _score_task_for_day(t, rem, day, carryover_map[t["id"]], horizon)
            scored.append((score, rem_days, t))

        if not scored:
            continue

        scored.sort(key=lambda item: (-item[0], item[1] if item[1] is not None else 999, item[2]["title"]))

        day_allocs: dict[str, int] = {}
        day_rem_days: dict[str, int | None] = {}

        if locked_rows:
            # Semi-auto modest mode: suggest at most 1-2 light '余裕があれば' items (<= 45 min each)
            for score, rem_days, t in scored:
                if len(day_allocs) >= MAX_OPTIONAL_SUGGESTIONS or left_cap < min_chunk:
                    break
                tid = t["id"]
                rem = remaining_map[tid]
                if rem <= 0:
                    continue
                cap_limit = min(left_cap, MAX_OPTIONAL_ITEM_MINUTES)
                alloc = min(rem, cap_limit)
                if alloc > unit:
                    alloc = (alloc // unit) * unit
                if alloc >= min_chunk:
                    day_allocs[tid] = alloc
                    day_rem_days[tid] = rem_days
                    remaining_map[tid] -= alloc
                    left_cap -= alloc
        else:
            # Standard automatic draft ('auto'): Pass 1 required pace + Pass 2 front-load
            for score, rem_days, t in scored:
                if left_cap < min_chunk:
                    break
                tid = t["id"]
                rem = remaining_map[tid]
                if rem <= 0:
                    continue
                if rem_days is not None:
                    raw_ideal = int(math.ceil(rem / float(max(1, rem_days))))
                    ideal = max(min_chunk, _round_up_unit(raw_ideal, unit))
                else:
                    ideal = max(min_chunk, 30)
                cap_limit = min(left_cap, max_per_task_day)
                if rem <= cap_limit:
                    alloc = min(rem, cap_limit)
                else:
                    alloc = min(cap_limit, ideal)
                    if alloc > unit:
                        alloc = (alloc // unit) * unit
                if alloc > 0:
                    day_allocs[tid] = alloc
                    day_rem_days[tid] = rem_days
                    remaining_map[tid] -= alloc
                    left_cap -= alloc

            if left_cap >= min_chunk:
                for score, rem_days, t in scored:
                    if left_cap < min_chunk:
                        break
                    tid = t["id"]
                    rem = remaining_map[tid]
                    already = day_allocs.get(tid, 0)
                    room = max(0, max_per_task_day - already)
                    if rem > 0 and room >= min_chunk:
                        extra = min(rem, left_cap, room)
                        if extra < rem and extra >= unit:
                            extra = (extra // unit) * unit
                        if extra > 0:
                            day_allocs[tid] = already + extra
                            day_rem_days[tid] = rem_days
                            remaining_map[tid] -= extra
                            left_cap -= extra

        first_step_tid: str | None = None
        if not locked_rows:
            for _, _, t in scored:
                if t["id"] in day_allocs:
                    first_step_tid = t["id"]
                    break

        day_overlays = build_today_roadmap_overlays(db, day)
        overlay_by_task = {ov["task_id"]: ov for ov in day_overlays if ov.get("task_id")}
        item_origin = "optional" if locked_rows else "auto"

        for tid, alloc_min in day_allocs.items():
            t = task_by_id[tid]
            guide = build_daily_study_guide(t, alloc_min, day_rem_days.get(tid))
            matched_ov = overlay_by_task.get(tid)
            if not matched_ov:
                for ov in day_overlays:
                    if ov["subject_name"] in t["title"]:
                        matched_ov = ov
                        break
            if matched_ov:
                guide = f"{matched_ov['daily_guide_line']} ／ 省エネ案: {matched_ov['low_energy_menu']}"
            if item_origin == "optional":
                guide = f"[余裕があれば] {guide}"
            generated_plans.append(
                {
                    "mission_key": f"{day.isoformat()}::{tid}",
                    "plan_date": day.isoformat(),
                    "task_id": tid,
                    "allocated_minutes": alloc_min,
                    "allocated_pomodoros": max(1, (alloc_min + 24) // 25),
                    "is_first_step": (tid == first_step_tid),
                    "study_guide": guide,
                    "carryover_count": carryover_map[tid],
                    "adjustment_reason": (
                        "余裕があれば候補" if item_origin == "optional" else ("繰越再配分" if carryover_map[tid] > 0 else "")
                    ),
                    "plan_origin": item_origin,
                    "user_goal_note": "",
                    "lock_order": 0,
                }
            )

    # Check if any task still has unallocated work past its deadline within horizon
    for t in active_tasks:
        due_dt = parse_iso_jst(t.get("due_at"))
        if not due_dt:
            continue
        due_date = due_dt.date()
        alloc_by_due = sum(
            p["allocated_minutes"]
            for p in generated_plans
            if p["task_id"] == t["id"] and date.fromisoformat(p["plan_date"]) <= due_date
        )
        shortage_min = int(t["remaining_minutes"]) - alloc_by_due
        if shortage_min > 0:
            overload_warnings.append(
                {
                    "task_id": t["id"],
                    "title": t["title"],
                    "due_at": t["due_at"],
                    "shortage_minutes": shortage_min,
                    "message": (
                        f"「{t['title']}」は締切({due_date.isoformat()})までに空き時間が"
                        f"約{format_minutes_ja(shortage_min)}不足する見込みです。"
                        f"作業範囲の優先順位付けか余力モードの見直しを検討してください。"
                    ),
                }
            )

    end_date = start_date + timedelta(days=horizon - 1)
    saved = db.save_daily_plans_for_horizon(start_date, end_date, generated_plans)
    db.export_dashboard_snapshot()
    return {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "plans_count": len(saved),
        "today_plans": [p for p in saved if p["plan_date"] == start_date.isoformat()],
        "today_availability": avails[start_date],
        "today_declaration": db.get_daily_declaration(start_date),
        "overload_warnings": overload_warnings,
    }


def collect_deadline_reminders(
    db: PlannerDB,
    target_date: date,
    alert_days: int | None = None,
) -> list[dict[str, Any]]:
    """
    Collect active tasks needing a deadline heads-up on `target_date`:
      - Overdue, due today, due within `alert_days` (default 4 days from config)
      - OR having a scheduled reminder falling on `target_date` (e.g. 7 days before a test)
    """
    from .config import load_categories_config

    cfg = load_categories_config()
    window_days = int(alert_days if alert_days is not None else cfg.get("reminder_alert_days_before", 4))
    all_active = db.list_tasks(statuses=["未着手", "進行中"])
    target_iso = target_date.isoformat()

    items: list[dict[str, Any]] = []
    for t in all_active:
        if int(t["remaining_minutes"]) <= 0:
            continue
        due_dt = parse_iso_jst(t.get("due_at"))
        if not due_dt:
            continue
        days_left = (due_dt.date() - target_date).days
        matched_rem_label = ""
        for rem in t.get("reminders") or []:
            if str(rem.get("remind_at", ""))[:10] == target_iso:
                matched_rem_label = rem.get("label", "")
                break

        if days_left <= window_days or matched_rem_label:
            if days_left < 0:
                risk = "期限超過"
                severity = "critical"
            elif days_left == 0:
                risk = "本日締切"
                severity = "critical"
            elif days_left == 1:
                risk = "明日締切"
                severity = "urgent"
            elif days_left == 2:
                risk = "あと2日"
                severity = "warning"
            elif matched_rem_label:
                risk = f"あと{days_left}日・{matched_rem_label}"
                severity = "heads_up"
            else:
                risk = f"あと{days_left}日（事前リマインド）"
                severity = "heads_up"

            items.append(
                {
                    "task_id": t["id"],
                    "title": t["title"],
                    "category": t["category"],
                    "item_type": t["item_type"],
                    "due_at": t["due_at"],
                    "days_left": days_left,
                    "risk_label": risk,
                    "severity": severity,
                    "remaining_minutes": int(t["remaining_minutes"]),
                }
            )

    items.sort(key=lambda x: (x["days_left"], -x["remaining_minutes"], x["title"]))
    return items


def refresh_all_active_reminders(db: PlannerDB, now: datetime | None = None) -> int:
    """Recalculate reminders for all active tasks using current config/categories.json rules."""
    from .config import now_jst
    from .parser import build_default_reminders

    base_now = (now or now_jst()).astimezone(JST)
    active = db.list_tasks(statuses=["未着手", "進行中"])
    updated = 0
    for t in active:
        if not t.get("due_at"):
            continue
        new_rems = build_default_reminders(t["due_at"], t["item_type"], base_now)
        db.upsert_task({"id": t["id"], "reminders": new_rems})
        updated += 1
    if updated:
        db.export_dashboard_snapshot()
    return updated


def build_evening_check(
    db: PlannerDB,
    target_date: date,
    check_hour: int = 18,
) -> dict[str, Any]:
    """Build 18:00 progress summary, risky/advance-reminder deadlines, and defer proposal (in minutes)."""
    rules = load_schedule_rules()
    cutoff_hour = int(rules.get("evening_cutoff_hour", 22))
    events = db.list_calendar_events(target_date, target_date)

    evening_start = datetime(target_date.year, target_date.month, target_date.day, check_hour, 0, tzinfo=JST)
    evening_end = datetime(target_date.year, target_date.month, target_date.day, cutoff_hour, 0, tzinfo=JST)
    evening_avail = compute_availability_for_date(
        target_date,
        events,
        rules,
        window_start_override=evening_start,
        window_end_override=evening_end,
        override=db.get_capacity_override(target_date),
    )
    evening_cap_min = int(evening_avail["available_minutes"])

    today_plans = db.list_daily_plans(target_date, target_date)
    locked_plans = [p for p in today_plans if p["plan_origin"] == "user_locked"]
    other_plans = [p for p in today_plans if p["plan_origin"] != "user_locked"]
    decl = db.get_daily_declaration(target_date)

    # Progress focuses on user-declared goals + active draft (optional items excluded from 'unfinished' pressure)
    tracked_plans = [p for p in today_plans if p["plan_origin"] != "optional"]
    if not tracked_plans:
        tracked_plans = today_plans

    total_alloc_min = sum(int(p["allocated_minutes"]) for p in tracked_plans)
    total_done_min = sum(int(p["completed_minutes"]) for p in today_plans)
    remaining_plans = [p for p in tracked_plans if int(p["remaining_minutes"]) > 0 and p["status"] != "完了"]
    total_rem_min = sum(int(p["remaining_minutes"]) for p in remaining_plans)

    urgent_tasks = collect_deadline_reminders(db, target_date)

    keep_tonight: list[dict[str, Any]] = []
    defer_to_tomorrow: list[dict[str, Any]] = []

    if total_rem_min > evening_cap_min:
        def _urgency_key(p: dict[str, Any]) -> tuple[int, int, float]:
            # User-declared locked items always stay prioritized over auto draft items
            origin_rank = 0 if p["plan_origin"] == "user_locked" else 1
            due_dt = parse_iso_jst(p.get("due_at"))
            d_left = (due_dt.date() - target_date).days if due_dt else 999
            return (origin_rank, d_left, -PRIORITY_WEIGHT.get(p.get("priority", "中"), 2.0))

        cap_left = evening_cap_min
        for p in sorted(remaining_plans, key=_urgency_key):
            rem = int(p["remaining_minutes"])
            take = min(rem, cap_left)
            defer = rem - take
            if take > 0:
                keep_tonight.append(
                    {
                        "task_id": p["task_id"],
                        "title": p["task_title"],
                        "minutes": take,
                        "plan_origin": p["plan_origin"],
                    }
                )
                cap_left -= take
            if defer > 0:
                defer_to_tomorrow.append(
                    {
                        "task_id": p["task_id"],
                        "title": p["task_title"],
                        "minutes": defer,
                        "plan_origin": p["plan_origin"],
                        "reason": "今夜の空き時間上限を超えるため翌日へ無理なく再配分",
                    }
                )
    else:
        for p in remaining_plans:
            keep_tonight.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "minutes": int(p["remaining_minutes"]),
                    "plan_origin": p["plan_origin"],
                }
            )

    from .triage import find_chronic_postponed_tasks

    triage_tasks = find_chronic_postponed_tasks(db)

    return {
        "target_date": target_date.isoformat(),
        "declaration": decl,
        "locked_plans": locked_plans,
        "other_plans": other_plans,
        "urgent_tasks": urgent_tasks,
        "triage_tasks": triage_tasks,
        "progress": {
            "allocated_minutes": total_alloc_min,
            "completed_minutes": total_done_min,
            "remaining_tasks_count": len(remaining_plans),
            "remaining_minutes": total_rem_min,
            "evening_capacity_minutes": evening_cap_min,
        },
        "needs_adjustment": len(defer_to_tomorrow) > 0,
        "keep_tonight": keep_tonight,
        "defer_to_tomorrow": defer_to_tomorrow,
    }


def run_night_rollover(db: PlannerDB, target_date: date) -> dict[str, Any]:
    """
    23:00 wrap-up (minute-based & declaration-aware):
    1) Backup DB
    2) Summarize today's declared goals + achievements & record streak (+ Sunday weekly summary)
    3) Mark unfinished non-optional plans as 一部残し / 翌日繰越 and auto-replan from tomorrow
    4) Detect chronic postponed tasks (>=3 carryovers)
    5) Return tomorrow's schedule + declared/draft study missions
    """
    from .streak import build_weekly_summary, compute_streak, record_daily_achievement
    from .triage import find_chronic_postponed_tasks

    db.backup(reason="night_rollover")
    today_plans = db.list_daily_plans(target_date, target_date)
    today_decl = db.get_daily_declaration(target_date)

    locked_review: list[dict[str, Any]] = []
    achievements: list[dict[str, Any]] = []
    carried_over: list[dict[str, Any]] = []

    for p in today_plans:
        done_min = int(p["completed_minutes"])
        alloc_min = int(p["allocated_minutes"])
        rem_min = max(0, alloc_min - done_min)
        origin = p["plan_origin"]

        if origin == "user_locked":
            locked_review.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "user_goal_note": p.get("user_goal_note", ""),
                    "allocated_minutes": alloc_min,
                    "completed_minutes": done_min,
                    "remaining_minutes": rem_min,
                    "fully_completed": rem_min == 0 or p["status"] == "完了",
                }
            )

        if done_min > 0:
            achievements.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "completed_minutes": done_min,
                    "fully_completed": rem_min == 0,
                    "plan_origin": origin,
                }
            )

        # Do not penalize untouched 'optional' (余裕があれば) suggestions as carryovers!
        if origin != "optional" and rem_min > 0 and p["status"] != "完了":
            new_status = "一部残し" if done_min > 0 else "翌日繰越"
            db.update_daily_plan_progress(
                plan_date=target_date,
                task_id=p["task_id"],
                completed_minutes=done_min,
                status=new_status,
                increment_carryover=True,
                adjustment_reason=f"{target_date.isoformat()} 未消化 {format_minutes_ja(rem_min)}を翌日以降へ自動再配分",
            )
            carried_over.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "remaining_minutes": rem_min,
                    "status": new_status,
                    "plan_origin": origin,
                }
            )

    record_daily_achievement(db, target_date)
    streak_info = compute_streak(db, target_date)
    weekly_summary = build_weekly_summary(db, target_date) if target_date.weekday() == 6 else None
    triage_tasks = find_chronic_postponed_tasks(db)

    tomorrow = target_date + timedelta(days=1)
    replan = generate_study_plan(db, start_date=tomorrow, create_backup=False)
    tomorrow_events = db.list_calendar_events(tomorrow, tomorrow)

    return {
        "target_date": target_date.isoformat(),
        "tomorrow_date": tomorrow.isoformat(),
        "today_declaration": today_decl,
        "locked_review": locked_review,
        "achievements": achievements,
        "total_completed_minutes": sum(a["completed_minutes"] for a in achievements),
        "carried_over": carried_over,
        "streak": streak_info,
        "weekly_summary": weekly_summary,
        "triage_tasks": triage_tasks,
        "tomorrow_events": tomorrow_events,
        "tomorrow_declaration": db.get_daily_declaration(tomorrow),
        "tomorrow_availability": replan["today_availability"],
        "tomorrow_missions": replan["today_plans"],
        "overload_warnings": replan["overload_warnings"],
    }

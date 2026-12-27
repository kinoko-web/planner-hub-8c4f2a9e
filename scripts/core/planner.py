"""Deterministic availability calculator, backward study planner, and carryover engine."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from .config import JST, load_schedule_rules, parse_iso_jst
from .db import PlannerDB
from .study_advisor import build_daily_study_guide

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PRIORITY_WEIGHT = {"高": 3.0, "中": 2.0, "低": 1.0}


def _parse_hhmm(target_date: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime(target_date.year, target_date.month, target_date.day, h, m, tzinfo=JST)


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda x: x[0])
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _clip_interval(
    start: datetime, end: datetime, win_start: datetime, win_end: datetime
) -> tuple[datetime, datetime] | None:
    s = max(start, win_start)
    e = min(end, win_end)
    return (s, e) if e > s else None


def compute_availability_for_date(
    target_date: date,
    events: list[dict[str, Any]],
    rules: dict[str, Any] | None = None,
    window_start_override: datetime | None = None,
    window_end_override: datetime | None = None,
) -> dict[str, Any]:
    """Calculate free study slots and available pomodoros for a given date (Asia/Tokyo)."""
    rules = rules or load_schedule_rules()
    is_weekend = target_date.weekday() >= 5
    win_cfg = rules["active_windows"]["weekend" if is_weekend else "weekday"]
    win_start = window_start_override or _parse_hhmm(target_date, win_cfg["start"])
    win_end = window_end_override or _parse_hhmm(target_date, win_cfg["end"])

    if win_end <= win_start:
        return {
            "plan_date": target_date.isoformat(),
            "busy_minutes": 0,
            "fixed_blocked_minutes": 0,
            "available_minutes": 0,
            "available_pomodoros": 0,
            "free_slots": [],
            "busy_summary": [],
        }

    buffer_td = timedelta(minutes=int(rules.get("event_buffer_minutes", 15)))
    day_key = DAY_KEYS[target_date.weekday()]

    event_blocks: list[tuple[datetime, datetime]] = []
    busy_summary: list[dict[str, Any]] = []

    for ev in events:
        s = parse_iso_jst(ev["start_at"])
        e = parse_iso_jst(ev["end_at"])
        if not s or not e:
            continue
        if ev.get("all_day"):
            if s.date() <= target_date <= (e - timedelta(seconds=1)).date():
                busy_summary.append(
                    {
                        "summary": ev["summary"],
                        "time_range": "終日",
                        "calendar_name": ev.get("calendar_name", "iPhone"),
                        "all_day": True,
                    }
                )
            continue

        clipped_raw = _clip_interval(s, e, win_start, win_end)
        if clipped_raw:
            busy_summary.append(
                {
                    "summary": ev["summary"],
                    "time_range": f"{clipped_raw[0].strftime('%H:%M')}-{clipped_raw[1].strftime('%H:%M')}",
                    "calendar_name": ev.get("calendar_name", "iPhone"),
                    "all_day": False,
                }
            )
            buffered = _clip_interval(s - buffer_td, e + buffer_td, win_start, win_end)
            if buffered:
                event_blocks.append(buffered)

    fixed_blocks: list[tuple[datetime, datetime]] = []
    for fb in rules.get("fixed_blocks", []):
        if day_key in fb.get("days", DAY_KEYS):
            fs = _parse_hhmm(target_date, fb["start"])
            fe = _parse_hhmm(target_date, fb["end"])
            clipped = _clip_interval(fs, fe, win_start, win_end)
            if clipped:
                fixed_blocks.append(clipped)

    merged_events = _merge_intervals(event_blocks)
    merged_fixed = _merge_intervals(fixed_blocks)
    merged_all_busy = _merge_intervals(merged_events + merged_fixed)

    busy_minutes = sum(int((e - s).total_seconds() // 60) for s, e in merged_events)
    fixed_minutes = sum(int((e - s).total_seconds() // 60) for s, e in merged_fixed)

    # Subtract busy intervals from active window to obtain free slots
    free_intervals: list[tuple[datetime, datetime]] = []
    cursor = win_start
    for bs, be in merged_all_busy:
        if bs > cursor:
            free_intervals.append((cursor, bs))
        cursor = max(cursor, be)
    if cursor < win_end:
        free_intervals.append((cursor, win_end))

    pomo_len = int(rules.get("pomodoro_minutes", 25))
    slot_len = int(rules.get("slot_minutes", 30))
    min_slot = int(rules.get("min_slot_minutes", 25))
    max_cap = int(rules["daily_max_pomodoros"]["weekend" if is_weekend else "weekday"])

    free_slots: list[dict[str, Any]] = []
    total_avail_minutes = 0
    raw_pomos = 0

    for fs, fe in free_intervals:
        dur = int((fe - fs).total_seconds() // 60)
        if dur < min_slot:
            continue
        # Count full 30-min (25+5) slots, plus 1 extra if remainder >= 25 min
        slots = dur // slot_len
        if (dur % slot_len) >= pomo_len:
            slots += 1
        if slots <= 0:
            continue
        raw_pomos += slots
        total_avail_minutes += dur
        free_slots.append(
            {
                "start": fs.strftime("%H:%M"),
                "end": fe.strftime("%H:%M"),
                "minutes": dur,
                "pomodoros": slots,
            }
        )

    capped_pomos = min(raw_pomos, max_cap)
    return {
        "plan_date": target_date.isoformat(),
        "busy_minutes": busy_minutes,
        "fixed_blocked_minutes": fixed_minutes,
        "available_minutes": total_avail_minutes,
        "available_pomodoros": capped_pomos,
        "free_slots": free_slots,
        "busy_summary": busy_summary,
    }


def refresh_availability_horizon(
    db: PlannerDB,
    start_date: date,
    horizon_days: int = 14,
) -> dict[date, dict[str, Any]]:
    """Compute and cache daily availability for [start_date, start_date + horizon_days - 1]."""
    rules = load_schedule_rules()
    end_date = start_date + timedelta(days=horizon_days - 1)
    events = db.list_calendar_events(start_date, end_date)
    result: dict[date, dict[str, Any]] = {}
    for offset in range(horizon_days):
        d = start_date + timedelta(days=offset)
        avail = compute_availability_for_date(d, events, rules)
        db.save_daily_availability(avail)
        result[d] = avail
    return result


def _score_task_for_day(
    task: dict[str, Any],
    remaining_pomos: int,
    day: date,
    carryover_count: int,
    horizon_days: int,
) -> tuple[float, int | None]:
    """Deterministic backward-scheduling urgency & pace score."""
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
    required_pace = remaining_pomos / max(1, denom)
    p_weight = PRIORITY_WEIGHT.get(task.get("priority", "中"), 2.0)
    study_bonus = 2.0 if task.get("item_type") == "勉強テーマ" else 0.0
    carry_bonus = carryover_count * 4.5

    score = urgency + (required_pace * 18.0) + (p_weight * 6.0) + study_bonus + carry_bonus
    return round(score, 2), remaining_days


def generate_study_plan(
    db: PlannerDB,
    start_date: date,
    horizon_days: int | None = None,
    create_backup: bool = True,
) -> dict[str, Any]:
    """
    Backward-schedule all active tasks across the planning horizon.
    Returns persisted plans, availability summary, and overload warnings.
    """
    rules = load_schedule_rules()
    horizon = horizon_days or int(rules.get("planning_horizon_days", 14))
    max_per_task_day = int(rules.get("max_pomodoros_per_task_per_day", 4))

    if create_backup:
        db.backup(reason="plan_generate")

    avails = refresh_availability_horizon(db, start_date, horizon)
    active_tasks = [
        t
        for t in db.list_tasks(statuses=["未着手", "進行中"])
        if t["remaining_pomodoros"] > 0
    ]

    remaining_map = {t["id"]: t["remaining_pomodoros"] for t in active_tasks}
    carryover_map = {t["id"]: db.get_task_carryover_count(t["id"]) for t in active_tasks}
    task_by_id = {t["id"]: t for t in active_tasks}

    generated_plans: list[dict[str, Any]] = []
    overload_warnings: list[dict[str, Any]] = []

    for offset in range(horizon):
        day = start_date + timedelta(days=offset)
        day_cap = avails[day]["available_pomodoros"]
        if day_cap <= 0:
            continue

        # Score eligible tasks with remaining pomodoros
        scored: list[tuple[float, int | None, dict[str, Any]]] = []
        for t in active_tasks:
            rem = remaining_map[t["id"]]
            if rem <= 0:
                continue
            score, rem_days = _score_task_for_day(t, rem, day, carryover_map[t["id"]], horizon)
            scored.append((score, rem_days, t))

        if not scored:
            break

        scored.sort(key=lambda item: (-item[0], item[1] if item[1] is not None else 999, item[2]["title"]))

        day_allocs: dict[str, int] = {}
        day_rem_days: dict[str, int | None] = {}
        left_cap = day_cap

        # Pass 1: allocate required daily pace chunk (at least 1 pomodoro, up to max_per_task_day)
        for score, rem_days, t in scored:
            if left_cap <= 0:
                break
            tid = t["id"]
            rem = remaining_map[tid]
            if rem <= 0:
                continue
            if rem_days is not None:
                ideal = max(1, (rem + rem_days - 1) // rem_days)
            else:
                ideal = 1
            alloc = min(rem, left_cap, max_per_task_day, ideal)
            if alloc > 0:
                day_allocs[tid] = alloc
                day_rem_days[tid] = rem_days
                remaining_map[tid] -= alloc
                left_cap -= alloc

        # Pass 2: if spare capacity remains, front-load highest-priority tasks cleanly
        if left_cap > 0:
            for score, rem_days, t in scored:
                if left_cap <= 0:
                    break
                tid = t["id"]
                rem = remaining_map[tid]
                already = day_allocs.get(tid, 0)
                room = max(0, max_per_task_day - already)
                if rem > 0 and room > 0:
                    extra = min(rem, left_cap, room)
                    day_allocs[tid] = already + extra
                    day_rem_days[tid] = rem_days
                    remaining_map[tid] -= extra
                    left_cap -= extra

        # Pick "まず最初の25分で手をつける1個" (highest urgency/score among allocated tasks)
        first_step_tid: str | None = None
        for _, _, t in scored:
            if t["id"] in day_allocs:
                first_step_tid = t["id"]
                break

        from .roadmap_planner import build_today_roadmap_overlays

        day_overlays = build_today_roadmap_overlays(db, day)
        overlay_by_task = {ov["task_id"]: ov for ov in day_overlays if ov.get("task_id")}

        for tid, alloc in day_allocs.items():
            t = task_by_id[tid]
            guide = build_daily_study_guide(t, alloc, day_rem_days.get(tid))
            matched_ov = overlay_by_task.get(tid)
            if not matched_ov:
                for ov in day_overlays:
                    if ov["subject_name"] in t["title"]:
                        matched_ov = ov
                        break
            if matched_ov:
                guide = f"{matched_ov['daily_guide_line']} ／ 省エネ案: {matched_ov['low_energy_menu']}"
            generated_plans.append(
                {
                    "mission_key": f"{day.isoformat()}::{tid}",
                    "plan_date": day.isoformat(),
                    "task_id": tid,
                    "allocated_pomodoros": alloc,
                    "allocated_minutes": alloc * 25,
                    "is_first_step": tid == first_step_tid,
                    "study_guide": guide,
                    "carryover_count": carryover_map[tid],
                    "adjustment_reason": "繰越再配分" if carryover_map[tid] > 0 else "",
                }
            )

    # Check if any task still has unallocated work past its deadline within horizon
    for t in active_tasks:
        due_dt = parse_iso_jst(t.get("due_at"))
        if not due_dt:
            continue
        due_date = due_dt.date()
        alloc_by_due = sum(
            p["allocated_pomodoros"]
            for p in generated_plans
            if p["task_id"] == t["id"] and date.fromisoformat(p["plan_date"]) <= due_date
        )
        shortage = t["remaining_pomodoros"] - alloc_by_due
        if shortage > 0:
            overload_warnings.append(
                {
                    "task_id": t["id"],
                    "title": t["title"],
                    "due_at": t["due_at"],
                    "shortage_pomodoros": shortage,
                    "shortage_minutes": shortage * 25,
                    "message": (
                        f"「{t['title']}」は締切({due_date.isoformat()})までに空き枠が"
                        f"{shortage}ポモ({shortage * 25}分)不足する見込みです。"
                        f"作業範囲の優先順位付けか上限枠の見直しを検討してください。"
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
        if t["remaining_pomodoros"] <= 0:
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
                    "remaining_pomodoros": t["remaining_pomodoros"],
                    "remaining_minutes": t["remaining_minutes"],
                }
            )

    items.sort(key=lambda x: (x["days_left"], -x["remaining_pomodoros"], x["title"]))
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
    """Build 18:00 progress summary, risky/advance-reminder deadlines, and defer proposal."""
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
    )
    evening_cap_pomos = evening_avail["available_pomodoros"]

    today_plans = db.list_daily_plans(target_date, target_date)
    total_alloc = sum(p["allocated_pomodoros"] for p in today_plans)
    total_done = sum(p["completed_pomodoros"] for p in today_plans)
    remaining_plans = [p for p in today_plans if p["remaining_pomodoros"] > 0 and p["status"] != "完了"]
    total_rem_pomos = sum(p["remaining_pomodoros"] for p in remaining_plans)

    # Risky & advance-reminder tasks (4 days out + scheduled reminder dates)
    urgent_tasks = collect_deadline_reminders(db, target_date)

    # Reschedule proposal if remaining work > evening capacity
    keep_tonight: list[dict[str, Any]] = []
    defer_to_tomorrow: list[dict[str, Any]] = []

    if total_rem_pomos > evening_cap_pomos:
        # Sort remaining missions by deadline urgency & priority
        def _urgency_key(p: dict[str, Any]) -> tuple[int, float]:
            due_dt = parse_iso_jst(p.get("due_at"))
            d_left = (due_dt.date() - target_date).days if due_dt else 999
            return (d_left, -PRIORITY_WEIGHT.get(p.get("priority", "中"), 2.0))

        cap_left = evening_cap_pomos
        for p in sorted(remaining_plans, key=_urgency_key):
            rem = p["remaining_pomodoros"]
            take = min(rem, cap_left)
            defer = rem - take
            if take > 0:
                keep_tonight.append(
                    {
                        "task_id": p["task_id"],
                        "title": p["task_title"],
                        "pomodoros": take,
                        "minutes": take * 25,
                    }
                )
                cap_left -= take
            if defer > 0:
                defer_to_tomorrow.append(
                    {
                        "task_id": p["task_id"],
                        "title": p["task_title"],
                        "pomodoros": defer,
                        "minutes": defer * 25,
                        "reason": "今夜の空き枠上限を超えるため翌日へ無理なく再配分",
                    }
                )
    else:
        for p in remaining_plans:
            keep_tonight.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "pomodoros": p["remaining_pomodoros"],
                    "minutes": p["remaining_minutes"],
                }
            )

    from .triage import find_chronic_postponed_tasks

    triage_tasks = find_chronic_postponed_tasks(db)

    return {
        "target_date": target_date.isoformat(),
        "urgent_tasks": urgent_tasks,
        "triage_tasks": triage_tasks,
        "progress": {
            "allocated_pomodoros": total_alloc,
            "completed_pomodoros": total_done,
            "remaining_tasks_count": len(remaining_plans),
            "remaining_pomodoros": total_rem_pomos,
            "remaining_minutes": total_rem_pomos * 25,
            "evening_capacity_pomodoros": evening_cap_pomos,
            "evening_capacity_minutes": evening_cap_pomos * 25,
        },
        "needs_adjustment": len(defer_to_tomorrow) > 0,
        "keep_tonight": keep_tonight,
        "defer_to_tomorrow": defer_to_tomorrow,
    }


def run_night_rollover(db: PlannerDB, target_date: date) -> dict[str, Any]:
    """
    23:00 wrap-up:
    1) Backup DB
    2) Summarize today's achievements & record daily achievement log / streak (+ Sunday weekly summary)
    3) Mark unfinished plans as 一部残し / 翌日繰越 and auto-replan from tomorrow
    4) Detect chronic postponed tasks (>=3 carryovers)
    5) Return tomorrow's schedule + study missions
    """
    from .streak import build_weekly_summary, compute_streak, record_daily_achievement
    from .triage import find_chronic_postponed_tasks

    db.backup(reason="night_rollover")
    today_plans = db.list_daily_plans(target_date, target_date)

    achievements: list[dict[str, Any]] = []
    carried_over: list[dict[str, Any]] = []

    for p in today_plans:
        done = p["completed_pomodoros"]
        alloc = p["allocated_pomodoros"]
        rem = max(0, alloc - done)

        if done > 0:
            achievements.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "completed_pomodoros": done,
                    "completed_minutes": done * 25,
                    "fully_completed": rem == 0,
                }
            )

        if rem > 0 and p["status"] != "完了":
            new_status = "一部残し" if done > 0 else "翌日繰越"
            db.update_daily_plan_progress(
                plan_date=target_date,
                task_id=p["task_id"],
                completed_pomodoros=done,
                status=new_status,
                increment_carryover=True,
                adjustment_reason=f"{target_date.isoformat()} 未消化 {rem}ポモを翌日以降へ自動再配分",
            )
            carried_over.append(
                {
                    "task_id": p["task_id"],
                    "title": p["task_title"],
                    "remaining_pomodoros": rem,
                    "remaining_minutes": rem * 25,
                    "status": new_status,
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
        "achievements": achievements,
        "total_completed_pomodoros": sum(a["completed_pomodoros"] for a in achievements),
        "total_completed_minutes": sum(a["completed_minutes"] for a in achievements),
        "carried_over": carried_over,
        "streak": streak_info,
        "weekly_summary": weekly_summary,
        "triage_tasks": triage_tasks,
        "tomorrow_events": tomorrow_events,
        "tomorrow_availability": replan["today_availability"],
        "tomorrow_missions": replan["today_plans"],
        "overload_warnings": replan["overload_warnings"],
    }

"""
Deterministic streak (連続記録) & weekly achievement summary engine (minute-based).

Rules:
- A day counts as `touched_goal = True` if >= `streak_min_minutes` (default 15 min)
  was completed OR a low-energy minimum menu / roadmap study session was completed on that date.
- Daily 23:00 notification appends a 1-line streak badge (e.g. `🔥 連続4日目`).
- Sunday 23:00 notification (`weekday() == 6`) automatically appends a weekly
  achievement summary (Monday–Sunday) without adding any extra scheduled job.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .config import load_schedule_rules
from .db import PlannerDB, format_minutes_ja


def record_daily_achievement(db: PlannerDB, target_date: date) -> dict[str, Any]:
    """Aggregate today's completed plans & roadmap progress into daily_achievement_logs (in minutes)."""
    rules = load_schedule_rules()
    min_touch_minutes = int(rules.get("streak_min_minutes", 15))
    plans = db.list_daily_plans(target_date, target_date)
    roadmap_days = db.list_roadmap_days(plan_date=target_date)

    total_minutes = 0
    completed_tasks = 0
    cat_minutes: dict[str, int] = {}
    best_item = ("", 0)

    for p in plans:
        done_min = int(p.get("completed_minutes") or (int(p.get("completed_pomodoros", 0)) * 25))
        if done_min > 0:
            total_minutes += done_min
            cat = p.get("category") or "その他"
            cat_minutes[cat] = cat_minutes.get(cat, 0) + done_min
            if done_min > best_item[1]:
                best_item = (p["task_title"], done_min)
        if p.get("status") == "完了":
            completed_tasks += 1

    low_energy_done = False
    roadmap_touched = False
    for rd in roadmap_days:
        note = rd.get("note") or ""
        status = rd.get("status") or ""
        if status == "完了":
            roadmap_touched = True
            if "低エネルギー" in note or "低エネルギー" in (rd.get("range_label") or ""):
                low_energy_done = True
            if not best_item[0]:
                best_item = (f"{rd['subject_name']} ({rd['range_label']})", int(rd.get("estimated_minutes", 25)))
        elif status == "進行中" and "低エネルギー" in note and rd.get("actual_end_unit"):
            low_energy_done = True
            roadmap_touched = True

    if total_minutes == 0 and (low_energy_done or roadmap_touched):
        total_minutes = 25

    touched_goal = (total_minutes >= min_touch_minutes) or low_energy_done or roadmap_touched

    return db.upsert_achievement_log(
        {
            "log_date": target_date.isoformat(),
            "completed_pomodoros": total_minutes // 25,
            "completed_minutes": total_minutes,
            "completed_tasks_count": completed_tasks,
            "low_energy_completed": low_energy_done,
            "touched_goal": touched_goal,
            "category_minutes": cat_minutes,
            "top_highlight": best_item[0],
        }
    )


def compute_streak(db: PlannerDB, as_of_date: date) -> dict[str, Any]:
    """Compute current consecutive days touching study/task goals (>=15 min) and all-time best streak."""
    rules = load_schedule_rules()
    min_touch_minutes = int(rules.get("streak_min_minutes", 15))

    logs = db.list_achievement_logs(end_date=as_of_date)
    touched_dates = {date.fromisoformat(l["log_date"]) for l in logs if l["touched_goal"]}

    # Also backfill from daily_plans if historical plans exist without explicit log rows
    all_past_plans = db.list_daily_plans(as_of_date - timedelta(days=90), as_of_date)
    mins_by_day: dict[date, int] = {}
    for p in all_past_plans:
        done_min = int(p.get("completed_minutes") or (int(p.get("completed_pomodoros", 0)) * 25))
        if done_min > 0:
            d = date.fromisoformat(p["plan_date"])
            mins_by_day[d] = mins_by_day.get(d, 0) + done_min
    for d, total_m in mins_by_day.items():
        if total_m >= min_touch_minutes:
            touched_dates.add(d)

    touched_today = as_of_date in touched_dates

    current_streak = 0
    cursor = as_of_date
    while cursor in touched_dates:
        current_streak += 1
        cursor -= timedelta(days=1)

    best_streak = 0
    run = 0
    prev_d: date | None = None
    for d in sorted(touched_dates):
        if prev_d is not None and (d - prev_d).days == 1:
            run += 1
        else:
            run = 1
        best_streak = max(best_streak, run)
        prev_d = d

    if current_streak >= 1:
        suffix = f"（過去最高 {best_streak}日）" if best_streak > current_streak else "（自己ベスト更新中！）"
        one_line = f"🔥 連続{current_streak}日目{suffix}"
    else:
        one_line = f"🌱 連続0日目（明日また{min_touch_minutes}分からスタートしよう！）"

    return {
        "as_of_date": as_of_date.isoformat(),
        "current_streak": current_streak,
        "best_streak": best_streak,
        "touched_today": touched_today,
        "one_line": one_line,
    }


def build_weekly_summary(db: PlannerDB, sunday_date: date) -> dict[str, Any]:
    """Build Monday–Sunday weekly achievement wrap-up (used on Sunday 23:00)."""
    week_start = sunday_date - timedelta(days=6)
    logs = db.list_achievement_logs(start_date=week_start, end_date=sunday_date)
    plans = db.list_daily_plans(week_start, sunday_date)

    total_minutes = 0
    completed_tasks = 0
    active_days = 0
    cat_minutes: dict[str, int] = {}
    task_effort: dict[str, int] = {}

    if logs:
        for l in logs:
            total_minutes += int(l["completed_minutes"])
            completed_tasks += int(l["completed_tasks_count"])
            if l["touched_goal"]:
                active_days += 1
            for cat, mins in (l.get("category_minutes") or {}).items():
                cat_minutes[cat] = cat_minutes.get(cat, 0) + int(mins)
            if l.get("top_highlight"):
                hl = l["top_highlight"]
                task_effort[hl] = task_effort.get(hl, 0) + max(15, int(l["completed_minutes"]))

    for p in plans:
        done_min = int(p.get("completed_minutes") or (int(p.get("completed_pomodoros", 0)) * 25))
        if done_min > 0:
            title = p["task_title"]
            task_effort[title] = task_effort.get(title, 0) + done_min
            if not logs:
                total_minutes += done_min
                cat = p.get("category") or "その他"
                cat_minutes[cat] = cat_minutes.get(cat, 0) + done_min

    top_effort = max(task_effort.items(), key=lambda kv: kv[1])[0] if task_effort else "今週の積み上げ準備"
    time_label = format_minutes_ja(total_minutes)
    sorted_cats = sorted(cat_minutes.items(), key=lambda kv: -kv[1])

    if active_days >= 6:
        encouragement = "ほぼ毎日コツコツ触れられた最高の1週間でした！来週もこのリズムを大事にしよう。"
    elif active_days >= 4:
        encouragement = "忙しい中でもしっかり前進できた1週間でした！今夜はゆっくり休んでリフレッシュしてね。"
    elif active_days >= 1:
        encouragement = "ゼロにせず手を動かした日がちゃんとあるのが偉い！来週は最初の15〜30分から気軽にいこう。"
    else:
        encouragement = "今週は充電期間だったね。月曜の朝、まずは15分だけ軽く触るところから再スタートしよう！"

    return {
        "week_start": week_start.isoformat(),
        "week_end": sunday_date.isoformat(),
        "active_days": active_days,
        "completed_tasks_count": completed_tasks,
        "total_minutes": total_minutes,
        "total_time_label": time_label,
        "category_breakdown": [{"category": c, "minutes": m} for c, m in sorted_cats],
        "top_effort": top_effort,
        "encouragement": encouragement,
    }

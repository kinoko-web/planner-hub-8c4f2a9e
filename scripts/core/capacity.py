"""
Flexible 4-tier daily capacity estimator, smart all-day event classifier,
and Discord 1-character override engine.

4 Capacity Modes (editable via config/schedule_rules.json):
  1: ほぼ無理日  (0-25 min  / max 1 pomo)
  2: バタバタ日  (26-59 min / max 2 pomos)
  3: ふつう日    (60-119 min / 3-4 pomos)
  4: がっつり日  (120-180 min / 5-7 pomos)
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .config import JST, load_schedule_rules, now_jst, parse_iso_jst
from .db import PlannerDB

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
FULLWIDTH_DIGITS = str.maketrans("１２３４", "1234")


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


def classify_all_day_event(summary: str, rules: dict[str, Any] | None = None) -> str:
    """
    Classify an iPhone Calendar all-day event title into:
      - 'heavy'     (forces level 1: ほぼ無理日)
      - 'partial'   (lowers level by 1 step)
      - 'memo'      (deadline/reminder: does NOT reduce capacity)
      - 'ambiguous' (unknown load: keeps estimate & flags a gentle check in notification)
    """
    rules = rules or load_schedule_rules()
    ad_rules = rules.get("all_day_event_rules", {})
    text = (summary or "").strip().lower()
    if not text:
        return "ambiguous"

    for kw in ad_rules.get("heavy_keywords", []):
        if kw.lower() in text:
            return "heavy"
    for kw in ad_rules.get("partial_keywords", []):
        if kw.lower() in text:
            return "partial"
    for kw in ad_rules.get("memo_keywords", []):
        if kw.lower() in text:
            return "memo"
    return "ambiguous"


def get_mode_spec(level: int, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = rules or load_schedule_rules()
    modes = rules.get("capacity_modes", {})
    lvl = max(1, min(4, int(level)))
    return modes.get(
        str(lvl),
        {
            "name": {1: "ほぼ無理日", 2: "バタバタ日", 3: "ふつう日", 4: "がっつり日"}[lvl],
            "short_label": {1: "最低限", 2: "軽め", 3: "ふつう", 4: "がっつり"}[lvl],
            "min_pomodoros": {1: 1, 2: 2, 3: 3, 4: 5}[lvl],
            "max_pomodoros": {1: 1, 2: 2, 3: 4, 4: 7}[lvl],
            "default_pomodoros": {1: 1, 2: 2, 3: 4, 4: 6}[lvl],
        },
    )


def _minutes_to_level_and_pomos(effective_minutes: int, rules: dict[str, Any]) -> tuple[int, int]:
    """Map conservative effective_minutes to (capacity_level 1..4, pomodoros)."""
    if effective_minutes <= 25:
        return 1, int(get_mode_spec(1, rules).get("default_pomodoros", 1))
    if effective_minutes < 60:
        return 2, int(get_mode_spec(2, rules).get("default_pomodoros", 2))
    if effective_minutes < 120:
        spec3 = get_mode_spec(3, rules)
        pomos = int(spec3.get("min_pomodoros", 3)) if effective_minutes < 90 else int(spec3.get("max_pomodoros", 4))
        return 3, pomos

    spec4 = get_mode_spec(4, rules)
    min_p = int(spec4.get("min_pomodoros", 5))
    max_p = int(spec4.get("max_pomodoros", 7))
    if effective_minutes < 150:
        return 4, min_p
    if effective_minutes < 175:
        return 4, min(max_p, min_p + 1)
    return 4, max_p


def estimate_daily_capacity(
    target_date: date,
    events: list[dict[str, Any]],
    rules: dict[str, Any] | None = None,
    override: dict[str, Any] | None = None,
    window_start_override: datetime | None = None,
    window_end_override: datetime | None = None,
) -> dict[str, Any]:
    """
    Estimate realistic daily capacity using:
      1. Active window minus timed events (with buffer) and fixed meal/bath blocks
      2. Conservative 55% efficiency scaling (plus busy-schedule fatigue drag, capped at 180 min)
      3. Smart 3-way classification of all-day events (heavy / partial / memo / ambiguous)
      4. Optional user 1-character override (highest priority)
    """
    rules = rules or load_schedule_rules()
    is_weekend = target_date.weekday() >= 5
    win_cfg = rules["active_windows"]["weekend" if is_weekend else "weekday"]
    win_start = window_start_override or _parse_hhmm(target_date, win_cfg["start"])
    win_end = window_end_override or _parse_hhmm(target_date, win_cfg["end"])
    is_partial_window = (window_start_override is not None) or (window_end_override is not None)

    if win_end <= win_start:
        spec1 = get_mode_spec(1, rules)
        return {
            "plan_date": target_date.isoformat(),
            "busy_minutes": 0,
            "fixed_blocked_minutes": 0,
            "raw_free_minutes": 0,
            "effective_minutes": 0,
            "available_minutes": 0,
            "available_pomodoros": 0,
            "capacity_level": 1,
            "capacity_mode": spec1["name"],
            "is_override": False,
            "all_day_classifications": [],
            "ambiguous_all_day_events": [],
            "capacity_reason": "残り活動枠なし",
            "free_slots": [],
            "busy_summary": [],
        }

    buffer_td = timedelta(minutes=int(rules.get("event_buffer_minutes", 15)))
    day_key = DAY_KEYS[target_date.weekday()]

    event_blocks: list[tuple[datetime, datetime]] = []
    busy_summary: list[dict[str, Any]] = []
    all_day_classifications: list[dict[str, str]] = []
    ambiguous_all_day: list[str] = []

    for ev in events:
        s = parse_iso_jst(ev["start_at"])
        e = parse_iso_jst(ev["end_at"])
        if not s or not e:
            continue
        if ev.get("all_day"):
            if s.date() <= target_date <= (e - timedelta(seconds=1)).date():
                kind = classify_all_day_event(ev["summary"], rules)
                all_day_classifications.append({"summary": ev["summary"], "kind": kind})
                if kind == "ambiguous":
                    ambiguous_all_day.append(ev["summary"])
                busy_summary.append(
                    {
                        "summary": ev["summary"],
                        "time_range": "終日",
                        "calendar_name": ev.get("calendar_name", "iPhone"),
                        "all_day": True,
                        "all_day_kind": kind,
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
    efficiency = float(rules.get("free_time_efficiency", 0.55))
    fatigue_ratio = float(rules.get("busy_fatigue_ratio", 0.25))

    free_slots: list[dict[str, Any]] = []
    raw_free_minutes = 0
    for fs, fe in free_intervals:
        dur = int((fe - fs).total_seconds() // 60)
        if dur < min_slot:
            continue
        raw_free_minutes += dur
        est_slot_pomos = max(1, int((dur * efficiency) // pomo_len)) if dur >= min_slot else 0
        free_slots.append(
            {
                "start": fs.strftime("%H:%M"),
                "end": fe.strftime("%H:%M"),
                "minutes": dur,
                "pomodoros": est_slot_pomos,
            }
        )

    # Partial window (e.g. 18:00-22:00 evening check): conservative 55% scaling capped by evening_max_pomodoros
    if is_partial_window:
        eff_min = int(raw_free_minutes * efficiency)
        evening_cap = int(rules.get("evening_max_pomodoros", 3))
        if any(c["kind"] == "heavy" for c in all_day_classifications):
            pomos = min(1, max(0, eff_min // pomo_len))
        else:
            pomos = min(evening_cap, max(0, eff_min // pomo_len))
        if override:
            lvl = int(override["level"])
            pomos = min(pomos, int(override["target_pomodoros"]))
        else:
            lvl = 1 if pomos <= 1 else (2 if pomos == 2 else 3)
        spec = get_mode_spec(lvl, rules)
        return {
            "plan_date": target_date.isoformat(),
            "busy_minutes": busy_minutes,
            "fixed_blocked_minutes": fixed_minutes,
            "raw_free_minutes": raw_free_minutes,
            "effective_minutes": eff_min,
            "available_minutes": pomos * pomo_len,
            "available_pomodoros": pomos,
            "capacity_level": lvl,
            "capacity_mode": spec["name"],
            "is_override": bool(override),
            "all_day_classifications": all_day_classifications,
            "ambiguous_all_day_events": ambiguous_all_day,
            "capacity_reason": f"夕方残り枠({int(efficiency*100)}%換算)",
            "free_slots": free_slots,
            "busy_summary": busy_summary,
        }

    # Full-day 4-tier flexible estimation
    eff_unclamped = max(0, int(raw_free_minutes * efficiency - busy_minutes * fatigue_ratio))
    effective_minutes = min(180, eff_unclamped)
    level, pomos = _minutes_to_level_and_pomos(effective_minutes, rules)
    reasons = [f"空き{raw_free_minutes}分×{int(efficiency*100)}%換算→実効約{effective_minutes}分"]

    # Apply smart all-day event rules
    heavy_evs = [c["summary"] for c in all_day_classifications if c["kind"] == "heavy"]
    partial_evs = [c["summary"] for c in all_day_classifications if c["kind"] == "partial"]
    memo_evs = [c["summary"] for c in all_day_classifications if c["kind"] == "memo"]

    if heavy_evs:
        level = 1
        pomos = int(get_mode_spec(1, rules).get("default_pomodoros", 1))
        reasons.append(f"重い終日予定({', '.join(heavy_evs[:2])})→ほぼ無理日")
    elif partial_evs:
        old_lvl = level
        level = max(1, level - 1)
        if level != old_lvl:
            pomos = int(get_mode_spec(level, rules).get("default_pomodoros", pomos))
        reasons.append(f"一部消費予定({', '.join(partial_evs[:2])})→1段階ダウン")
    if memo_evs:
        reasons.append(f"締切/メモ予定({', '.join(memo_evs[:2])})→減算なし")

    is_override = False
    if override:
        level = max(1, min(4, int(override["level"])))
        spec = get_mode_spec(level, rules)
        pomos = int(override["target_pomodoros"])
        is_override = True
        reasons = [f"手動上書き({override.get('source', 'Discord')}): {spec['name']}"]
    else:
        spec = get_mode_spec(level, rules)
        # Respect mode bounds and global daily cap
        pomos = max(int(spec.get("min_pomodoros", 1)), min(int(spec.get("max_pomodoros", 7)), pomos))

    return {
        "plan_date": target_date.isoformat(),
        "busy_minutes": busy_minutes,
        "fixed_blocked_minutes": fixed_minutes,
        "raw_free_minutes": raw_free_minutes,
        "effective_minutes": effective_minutes,
        "available_minutes": pomos * pomo_len,
        "available_pomodoros": pomos,
        "capacity_level": level,
        "capacity_mode": spec["name"],
        "is_override": is_override,
        "all_day_classifications": all_day_classifications,
        "ambiguous_all_day_events": ambiguous_all_day,
        "capacity_reason": " / ".join(reasons),
        "free_slots": free_slots,
        "busy_summary": busy_summary,
    }


def apply_capacity_override(
    db: PlannerDB,
    target_date: date,
    level: int,
    source: str = "Discord",
    note: str = "",
) -> dict[str, Any]:
    """
    Save manual 1..4 capacity override for `target_date` and immediately recalculate:
      - Daily availability & pomodoro cap
      - Backward study plan (`daily_plans`)
      - Active exam roadmap daily range (`study_roadmap_days`: low-energy <=25m if level==1, else replan)
    """
    from .planner import generate_study_plan, refresh_availability_horizon
    from .roadmap_planner import activate_low_energy_mode, replan_remaining_days

    rules = load_schedule_rules()
    lvl = max(1, min(4, int(level)))
    spec = get_mode_spec(lvl, rules)
    target_pomos = int(spec.get("default_pomodoros", lvl))

    db.backup(reason=f"capacity_override_{target_date.isoformat()}")
    ov = db.save_capacity_override(
        plan_date=target_date,
        level=lvl,
        mode_name=spec["name"],
        target_pomodoros=target_pomos,
        source=source,
        note=note,
    )

    # Refresh availability & replan tasks from target_date
    refresh_availability_horizon(db, target_date, horizon_days=14)
    plan_res = generate_study_plan(db, start_date=target_date, create_backup=False)

    # Recalculate active study roadmaps for target_date
    roadmap_updates: list[dict[str, Any]] = []
    if lvl == 1:
        adjusted = activate_low_energy_mode(db, target_date=target_date)
        for item in adjusted:
            roadmap_updates.append(
                {
                    "roadmap_id": item["roadmap_id"],
                    "subject_name": item["subject_name"],
                    "range_label": item["today"]["range_label"] if item.get("today") else "",
                    "estimated_minutes": item["today"]["estimated_minutes"] if item.get("today") else 25,
                }
            )
    else:
        for rm in db.list_roadmaps(statuses=["未着手", "進行中"]):
            rep = replan_remaining_days(db, rm["id"], from_date=target_date, create_backup=False)
            day_row = next((d for d in rep["days"] if d["plan_date"] == target_date.isoformat()), None)
            if day_row:
                roadmap_updates.append(
                    {
                        "roadmap_id": rm["id"],
                        "subject_name": rm["subject_name"],
                        "range_label": day_row["range_label"],
                        "estimated_minutes": day_row["estimated_minutes"],
                    }
                )

    # Regenerate daily plans once more if roadmap guides changed
    if roadmap_updates:
        plan_res = generate_study_plan(db, start_date=target_date, create_backup=False)

    missions = plan_res["today_plans"]
    d_label = f"{target_date.month}/{target_date.day}"
    mission_lines = [
        f"- {'⭐ ' if m.get('is_first_step') else ''}**{m['task_title']}**（{m['allocated_pomodoros']}ポモ＝{m['allocated_minutes']}分）"
        for m in missions
    ] or ["- 割当タスクなし"]
    rm_lines = [
        f"- 📖 **{u['subject_name']}**: {u['range_label']}（目安{u['estimated_minutes']}分）"
        for u in roadmap_updates
    ]
    rm_block = ("\n\n**テスト勉強範囲の再計算**\n" + "\n".join(rm_lines)) if rm_lines else ""

    reply = (
        f"🎛️ **{d_label} の余力を `{lvl}: {spec['name']}（{target_pomos}ポモ＝{target_pomos * 25}分上限）` に変更し、即再計算しました！**\n\n"
        f"**再計算後のミッション**\n"
        + "\n".join(mission_lines)
        + rm_block
    )

    return {
        "override": ov,
        "target_date": target_date.isoformat(),
        "level": lvl,
        "mode_name": spec["name"],
        "target_pomodoros": target_pomos,
        "missions": missions,
        "roadmap_updates": roadmap_updates,
        "roadmap_ids": [u["roadmap_id"] for u in roadmap_updates],
        "reply": reply,
    }


def detect_and_handle_capacity_override(
    db: PlannerDB,
    raw_text: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Detect Discord / chat 1-char or short capacity override replies:
      - Bare `1` / `2` / `3` / `4` (targets tomorrow at 21:00-23:59 JST, today otherwise)
      - Explicit day: `今日1`, `明日3`, `明日の余力2`
      - Natural phrases: `今日ムリ`, `明日無理`, `バタバタ`, `軽め`, `ふつう`, `がっつり`
      - Reset: `余力リセット` / `明日リセット`
    """
    base_now = (now or now_jst()).astimezone(JST)
    today = base_now.date()
    text = raw_text.strip().translate(FULLWIDTH_DIGITS)
    if not text or len(text) > 20:
        return {"matched": False}

    # Explicit reset
    m_reset = re.match(r"^(今日|明日)?(?:の)?余力リセット$", text)
    if m_reset:
        day_word = m_reset.group(1)
        target = (today + timedelta(days=1)) if (day_word == "明日" or (not day_word and base_now.hour >= 21)) else today
        db.backup(reason="capacity_override_clear")
        db.clear_capacity_override(target)
        from .planner import generate_study_plan, refresh_availability_horizon

        avails = refresh_availability_horizon(db, target, horizon_days=14)
        generate_study_plan(db, start_date=target, create_backup=False)
        av = avails[target]
        return {
            "matched": True,
            "action": "reset",
            "target_date": target.isoformat(),
            "roadmap_ids": [],
            "reply": (
                f"🔄 **{target.month}/{target.day} の手動上書きを解除し、カレンダー自動推定に戻しました**\n"
                f"・推定モード: **{av['capacity_mode']}（{av['available_pomodoros']}ポモ＝{av['available_minutes']}分）**"
            ),
        }

    level: int | None = None
    day_word: str | None = None

    # 1. Single digit or explicit `<今日|明日>? 余力? <1-4>`
    m_num = re.match(r"^(今日|明日)?(?:の)?(?:余力)?\s*([1-4])$", text)
    if m_num:
        day_word = m_num.group(1)
        level = int(m_num.group(2))
    else:
        # 2. Natural short phrases
        phrase_map = [
            (r"^(今日|明日)?(?:は)?(?:ムリ|無理|ほぼ無理|最低限|無理日)$", 1),
            (r"^(今日|明日)?(?:は)?(?:バタバタ|ばたばた|軽め|忙しめ)$", 2),
            (r"^(今日|明日)?(?:は)?(?:ふつう|普通|通常)$", 3),
            (r"^(今日|明日)?(?:は)?(?:がっつり|ガッツリ|集中日)$", 4),
        ]
        for pat, lvl in phrase_map:
            m = re.match(pat, text)
            if m:
                day_word = m.group(1)
                level = lvl
                break

    if level is None:
        return {"matched": False}

    if day_word == "明日":
        target_date = today + timedelta(days=1)
    elif day_word == "今日":
        target_date = today
    else:
        # 21:00-23:59 JST: right around 23:00 tomorrow check -> target tomorrow
        target_date = (today + timedelta(days=1)) if base_now.hour >= 21 else today

    res = apply_capacity_override(
        db,
        target_date=target_date,
        level=level,
        source="Discord",
        note=raw_text.strip(),
    )
    return {"matched": True, "action": "override", **res}

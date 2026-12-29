"""
Flexible 5-tier daily capacity estimator (minute-based), smart all-day event classifier,
and Discord natural-language schedule hint / direct override engine.

5 Capacity Modes (editable via config/schedule_rules.json):
  1: ほぼ無理日         (30分)
  2: バタバタ日         (90分)
  3: 普通日             (150分 / 2時間30分)
  4: がっつり日（平日） (210分 / 3時間30分)
  5: がっつり日（休日） (240分 / 4時間)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .config import JST, load_schedule_rules, now_jst, parse_iso_jst
from .db import PlannerDB, format_minutes_detail, format_minutes_ja
from .schedule_hint_parser import parse_capacity_or_schedule_input

DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

DEFAULT_MODES: dict[int, dict[str, Any]] = {
    1: {"name": "ほぼ無理日", "short_label": "ほぼ無理", "target_minutes": 30},
    2: {"name": "バタバタ日", "short_label": "バタバタ", "target_minutes": 90},
    3: {"name": "普通日", "short_label": "普通", "target_minutes": 150},
    4: {"name": "がっつり日（平日）", "short_label": "がっつり(平日)", "target_minutes": 210},
    5: {"name": "がっつり日（休日）", "short_label": "がっつり(休日)", "target_minutes": 240},
}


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
      - 'heavy'     (forces level 1: ほぼ無理日 30分)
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
    lvl = max(1, min(5, int(level)))
    return modes.get(str(lvl), DEFAULT_MODES[lvl])


def nearest_level_for_minutes(
    minutes: int,
    is_holiday: bool = False,
    rules: dict[str, Any] | None = None,
) -> int:
    """Map an explicit minute budget to the closest 5-tier capacity level (midpoint breaks upward)."""
    rules = rules or load_schedule_rules()
    candidates = [1, 2, 3, 5 if is_holiday else 4]
    return min(candidates, key=lambda lv: (abs(int(get_mode_spec(lv, rules)["target_minutes"]) - minutes), -lv))


def _step_down_level(level: int) -> int:
    """Lower capacity mode by 1 step: 5->3, 4->3, 3->2, 2->1, 1->1."""
    if level >= 4:
        return 3
    return max(1, level - 1)


def _effective_minutes_to_level(
    effective_minutes: int,
    is_holiday: bool,
    rules: dict[str, Any],
) -> int:
    """Map conservative effective_minutes to one of the 5 capacity modes."""
    m1_max = int(get_mode_spec(1, rules).get("max_effective_minutes", 49))
    m2_max = int(get_mode_spec(2, rules).get("max_effective_minutes", 124))
    m3_max = int(get_mode_spec(3, rules).get("max_effective_minutes", 239))

    if effective_minutes <= m1_max:
        return 1
    if effective_minutes <= m2_max:
        return 2
    if effective_minutes <= m3_max:
        return 3
    return 5 if is_holiday else 4


def estimate_daily_capacity(
    target_date: date,
    events: list[dict[str, Any]],
    rules: dict[str, Any] | None = None,
    override: dict[str, Any] | None = None,
    window_start_override: datetime | None = None,
    window_end_override: datetime | None = None,
) -> dict[str, Any]:
    """
    Estimate realistic daily capacity in minutes using:
      1. Active window minus timed events (with buffer) and fixed meal/bath blocks
      2. Conservative margin scaling (efficiency + fatigue drag) snapped to 5 tiers:
         30 / 90 / 150 / 210 (weekday) / 240 (weekend/holiday) min
      3. Smart 3-way classification of all-day events (heavy / partial / memo / ambiguous)
      4. Optional Discord schedule hint or manual override (highest priority)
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

    # Merge calendar events with any Discord schedule hint events stored on override
    combined_events = list(events)
    if override and override.get("hint_events"):
        existing_sigs = {(e.get("summary", ""), e.get("start_at", "")[:16]) for e in combined_events}
        for he in override["hint_events"]:
            sig = (he.get("summary", ""), he.get("start_at", "")[:16])
            if sig not in existing_sigs:
                combined_events.append(he)

    buffer_td = timedelta(minutes=int(rules.get("event_buffer_minutes", 15)))
    day_key = DAY_KEYS[target_date.weekday()]

    event_blocks: list[tuple[datetime, datetime]] = []
    busy_summary: list[dict[str, Any]] = []
    all_day_classifications: list[dict[str, str]] = []
    ambiguous_all_day: list[str] = []
    is_holiday = is_weekend

    for ev in combined_events:
        s = parse_iso_jst(ev["start_at"])
        e = parse_iso_jst(ev["end_at"])
        if not s or not e:
            continue
        if ev.get("all_day"):
            if s.date() <= target_date <= (e - timedelta(seconds=1)).date():
                summary = ev["summary"]
                if any(w in summary for w in ("祝日", "休日", "振替休日", "全休")):
                    is_holiday = True
                kind = classify_all_day_event(summary, rules)
                all_day_classifications.append({"summary": summary, "kind": kind})
                if kind == "ambiguous":
                    ambiguous_all_day.append(summary)
                busy_summary.append(
                    {
                        "summary": summary,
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

    alloc_unit = int(rules.get("allocation_unit_minutes", 15))
    min_slot = int(rules.get("min_slot_minutes", 15))
    efficiency = float(rules.get("free_time_efficiency", 0.45))
    fatigue_ratio = float(rules.get("busy_fatigue_ratio", 0.08))

    free_slots: list[dict[str, Any]] = []
    raw_free_minutes = 0
    for fs, fe in free_intervals:
        dur = int((fe - fs).total_seconds() // 60)
        if dur < min_slot:
            continue
        raw_free_minutes += dur
        est_usable = max(alloc_unit, int((dur * efficiency) // alloc_unit) * alloc_unit) if dur >= min_slot else 0
        free_slots.append(
            {
                "start": fs.strftime("%H:%M"),
                "end": fe.strftime("%H:%M"),
                "minutes": dur,
                "usable_minutes": est_usable,
            }
        )

    # Partial window (e.g. 18:00-22:00 evening check)
    if is_partial_window:
        eff_min = int(raw_free_minutes * efficiency)
        evening_cap = int(rules.get("evening_max_minutes", 90))
        if any(c["kind"] == "heavy" for c in all_day_classifications):
            avail_min = min(30, (eff_min // alloc_unit) * alloc_unit)
        else:
            avail_min = min(evening_cap, (eff_min // alloc_unit) * alloc_unit)
        if override:
            ov_min = int(override.get("target_minutes") or (int(override.get("target_pomodoros", 0)) * 25))
            avail_min = min(avail_min, ov_min)
            lvl = max(1, min(5, int(override["level"])))
        else:
            lvl = nearest_level_for_minutes(avail_min, is_holiday=is_holiday, rules=rules)
        spec = get_mode_spec(lvl, rules)
        return {
            "plan_date": target_date.isoformat(),
            "busy_minutes": busy_minutes,
            "fixed_blocked_minutes": fixed_minutes,
            "raw_free_minutes": raw_free_minutes,
            "effective_minutes": eff_min,
            "available_minutes": avail_min,
            "available_pomodoros": avail_min // 25,
            "capacity_level": lvl,
            "capacity_mode": spec["name"],
            "is_override": bool(override),
            "all_day_classifications": all_day_classifications,
            "ambiguous_all_day_events": ambiguous_all_day,
            "capacity_reason": f"夕方残り枠（余白考慮 {format_minutes_ja(avail_min)}）",
            "free_slots": free_slots,
            "busy_summary": busy_summary,
        }

    # Full-day 5-tier estimation
    effective_minutes = max(0, int(raw_free_minutes * efficiency - busy_minutes * fatigue_ratio))
    level = _effective_minutes_to_level(effective_minutes, is_holiday=is_holiday, rules=rules)
    reasons = [f"空き{raw_free_minutes}分から移動・休憩余白を差し引き→実効目安約{effective_minutes}分"]

    # Smart all-day event rules
    heavy_evs = [c["summary"] for c in all_day_classifications if c["kind"] == "heavy"]
    partial_evs = [c["summary"] for c in all_day_classifications if c["kind"] == "partial"]
    memo_evs = [c["summary"] for c in all_day_classifications if c["kind"] == "memo"]

    if heavy_evs:
        level = 1
        reasons.append(f"重い終日予定（{', '.join(heavy_evs[:2])}）→ほぼ無理日")
    elif partial_evs:
        old_lvl = level
        level = _step_down_level(level)
        if level != old_lvl:
            reasons.append(f"一部消費予定（{', '.join(partial_evs[:2])}）→1段階ダウン")
    if memo_evs:
        reasons.append(f"締切/メモ予定（{', '.join(memo_evs[:2])}）→減算なし")

    is_override = False
    if override:
        level = max(1, min(5, int(override["level"])))
        spec = get_mode_spec(level, rules)
        avail_min = int(override.get("target_minutes") or spec["target_minutes"])
        mode_name = override.get("mode_name") or spec["name"]
        is_override = True
        src = override.get("source", "Discord")
        reasons = [f"{src}指定: {mode_name}（{format_minutes_ja(avail_min)}）"]
    else:
        spec = get_mode_spec(level, rules)
        avail_min = int(spec["target_minutes"])
        mode_name = spec["name"]

    return {
        "plan_date": target_date.isoformat(),
        "busy_minutes": busy_minutes,
        "fixed_blocked_minutes": fixed_minutes,
        "raw_free_minutes": raw_free_minutes,
        "effective_minutes": effective_minutes,
        "available_minutes": avail_min,
        "available_pomodoros": max(1, (avail_min + 24) // 25) if avail_min > 0 else 0,
        "capacity_level": level,
        "capacity_mode": mode_name,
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
    level: int | None = None,
    target_minutes: int | None = None,
    source: str = "Discord",
    note: str = "",
    hint_events: list[dict[str, Any]] | None = None,
    custom_headline: str | None = None,
) -> dict[str, Any]:
    """
    Save manual capacity override (by 5-tier level or explicit minutes) for `target_date`
    and immediately recalculate:
      - Daily availability & minute cap
      - Backward study plan (`daily_plans`)
      - Active exam roadmap daily range (`study_roadmap_days`: low-energy <=25m if <=30m, else replan)
    """
    from .planner import generate_study_plan, refresh_availability_horizon
    from .roadmap_planner import activate_low_energy_mode, replan_remaining_days

    rules = load_schedule_rules()
    is_holiday = target_date.weekday() >= 5

    if level is None and target_minutes is None:
        raise ValueError("Either level or target_minutes must be specified.")

    if level is not None:
        lvl = max(1, min(5, int(level)))
        spec = get_mode_spec(lvl, rules)
        final_minutes = int(target_minutes) if target_minutes is not None else int(spec["target_minutes"])
    else:
        final_minutes = max(15, int(target_minutes or 150))
        lvl = nearest_level_for_minutes(final_minutes, is_holiday=is_holiday, rules=rules)
        spec = get_mode_spec(lvl, rules)

    mode_name = spec["name"]
    if target_minutes is not None and final_minutes != int(spec["target_minutes"]):
        mode_name = f"{spec['name']}・カスタム"

    db.backup(reason=f"capacity_override_{target_date.isoformat()}")
    ov = db.save_capacity_override(
        plan_date=target_date,
        level=lvl,
        mode_name=mode_name,
        target_minutes=final_minutes,
        source=source,
        note=note,
        hint_events=hint_events,
    )

    refresh_availability_horizon(db, target_date, horizon_days=14)
    plan_res = generate_study_plan(db, start_date=target_date, create_backup=False)

    # Recalculate active study roadmaps for target_date
    roadmap_updates: list[dict[str, Any]] = []
    if final_minutes <= 30:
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

    if roadmap_updates:
        plan_res = generate_study_plan(db, start_date=target_date, create_backup=False)

    missions = plan_res["today_plans"]
    d_label = f"{target_date.month}/{target_date.day}"
    mission_lines = [
        f"- {'⭐ ' if m.get('is_first_step') else ''}**{m['task_title']}**（{format_minutes_ja(m['allocated_minutes'])}）"
        for m in missions
    ] or ["- 割当タスクなし"]
    rm_lines = [
        f"- 📖 **{u['subject_name']}**: {u['range_label']}（目安 {format_minutes_ja(u['estimated_minutes'])}）"
        for u in roadmap_updates
    ]
    rm_block = ("\n\n**テスト勉強範囲の再計算**\n" + "\n".join(rm_lines)) if rm_lines else ""

    headline = custom_headline or (
        f"🎛️ **{d_label} の余力を `{mode_name}（{format_minutes_detail(final_minutes)}）` に変更し、即再計算しました！**"
    )
    reply = (
        f"{headline}\n\n"
        f"**再計算後のミッション**\n"
        + "\n".join(mission_lines)
        + rm_block
    )

    return {
        "override": ov,
        "target_date": target_date.isoformat(),
        "level": lvl,
        "mode_name": mode_name,
        "target_minutes": final_minutes,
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
    Unified entrypoint for Discord / chat capacity updates:
      - 5-tier shortcuts & mode names ("1".."5", "明日はバタバタ日", "今日ムリ")
      - Explicit minutes/hours ("明日は120分くらい", "今日は45分だけ")
      - Natural-language schedule hints ("明日は3限まで授業で18時からバイト", "明日は昼から友達と遊ぶ")
      - Reset ("余力リセット")
    """
    rules = load_schedule_rules()
    parsed = parse_capacity_or_schedule_input(raw_text, now=now, rules=rules)
    if not parsed.get("matched"):
        return {"matched": False}

    action = parsed["action"]
    target_date: date = parsed["target_date"]
    d_label = f"{target_date.month}/{target_date.day}"

    if action == "reset":
        db.backup(reason="capacity_override_clear")
        db.clear_capacity_override(target_date)
        from .planner import generate_study_plan, refresh_availability_horizon

        avails = refresh_availability_horizon(db, target_date, horizon_days=14)
        generate_study_plan(db, start_date=target_date, create_backup=False)
        av = avails[target_date]
        return {
            "matched": True,
            "action": "reset",
            "target_date": target_date.isoformat(),
            "roadmap_ids": [],
            "reply": (
                f"🔄 **{d_label} の手動指定を解除し、カレンダー自動推定に戻しました**\n"
                f"・推定モード: **{av['capacity_mode']}（{format_minutes_detail(av['available_minutes'])}）**"
            ),
        }

    if action == "mode_override":
        res = apply_capacity_override(
            db,
            target_date=target_date,
            level=int(parsed["level"]),
            source="Discord",
            note=parsed["raw_text"],
        )
        return {"matched": True, "action": "override", **res}

    if action == "minutes_override":
        t_min = int(parsed["target_minutes"])
        res = apply_capacity_override(
            db,
            target_date=target_date,
            target_minutes=t_min,
            source="Discord",
            note=parsed["raw_text"],
        )
        return {"matched": True, "action": "minutes_override", **res}

    # action == "schedule_hint"
    hint_events: list[dict[str, Any]] = parsed.get("hint_events", [])
    existing_events = db.list_calendar_events(target_date, target_date)
    combined = list(existing_events)
    if parsed.get("is_explicit_free_day"):
        # User explicitly declared a free day -> ignore calendar clutter for estimate
        combined = []
    else:
        existing_sigs = {(e.get("summary", ""), e.get("start_at", "")[:16]) for e in combined}
        for he in hint_events:
            sig = (he.get("summary", ""), he.get("start_at", "")[:16])
            if sig not in existing_sigs:
                combined.append(he)

    est = estimate_daily_capacity(target_date=target_date, events=combined, rules=rules, override=None)
    lvl = int(est["capacity_level"])
    est_min = int(est["available_minutes"])
    mode_name = est["capacity_mode"]

    if parsed.get("is_explicit_free_day"):
        parsed_summary = "予定なし（フリー）"
    else:
        parts = []
        for he in hint_events:
            if he.get("all_day"):
                parts.append(f"終日 {he['summary']}")
            else:
                parts.append(f"{he['start_at'][11:16]}-{he['end_at'][11:16]} {he['summary']}")
        parsed_summary = " / ".join(parts)

    headline = (
        f"🗓️ **{d_label} の予定を受け取り、使える時間を自動計算しました！**\n"
        f"・読み取った予定: {parsed_summary}\n"
        f"・移動・ご飯・休憩の余白を考慮した使える目安: **{mode_name}（{format_minutes_detail(est_min)}）**\n"
        f"（※体感と違えば「{d_label[0:0]}明日は120分くらい」「明日はバタバタ日」等でいつでも上書きできます）"
    )
    res = apply_capacity_override(
        db,
        target_date=target_date,
        level=lvl,
        target_minutes=est_min,
        source="Discord予定申告",
        note=parsed["raw_text"],
        hint_events=hint_events,
        custom_headline=headline,
    )
    return {
        "matched": True,
        "action": "schedule_hint",
        "parsed_events": hint_events,
        "estimated_capacity": est,
        **res,
    }

"""
Deterministic detailed exam study roadmap planner.

Features:
- Multi-round study design (1st/2nd/3rd round procedures + milestone deadlines)
- Automatic buffer days (weekly buffer day + 2 days before exam)
- Free-time weighted daily page/problem range allocation using calendar availability
- Low-energy day mode (<= 25 min minimum menu) with automatic remaining-day replanning
- Extraction of today's scope for existing DB② (`今日の勉強法ガイド`) and 07:30 briefing
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from .config import (
    load_notebook_prompts_config,
    load_roadmap_rules,
    today_jst,
)
from .db import PlannerDB
from .study_advisor import recommend_study_method

UNIT_LABELS = {
    "page": ("P.", "ページ"),
    "problem": ("問", "問"),
    "chapter": ("第", "章"),
}


def format_unit_range(unit_type: str, start: int | None, end: int | None) -> str:
    """Format a numeric unit range into readable Japanese notation."""
    if start is None or end is None:
        return "総復習・調整"
    if unit_type == "page":
        return f"P.{start}" if start == end else f"P.{start}〜P.{end}"
    if unit_type == "problem":
        return f"問{start}" if start == end else f"問{start}〜問{end}"
    if unit_type == "chapter":
        return f"第{start}章" if start == end else f"第{start}〜{end}章"
    return f"{start}〜{end}"


def _build_default_goals(
    subject_name: str,
    unit_type: str,
    total_units: int,
    goal_text: str,
    rounds_count: int,
) -> list[dict[str, Any]]:
    """Create concrete To-Do checklist goals tailored to the subject & scope."""
    profile = recommend_study_method(
        title=subject_name,
        category="大学自習復習",
        item_type="勉強テーマ",
    )
    full_range = format_unit_range(unit_type, 1, total_units)
    goals = [
        {"text": f"1周目完了：{full_range} の全体像と基本定義・用語を一通り確認する", "checked": False},
        {"text": f"つまずき・×印の洗い出し：自力で解けない箇所をすべて×印メモへ記録する", "checked": False},
    ]
    if profile["profile_id"] == "acoustics_math_physics":
        goals.append({"text": f"{subject_name} の主要公式・導出手順を白紙から再現できる", "checked": False})
    elif profile["profile_id"] == "report_writing_id":
        goals.append({"text": f"{subject_name} の論点構成と記述テンプレートを時間内に書き切れる", "checked": False})
    else:
        goals.append({"text": f"{subject_name} の重要用語・典型問題を答えを見ずに想起できる", "checked": False})

    if rounds_count >= 2:
        goals.append({"text": "2周目以降で×印リストをすべて自力正解（○）へ変える", "checked": False})
    if goal_text:
        goals.append({"text": f"最終到達目標の達成：{goal_text}", "checked": False})
    else:
        goals.append({"text": "テスト2日前の予備日までに過去問・総合演習を通しで1回解く", "checked": False})
    return goals


def _select_buffer_dates(
    start_date: date,
    exam_date: date,
    rounds_count: int,
    rules: dict[str, Any],
) -> dict[date, str]:
    """Select automatic weekly buffer day + 2-days-before-exam buffer day safely."""
    last_study_day = exam_date - timedelta(days=1)
    if last_study_day < start_date:
        return {}

    all_days = [
        start_date + timedelta(days=i)
        for i in range((last_study_day - start_date).days + 1)
    ]
    total_days = len(all_days)
    buffers: dict[date, str] = {}

    min_pre = int(rules.get("min_study_days_for_pre_exam_buffer", 4))
    min_weekly = int(rules.get("min_study_days_for_weekly_buffer", 6))
    pre_offset = int(rules.get("pre_exam_buffer_days_before", 2))
    weekly_wd = int(rules.get("weekly_buffer_weekday", 6))  # Sunday = 6

    # 1. Pre-exam buffer (2 days before exam)
    if total_days >= min_pre:
        pre_day = exam_date - timedelta(days=pre_offset)
        if start_date < pre_day <= last_study_day:
            buffers[pre_day] = "予備日（テスト2日前バッファ：遅れ回収＆×印総復習）"

    # 2. Weekly buffer day (e.g. Sunday), ensuring enough study days remain for all rounds
    if total_days >= min_weekly:
        for d in all_days:
            if d == start_date or d in buffers:
                continue
            if d.weekday() == weekly_wd:
                remaining_study = total_days - (len(buffers) + 1)
                if remaining_study >= max(rounds_count, 3):
                    buffers[d] = "予備日（週次バッファ：未消化回収＆弱点見直し）"

    return buffers


def _split_days_into_rounds(
    study_days: list[date],
    start_round: int,
    total_rounds: int,
    rules: dict[str, Any],
) -> list[tuple[int, list[date]]]:
    """Partition non-buffer study days across remaining rounds using configured ratios."""
    rem_rounds = list(range(start_round, total_rounds + 1))
    if not study_days or not rem_rounds:
        return []

    if len(study_days) <= len(rem_rounds):
        # Fewer study days than remaining rounds: assign 1 day per round up to available days
        out: list[tuple[int, list[date]]] = []
        for idx, d in enumerate(study_days):
            r_no = rem_rounds[min(idx, len(rem_rounds) - 1)]
            out.append((r_no, [d]))
        return out

    ratios_map = rules.get("round_day_ratios", {})
    base_ratios = ratios_map.get(str(len(rem_rounds)))
    if not base_ratios or len(base_ratios) != len(rem_rounds):
        base_ratios = [1.0 / len(rem_rounds)] * len(rem_rounds)

    counts = [max(1, int(round(len(study_days) * r))) for r in base_ratios]
    diff = len(study_days) - sum(counts)
    idx = 0
    while diff != 0:
        if diff > 0:
            counts[idx % len(counts)] += 1
            diff -= 1
        else:
            pos = idx % len(counts)
            if counts[pos] > 1:
                counts[pos] -= 1
                diff += 1
        idx += 1

    result: list[tuple[int, list[date]]] = []
    cursor = 0
    for r_no, cnt in zip(rem_rounds, counts):
        result.append((r_no, study_days[cursor : cursor + cnt]))
        cursor += cnt
    return result


def _distribute_units_by_weights(
    start_unit: int,
    end_unit: int,
    weights: list[int],
) -> list[tuple[int, int] | None]:
    """Distribute integer unit range [start_unit, end_unit] across days weighted by free time."""
    n = len(weights)
    if n == 0 or start_unit > end_unit:
        return [None] * n

    total = end_unit - start_unit + 1
    safe_weights = [max(1, int(w)) for w in weights]
    sum_w = sum(safe_weights)

    # Ideal quotas, ensuring every day gets at least 1 if total >= n
    allocs = [0] * n
    if total >= n:
        for i in range(n):
            allocs[i] = max(1, int(math.floor(total * safe_weights[i] / sum_w)))
        rem = total - sum(allocs)
        order = sorted(range(n), key=lambda i: (-safe_weights[i], i))
        k = 0
        while rem > 0:
            allocs[order[k % n]] += 1
            rem -= 1
            k += 1
        while rem < 0:
            pos = order[k % n]
            if allocs[pos] > 1:
                allocs[pos] -= 1
                rem += 1
            k += 1
    else:
        # Fewer remaining units than days: assign 1 unit to highest-weight earliest days
        order = sorted(range(n), key=lambda i: (-safe_weights[i], i))[:total]
        for i in sorted(order):
            allocs[i] = 1

    ranges: list[tuple[int, int] | None] = []
    cur = start_unit
    for count in allocs:
        if count <= 0 or cur > end_unit:
            ranges.append(None)
        else:
            hi = min(end_unit, cur + count - 1)
            ranges.append((cur, hi))
            cur = hi + 1
    return ranges


def _build_low_energy_menu(
    unit_type: str,
    r_start: int | None,
    r_end: int | None,
    weak_points: list[dict[str, Any]],
    rules: dict[str, Any],
) -> str:
    """Create a <=25 min minimum study menu for fatigued/low-energy days."""
    max_min = int(rules.get("low_energy_max_minutes", 25))
    frac = float(rules.get("low_energy_unit_fraction", 0.25))
    unresolved = [w["item_label"] for w in weak_points if not w.get("resolved")]

    if r_start is not None and r_end is not None:
        span = r_end - r_start + 1
        mini_count = max(1, min(span, math.ceil(span * frac)))
        mini_range = format_unit_range(unit_type, r_start, r_start + mini_count - 1)
        if unresolved:
            return f"【低エネルギー{max_min}分】{mini_range} の要点確認＋×印「{unresolved[0]}」を1回見直すだけ"
        return f"【低エネルギー{max_min}分】{mini_range} の見出し・例題1つだけ確認して終了OK"

    if unresolved:
        return f"【低エネルギー{max_min}分】×印「{unresolved[0]}」だけ軽く解説を読み直す"
    return f"【低エネルギー{max_min}分】ノート・重要公式を15分だけ眺めて休息優先"


def _compute_schedule_rows(
    db: PlannerDB,
    subject_name: str,
    exam_date: date,
    unit_type: str,
    total_units: int,
    rounds_count: int,
    start_date: date,
    current_round: int,
    current_unit: int,
    weak_points: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build round_plan metadata (procedures + milestone deadlines) and daily rows."""
    rules = load_roadmap_rules()
    last_study_day = exam_date - timedelta(days=1)
    if last_study_day < start_date:
        last_study_day = start_date

    all_days = [
        start_date + timedelta(days=i)
        for i in range((last_study_day - start_date).days + 1)
    ]
    buffers = _select_buffer_dates(start_date, exam_date, rounds_count, rules)
    study_days = [d for d in all_days if d not in buffers]
    if not study_days:
        buffers = {}
        study_days = list(all_days)

    round_partitions = _split_days_into_rounds(study_days, current_round, rounds_count, rules)
    round_templates = rules.get("round_templates", {})
    min_per_unit = int(rules.get("minutes_per_unit", {}).get(unit_type, 5))
    speed_mults = rules.get("round_speed_multiplier", {})
    unresolved_wp = [w["item_label"] for w in weak_points if not w.get("resolved")]

    # Day -> weight from iPhone calendar / Discord availability cache (minutes)
    weights_by_date: dict[date, int] = {}
    for d in all_days:
        avail = db.get_daily_availability(d)
        weights_by_date[d] = max(30, int(avail["available_minutes"])) if avail else 150

    day_map: dict[date, dict[str, Any]] = {}
    round_plan: list[dict[str, Any]] = []

    for r_no, r_days in round_partitions:
        tpl = round_templates.get(str(r_no), round_templates.get("3", {}))
        r_title = tpl.get("title", f"{r_no}周目")
        r_proc = tpl.get("procedure", "範囲を進めて×印を記録する。")
        mult = float(speed_mults.get(str(r_no), 0.7))

        r_start_unit = (current_unit + 1) if (r_no == current_round and current_unit < total_units) else 1
        if r_no == current_round and current_unit >= total_units:
            r_start_unit = 1

        r_weights = [weights_by_date[d] for d in r_days]
        slices = _distribute_units_by_weights(r_start_unit, total_units, r_weights)

        round_plan.append(
            {
                "round_no": r_no,
                "title": r_title,
                "start_date": r_days[0].isoformat(),
                "milestone_deadline": r_days[-1].isoformat(),
                "study_days_count": len(r_days),
                "procedure": r_proc,
            }
        )

        for d, rng in zip(r_days, slices):
            r_s, r_e = rng if rng else (None, None)
            base_label = format_unit_range(unit_type, r_s, r_e)
            if r_no >= 3 and unresolved_wp:
                wp_preview = "・".join(unresolved_wp[:3])
                range_label = f"×印({wp_preview})＋{base_label}"
            else:
                range_label = base_label

            unit_cnt = (r_e - r_s + 1) if (r_s is not None and r_e is not None) else 2
            est_min = max(25, min(180, int(round(unit_cnt * min_per_unit * mult / 5.0)) * 5))
            low_menu = _build_low_energy_menu(unit_type, r_s, r_e, weak_points, rules)

            day_map[d] = {
                "plan_date": d.isoformat(),
                "round_no": r_no,
                "range_start": r_s,
                "range_end": r_e,
                "range_label": range_label,
                "study_procedure": f"[{r_title}] {r_proc}",
                "estimated_minutes": est_min,
                "is_buffer_day": False,
                "low_energy_menu": low_menu,
                "status": "予定",
                "note": "",
            }

    # Add buffer day rows
    for b_date, b_desc in buffers.items():
        # Determine surrounding round number
        active_r = current_round
        for rp in round_plan:
            if rp["start_date"] <= b_date.isoformat() <= rp["milestone_deadline"]:
                active_r = rp["round_no"]
                break
        wp_note = f"（優先×印: {'・'.join(unresolved_wp[:3])}）" if unresolved_wp else ""
        day_map[b_date] = {
            "plan_date": b_date.isoformat(),
            "round_no": active_r,
            "range_start": None,
            "range_end": None,
            "range_label": f"予備日（遅れ回収・×印復習）{wp_note}",
            "study_procedure": b_desc,
            "estimated_minutes": 50,
            "is_buffer_day": True,
            "low_energy_menu": "【低エネルギー25分】予備日なので休息優先。余裕があれば×印を1問だけ見直す。",
            "status": "予定",
            "note": "自動設定バッファ日",
        }

    ordered_rows = [day_map[d] for d in sorted(day_map.keys())]
    return round_plan, ordered_rows


def create_or_update_roadmap(
    db: PlannerDB,
    term_name: str,
    subject_name: str,
    exam_date: date,
    total_units: int,
    unit_type: str = "page",
    rounds_count: int = 3,
    goal_text: str = "",
    task_id: str | None = None,
    notebook_id: str = "",
    notebook_url: str = "",
    start_date: date | None = None,
    create_backup: bool = True,
) -> dict[str, Any]:
    """Create or regenerate a complete subject exam roadmap in SQLite."""
    if create_backup:
        db.backup(reason="roadmap_create")

    start = start_date or today_jst()
    existing = db.find_roadmap_by_subject(subject_name, term_name)
    current_round = existing["current_round"] if existing else 1
    current_unit = existing["current_unit"] if existing else 0
    weak_points = db.list_weak_points(existing["id"]) if existing else []

    goals = (
        existing["goals"]
        if (existing and existing.get("goals"))
        else _build_default_goals(subject_name, unit_type, total_units, goal_text, rounds_count)
    )

    round_plan, day_rows = _compute_schedule_rows(
        db=db,
        subject_name=subject_name,
        exam_date=exam_date,
        unit_type=unit_type,
        total_units=total_units,
        rounds_count=rounds_count,
        start_date=start,
        current_round=current_round,
        current_unit=current_unit,
        weak_points=weak_points,
    )

    roadmap, created = db.upsert_roadmap(
        {
            "term_name": term_name,
            "subject_name": subject_name,
            "task_id": task_id if task_id is not None else (existing.get("task_id") if existing else None),
            "exam_date": exam_date.isoformat(),
            "goal_text": goal_text or (existing.get("goal_text", "") if existing else ""),
            "unit_type": unit_type,
            "total_units": total_units,
            "current_unit": current_unit,
            "current_round": current_round,
            "rounds_count": rounds_count,
            "round_plan": round_plan,
            "goals": goals,
            "notebook_id": notebook_id or (existing.get("notebook_id", "") if existing else ""),
            "notebook_url": notebook_url or (existing.get("notebook_url", "") if existing else ""),
            "status": "進行中",
        }
    )

    saved_days = db.replace_roadmap_days_from(roadmap["id"], start, day_rows, preserve_completed=True)
    db.export_dashboard_snapshot()
    return {
        "created": created,
        "roadmap": roadmap,
        "days": saved_days,
        "weak_points": db.list_weak_points(roadmap["id"]),
    }


def replan_remaining_days(
    db: PlannerDB,
    roadmap_id: str,
    from_date: date | None = None,
    create_backup: bool = True,
    assumed_completed_unit: int | None = None,
) -> dict[str, Any]:
    """Recompute remaining daily ranges from `from_date` onward after progress or fatigue."""
    roadmap = db.get_roadmap(roadmap_id)
    if not roadmap:
        raise KeyError(f"Roadmap not found: {roadmap_id}")

    if create_backup:
        db.backup(reason="roadmap_replan")

    start = from_date or today_jst()
    exam_d = date.fromisoformat(roadmap["exam_date"])
    weak_points = db.list_weak_points(roadmap_id)

    cur_round = int(roadmap["current_round"])
    cur_unit = int(assumed_completed_unit if assumed_completed_unit is not None else roadmap["current_unit"])
    total_units = int(roadmap["total_units"])
    rounds_count = int(roadmap["rounds_count"])

    # Advance round automatically if current round finished all units
    if cur_unit >= total_units and cur_round < rounds_count:
        cur_round += 1
        cur_unit = 0
        if assumed_completed_unit is None:
            roadmap, _ = db.upsert_roadmap(
                {"id": roadmap_id, "current_round": cur_round, "current_unit": cur_unit}
            )

    round_plan, day_rows = _compute_schedule_rows(
        db=db,
        subject_name=roadmap["subject_name"],
        exam_date=exam_d,
        unit_type=roadmap["unit_type"],
        total_units=total_units,
        rounds_count=rounds_count,
        start_date=start,
        current_round=cur_round,
        current_unit=cur_unit,
        weak_points=weak_points,
    )

    roadmap, _ = db.upsert_roadmap({"id": roadmap_id, "round_plan": round_plan})
    saved_days = db.replace_roadmap_days_from(roadmap_id, start, day_rows, preserve_completed=True)
    db.export_dashboard_snapshot()
    return {
        "roadmap": roadmap,
        "days": saved_days,
        "weak_points": weak_points,
    }


def activate_low_energy_mode(
    db: PlannerDB,
    target_date: date,
    roadmap_id: str | None = None,
) -> list[dict[str, Any]]:
    """
    Shrink today's roadmap allocation(s) to <= 25 min minimum menu and automatically
    redistribute remaining scope across upcoming days starting tomorrow.
    """
    db.backup(reason="low_energy_mode")
    rules = load_roadmap_rules()
    max_min = int(rules.get("low_energy_max_minutes", 25))
    frac = float(rules.get("low_energy_unit_fraction", 0.25))

    today_rows = db.list_roadmap_days(roadmap_id=roadmap_id, plan_date=target_date)
    adjusted: list[dict[str, Any]] = []

    for row in today_rows:
        rid = row["roadmap_id"]
        rm = db.get_roadmap(rid)
        if not rm or row["status"] == "完了":
            continue

        r_s = row.get("range_start")
        r_e = row.get("range_end")
        if r_s is not None and r_e is not None:
            span = r_e - r_s + 1
            mini_count = max(1, min(span, math.ceil(span * frac)))
            new_end = r_s + mini_count - 1
            new_label = f"【低エネルギー】{format_unit_range(rm['unit_type'], r_s, new_end)}"
        else:
            new_end = r_e
            new_label = "【低エネルギー】×印1問の見直しのみ"

        updated_day = db.update_roadmap_day(
            rid,
            target_date,
            {
                "range_end": new_end,
                "range_label": new_label,
                "study_procedure": row["low_energy_menu"],
                "estimated_minutes": min(max_min, int(row["estimated_minutes"] or max_min)),
                "status": "進行中",
                "note": "低エネルギー日モード（25分以内へ自動縮小・残りは翌日以降へ再配分）",
            },
        )
        replan_res = replan_remaining_days(
            db,
            roadmap_id=rid,
            from_date=target_date + timedelta(days=1),
            create_backup=False,
            assumed_completed_unit=new_end if new_end is not None else int(rm["current_unit"]),
        )
        adjusted.append(
            {
                "roadmap_id": rid,
                "subject_name": rm["subject_name"],
                "today": updated_day,
                "tomorrow": next(
                    (d for d in replan_res["days"] if d["plan_date"] == (target_date + timedelta(days=1)).isoformat()),
                    None,
                ),
            }
        )

    db.export_dashboard_snapshot()
    return adjusted


def build_notebook_prompts(
    roadmap: dict[str, Any],
    today_row: dict[str, Any] | None,
    weak_points: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Build 1-click copyable Gemini Notebook prompts populated with subject & ×-mark context."""
    cfg = load_notebook_prompts_config()
    today_range = (
        today_row["range_label"]
        if today_row and today_row.get("range_label")
        else format_unit_range(roadmap["unit_type"], 1, roadmap["total_units"])
    )
    unresolved = [w for w in weak_points if not w.get("resolved")]
    if unresolved:
        wp_bullets = "\n".join(
            f"- {w['item_label']}" + (f"（{w['detail']}）" if w.get("detail") else "")
            for w in unresolved
        )
    else:
        wp_bullets = "- （まだ登録なし：学習中に解けなかった問題や用語を追記してください）"

    ctx = {
        "subject": roadmap["subject_name"],
        "exam_date": roadmap["exam_date"],
        "goal": roadmap.get("goal_text") or "試験範囲の確実な定着・高得点",
        "today_range": today_range,
        "weak_points_bullets": wp_bullets,
    }
    out: list[dict[str, str]] = []
    for p in cfg.get("prompts", []):
        out.append(
            {
                "id": p["id"],
                "title": p["title"],
                "prompt": p["template"].format(**ctx),
            }
        )
    return out


def build_today_roadmap_overlays(
    db: PlannerDB,
    target_date: date,
) -> list[dict[str, Any]]:
    """Extract today's concise roadmap entries for DB② (`今日の勉強法ガイド`) & 07:30 briefing."""
    rows = db.list_roadmap_days(plan_date=target_date)
    overlays: list[dict[str, Any]] = []
    for row in rows:
        wps = db.list_weak_points(row["roadmap_id"], include_resolved=False)
        wp_labels = [w["item_label"] for w in wps[:3]]
        buf_tag = "【予備日】" if row["is_buffer_day"] else f"【{row['round_no']}周目】"
        wp_suffix = f"｜×印注意: {', '.join(wp_labels)}" if wp_labels else ""
        guide_line = (
            f"{buf_tag} {row['range_label']}（目安{row['estimated_minutes']}分）"
            f"｜手順: {row['study_procedure']}{wp_suffix}"
        )
        overlays.append(
            {
                "roadmap_id": row["roadmap_id"],
                "term_name": row["term_name"],
                "subject_name": row["subject_name"],
                "task_id": row.get("task_id"),
                "exam_date": row["exam_date"],
                "round_no": row["round_no"],
                "range_label": row["range_label"],
                "study_procedure": row["study_procedure"],
                "estimated_minutes": row["estimated_minutes"],
                "is_buffer_day": row["is_buffer_day"],
                "low_energy_menu": row["low_energy_menu"],
                "status": row["status"],
                "notebook_url": row.get("notebook_url", ""),
                "weak_points": wp_labels,
                "daily_guide_line": guide_line,
            }
        )
    return overlays

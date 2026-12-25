"""Automatic study method & phased daily guide recommendation engine."""

from __future__ import annotations

from typing import Any

from .config import load_study_methods_config


def recommend_study_method(
    title: str,
    category: str,
    item_type: str,
    subcategory: str | None = None,
    volume_note: str = "",
    raw_input: str = "",
) -> dict[str, Any]:
    """Select the best-fit study/execution method profile for a task or study theme."""
    cfg = load_study_methods_config()
    text = " ".join(part for part in (title, category, subcategory or "", volume_note, raw_input) if part).lower()

    best_profile = None
    best_score = -1

    for profile in cfg.get("profiles", []):
        score = 0
        if category in profile.get("categories", []):
            score += 3
        for kw in profile.get("keywords", []):
            if kw.lower() in text:
                score += 2
        if profile["id"] == "report_writing_id" and any(w in text for w in ("レポート", "小論文", "スライド", "プレゼン", "プロトタイプ")):
            score += 6
        if profile["id"] == "acoustics_math_physics" and item_type == "勉強テーマ" and any(w in text for w in ("音響", "物理", "数学", "フーリエ", "信号処理")):
            score += 5
        if item_type == "勉強テーマ" and profile["id"] in ("acoustics_math_physics", "memorization_recall"):
            score += 1
        if score > best_score and score >= 3:
            best_score = score
            best_profile = profile

    chosen = best_profile or cfg["fallback"]
    return {
        "profile_id": chosen["id"],
        "label": chosen["label"],
        "overall_method": chosen["overall_method"],
        "phases": chosen["phases"],
    }


def build_daily_study_guide(
    task: dict[str, Any],
    allocated_pomodoros: int,
    remaining_days: int | None,
) -> str:
    """Generate a concrete, phase-aware daily study guide for a mission."""
    profile = recommend_study_method(
        title=task["title"],
        category=task["category"],
        item_type=task["item_type"],
        subcategory=task.get("subcategory"),
        volume_note=task.get("volume_note", ""),
        raw_input=task.get("raw_input", ""),
    )
    est = max(1, int(task.get("estimated_pomodoros", 1)))
    comp = max(0, int(task.get("completed_pomodoros", 0)))
    ratio = comp / est

    if ratio >= 0.7 or (remaining_days is not None and remaining_days <= 1):
        phase_key = "final"
        phase_label = "仕上げ"
    elif ratio >= 0.3:
        phase_key = "middle"
        phase_label = "本作業"
    else:
        phase_key = "early"
        phase_label = "着手・土台"

    phase_action = profile["phases"][phase_key]
    mins = allocated_pomodoros * 25
    vol_suffix = f"（範囲目安: {task['volume_note']}）" if task.get("volume_note") else ""
    return f"[{profile['label']} / {phase_label}] {phase_action}（今日 {allocated_pomodoros}ポモ={mins}分）{vol_suffix}"

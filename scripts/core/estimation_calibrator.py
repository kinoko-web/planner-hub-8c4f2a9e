"""
Deterministic estimation error calibrator (minute-based).

- Records ratio (`actual_completed_minutes / initial_estimated_minutes`) upon task completion.
- Once >= 3 recent completed tasks exist for a category (fallback: item_type),
  computes the outlier-resistant median multiplier clamped strictly to [0.7, 2.0].
- Automatically adjusts initial minute estimates (rounded to 15-min steps) on new task intake.
"""

from __future__ import annotations

import statistics
from typing import Any

from .db import PlannerDB

MIN_SAMPLES = 3
HISTORY_WINDOW = 15
MIN_FACTOR = 0.7
MAX_FACTOR = 2.0
ROUND_STEP_MINUTES = 15


def round_to_step_minutes(minutes: float, step: int = ROUND_STEP_MINUTES) -> int:
    """Round a positive duration to clean 15-minute increments (minimum 15 min)."""
    return max(step, int(round(minutes / float(step))) * step)


def get_calibration_factor(
    db: PlannerDB,
    category: str,
    item_type: str,
    min_samples: int = MIN_SAMPLES,
    window: int = HISTORY_WINDOW,
) -> dict[str, Any]:
    """Return outlier-resistant median calibration factor clamped to [0.7, 2.0]."""
    cat_rows = db.list_estimation_history(category=category, limit=window)
    basis = ""
    rows: list[dict[str, Any]] = []

    if len(cat_rows) >= min_samples:
        rows = cat_rows
        basis = f"カテゴリ「{category}」直近{len(rows)}件"
    else:
        type_rows = db.list_estimation_history(item_type=item_type, limit=window)
        if len(type_rows) >= min_samples:
            rows = type_rows
            basis = f"種別「{item_type}」直近{len(rows)}件"

    if not rows:
        return {
            "applied": False,
            "factor": 1.0,
            "sample_count": len(cat_rows),
            "basis": "",
        }

    ratios = [float(r["ratio"]) for r in rows if float(r["ratio"]) > 0]
    if len(ratios) < min_samples:
        return {
            "applied": False,
            "factor": 1.0,
            "sample_count": len(ratios),
            "basis": "",
        }

    raw_median = statistics.median(ratios)
    clamped = max(MIN_FACTOR, min(MAX_FACTOR, raw_median))
    factor = round(clamped, 2)
    applied = abs(factor - 1.0) >= 0.05

    return {
        "applied": applied,
        "factor": factor,
        "raw_median": round(raw_median, 3),
        "sample_count": len(ratios),
        "basis": basis,
    }


def calibrate_minutes(
    db: PlannerDB,
    raw_minutes: int,
    category: str,
    item_type: str,
) -> dict[str, Any]:
    """Apply median calibration factor to a raw minute estimate."""
    raw = max(ROUND_STEP_MINUTES, int(raw_minutes))
    info = get_calibration_factor(db, category=category, item_type=item_type)
    if not info["applied"]:
        return {
            "applied": False,
            "raw_minutes": raw,
            "calibrated_minutes": raw,
            "factor": 1.0,
            "basis": "",
            "note": "",
        }

    factor = float(info["factor"])
    calibrated = round_to_step_minutes(raw * factor)
    factor_disp = f"{factor:.1f}"
    note = f"過去の実績（約{factor_disp}倍・{info['basis']}）をもとに見積もりました"
    return {
        "applied": True,
        "raw_minutes": raw,
        "calibrated_minutes": calibrated,
        "factor": factor,
        "basis": info["basis"],
        "note": note,
    }


def calibrate_pomodoros(
    db: PlannerDB,
    raw_pomodoros: int,
    category: str,
    item_type: str,
) -> dict[str, Any]:
    """Backward-compatible wrapper delegating to minute-based calibration."""
    res = calibrate_minutes(db, max(1, int(raw_pomodoros)) * 25, category, item_type)
    return {
        **res,
        "raw_pomodoros": max(1, int(raw_pomodoros)),
        "calibrated_pomodoros": max(1, (res["calibrated_minutes"] + 24) // 25),
    }

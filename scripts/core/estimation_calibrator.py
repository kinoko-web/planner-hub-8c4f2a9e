"""
Deterministic estimation error calibrator.

- Records ratio (`actual_completed_pomodoros / initial_estimated_pomodoros`) upon task completion.
- Once >= 3 recent completed tasks exist for a category (fallback: item_type),
  computes the outlier-resistant median multiplier clamped strictly to [0.7, 2.0].
- Automatically adjusts initial estimates on new task intake and supplies a subtle notice.
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from .db import PlannerDB

MIN_SAMPLES = 3
HISTORY_WINDOW = 15
MIN_FACTOR = 0.7
MAX_FACTOR = 2.0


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


def calibrate_pomodoros(
    db: PlannerDB,
    raw_pomodoros: int,
    category: str,
    item_type: str,
) -> dict[str, Any]:
    """Apply median calibration factor to a raw pomodoro estimate."""
    raw = max(1, int(raw_pomodoros))
    info = get_calibration_factor(db, category=category, item_type=item_type)
    if not info["applied"]:
        return {
            "applied": False,
            "raw_pomodoros": raw,
            "calibrated_pomodoros": raw,
            "factor": 1.0,
            "basis": "",
            "note": "",
        }

    factor = float(info["factor"])
    calibrated = max(1, int(math.ceil(raw * factor - 1e-9)))
    factor_disp = f"{factor:.1f}"
    note = f"過去の実績（約{factor_disp}倍・{info['basis']}）をもとに見積もりました"
    return {
        "applied": True,
        "raw_pomodoros": raw,
        "calibrated_pomodoros": calibrated,
        "factor": factor,
        "basis": info["basis"],
        "note": note,
    }

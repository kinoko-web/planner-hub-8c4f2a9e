#!/usr/bin/env python3
"""
End-to-End verification demo for:
  1. 4-tier flexible capacity modes (55% conservative conversion)
  2. Smart all-day event classification (heavy / partial / memo / ambiguous)
  3. 07:30 & 23:00 notifications showing mode badges, ambiguous event check, and 1-char guide
  4. Discord 1-character override (`1`..`4`, `今日ムリ`, `明日2`, `余力リセット`) with
     instant recalculation of both daily pomodoro allocations AND exam roadmap scope!
"""

from __future__ import annotations

import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.capacity import detect_and_handle_capacity_override
from scripts.core.config import DATA_DIR, JST
from scripts.core.db import PlannerDB
from scripts.core.planner import refresh_availability_horizon
from scripts.core.roadmap_planner import create_or_update_roadmap
from scripts.intake import intake_memo
from scripts.notify import prepare_and_send_notification


def run_capacity_demo() -> None:
    demo_dir = DATA_DIR / "demo" / "capacity"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)

    db = PlannerDB(db_path=demo_dir / "capacity_demo.db", backups_dir=demo_dir / "backups")

    base_day = date(2026, 12, 29)  # Tuesday
    # Create 5 realistic days testing every all-day event category + timed events
    events = [
        # Day 0 (12/29): Heavy all-day ("3研 ライブ本番") -> ほぼ無理日 (1 pomo)
        {
            "uid": "ev-heavy",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "3研 ライブ本番",
            "start_at": "2026-12-29T00:00:00+09:00",
            "end_at": "2026-12-30T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
        # Day 1 (12/30): Open day + Partial all-day ("友達とご飯") -> steps down 1 level (4->3 ふつう日)
        {
            "uid": "ev-partial",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "友達とご飯",
            "start_at": "2026-12-30T00:00:00+09:00",
            "end_at": "2026-12-31T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
        # Day 2 (12/31): Open day + Memo all-day ("バイト シフト提出締切") -> NO reduction (がっつり日)
        {
            "uid": "ev-memo",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "バイト シフト提出締切",
            "start_at": "2026-12-31T00:00:00+09:00",
            "end_at": "2027-01-01T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
        # Day 3 (01/01): Ambiguous all-day ("渋谷") + timed event -> flags gentle confirmation
        {
            "uid": "ev-ambig",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "渋谷",
            "start_at": "2027-01-01T00:00:00+09:00",
            "end_at": "2027-01-02T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
        {
            "uid": "ev-timed",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "ゼミ勉強会",
            "start_at": "2027-01-01T13:00:00+09:00",
            "end_at": "2027-01-01T17:00:00+09:00",
            "all_day": False,
            "source_type": "ics",
        },
    ]
    db.replace_calendar_events(events, "demo_cal", base_day, base_day + timedelta(days=7))
    avails = refresh_availability_horizon(db, base_day, horizon_days=5)

    print("=" * 72)
    print("STEP 1: 終日予定スマート判定＆5段階余力モード（分単位）検証")
    print("=" * 72)
    for offset in range(4):
        d = base_day + timedelta(days=offset)
        av = avails[d]
        print(
            f"- {d.isoformat()}: [{av['capacity_mode']}] 目安 {av['available_minutes']}分"
            f"｜理由: {av['capacity_reason']}"
            + (f"｜要確認終日: {av['ambiguous_all_day_events']}" if av["ambiguous_all_day_events"] else "")
        )

    assert avails[date(2026, 12, 29)]["capacity_level"] == 1  # ライブ本番 -> ほぼ無理日 (30分)
    assert avails[date(2026, 12, 30)]["capacity_level"] == 3  # 友達とご飯 -> 4->3 普通日 (150分)
    assert avails[date(2026, 12, 31)]["capacity_level"] == 4  # シフト提出締切 -> 減算なし がっつり日（平日）(210分)
    assert avails[date(2027, 1, 1)]["ambiguous_all_day_events"] == ["渋谷"]

    # Register sample tasks + an exam roadmap
    now_am = datetime(2027, 1, 1, 7, 35, tzinfo=JST)
    t1 = intake_memo(db, "1/5 23:59 音響信号処理 期末対策 150分", source="Discord", now=now_am)["task"]
    intake_memo(db, "1/3 23:59 IDレポート下書き 90分", source="Discord", now=now_am)
    create_or_update_roadmap(
        db,
        term_name="2026後期",
        subject_name="音響信号処理",
        exam_date=date(2027, 1, 10),
        total_units=90,
        unit_type="page",
        rounds_count=3,
        task_id=t1["id"],
        start_date=date(2027, 1, 1),
    )

    print("\n" + "=" * 72)
    print("STEP 2: 07:30 朝通知プレビュー（曖昧終日予定「渋谷」確認＋返信案内付き）")
    print("=" * 72)
    morning = prepare_and_send_notification(db, slot="morning", target_date=date(2027, 1, 1), channel="both", dry_run=True)
    print(morning["messages"]["discord"])
    assert "終日予定 「渋谷」" in morning["messages"]["discord"]
    assert "今日の予定や余力" in morning["messages"]["discord"]
    assert "ポモ" not in morning["messages"]["discord"]

    print("\n" + "=" * 72)
    print("STEP 3: Discord からの1文字上書き＆即時再計算テスト")
    print("=" * 72)
    # 07:40 AM -> bare `1` overrides TODAY (01/01) to ほぼ無理日 (30分) & shrinks roadmap to <=25 min!
    ov1 = detect_and_handle_capacity_override(db, "1", now=datetime(2027, 1, 1, 7, 40, tzinfo=JST))
    print("\n[07:40 返信: `1`]")
    print(ov1["reply"])
    assert ov1["matched"] and ov1["target_date"] == "2027-01-01" and ov1["target_minutes"] == 30
    assert sum(m["allocated_minutes"] for m in ov1["missions"]) <= 30

    # 23:05 PM -> bare `2` overrides TOMORROW (01/02) to バタバタ日 (90分)!
    ov2 = detect_and_handle_capacity_override(db, "2", now=datetime(2027, 1, 1, 23, 5, tzinfo=JST))
    print("\n[23:05 返信: `2`（23:00通知直後なので自動で翌日 01/02 を上書き）]")
    print(ov2["reply"])
    assert ov2["matched"] and ov2["target_date"] == "2027-01-02" and ov2["target_minutes"] == 90

    # Natural phrase `今日ムリ` -> level 1 today
    ov3 = detect_and_handle_capacity_override(db, "今日ムリ", now=datetime(2027, 1, 1, 14, 0, tzinfo=JST))
    assert ov3["matched"] and ov3["level"] == 1 and ov3["target_date"] == "2027-01-01"

    print("\n" + "=" * 72)
    print("STEP 4: 23:00 夜通知プレビュー（明日の余力モード反映＋予定申告案内＋ストリーク）")
    print("=" * 72)
    night = prepare_and_send_notification(db, slot="night", target_date=date(2027, 1, 1), channel="both", dry_run=True)
    print(night["messages"]["discord"])
    assert "バタバタ日" in night["messages"]["discord"]
    assert "明日の予定をひと言送る" in night["messages"]["discord"]
    assert "ポモ" not in night["messages"]["discord"]

    print("\n✅ 柔軟な5段階余力モード・終日予定スマート判定・Discord上書きのE2E検証完了！")


if __name__ == "__main__":
    run_capacity_demo()

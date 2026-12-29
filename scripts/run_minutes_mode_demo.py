#!/usr/bin/env python3
"""
Dedicated E2E verification demo for the 3-part upgrade:
  1. 5-tier flexible capacity modes (30 / 90 / 150 / 210 weekday / 240 weekend min)
     + smart 3-way all-day event classification
  2. Discord natural-language schedule hints for tomorrow's free time
     ("明日は3限まで授業で18時からバイト", "明日は昼から友達と遊ぶ", "明日18時からバイト",
      "明日は120分くらい", "明日はバタバタ日")
  3. Complete removal of pomodoro units across allocations, calibration, streaks (>=15m),
     Discord replies, and 07:30 / 18:00 / 23:00 notifications (asserts ZERO "ポモ" strings!).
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
from scripts.core.db import PlannerDB, format_minutes_detail
from scripts.core.planner import generate_study_plan, refresh_availability_horizon
from scripts.core.roadmap_planner import create_or_update_roadmap
from scripts.intake import intake_memo
from scripts.notify import prepare_and_send_notification


def _assert_no_pomodoro_wording(label: str, text: str) -> None:
    assert "ポモ" not in text, f"Unexpected pomodoro wording found in {label}:\n{text}"


def run_minutes_mode_demo() -> None:
    demo_dir = DATA_DIR / "demo" / "minutes_mode"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)

    db = PlannerDB(db_path=demo_dir / "minutes_demo.db", backups_dir=demo_dir / "backups")

    # Calendar timeline:
    # - 2026-12-29 (Tue, weekday): Heavy all-day ("3研 ライブ本番") -> ほぼ無理日 (30分)
    # - 2026-12-30 (Wed, weekday): Free weekday -> がっつり日（平日）(210分)
    # - 2026-12-31 (Thu, weekday): Partial all-day ("友達とご飯") -> 普通日 (150分)
    # - 2027-01-01 (Fri, weekday): Memo all-day ("バイト シフト提出締切") -> がっつり日（平日）(210分)
    # - 2027-01-02 (Sat, weekend): Free weekend -> がっつり日（休日）(240分)
    # - 2027-01-03 (Sun, weekend): Ambiguous all-day ("渋谷") -> flags gentle check
    # - 2027-01-04 (Mon, weekday): Target day for Discord natural-language schedule hints!
    base_day = date(2026, 12, 29)
    events = [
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
        {
            "uid": "ev-partial",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "友達とご飯",
            "start_at": "2026-12-31T00:00:00+09:00",
            "end_at": "2027-01-01T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
        {
            "uid": "ev-memo",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "バイト シフト提出締切",
            "start_at": "2027-01-01T00:00:00+09:00",
            "end_at": "2027-01-02T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
        {
            "uid": "ev-ambig",
            "recurrence_id": "",
            "calendar_name": "iPhone",
            "summary": "渋谷",
            "start_at": "2027-01-03T00:00:00+09:00",
            "end_at": "2027-01-04T00:00:00+09:00",
            "all_day": True,
            "source_type": "ics",
        },
    ]
    db.replace_calendar_events(events, "demo_cal", base_day, base_day + timedelta(days=10))
    avails = refresh_availability_horizon(db, base_day, horizon_days=8)

    print("=" * 72)
    print("TEST 1: 5段階余力モード（30 / 90 / 150 / 210平日 / 240休日）＆ 終日予定判定")
    print("=" * 72)
    for offset in range(6):
        d = base_day + timedelta(days=offset)
        av = avails[d]
        print(
            f"- {d.isoformat()} ({'土日' if d.weekday() >= 5 else '平日'}): "
            f"[{av['capacity_mode']}] {format_minutes_detail(av['available_minutes'])}"
            f"｜{av['capacity_reason']}"
            + (f"｜曖昧終日: {av['ambiguous_all_day_events']}" if av["ambiguous_all_day_events"] else "")
        )

    assert avails[date(2026, 12, 29)]["capacity_mode"] == "ほぼ無理日"
    assert avails[date(2026, 12, 29)]["available_minutes"] == 30
    assert avails[date(2026, 12, 30)]["capacity_mode"] == "がっつり日（平日）"
    assert avails[date(2026, 12, 30)]["available_minutes"] == 210
    assert avails[date(2026, 12, 31)]["capacity_mode"] == "普通日"
    assert avails[date(2026, 12, 31)]["available_minutes"] == 150
    assert avails[date(2027, 1, 1)]["capacity_mode"] == "がっつり日（平日）"
    assert avails[date(2027, 1, 1)]["available_minutes"] == 210
    assert avails[date(2027, 1, 2)]["capacity_mode"] == "がっつり日（休日）"
    assert avails[date(2027, 1, 2)]["available_minutes"] == 240
    assert avails[date(2027, 1, 3)]["ambiguous_all_day_events"] == ["渋谷"]

    # Register tasks in minutes + a study roadmap
    now_ref = datetime(2027, 1, 3, 22, 30, tzinfo=JST)
    t1_res = intake_memo(db, "1/6 23:59 音響信号処理 期末対策 3時間", source="Discord", now=now_ref)
    t2_res = intake_memo(db, "1/5 23:59 IDレポート下書き 90分", source="Discord", now=now_ref)
    t3_res = intake_memo(db, "1/5 18:00 3研 機材チェックリスト更新 45分", source="Discord", now=now_ref)
    _assert_no_pomodoro_wording("intake t1", t1_res["reply"])
    _assert_no_pomodoro_wording("intake t2", t2_res["reply"])
    _assert_no_pomodoro_wording("intake t3", t3_res["reply"])
    assert t1_res["task"]["estimated_minutes"] == 180
    assert t2_res["task"]["estimated_minutes"] == 90
    assert t3_res["task"]["estimated_minutes"] == 45

    create_or_update_roadmap(
        db,
        term_name="2026後期",
        subject_name="音響信号処理",
        exam_date=date(2027, 1, 12),
        total_units=90,
        unit_type="page",
        rounds_count=3,
        task_id=t1_res["task"]["id"],
        start_date=date(2027, 1, 3),
    )

    print("\n" + "=" * 72)
    print("TEST 2: Discord ひとこと予定申告 → 明日の使える時間を自動計算＆再配分")
    print("=" * 72)
    hint_cases = [
        ("明日18時からバイト", "普通日", 150),
        ("明日は3限まで授業で18時からバイト", "バタバタ日", 90),
        ("明日は昼から友達と遊ぶ", "バタバタ日", 90),
        ("明日は120分くらい", "普通日・カスタム", 120),
        ("明日はバタバタ日", "バタバタ日", 90),
    ]
    for msg_text, expected_mode, expected_min in hint_cases:
        res = detect_and_handle_capacity_override(db, msg_text, now=now_ref)
        print(f"\n[Discord入力] 「{msg_text}」")
        print(res["reply"])
        _assert_no_pomodoro_wording(f"discord reply ({msg_text})", res["reply"])
        assert res["matched"], f"Failed to match: {msg_text}"
        assert res["target_date"] == "2027-01-04"
        assert res["mode_name"] == expected_mode, f"Expected {expected_mode}, got {res['mode_name']}"
        assert res["target_minutes"] == expected_min, f"Expected {expected_min}, got {res['target_minutes']}"
        total_alloc = sum(int(m["allocated_minutes"]) for m in res["missions"])
        assert total_alloc <= expected_min

    # Re-apply "明日18時からバイト" so tomorrow's 07:30 briefing shows the Discord hint event + 150分 plan!
    final_hint = detect_and_handle_capacity_override(db, "明日18時からバイト", now=now_ref)
    assert final_hint["target_minutes"] == 150

    print("\n" + "=" * 72)
    print("TEST 3: 07:30 / 18:00 / 23:00 通知プレビュー（ポモ表記ゼロ検証）")
    print("=" * 72)
    # 07:30 on 2027-01-04 (day after user said "明日18時からバイト")
    morning_04 = prepare_and_send_notification(db, slot="morning", target_date=date(2027, 1, 4), channel="both", dry_run=True)
    print("\n--- [Discord 07:30 (「明日18時からバイト」反映後)] ---")
    print(morning_04["messages"]["discord"])
    _assert_no_pomodoro_wording("morning discord", morning_04["messages"]["discord"])
    _assert_no_pomodoro_wording("morning line", morning_04["messages"]["line"])
    assert "普通日" in morning_04["messages"]["discord"]
    assert "150分" in morning_04["messages"]["discord"]
    assert "18:00-22:00 バイト" in morning_04["messages"]["discord"]

    # Record 30 min completed on 2027-01-04 -> verifies >=15 min streak threshold!
    day_plans = db.list_daily_plans(date(2027, 1, 4), date(2027, 1, 4))
    assert day_plans
    db.update_daily_plan_progress(date(2027, 1, 4), day_plans[0]["task_id"], completed_minutes=30)
    db.update_task_progress(day_plans[0]["task_id"], add_completed_minutes=30)

    evening_04 = prepare_and_send_notification(db, slot="evening", target_date=date(2027, 1, 4), channel="both", dry_run=True)
    print("\n--- [Discord 18:00] ---")
    print(evening_04["messages"]["discord"])
    _assert_no_pomodoro_wording("evening discord", evening_04["messages"]["discord"])
    _assert_no_pomodoro_wording("evening line", evening_04["messages"]["line"])

    night_04 = prepare_and_send_notification(db, slot="night", target_date=date(2027, 1, 4), channel="both", dry_run=True)
    print("\n--- [Discord 23:00] ---")
    print(night_04["messages"]["discord"])
    _assert_no_pomodoro_wording("night discord", night_04["messages"]["discord"])
    _assert_no_pomodoro_wording("night line", night_04["messages"]["line"])
    assert "連続1日目" in night_04["messages"]["discord"]

    # Also verify a weekend がっつり日（休日）240分 morning notification
    generate_study_plan(db, start_date=date(2027, 1, 2), create_backup=False)
    morning_sat = prepare_and_send_notification(db, slot="morning", target_date=date(2027, 1, 2), channel="both", dry_run=True)
    print("\n--- [Discord 07:30 (土曜 がっつり日（休日）240分)] ---")
    print(morning_sat["messages"]["discord"])
    _assert_no_pomodoro_wording("sat morning discord", morning_sat["messages"]["discord"])
    assert "がっつり日（休日）" in morning_sat["messages"]["discord"]
    assert "240分" in morning_sat["messages"]["discord"]

    print("\n✅ 5段階余力・Discord予定申告・分単位完全統一（ポモ表記ゼロ）の全テストが通過しました！")


if __name__ == "__main__":
    run_minutes_mode_demo()

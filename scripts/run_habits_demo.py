#!/usr/bin/env python3
"""
End-to-End verification demo for the 4 new habit & calibration features:
  1. Streak (連続4日目) + Sunday 23:00 weekly achievement summary
  2. Chronic postponement (>=3 carryovers) detection at 18:00/23:00 + 3-option Discord replies (①/②/③ + backup)
  3. Recurring tasks (2 sample rules: monthly & weekly) + duplicate prevention + natural-language add/stop
  4. Estimation error calibration (>=3 completed samples -> outlier-resistant median clamped to 0.7..2.0)

Runs cleanly inside isolated `data/demo/habits/` without touching production DB or rules.
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.config import DATA_DIR, JST
from scripts.core.db import PlannerDB
from scripts.core.estimation_calibrator import get_calibration_factor
from scripts.core.planner import generate_study_plan
from scripts.core.recurring import (
    add_recurring_rule,
    detect_and_handle_recurring_command,
    generate_due_recurring_tasks,
)
from scripts.core.triage import detect_and_handle_triage_reply, find_chronic_postponed_tasks
from scripts.intake import intake_memo
from scripts.notify import prepare_and_send_notification
from scripts.sync_calendar import sync_calendars_readonly


def run_habits_demo() -> None:
    demo_dir = DATA_DIR / "demo" / "habits"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)

    db = PlannerDB(db_path=demo_dir / "habits_demo.db", backups_dir=demo_dir / "backups")
    rules_path = demo_dir / "recurring_rules.json"

    # Use Sunday 2026-12-27 so we also verify the Sunday 23:00 Weekly Summary!
    sunday = date(2026, 12, 27)
    demo_now = datetime(2026, 12, 27, 7, 25, tzinfo=JST)

    sync_calendars_readonly(
        db,
        start_date=sunday - timedelta(days=3),
        days=10,
        ics_files=[str(DATA_DIR / "samples" / "sample_calendar.ics")],
    )

    print("=" * 72)
    print("FEATURE 4: 見積もり誤差の自動補正（過去実績3件＋外れ値1件 → 中央値補正）")
    print("=" * 72)
    # Seed 4 completed tasks in `大学音響課題` with ratios: 1.25, 1.33, 1.50, and an extreme outlier 5.0
    # Median of [1.25, 1.3333, 1.5, 5.0] = 1.4167 -> ~1.4倍 (outlier-resistant & clamped to [0.7, 2.0])
    past_samples = [
        ("音響演習レポート1", 4, 5),   # 1.25x
        ("音響信号処理課題2", 3, 4),   # 1.33x
        ("フーリエ解析演習3", 2, 3),   # 1.50x
        ("音響実験トラブル回", 2, 10),  # 5.00x outlier
    ]
    for idx, (title, init_p, actual_p) in enumerate(past_samples, 1):
        r = intake_memo(
            db,
            raw_text=f"12/{20 + idx} {title} {init_p}ポモ",
            source="Antigravity",
            now=datetime(2026, 12, 20, 9, 0, tzinfo=JST),
        )
        tid = r["task"]["id"]
        # Record raw initial estimate and mark completed with actual_p
        db.save_task_estimation_meta(tid, init_p, init_p, 1.0, "")
        db.update_task_progress(tid, set_completed_pomodoros=actual_p, status="完了")

    cal_info = get_calibration_factor(db, category="大学音響課題", item_type="タスク")
    print(f"算出された補正係数: {cal_info}")
    assert cal_info["applied"] and 1.3 <= cal_info["factor"] <= 1.5

    # Now register a NEW `大学音響課題` task estimated at 4 pomodoros (100 min) -> auto-calibrated!
    new_acoustics = intake_memo(
        db,
        raw_text="12/30 23:59 音響フィルタ設計レポート 4ポモ",
        source="Discord",
        now=demo_now,
    )
    print("\n[新規タスク登録（自動補正適用）]")
    print(new_acoustics["reply"])
    assert new_acoustics["task"]["estimated_pomodoros"] > 4

    print("\n" + "=" * 72)
    print("FEATURE 3: 定期タスクの自動発生（ルール2件＋重複防止＋自然文追加/停止）")
    print("=" * 72)
    add_recurring_rule(
        {
            "id": "rec_shift_monthly",
            "title": "アルバイト シフト提出",
            "category": "家事バイト等その他",
            "item_type": "タスク",
            "priority": "高",
            "estimated_pomodoros": 1,
            "frequency": "monthly",
            "day_of_month": 28,
            "due_time": "23:59",
            "lead_days": 2,
            "active": True,
        },
        rules_path=rules_path,
    )
    add_recurring_rule(
        {
            "id": "rec_3ken_weekly",
            "title": "3研 定例ミーティング準備",
            "category": "サークル仕事",
            "subcategory": "3研",
            "item_type": "タスク",
            "priority": "中",
            "estimated_pomodoros": 2,
            "frequency": "weekly",
            "weekday": 0,  # Monday (2026-12-28 -> lead_days=1 matches Sunday 12/27!)
            "due_time": "18:00",
            "lead_days": 1,
            "active": True,
        },
        rules_path=rules_path,
    )

    gen1 = generate_due_recurring_tasks(db, target_date=sunday, rules_path=rules_path)
    gen2 = generate_due_recurring_tasks(db, target_date=sunday, rules_path=rules_path)
    print(f"1回目生成: {len(gen1['generated'])}件 ({[g['title'] for g in gen1['generated']]})")
    print(f"2回目再実行（重複防止確認）: 新規生成={len(gen2['generated'])}件, 重複スキップ={gen2['skipped_existing']}")
    assert len(gen1["generated"]) == 2 and len(gen2["generated"]) == 0

    nl_add = detect_and_handle_recurring_command(db, "毎月20日に家賃振込を追加", target_date=sunday, rules_path=rules_path)
    nl_stop = detect_and_handle_recurring_command(db, "定期タスク 家賃振込を停止", target_date=sunday, rules_path=rules_path)
    print(f"\n[自然文追加] {nl_add['reply']}")
    print(f"[自然文停止] {nl_stop['reply']}")
    assert nl_add["action"] == "added" and nl_stop["action"] == "stopped"

    print("\n" + "=" * 72)
    print("FEATURE 2: 先延ばし常習タスク（繰越3回以上）の検出＆18:00通知＆①②③仕分け")
    print("=" * 72)
    # Create 2 tasks with 3+ carryovers
    stalled_a = intake_memo(db, "12/29 23:59 ID課題スライド構成メモ 3ポモ", source="Discord", now=demo_now)["task"]
    stalled_b = intake_memo(db, "12/28 23:59 部屋の大掃除リスト整理 2ポモ", source="Discord", now=demo_now)["task"]
    generate_study_plan(db, start_date=sunday, create_backup=False)

    # Simulate 3 carryovers for stalled_a and 4 carryovers for stalled_b
    with db.connect() as conn:
        conn.execute("UPDATE daily_plans SET carryover_count = 3 WHERE task_id = ?", (stalled_a["id"],))
        conn.execute("UPDATE daily_plans SET carryover_count = 4 WHERE task_id = ?", (stalled_b["id"],))

    flagged = find_chronic_postponed_tasks(db, min_carryover=3)
    print(f"検知された常習先延ばしタスク: {[(f['title'], f['carryover_count']) for f in flagged]}")
    assert len(flagged) >= 2

    evening_notif = prepare_and_send_notification(db, slot="evening", target_date=sunday, channel="both", dry_run=True)
    print("\n--- [Discord 18:00（先延ばし3択付き）] ---")
    print(evening_notif["messages"]["discord"])

    # Reply ① for stalled_a (split into 25-min micro-task)
    rep1 = detect_and_handle_triage_reply(db, "ID課題スライド構成メモは①で", now=demo_now)
    print(f"\n[Discord返信 ①] {rep1['reply']}")
    assert rep1["matched"] and rep1["option"] == "1_split"

    # Reply ② for stalled_b (reschedule), then ③ (hold) & explicit delete confirmation
    rep2 = detect_and_handle_triage_reply(db, "部屋の大掃除リスト整理は②で 1/5 23:59", now=demo_now)
    print(f"\n[Discord返信 ②] {rep2['reply']}")
    assert rep2["matched"] and rep2["option"] == "2_reschedule"

    # Test ③ drop (hold -> explicit backup-first delete) on stalled_b
    db.upsert_triage_session(stalled_b["id"], carryover_count=4, status="pending")
    rep3_hold = detect_and_handle_triage_reply(db, "部屋の大掃除リスト整理は③で", now=demo_now)
    print(f"\n[Discord返信 ③（安全保留）] {rep3_hold['reply']}")
    assert rep3_hold["status"] == "held"
    rep3_del = detect_and_handle_triage_reply(db, f"削除確定 {stalled_b['id']}", now=demo_now)
    print(f"\n[Discord返信 削除確定（バックアップ必須）] {rep3_del['reply']}")
    assert rep3_del["status"] == "deleted" and Path(rep3_del["backup"]["db_backup"]).exists()

    print("\n" + "=" * 72)
    print("FEATURE 1: 連続記録（4日連続ストリーク）＆ 日曜23:00 週次達成まとめ")
    print("=" * 72)
    # Seed 3 prior consecutive days (Thu 12/24, Fri 12/25, Sat 12/26)
    prior_logs = [
        ("2026-12-24", 3, 75, 1, False, {"大学音響課題": 75}, "音響演習レポート1"),
        ("2026-12-25", 4, 100, 2, False, {"大学音響課題": 50, "サークル仕事": 50}, "3研 ライブ機材リスト"),
        ("2026-12-26", 1, 25, 1, True, {"大学自習復習": 25}, "物理音響学（低エネルギー25分）"),
    ]
    for d_str, pomos, mins, cnt, low_e, cats, hl in prior_logs:
        db.upsert_achievement_log(
            {
                "log_date": d_str,
                "completed_pomodoros": pomos,
                "completed_minutes": mins,
                "completed_tasks_count": cnt,
                "low_energy_completed": low_e,
                "touched_goal": True,
                "category_minutes": cats,
                "top_highlight": hl,
            }
        )

    # Mark 2 pomodoros completed today (Sunday 12/27) -> becomes 4-day streak!
    sun_plans = db.list_daily_plans(sunday, sunday)
    if sun_plans:
        db.update_daily_plan_progress(sunday, sun_plans[0]["task_id"], completed_pomodoros=min(2, sun_plans[0]["allocated_pomodoros"]))
        db.update_task_progress(sun_plans[0]["task_id"], add_completed_pomodoros=min(2, sun_plans[0]["allocated_pomodoros"]))

    night_notif = prepare_and_send_notification(db, slot="night", target_date=sunday, channel="both", dry_run=True)
    print("\n--- [Discord 23:00（日曜 週次達成まとめ＋連続4日目）] ---")
    print(night_notif["messages"]["discord"])
    print("\n--- [LINE Messaging API 23:00] ---")
    print(night_notif["messages"]["line"])

    assert "連続4日目" in night_notif["messages"]["discord"]
    assert "今週の達成まとめ" in night_notif["messages"]["discord"]
    assert "連続4日目" in night_notif["messages"]["line"]

    backups = sorted((demo_dir / "backups").glob("*.db"))
    print(f"\n自動バックアップ生成数: {len(backups)}個")
    print("✅ 4機能（ストリーク＆週次まとめ・先延ばし仕分け・定期タスク・見積もり自動補正）のE2E検証完了！")


if __name__ == "__main__":
    run_habits_demo()

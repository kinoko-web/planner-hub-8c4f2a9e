#!/usr/bin/env python3
"""
End-to-End verification demo using 3 sample tasks/exams (+ 1 ambiguous-date test)
and sample read-only iPhone calendar (.ics).

Runs cleanly in an isolated `data/demo/` directory so production `data/planner.db`
remains untouched.
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.notion_client import push_daily_plans_to_notion, push_tasks_to_notion
from scripts.core.config import DATA_DIR, parse_iso_jst
from scripts.core.db import PlannerDB
from scripts.intake import intake_memo, resolve_pending_due
from scripts.notify import prepare_and_send_notification
from scripts.sync_calendar import sync_calendars_readonly


def run_demo() -> None:
    demo_dir = DATA_DIR / "demo" / "core"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)

    db = PlannerDB(db_path=demo_dir / "demo_planner.db", backups_dir=demo_dir / "backups")

    sample_path = DATA_DIR / "samples" / "sample_tasks.json"
    sample_ics = DATA_DIR / "samples" / "sample_calendar.ics"
    sample_data = json.loads(sample_path.read_text(encoding="utf-8"))

    demo_date = date.fromisoformat(sample_data["demo_date"])
    demo_now = parse_iso_jst(sample_data["demo_now"])
    assert demo_now is not None

    print("=" * 72)
    print("STEP 1: iPhoneカレンダー（読み取り専用 .ics）同期＆空き時間算出")
    print("=" * 72)
    cal_res = sync_calendars_readonly(
        db,
        start_date=demo_date,
        days=7,
        ics_files=[str(sample_ics)],
    )
    print(f"同期ソース: {cal_res['sources']}")
    t_avail = cal_res["today_availability"]
    print(f"対象日({t_avail['plan_date']})の予定: {t_avail['busy_summary']}")
    print(
        f"空き作業キャパ: {t_avail['available_pomodoros']}ポモ"
        f"（{t_avail['available_pomodoros'] * 25}分）｜空き枠: {t_avail['free_slots']}"
    )

    print("\n" + "=" * 72)
    print("STEP 2: Discord 1行メモからの自動抽出・分類・登録（サンプル3件 + 重複 + 曖昧期限）")
    print("=" * 72)
    registered_ids: list[str] = []
    for item in sample_data["sample_memos"]:
        res = intake_memo(
            db,
            raw_text=item["text"],
            source=item["source"],
            source_ref=item["source_ref"],
            now=demo_now,
        )
        print(f"\n[入力] {item['text']}")
        print(res["reply"])
        if res.get("task"):
            registered_ids.append(res["task"]["id"])

    # Verify deduplication on identical memo
    dup_res = intake_memo(
        db,
        raw_text=sample_data["sample_memos"][0]["text"],
        source="Antigravity",
        now=demo_now,
    )
    print(f"\n[重複防止チェック] status={dup_res['status']} (既存ID保持: {dup_res['task']['id']})")

    # Verify ambiguous deadline is NOT guessed -> asks clarification -> resolves cleanly
    ambig = sample_data["ambiguous_memo"]
    ambig_res = intake_memo(
        db,
        raw_text=ambig["text"],
        source=ambig["source"],
        source_ref=ambig["source_ref"],
        now=demo_now,
    )
    print(f"\n[曖昧期限チェック] 入力: {ambig['text']}")
    print(ambig_res["reply"])
    assert ambig_res["status"] == "pending_clarification", "Ambiguous date should not be fabricated!"

    resolved_res = resolve_pending_due(
        db,
        intake_id=ambig_res["intake_id"],
        due_text=ambig["follow_up_date"],
        now=demo_now,
    )
    print(f"\n[確認返信後の確定登録] 返信: {ambig['follow_up_date']}")
    print(resolved_res["reply"])
    assert resolved_res["status"] == "registered"

    print("\n" + "=" * 72)
    print("STEP 3: 07:30 朝の作戦会議プレビュー（逆算配分＋勉強法＋最初の25分）")
    print("=" * 72)
    morning = prepare_and_send_notification(
        db, slot="morning", target_date=demo_date, channel="both", dry_run=True
    )
    print("\n--- [Discord 07:30] ---")
    print(morning["messages"]["discord"])
    print("\n--- [LINE Messaging API 07:30] ---")
    print(morning["messages"]["line"])

    # Simulate partial daytime progress: finish 2 pomodoros on the first allocated task
    today_plans = db.list_daily_plans(demo_date, demo_date)
    if today_plans:
        first_plan = today_plans[0]
        done_today = min(2, first_plan["allocated_pomodoros"])
        db.update_daily_plan_progress(demo_date, first_plan["task_id"], completed_pomodoros=done_today)
        db.update_task_progress(first_plan["task_id"], add_completed_pomodoros=done_today)
        print(f"\n[日中進捗シミュレート] 「{first_plan['task_title']}」を {done_today}ポモ({done_today*25}分) 完了記録")

    print("\n" + "=" * 72)
    print("STEP 4: 18:00 夕方の進捗＆期限チェック＋明日へ回す調整案プレビュー")
    print("=" * 72)
    evening = prepare_and_send_notification(
        db, slot="evening", target_date=demo_date, channel="both", dry_run=True
    )
    print("\n--- [Discord 18:00] ---")
    print(evening["messages"]["discord"])
    print("\n--- [LINE Messaging API 18:00] ---")
    print(evening["messages"]["line"])

    print("\n" + "=" * 72)
    print("STEP 5: 23:00 夜の締め＆自動繰り越し＋明日の準備プレビュー")
    print("=" * 72)
    night = prepare_and_send_notification(
        db, slot="night", target_date=demo_date, channel="both", dry_run=True
    )
    print("\n--- [Discord 23:00] ---")
    print(night["messages"]["discord"])
    print("\n--- [LINE Messaging API 23:00] ---")
    print(night["messages"]["line"])

    print("\n" + "=" * 72)
    print("STEP 6: Notion 2DB dry-run ペイロード・バックアップ・Phase-2 JSON 検証")
    print("=" * 72)
    notion_tasks_preview = push_tasks_to_notion(db, dry_run=True)
    notion_daily_preview = push_daily_plans_to_notion(db, demo_date, demo_date, dry_run=True)
    snap_path = db.export_dashboard_snapshot(demo_dir / "dashboard_snapshot.json")
    backup_files = sorted((demo_dir / "backups").glob("*.db"))

    print(f"- Notion DB① 同期予定件数: {len(notion_tasks_preview['previews'])}件")
    print(f"- Notion DB② 同期予定件数: {len(notion_daily_preview['previews'])}件")
    print(f"- 自動バックアップ生成数: {len(backup_files)}個 ({[p.name for p in backup_files]})")
    print(f"- Phase-2 JSONスナップショット出力先: {snap_path}")
    print("\n✅ E2E デモ検証がすべて正常に完了しました！")


if __name__ == "__main__":
    run_demo()

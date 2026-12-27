#!/usr/bin/env python3
"""
End-to-End verification demo for:
  1. Detailed multi-round exam study roadmap (automatic weekly + 2-days-before-exam buffers)
  2. Optional Gemini Notebook creation + Web / YouTube / Text / PDF source ingestion (dry-run)
  3. Automatic injection into existing DB② (`今日の勉強法ガイド`) & 07:30 morning briefing
  4. Natural-language Discord feedback:
       - "音響信号処理 P.18まで終わった" (progress + remaining-day replan)
       - "音響信号処理 問5が無理だった" (×-mark weak point + Notebook prompt)
       - "今日は疲れた" (low-energy <=25 min mode + automatic replan)
  5. Notion Study Hub 3-tier hierarchy & 5-block rendering (dry-run)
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

from scripts.adapters.gemini_notebook_client import (
    add_text_source,
    add_web_source,
    add_youtube_source,
    create_notebook,
    upload_file_source,
)
from scripts.adapters.notion_study_hub import sync_roadmap_to_notion_hub
from scripts.core.config import DATA_DIR, parse_iso_jst
from scripts.core.db import PlannerDB
from scripts.core.roadmap_feedback import detect_and_handle_feedback
from scripts.core.roadmap_planner import create_or_update_roadmap
from scripts.intake import intake_memo
from scripts.notify import prepare_and_send_notification
from scripts.sync_calendar import sync_calendars_readonly


def run_roadmap_demo() -> None:
    demo_dir = DATA_DIR / "demo" / "roadmap"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)

    db = PlannerDB(db_path=demo_dir / "roadmap_demo.db", backups_dir=demo_dir / "backups")
    start_date = date(2026, 12, 25)
    exam_date = date(2027, 1, 7)
    demo_now = parse_iso_jst("2026-12-25T07:20:00+09:00")
    assert demo_now is not None

    print("=" * 72)
    print("STEP 1: カレンダー同期＆既存タスクDB①へのテスト勉強テーマ登録")
    print("=" * 72)
    sync_calendars_readonly(
        db,
        start_date=start_date,
        days=14,
        ics_files=[str(DATA_DIR / "samples" / "sample_calendar.ics")],
    )
    intake_res = intake_memo(
        db,
        raw_text="1/7 10:00 音響信号処理 期末テスト対策 120ページ 6時間",
        source="Discord",
        now=demo_now,
    )
    linked_task_id = intake_res["task"]["id"]
    print(f"既存DB①タスク登録OK: {intake_res['task']['title']} ({linked_task_id})")

    print("\n" + "=" * 72)
    print("STEP 2: Gemini Notebook 作成＆ソース追加 (dry-run) ＋ 詳細3周ロードマップ生成")
    print("=" * 72)
    nb = create_notebook("[2026後期] 音響信号処理 テスト対策", dry_run=True)
    web_res = add_web_source(nb["notebook_id"], "https://example.com/acoustics-fft", display_name="FFT講義ノート", dry_run=True)
    yt_res = add_youtube_source(nb["notebook_id"], "https://www.youtube.com/watch?v=example123", display_name="フーリエ変換解説動画", dry_run=True)
    txt_res = add_text_source(nb["notebook_id"], "講義要点メモ", "# 畳み込みとスペクトル解析\n定義と性質まとめ", dry_run=True)
    pdf_res = upload_file_source(nb["notebook_id"], "lecture_slides.pdf", display_name="音響信号処理スライド.pdf", dry_run=True)
    print(f"Gemini Notebook URL (dry-run): {nb['notebook_url']}")
    print(f"追加ソース検証: Web={bool(web_res['dry_run'])}, YouTube={bool(yt_res['dry_run'])}, Text={bool(txt_res['dry_run'])}, PDF={pdf_res['mime_type']}")

    rm_res = create_or_update_roadmap(
        db,
        term_name="2026後期",
        subject_name="音響信号処理",
        exam_date=exam_date,
        total_units=120,
        unit_type="page",
        rounds_count=3,
        goal_text="過去問8割以上＆フーリエ変換・フィルタ設計を白紙再現",
        task_id=linked_task_id,
        notebook_id=nb["notebook_id"],
        notebook_url=nb["notebook_url"],
        start_date=start_date,
    )
    rm = rm_res["roadmap"]
    days = rm_res["days"]
    buffer_days = [d["plan_date"] for d in days if d["is_buffer_day"]]
    print(f"ロードマップ生成完了: {rm['term_name']} / {rm['subject_name']}（計{len(days)}日）")
    print(f"自動組込された予備日: {buffer_days}")
    for rp in rm["round_plan"]:
        print(f"  - {rp['title']}: {rp['start_date']} 〜 中間締切 {rp['milestone_deadline']} ({rp['study_days_count']}日)")
    print("最初の5日間の日毎テーブル:")
    for d in days[:5]:
        buf = "【予備日】" if d["is_buffer_day"] else f"{d['round_no']}周目"
        print(f"  {d['plan_date']} | {buf} | {d['range_label']} | {d['estimated_minutes']}分 | {d['status']}")

    print("\n" + "=" * 72)
    print("STEP 3: 既存DB②（今日の勉強法ガイド）＆ 07:30 朝通知への自動差し込み確認")
    print("=" * 72)
    morning = prepare_and_send_notification(
        db, slot="morning", target_date=start_date, channel="both", dry_run=True
    )
    today_missions = db.list_daily_plans(start_date, start_date)
    print(f"DB② `今日の勉強法ガイド` 差し込み結果:\n  {today_missions[0]['study_guide']}")
    print("\n--- [Discord 07:30 プレビュー] ---")
    print(morning["messages"]["discord"])

    print("\n" + "=" * 72)
    print("STEP 4: Discord 進捗報告・×印報告・低エネルギー日モードの自動再編成テスト")
    print("=" * 72)
    fb_progress = detect_and_handle_feedback(db, "音響信号処理 P.18まで終わった", target_date=start_date)
    assert fb_progress["matched"] and fb_progress["action"] == "progress"
    print("\n[入力] 音響信号処理 P.18まで終わった")
    print(fb_progress["reply"])

    fb_weak = detect_and_handle_feedback(db, "音響信号処理 問5が無理だった", target_date=start_date)
    assert fb_weak["matched"] and fb_weak["action"] == "weak_point"
    print("\n[入力] 音響信号処理 問5が無理だった")
    print(fb_weak["reply"])

    next_day = date(2026, 12, 26)
    fb_low = detect_and_handle_feedback(db, "今日は疲れた", target_date=next_day)
    assert fb_low["matched"] and fb_low["action"] == "low_energy"
    print(f"\n[入力 ({next_day.isoformat()})] 今日は疲れた")
    print(fb_low["reply"])

    print("\n" + "=" * 72)
    print("STEP 5: Notion「テスト勉強ハブ」3階層＆5ブロック dry-run 検証")
    print("=" * 72)
    hub_preview = sync_roadmap_to_notion_hub(db, rm["id"], dry_run=True)
    print(f"階層アクション: {hub_preview['hierarchy']['actions']}")
    print(
        f"セクション数: {hub_preview['sections']}｜生成ブロック数: {hub_preview['blocks_count']}｜"
        f"テーブル行数: {hub_preview['table_rows_count']}｜ワンクリックプロンプト数: {hub_preview['prompts_count']}"
    )
    print(f"\n[ブロック1 基本情報プレビュー]\n{hub_preview['preview_basic_info']}")
    print(f"\n[ブロック5 ×印メモプレビュー]\n{hub_preview['preview_weak_points']}")
    print(f"\n[ワンクリックコピー用プロンプト例]\n{hub_preview['preview_first_prompt']['prompt']}")

    backups = sorted((demo_dir / "backups").glob("*.db"))
    print(f"\n自動バックアップ生成数: {len(backups)}個")
    print("✅ 詳細テスト勉強計画＆Notionテスト勉強ハブ＆Gemini Notebook E2E 検証完了！")


if __name__ == "__main__":
    run_roadmap_demo()

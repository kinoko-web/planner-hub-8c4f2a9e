#!/usr/bin/env python3
"""
End-to-End verification demo for the Semi-Auto Daily Declaration (今日の宣言・手動ロック) mode:
  Pattern 1: No reply day -> Automatic draft (たたき台) runs seamlessly
  Pattern 2: User declares "今日は音響レポートを60分だけやる" -> Locked at top, exclusive (no clutter),
             survives replanning, appears FIRST in 18:00 & 23:00 notifications, and tags Notion DB② `[本人指定]`
  Pattern 3: User declares "今日は音響信号処理をP.20までやる" (standard non-exclusive -> locked + modest 1-2 optional),
             modifies via "やっぱり今日はP.15までに変更", and cancels via "今日の宣言を取消"
  Bonus checks: "今日はこれとこれだけやる：AとB", "明日は過去問1年分だけやる", zero pomodoro wording.
"""

from __future__ import annotations

import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.notion_client import push_daily_plans_to_notion
from scripts.core.config import DATA_DIR, JST
from scripts.core.daily_declaration import detect_and_handle_daily_declaration
from scripts.core.db import PlannerDB
from scripts.core.planner import generate_study_plan, refresh_availability_horizon
from scripts.core.roadmap_planner import create_or_update_roadmap
from scripts.intake import intake_memo
from scripts.notify import prepare_and_send_notification


def _assert_no_pomo(label: str, text: str) -> None:
    assert "ポモ" not in text, f"Unexpected pomodoro text in {label}:\n{text}"


def run_declaration_demo() -> None:
    demo_dir = DATA_DIR / "demo" / "declaration"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    demo_dir.mkdir(parents=True, exist_ok=True)

    db = PlannerDB(db_path=demo_dir / "declaration_demo.db", backups_dir=demo_dir / "backups")

    day1 = date(2026, 12, 29)  # Pattern 1: No reply (auto draft)
    day2 = date(2026, 12, 30)  # Pattern 2: Exclusive declaration ("今日は音響レポートを60分だけやる")
    day3 = date(2026, 12, 31)  # Pattern 3: Non-exclusive + modify ("P.15までに変更") + cancel

    ref_now_d1 = datetime(2026, 12, 29, 7, 25, tzinfo=JST)
    refresh_availability_horizon(db, day1, horizon_days=10)

    t_acoustics = intake_memo(db, "1/2 23:59 音響レポート 120分", source="Discord", now=ref_now_d1)["task"]
    t_id = intake_memo(db, "1/3 23:59 ID課題プロトタイプ 90分", source="Discord", now=ref_now_d1)["task"]
    t_circle = intake_memo(db, "1/2 18:00 3研 機材チェックリスト 45分", source="Discord", now=ref_now_d1)["task"]
    t_exam = intake_memo(db, "1/8 23:59 音響信号処理 テスト対策 180分", source="Discord", now=ref_now_d1)["task"]

    create_or_update_roadmap(
        db,
        term_name="2026後期",
        subject_name="音響信号処理",
        exam_date=date(2027, 1, 8),
        total_units=80,
        unit_type="page",
        rounds_count=3,
        task_id=t_exam["id"],
        start_date=day1,
    )

    print("=" * 74)
    print("PATTERN 1: 何も返信しない日（自動のたたき台だけで回る）")
    print("=" * 74)
    morning_p1 = prepare_and_send_notification(db, slot="morning", target_date=day1, channel="both", dry_run=True)
    print(morning_p1["messages"]["discord"])
    _assert_no_pomo("p1 morning discord", morning_p1["messages"]["discord"])
    _assert_no_pomo("p1 morning line", morning_p1["messages"]["line"])
    assert "今日のたたき台（おすすめ案）" in morning_p1["messages"]["discord"]
    assert "このまま行くならスルーでOK" in morning_p1["messages"]["discord"]
    assert all(p["plan_origin"] == "auto" for p in db.list_daily_plans(day1, day1))

    print("\n" + "=" * 74)
    print("PATTERN 2: Discordで「今日は音響レポートを60分だけやる」と宣言した日")
    print("=" * 74)
    now_d2 = datetime(2026, 12, 30, 8, 5, tzinfo=JST)
    decl_p2 = detect_and_handle_daily_declaration(db, "今日は音響レポートを60分だけやる", now=now_d2)
    print("\n[Discord返信]")
    print(decl_p2["reply"])
    assert decl_p2["matched"] and decl_p2["exclusive_only"] is True
    assert len(decl_p2["locked_plans"]) == 1
    assert decl_p2["locked_plans"][0]["task_id"] == t_acoustics["id"]
    assert decl_p2["locked_plans"][0]["allocated_minutes"] == 60
    assert len(decl_p2["optional_plans"]) == 0, "Exclusive declaration must NOT add extra recommendations!"

    # Verify auto-replan NEVER overwrites or adds clutter on an exclusive declared day!
    generate_study_plan(db, start_date=day2, create_backup=False)
    d2_plans_after_replan = db.list_daily_plans(day2, day2)
    assert len(d2_plans_after_replan) == 1
    assert d2_plans_after_replan[0]["plan_origin"] == "user_locked"
    assert d2_plans_after_replan[0]["allocated_minutes"] == 60

    # Verify Notion DB② dry-run payload includes `[本人指定]` without adding columns
    notion_preview = push_daily_plans_to_notion(db, day2, day2, dry_run=True)
    mission_title = notion_preview["previews"][0]["properties"]["ミッション名"]["title"][0]["text"]["content"]
    print(f"\n[Notion DB② ミッション名プレビュー] {mission_title}")
    assert "[本人指定]" in mission_title

    # Record 30 min done before 18:00 check
    db.update_daily_plan_progress(day2, t_acoustics["id"], completed_minutes=30)
    db.update_task_progress(t_acoustics["id"], add_completed_minutes=30)

    evening_p2 = prepare_and_send_notification(db, slot="evening", target_date=day2, channel="both", dry_run=True)
    print("\n--- [Discord 18:00（『今日自分で決めたこと』が一番上）] ---")
    print(evening_p2["messages"]["discord"])
    _assert_no_pomo("p2 evening discord", evening_p2["messages"]["discord"])
    assert evening_p2["messages"]["discord"].index("今日自分で決めたこと") < evening_p2["messages"]["discord"].index("期限リマインド")

    # Complete remaining 30 min -> 60/60 done before 23:00! Also declare tomorrow's exclusive goal.
    db.update_daily_plan_progress(day2, t_acoustics["id"], completed_minutes=60)
    db.update_task_progress(t_acoustics["id"], add_completed_minutes=30)
    tmr_decl = detect_and_handle_daily_declaration(db, "明日は過去問1年分だけやる", now=datetime(2026, 12, 30, 22, 10, tzinfo=JST))
    assert tmr_decl["matched"] and tmr_decl["target_date"] == "2026-12-31" and tmr_decl["exclusive_only"] is True

    night_p2 = prepare_and_send_notification(db, slot="night", target_date=day2, channel="both", dry_run=True)
    print("\n--- [Discord 23:00（『今日自分で決めたことの振り返り』が一番上＋明日固定）] ---")
    print(night_p2["messages"]["discord"])
    _assert_no_pomo("p2 night discord", night_p2["messages"]["discord"])
    _assert_no_pomo("p2 night line", night_p2["messages"]["line"])
    assert night_p2["messages"]["discord"].index("今日自分で決めたことの振り返り") < night_p2["messages"]["discord"].index("今日終わらせたこと")
    assert "明日自分で決めたこと（固定）" in night_p2["messages"]["discord"]
    assert "このまま行くならスルーでOK" in night_p2["messages"]["discord"]

    print("\n" + "=" * 74)
    print("PATTERN 3: 宣言の変更（「やっぱり今日はP.15までに変更」）＆ 取り消し・複数指定テスト")
    print("=" * 74)
    now_d3 = datetime(2026, 12, 31, 8, 0, tzinfo=JST)

    # First declare non-exclusive page goal: locked + modest 1-2 optional candidates
    decl_p3 = detect_and_handle_daily_declaration(db, "今日は音響信号処理をP.20までやる", now=now_d3)
    print("\n[① 宣言: 今日は音響信号処理をP.20までやる]")
    print(decl_p3["reply"])
    assert decl_p3["matched"] and decl_p3["exclusive_only"] is False
    assert 1 <= len(decl_p3["optional_plans"]) <= 2

    # Morning preview on Day 3 showing locked + modest '余裕があれば'
    morning_p3 = prepare_and_send_notification(db, slot="morning", target_date=day3, channel="both", dry_run=True)
    print("\n--- [Discord 07:30（本人指定＋控えめな『余裕があれば』枠）] ---")
    print(morning_p3["messages"]["discord"])
    assert "今日自分で決めたこと（固定）" in morning_p3["messages"]["discord"]
    assert "余裕があれば" in morning_p3["messages"]["discord"]

    # Modify to P.15 without repeating subject name!
    upd_p3 = detect_and_handle_daily_declaration(db, "やっぱり今日はP.15までに変更", now=now_d3)
    print("\n[② 変更: やっぱり今日はP.15までに変更]")
    print(upd_p3["reply"])
    assert upd_p3["matched"] and upd_p3["action"] == "updated"
    assert "P.15まで" in upd_p3["locked_plans"][0]["user_goal_note"]
    assert upd_p3["roadmap_updates"] and "P.15" in upd_p3["roadmap_updates"][0]["range_label"]

    # Multi-item exclusive declaration: "今日はこれとこれだけやる：ID課題と3研機材"
    multi_p3 = detect_and_handle_daily_declaration(db, "今日はこれとこれだけやる：ID課題と3研機材", now=now_d3)
    print("\n[③ 複数これだけ宣言: 今日はこれとこれだけやる：ID課題と3研機材]")
    print(multi_p3["reply"])
    assert multi_p3["matched"] and multi_p3["exclusive_only"] is True
    assert len(multi_p3["locked_plans"]) == 2
    assert {p["task_id"] for p in multi_p3["locked_plans"]} == {t_id["id"], t_circle["id"]}
    assert len(multi_p3["optional_plans"]) == 0

    # Cancel declaration -> cleanly reverts to automatic draft!
    clr_p3 = detect_and_handle_daily_declaration(db, "今日の宣言を取消", now=now_d3)
    print("\n[④ 取消: 今日の宣言を取消]")
    print(clr_p3["reply"])
    assert clr_p3["matched"] and clr_p3["action"] == "cleared"
    assert db.get_daily_declaration(day3) is None
    assert all(p["plan_origin"] == "auto" for p in db.list_daily_plans(day3, day3))

    print("\n" + "=" * 74)
    print("PATTERN 4: 23:00「明日何する〜？」確認＆複合返信（予定＋やりたいこと）テスト")
    print("=" * 74)
    from scripts.core.nightly_checkin import detect_and_handle_nightly_checkin_reply

    night_p4 = prepare_and_send_notification(db, slot="night", target_date=day3, channel="both", dry_run=True)
    checkin_prompt = night_p4["messages"]["discord_checkin"]
    print("\n--- [23:00 Discord: 明日何する〜？] ---")
    print(checkin_prompt)
    assert "何する〜？" in checkin_prompt
    _assert_no_pomo("checkin prompt", checkin_prompt)

    # Simulate pending check-in stored for 2027-01-01
    day4 = date(2027, 1, 1)
    now_2305 = datetime(2026, 12, 31, 23, 5, tzinfo=JST)
    db.save_nightly_checkin(day4, prompt_message_id="msg_checkin_001", status="pending", asked_at=now_2305.isoformat())

    # Guard check: normal future-dated task memo at 23:06 is NOT swallowed by check-in!
    not_swallowed = detect_and_handle_nightly_checkin_reply(db, "1/10 英語レポート提出", now=now_2305)
    assert not_swallowed["matched"] is False

    # Casual combined reply WITHOUT "明日は" or "やる": schedule + exclusive goal!
    chk_reply = detect_and_handle_nightly_checkin_reply(
        db,
        "3限まで授業で18時からバイト、音響レポート60分だけ",
        ref_message_id="msg_checkin_001",
        now=now_2305,
    )
    print("\n[23:05 返信: 「3限まで授業で18時からバイト、音響レポート60分だけ」]")
    print(chk_reply["reply"])
    assert chk_reply["matched"] and chk_reply["action"] == "answered"
    assert chk_reply["capacity_updated"] and chk_reply["declaration_updated"]
    assert chk_reply["capacity_result"]["target_minutes"] == 90
    assert chk_reply["declaration_result"]["exclusive_only"] is True
    assert chk_reply["declaration_result"]["locked_plans"][0]["task_id"] == t_acoustics["id"]
    assert chk_reply["declaration_result"]["locked_plans"][0]["allocated_minutes"] == 60
    _assert_no_pomo("checkin reply", chk_reply["reply"])

    # Verify next morning 07:30 reflects BOTH the schedule & locked goal!
    morning_day4 = prepare_and_send_notification(db, slot="morning", target_date=day4, channel="both", dry_run=True)
    print("\n--- [翌朝 07:30（23時チェックイン返信を自動反映）] ---")
    print(morning_day4["messages"]["discord"])
    assert "バタバタ日" in morning_day4["messages"]["discord"]
    assert "1〜3限 授業" in morning_day4["messages"]["discord"]
    assert "18:00-22:00 バイト" in morning_day4["messages"]["discord"]
    assert "今日自分で決めたこと（固定）" in morning_day4["messages"]["discord"]
    assert "音響レポート" in morning_day4["messages"]["discord"]
    _assert_no_pomo("day4 morning", morning_day4["messages"]["discord"])

    # Verify skip reply ("お任せ") marks skipped cleanly
    day5 = date(2027, 1, 2)
    now_d4_night = datetime(2027, 1, 1, 23, 5, tzinfo=JST)
    db.save_nightly_checkin(day5, prompt_message_id="msg_checkin_002", status="pending", asked_at=now_d4_night.isoformat())
    skip_res = detect_and_handle_nightly_checkin_reply(db, "お任せ", now=now_d4_night)
    print(f"\n[23:05 返信: 「お任せ」] {skip_res['reply']}")
    assert skip_res["matched"] and skip_res["action"] == "skipped"

    print("\n✅ 半自動モード＋23時「明日何する〜？」チェックインの全テストが通過しました！")


if __name__ == "__main__":
    run_declaration_demo()

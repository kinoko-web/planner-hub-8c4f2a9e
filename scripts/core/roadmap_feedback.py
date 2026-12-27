"""
Natural-language feedback detector & updater for detailed study roadmaps.

Handles Discord / CLI / chat messages such as:
  - Progress:   "音響信号処理 P.18まで終わった" / "問20まで完了"
  - Weak point: "音響信号処理 問5が無理だった" / "× フーリエ変換の畳み込み"
  - Low energy: "今日は疲れた" / "低エネルギー日モード"
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from .config import load_notebook_prompts_config, today_jst
from .db import PlannerDB
from .roadmap_planner import (
    activate_low_energy_mode,
    format_unit_range,
    replan_remaining_days,
)

LOW_ENERGY_PATTERNS = [
    r"低エネルギー",
    r"省エネモード",
    r"25分モード",
    r"今日は?疲れた",
    r"めちゃ疲れた",
    r"しんどい(?:ので|から)?",
    r"体調(?:が)?(?:悪い|いまいち)",
]

WEAK_POINT_PATTERNS = [
    r"^[×xXバツ]\s*(.+)$",
    r"(.+?)(?:が|は|で)(?:無理だった|無理|わからん|分からない|わからない|解けない|解けなかった|つまずいた|苦手|ミスった|詰まった)",
]

PROGRESS_PATTERNS = [
    (r"(?:P\.?|p\.?|ページ)\s*(\d{1,4})\s*(?:まで)?\s*(?:終わった|完了|終了|やった|進んだ|済)", "page"),
    (r"(\d{1,4})\s*(?:ページ|頁|p|P)\s*(?:まで)?\s*(?:終わった|完了|終了|やった|進んだ|済)", "page"),
    (r"問\s*(\d{1,4})\s*(?:まで)?\s*(?:終わった|完了|終了|やった|進んだ|済)", "problem"),
    (r"(\d{1,4})\s*問\s*(?:まで)?\s*(?:終わった|完了|終了|やった|進んだ|済)", "problem"),
    (r"第?\s*(\d{1,3})\s*章\s*(?:まで)?\s*(?:終わった|完了|終了|やった|進んだ|済)", "chapter"),
]


def _match_active_roadmap(
    roadmaps: list[dict[str, Any]],
    text: str,
) -> tuple[dict[str, Any] | None, str]:
    """Match subject name in text against active roadmaps. Returns (roadmap, cleaned_text)."""
    # Longest subject name first to avoid partial collisions
    for rm in sorted(roadmaps, key=lambda r: -len(r["subject_name"])):
        subj = rm["subject_name"]
        if subj in text:
            cleaned = text.replace(subj, " ").strip(" []【】・、。:")
            return rm, cleaned
    if len(roadmaps) == 1:
        return roadmaps[0], text.strip()
    return None, text.strip()


def detect_and_handle_feedback(
    db: PlannerDB,
    raw_text: str,
    target_date: date | None = None,
) -> dict[str, Any]:
    """
    Detect whether `raw_text` is a roadmap progress update, weak-point (×-mark) report,
    or low-energy day request. Returns `{"matched": False}` if it should fall through
    to standard task intake.
    """
    text = raw_text.strip()
    if not text:
        return {"matched": False}

    active_roadmaps = db.list_roadmaps(statuses=["未着手", "進行中"])
    if not active_roadmaps:
        return {"matched": False}

    today = target_date or today_jst()

    # 1. Low-energy day mode (do not trigger if message has explicit future deadline like 12/30)
    has_date_cue = bool(re.search(r"\d{1,2}[/月]\d{1,2}|20\d{2}-\d{2}-\d{2}", text))
    if not has_date_cue and any(re.search(pat, text) for pat in LOW_ENERGY_PATTERNS):
        rm, _ = _match_active_roadmap(active_roadmaps, text)
        adjusted = activate_low_energy_mode(
            db,
            target_date=today,
            roadmap_id=rm["id"] if rm else None,
        )
        if not adjusted:
            return {
                "matched": True,
                "action": "low_energy",
                "should_sync_notion_hub": False,
                "roadmap_ids": [],
                "reply": "🔋 **低エネルギー日モード**を確認しましたが、本日の対象ロードマップ予定はありませんでした。今日はゆっくり休んでください！",
            }
        lines = []
        for item in adjusted:
            today_d = item["today"]
            tmr = item.get("tomorrow")
            tmr_str = f"（明日: {tmr['range_label']}）" if tmr else ""
            lines.append(
                f"- **{item['subject_name']}**: {today_d['range_label']}（{today_d['estimated_minutes']}分）\n"
                f"  ▶ {today_d['study_procedure']} {tmr_str}"
            )
        return {
            "matched": True,
            "action": "low_energy",
            "should_sync_notion_hub": True,
            "roadmap_ids": [a["roadmap_id"] for a in adjusted],
            "adjusted": adjusted,
            "reply": (
                "🔋 **低エネルギー日モードに切り替えました（25分以内メニュー）**\n"
                "無理せず最低限だけ触って、残りの範囲は翌日以降へ自動再配分しました。\n"
                + "\n".join(lines)
            ),
        }

    # 2. Progress report ("P.18まで終わった", "問20まで完了")
    for pat, detected_unit_type in PROGRESS_PATTERNS:
        m = re.search(pat, text)
        if m:
            reached_unit = int(m.group(1))
            rm, _ = _match_active_roadmap(active_roadmaps, text)
            if not rm:
                names = " / ".join(f"`{r['subject_name']}`" for r in active_roadmaps)
                return {
                    "matched": True,
                    "action": "clarify_subject",
                    "should_sync_notion_hub": False,
                    "roadmap_ids": [],
                    "reply": f"❓ どの科目の進捗ですか？科目名を付けてもう一度送ってください（登録中：{names}）",
                }

            db.backup(reason="roadmap_progress")
            total_units = int(rm["total_units"])
            clamped_unit = min(total_units, max(0, reached_unit))
            today_rows = db.list_roadmap_days(roadmap_id=rm["id"], plan_date=today)
            planned_end = today_rows[0].get("range_end") if today_rows else None

            day_status = "完了" if (planned_end is None or clamped_unit >= planned_end) else "一部残し"
            if today_rows:
                db.update_roadmap_day(
                    rm["id"],
                    today,
                    {
                        "status": day_status,
                        "actual_end_unit": clamped_unit,
                        "note": f"実績: {format_unit_range(rm['unit_type'], 1, clamped_unit)} まで到達",
                    },
                )

            cur_round = int(rm["current_round"])
            rounds_count = int(rm["rounds_count"])
            new_status = rm["status"]
            next_round = cur_round
            next_unit = clamped_unit

            if clamped_unit >= total_units:
                if cur_round >= rounds_count:
                    new_status = "完了"
                else:
                    next_round = cur_round + 1
                    next_unit = 0

            db.upsert_roadmap(
                {
                    "id": rm["id"],
                    "current_unit": next_unit,
                    "current_round": next_round,
                    "status": new_status,
                }
            )
            replan = replan_remaining_days(
                db,
                roadmap_id=rm["id"],
                from_date=today + timedelta(days=1),
                create_backup=False,
            )
            tomorrow_iso = (today + timedelta(days=1)).isoformat()
            tmr_row = next((d for d in replan["days"] if d["plan_date"] == tomorrow_iso), None)
            tmr_text = (
                f"明日（{tomorrow_iso[5:].replace('-', '/')}）: **{tmr_row['range_label']}**（{tmr_row['estimated_minutes']}分）"
                if tmr_row
                else "以降の予定はすべて完了しました！"
            )
            pct = int(round((clamped_unit / max(1, total_units)) * 100))
            return {
                "matched": True,
                "action": "progress",
                "should_sync_notion_hub": True,
                "roadmap_ids": [rm["id"]],
                "roadmap": replan["roadmap"],
                "reply": (
                    f"📈 **進捗を記録し、残りの日割りを自動再編成しました！**\n"
                    f"・**科目**: {rm['subject_name']}（{cur_round}周目：{clamped_unit}/{total_units}＝{pct}%｜当日状態：`{day_status}`）\n"
                    f"・**次回予定**: {tmr_text}\n"
                    f"・Notion 科目ページの「日毎の勉強範囲テーブル」も更新対象に反映しました。"
                ),
            }

    # 3. Weak point / ×-mark report ("問5が無理だった", "× 畳み込み積分")
    for pat in WEAK_POINT_PATTERNS:
        m = re.search(pat, text)
        if m:
            rm, cleaned = _match_active_roadmap(active_roadmaps, text)
            if not rm:
                names = " / ".join(f"`{r['subject_name']}`" for r in active_roadmaps)
                return {
                    "matched": True,
                    "action": "clarify_subject",
                    "should_sync_notion_hub": False,
                    "roadmap_ids": [],
                    "reply": f"❓ どの科目の×印メモですか？科目名を付けて送ってください（登録中：{names}）",
                }

            # Re-match against cleaned text (subject name stripped)
            m_clean = re.search(pat, cleaned) or m
            weak_item = m_clean.group(1).strip(" ・、。:「」『』")
            if not weak_item:
                weak_item = cleaned

            db.backup(reason="roadmap_weak_point")
            wp = db.add_weak_point(rm["id"], item_label=weak_item, detail=text)
            # Replan upcoming days so 3rd round & buffer days pick up the new weak point
            replan_remaining_days(
                db,
                roadmap_id=rm["id"],
                from_date=today + timedelta(days=1),
                create_backup=False,
            )

            nb_cfg = load_notebook_prompts_config()
            quick_prompt = nb_cfg["single_weak_point_reply_template"].format(
                subject=rm["subject_name"],
                weak_item=wp["item_label"],
            )
            nb_link = f"\n・**Gemini Notebook**: {rm['notebook_url']}" if rm.get("notebook_url") else ""
            return {
                "matched": True,
                "action": "weak_point",
                "should_sync_notion_hub": True,
                "roadmap_ids": [rm["id"]],
                "weak_point": wp,
                "roadmap": db.get_roadmap(rm["id"]),
                "reply": (
                    f"📌 **つまずき・×印メモに追加しました**\n"
                    f"・**科目**: {rm['subject_name']}｜**×印**: `{wp['item_label']}`\n"
                    f"・予備日＆3周目の重点復習リストへ自動で組み込みました。{nb_link}\n"
                    f"・**Notebookにそのまま貼れる質問プロンプト**:\n"
                    f"```\n{quick_prompt}\n```"
                ),
            }

    return {"matched": False}

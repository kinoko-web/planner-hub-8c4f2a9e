"""
Nightly 23:00 casual Discord check-in ("明日何する〜？") prompt builder and reply handler.

Flow:
  1. Every day at 23:00, right after the night wrap-up, the system posts a casual check-in
     directly in `DISCORD_INTAKE_CHANNEL_ID`: "🌙 明日 M/D(曜) 何する〜？"
     and records a `pending` row in `nightly_checkins`.
  2. If the user ignores it -> next morning's 07:30 runs the automatic draft as usual.
  3. If the user replies (via Discord Reply OR casually in the same channel before morning):
       - "お任せ" / "特になし" / "そのまま" -> marks skipped & confirms auto-draft.
       - Casual schedule + goals combined in ONE message, even WITHOUT saying "明日は" or "やる":
           "3限まで授業で18時からバイト、音響レポート60分だけ"
           "昼から友達と遊ぶから、音響レポート45分だけ"
           "音響信号処理P.20までと3研機材リスト"
           "18時からバイト"
           "過去問1年分だけ"
       - Automatically applies tomorrow's capacity/schedule AND locks declared goals,
         rebuilds tomorrow's plan (and Study Hub if page/problem specified), and replies!
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .capacity import apply_capacity_override, estimate_daily_capacity
from .config import JST, load_schedule_rules, now_jst, parse_iso_jst
from .daily_declaration import (
    EXCLUSIVE_CUE_PAT,
    _parse_item_fragment,
    _split_multi_items,
    apply_daily_declaration,
)
from .db import PlannerDB, format_minutes_detail, format_minutes_ja
from .schedule_hint_parser import parse_capacity_or_schedule_input

WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]
FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９：（）", "0123456789:()")

SKIP_REPLY_PAT = re.compile(
    r"^(?:特になし|特にない|特にないかな|なし|ない|ないよ|お任せ|おまかせ|自動でお任せ|自動で|そのまま|そのままで|スルー|未定|まだ未定|わからん|分からない|わからない|また明日|おやすみ)[！!。〜~]*$"
)

# Messages with explicit future dates (e.g. "1/10 英語レポート") are normal task memos, NOT check-in replies
FUTURE_DATE_MEMO_PAT = re.compile(
    r"(?:20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}[/月]\d{1,2}日?|来週[月火水木金土日]|\d+日後)"
)

# Existing structured commands should not be swallowed by check-in
OTHER_COMMAND_PAT = re.compile(
    r"^(?:in_[a-f0-9]{10}\s|削除確定\s|定期タスク|定期ルール|毎月\d+日|毎週[月火水木金土日]|隔週[月火水木金土日]|余力リセット|今日の宣言)"
)


def build_nightly_checkin_prompt(
    tomorrow_date: date,
    tomorrow_availability: dict[str, Any],
    tomorrow_missions: list[dict[str, Any]],
) -> str:
    """Build the friendly 23:00 Discord prompt asking '明日何する〜？'."""
    d_label = f"{tomorrow_date.month}/{tomorrow_date.day}({WEEKDAYS_JA[tomorrow_date.weekday()]})"
    mode = tomorrow_availability.get("capacity_mode", "普通日")
    mins = int(tomorrow_availability.get("available_minutes", 150))

    top_titles = [m["task_title"] for m in tomorrow_missions[:2]]
    draft_hint = "・".join(f"「{t}」" for t in top_titles) if top_titles else "未割当"

    return (
        f"🌙 **明日 {d_label} 何する〜？**\n"
        f"予定とか、明日やりたいことがあればそのまま返信してね！（予定＋やりたいことを混ぜて送ってもOKだよ〜）\n"
        f"・今の仮たたき台：{mode}（目安 {format_minutes_detail(mins)}）／ {draft_hint}\n"
        f"・返信例：`3限まで授業で18時からバイト、音響レポート60分だけ` / `音響信号処理P.20まで` / `お任せ`\n"
        f"（※このまま行くならスルーでOK！明朝07:30に自動で用意しておくよ）"
    )


def _split_into_clauses(text: str) -> list[str]:
    """Split a casual reply into schedule vs goal clauses without breaking '18時からバイト' or '友達と遊ぶ'."""
    # Split on Japanese punctuation, newlines, "あと", or causal "ので/けど" (never temporal "18時から")
    raw_parts = re.split(r"[、。\n]+|(?:\s+あと\s*|(?<![時限昼夜朝午])から(?=[、\s]+)|ので|けど)", text)
    out = []
    for p in raw_parts:
        s = p.strip(" ・、。!！?？")
        if s:
            out.append(s)
    return out


def _try_parse_schedule_clause(clause: str, target_date: date, base_now: datetime, rules: dict[str, Any]) -> dict[str, Any] | None:
    """Try parsing a single clause as a schedule hint / capacity mode / minutes budget for `target_date`."""
    # Temporarily normalize day prefix so clauses without "明日は" still parse cleanly
    cleaned = re.sub(r"^(?:明日|あした|今日|本日)(?:は|の予定は?)?\s*", "", clause).strip()
    if not cleaned:
        return None

    # Compute a synthetic reference now whose "tomorrow" is `target_date`
    ref_prev = target_date - timedelta(days=1)
    synth_now = datetime(ref_prev.year, ref_prev.month, ref_prev.day, 23, 5, tzinfo=JST)

    # First try as-is (for single digits "1".."5" or mode words "バタバタ日")
    parsed = parse_capacity_or_schedule_input(cleaned, now=synth_now, rules=rules)
    if parsed.get("matched") and parsed.get("action") in ("mode_override", "minutes_override", "schedule_hint"):
        return parsed

    # Try with explicit "明日は" prefix (for "3限まで授業で18時からバイト", "昼から友達と遊ぶ", "120分くらい")
    parsed2 = parse_capacity_or_schedule_input(f"明日は{cleaned}", now=synth_now, rules=rules)
    if parsed2.get("matched") and parsed2.get("action") in ("mode_override", "minutes_override", "schedule_hint"):
        return parsed2

    return None


def _is_active_pending_checkin(checkin: dict[str, Any], base_now: datetime) -> bool:
    if checkin.get("status") != "pending":
        return False
    target_d = date.fromisoformat(checkin["target_date"])
    today = base_now.date()
    # Valid on the night it was asked (target == tomorrow) or early the next morning (target == today, before 10:00)
    if target_d == today + timedelta(days=1):
        asked_dt = parse_iso_jst(checkin.get("asked_at"))
        if asked_dt and (base_now - asked_dt).total_seconds() <= 14 * 3600:
            return True
    if target_d == today and base_now.hour < 10:
        return True
    return False


def detect_and_handle_nightly_checkin_reply(
    db: PlannerDB,
    raw_text: str,
    ref_message_id: str | None = None,
    ref_content: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Handle a user's reply to the 23:00 "明日何する〜？" Discord check-in.

    Activates when:
      - User explicitly replied to the check-in message (`ref_message_id` or `ref_content`), OR
      - There is an active `pending` nightly check-in and the message isn't a future-dated memo/command.
    """
    base_now = (now or now_jst()).astimezone(JST)
    text = raw_text.strip().translate(FULLWIDTH_TRANS)
    if not text or len(text) > 200:
        return {"matched": False}

    # Resolve whether this message is answering a nightly check-in
    is_direct_reply = False
    checkin: dict[str, Any] | None = None

    if ref_message_id:
        checkin = db.find_nightly_checkin_by_message_id(ref_message_id)
        if checkin:
            is_direct_reply = True

    if not checkin and ref_content and "何する〜？" in ref_content:
        is_direct_reply = True
        # Infer target date from prompt or default tomorrow (or today if early morning)
        inferred = (base_now.date() + timedelta(days=1)) if base_now.hour >= 18 else base_now.date()
        checkin = db.get_nightly_checkin(inferred) or {
            "target_date": inferred.isoformat(),
            "status": "pending",
            "prompt_message_id": ref_message_id or "",
        }

    if not checkin:
        pending = db.get_latest_pending_nightly_checkin()
        if pending and _is_active_pending_checkin(pending, base_now):
            checkin = pending

    if not checkin:
        return {"matched": False}

    # If NOT a direct reply to the prompt message, protect normal future-dated memos, triage/recurring commands, and "今日は..." messages
    if not is_direct_reply:
        if OTHER_COMMAND_PAT.search(text):
            return {"matched": False}
        if FUTURE_DATE_MEMO_PAT.search(text):
            return {"matched": False}
        if re.match(r"^(?:今日|本日)(?:は|の)", text):
            return {"matched": False}
        # Let past-tense progress / ×-mark reports fall through
        if re.search(r"(?:終わった|完了した|無理だった|解けない|わからん)\s*$", text) or text.startswith("×"):
            return {"matched": False}

    target_date = date.fromisoformat(checkin["target_date"])
    d_label = f"{target_date.month}/{target_date.day}({WEEKDAYS_JA[target_date.weekday()]})"

    # 1. Skip / auto-draft confirmation ("お任せ", "特になし", "そのまま")
    if SKIP_REPLY_PAT.match(text):
        db.save_nightly_checkin(target_date, status="skipped", reply_text=raw_text.strip())
        return {
            "matched": True,
            "action": "skipped",
            "target_date": target_date.isoformat(),
            "roadmap_ids": [],
            "reply": f"了解〜！明日 **{d_label}** は自動のたたき台で明朝 `07:30` に用意しておくね🌙 おやすみ！",
        }

    # 2. Split casual reply into schedule/capacity clauses AND goal clauses
    rules = load_schedule_rules()
    clauses = _split_into_clauses(text)

    schedule_hint_events: list[dict[str, Any]] = []
    explicit_free_day = False
    direct_mode_level: int | None = None
    direct_target_minutes: int | None = None
    goal_clauses: list[str] = []

    for clause in clauses:
        # Check if clause explicitly ends with exclusive/goal cues alongside a task/study noun
        # e.g. "音響レポート60分だけ" should be a GOAL, not a 60-min capacity override!
        looks_like_goal = bool(
            re.search(r"(?:レポート|課題|テスト|試験|過去問|復習|予習|暗記|単語|スライド|P\.?\d+|問\d+|章|機材|リスト|発表|制作|演習|勉強)", clause)
            or re.search(r"(?:やる|終わらせる|進める|取り組む|仕上げる|構成まで|だけ$)", clause)
        )
        # Exception: bare "120分だけ" / "90分くらい" / "バタバタ日" without task subject IS a capacity override
        is_pure_time_or_mode = bool(
            re.match(r"^(?:明日|あした)?(?:は)?(?:約|だいたい)?(?:\d+(?:\.\d+)?時間(?:半)?|\d{1,3}分)(?:くらい|ぐらい|だけ|のみ|使える)?$", clause)
            or re.match(r"^(?:明日|あした)?(?:は)?(?:[1-5]|ムリ|無理|ほぼ無理日?|バタバタ日?|普通日?|ふつう日?|がっつり日?|全休|予定なし)$", clause)
        )

        sched = None if (looks_like_goal and not is_pure_time_or_mode) else _try_parse_schedule_clause(clause, target_date, base_now, rules)
        if sched:
            act = sched["action"]
            if act == "schedule_hint":
                if sched.get("is_explicit_free_day"):
                    explicit_free_day = True
                schedule_hint_events.extend(sched.get("hint_events", []))
            elif act == "mode_override":
                direct_mode_level = int(sched["level"])
            elif act == "minutes_override":
                direct_target_minutes = int(sched["target_minutes"])
        else:
            # Strip leading "明日は" / "あとは" / "これとこれだけ："
            clean_g = re.sub(r"^(?:やっぱり)?(?:明日|あした)(?:は|の目標は?)?\s*", "", clause).strip()
            clean_g = re.sub(r"^(?:これとこれ|これ|次|以下)?(?:だけ|のみ)(?:やる|やります|にする)?\s*[:：]\s*", "", clean_g).strip()
            if clean_g:
                goal_clauses.append(clean_g)

    # Apply schedule/capacity part first if present
    cap_result: dict[str, Any] | None = None
    roadmap_ids: list[str] = []

    if schedule_hint_events or explicit_free_day:
        existing_events = [] if explicit_free_day else db.list_calendar_events(target_date, target_date)
        combined = list(existing_events)
        existing_sigs = {(e.get("summary", ""), e.get("start_at", "")[:16]) for e in combined}
        for he in schedule_hint_events:
            sig = (he.get("summary", ""), he.get("start_at", "")[:16])
            if sig not in existing_sigs:
                combined.append(he)
        est = estimate_daily_capacity(target_date=target_date, events=combined, rules=rules, override=None)
        cap_result = apply_capacity_override(
            db,
            target_date=target_date,
            level=direct_mode_level or int(est["capacity_level"]),
            target_minutes=direct_target_minutes or int(est["available_minutes"]),
            source="23時チェックイン",
            note=raw_text.strip(),
            hint_events=schedule_hint_events,
        )
        roadmap_ids.extend(cap_result.get("roadmap_ids", []))
    elif direct_mode_level is not None or direct_target_minutes is not None:
        cap_result = apply_capacity_override(
            db,
            target_date=target_date,
            level=direct_mode_level,
            target_minutes=direct_target_minutes,
            source="23時チェックイン",
            note=raw_text.strip(),
        )
        roadmap_ids.extend(cap_result.get("roadmap_ids", []))

    # Apply goal declaration part if present
    decl_result: dict[str, Any] | None = None
    if goal_clauses:
        exclusive_only = bool(
            EXCLUSIVE_CUE_PAT.search(text)
            or any(re.search(r"(?:だけ|のみ)\s*$", g) for g in goal_clauses)
        )
        expanded_frags: list[str] = []
        for g in goal_clauses:
            # Split "AとB" inside goal clauses
            sub_parts = _split_multi_items(g)
            expanded_frags.extend(sub_parts if sub_parts else [g])
        parsed_items = [_parse_item_fragment(frag) for frag in expanded_frags]
        decl_result = apply_daily_declaration(
            db,
            target_date=target_date,
            items=parsed_items,
            exclusive_only=exclusive_only,
            replace_existing=True,
            raw_text=raw_text.strip(),
            source="23時チェックイン",
            now=base_now,
        )
        roadmap_ids.extend(decl_result.get("roadmap_ids", []))

    # Mark check-in answered
    db.save_nightly_checkin(target_date, status="answered", reply_text=raw_text.strip())

    # Build a single warm, clear confirmation reply for tomorrow
    sections: list[str] = [f"🌙 **了解！明日 {d_label} の予定・目標を反映してプランを組み直したよ！**"]

    if cap_result:
        if schedule_hint_events:
            ev_parts = [
                f"終日 {he['summary']}" if he.get("all_day") else f"{he['start_at'][11:16]}-{he['end_at'][11:16]} {he['summary']}"
                for he in schedule_hint_events
            ]
            sections.append(f"🗓️ **反映した予定**：{' / '.join(ev_parts)}")
        elif explicit_free_day:
            sections.append("🗓️ **反映した予定**：予定なし（フリー）")
        sections.append(
            f"⏱️ **明日の使える目安**：**{cap_result['mode_name']}（{format_minutes_detail(cap_result['target_minutes'])}）**"
        )

    if decl_result:
        mode_tag = "（これだけ集中・他のおすすめなし）" if decl_result["exclusive_only"] else "（固定・余り枠に控えめ候補のみ）"
        l_lines = [
            f"- 🔒 **{p['task_title']}**（{format_minutes_detail(p['allocated_minutes'])}）"
            + (f"｜目標: {p['user_goal_note']}" if p.get("user_goal_note") and p["user_goal_note"] != p["task_title"] else "")
            for p in decl_result["locked_plans"]
        ]
        sections.append(f"\n📌 **明日自分で決めたこと（固定）** {mode_tag}\n" + "\n".join(l_lines))
        if decl_result.get("optional_plans"):
            o_lines = [f"- 🌱 {p['task_title']}（{format_minutes_ja(p['allocated_minutes'])}）" for p in decl_result["optional_plans"]]
            sections.append("\n🌱 **余裕があれば**\n" + "\n".join(o_lines))
        if decl_result.get("roadmap_updates"):
            rm_lines = [f"- 📖 **{u['subject_name']}**: {u['range_label']}（目安 {format_minutes_ja(u['estimated_minutes'])}）" for u in decl_result["roadmap_updates"]]
            sections.append("\n📖 **テスト勉強ハブも連動更新**\n" + "\n".join(rm_lines))
    elif cap_result:
        m_lines = [
            f"- {'⭐ ' if m.get('is_first_step') else ''}**{m['task_title']}**（{format_minutes_ja(m['allocated_minutes'])}）"
            for m in cap_result.get("missions", [])
        ] or ["- 割当タスクなし"]
        sections.append("\n📋 **明日のたたき台（再計算後）**\n" + "\n".join(m_lines))

    sections.append("\n明朝 `07:30` の通知と Notion にもこのまま反映しておくね！おやすみ〜🌙")

    return {
        "matched": True,
        "action": "answered",
        "target_date": target_date.isoformat(),
        "capacity_updated": cap_result is not None,
        "declaration_updated": decl_result is not None,
        "capacity_result": cap_result,
        "declaration_result": decl_result,
        "roadmap_ids": sorted(set(roadmap_ids)),
        "reply": "\n".join(sections),
    }

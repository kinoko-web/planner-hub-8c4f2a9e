"""Notification message builders for 07:30 morning, 18:00 evening, and 23:00 night slots (pure minute-based)."""

from __future__ import annotations

from datetime import date
from typing import Any

from .db import format_minutes_detail, format_minutes_ja

WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]


def _fmt_date_ja(d: date) -> str:
    return f"{d.month}/{d.day}({WEEKDAYS_JA[d.weekday()]})"


def _truncate_line(text: str, limit: int = 1900) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 25].rstrip() + "\n…（続きはNotionで確認）"


def _severity_icon(severity: str) -> str:
    if severity in ("critical", "urgent"):
        return "🚨"
    if severity == "warning":
        return "⚠️"
    return "🔔"


def _format_capacity_badge(availability: dict[str, Any]) -> str:
    mode = availability.get("capacity_mode", "普通日")
    mins = int(availability.get("available_minutes", 0))
    src = "（Discord指定）" if availability.get("is_override") else "（カレンダー推定）"
    return f"**{mode}**（目安 {format_minutes_detail(mins)}）{src}"


def _format_ambiguous_all_day_note(availability: dict[str, Any], day_word: str) -> tuple[str, str]:
    ambig = availability.get("ambiguous_all_day_events") or []
    if not ambig:
        return "", ""
    joined = "・".join(f"「{x}」" for x in ambig[:3])
    return (
        f"\n🤔 終日予定 {joined} の負荷が自動判定しづらかったため仮推定です（{day_word}の余力を変えたい時は「{day_word}はバタバタ日」「{day_word}は120分くらい」等で返信してね）。",
        f"\n※終日予定{joined}の負荷不明→必要なら余力を返信で調整",
    )


def build_morning_messages(
    target_date: date,
    availability: dict[str, Any],
    missions: list[dict[str, Any]],
    overload_warnings: list[dict[str, Any]] | None = None,
    deadline_reminders: list[dict[str, Any]] | None = None,
    roadmap_overlays: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Build 07:30 morning start notification for Discord and LINE Messaging API."""
    date_label = _fmt_date_ja(target_date)
    busy = availability.get("busy_summary", [])
    free_slots = availability.get("free_slots", [])
    avail_mins = int(availability.get("available_minutes", 0))
    cap_mode = availability.get("capacity_mode", "普通日")
    ambig_d, ambig_l = _format_ambiguous_all_day_note(availability, "今日")

    schedule_lines = [
        f"- {b['time_range']} {b['summary']}" for b in busy
    ] or ["- 予定なし（終日フリー）"]
    slot_summary = " / ".join(f"{s['start']}-{s['end']}" for s in free_slots[:4]) or "空き枠少なめ"

    first_step = next((m for m in missions if m.get("is_first_step")), missions[0] if missions else None)

    mission_lines_discord: list[str] = []
    mission_lines_line: list[str] = []
    for idx, m in enumerate(missions, 1):
        star = "⭐" if m.get("is_first_step") else f"{idx}."
        sub = f"/{m['subcategory']}" if m.get("subcategory") else ""
        due = m["due_at"][5:10].replace("-", "/") if m.get("due_at") else "未定"
        alloc_min = int(m["allocated_minutes"])
        mission_lines_discord.append(
            f"{star} **{m['task_title']}** `[{m['category']}{sub}]`（締切 {due}）\n"
            f"   ・配分: **{format_minutes_detail(alloc_min)}**\n"
            f"   ・勉強法: {m['study_guide']}"
        )
        mission_lines_line.append(
            f"{star} {m['task_title']}（{format_minutes_ja(alloc_min)}・締切{due}）\n"
            f"  進め方: {m['study_guide']}"
        )

    if not mission_lines_discord:
        mission_lines_discord = ["- 本日の割当ミッションはありません。復習や前倒しタスクを追加できます。"]
        mission_lines_line = ["・本日の割当ミッションはありません。"]

    first_min = min(30, int(first_step["allocated_minutes"])) if first_step else 30
    first_block_discord = (
        f"🚀 **まず最初の{first_min}分で手をつける1個**\n"
        f"> **{first_step['task_title']}**（まずは{first_min}分だけ着手）\n"
        f"> 最初の一手: {first_step['study_guide']}"
        if first_step
        else "🚀 **まず最初に手をつける1個**\n> 未完了タスクはありません。ゆっくり過ごしましょう！"
    )
    first_block_line = (
        f"【最初の{first_min}分で手をつける1個】\n"
        f"▶ {first_step['task_title']}\n"
        f"  {first_step['study_guide']}"
        if first_step
        else "【最初に手をつける1個】\n▶ 今日の予定タスクはありません。"
    )

    rem_list = deadline_reminders or []
    rem_section_discord = ""
    rem_section_line = ""
    if rem_list:
        rem_d_lines = [
            f"- {_severity_icon(r.get('severity', 'heads_up'))} **{r['title']}**（{r['risk_label']}｜残り {format_minutes_detail(r['remaining_minutes'])}）"
            for r in rem_list[:6]
        ]
        rem_l_lines = [
            f"・{r['title']}（{r['risk_label']} / 残{format_minutes_ja(r['remaining_minutes'])}）"
            for r in rem_list[:6]
        ]
        rem_section_discord = "\n\n🔔 **締切リマインド（4日以内・事前通知）**\n" + "\n".join(rem_d_lines)
        rem_section_line = "\n\n【締切リマインド(4日以内)】\n" + "\n".join(rem_l_lines)

    rm_list = roadmap_overlays or []
    rm_section_discord = ""
    rm_section_line = ""
    if rm_list:
        rm_d_lines = []
        rm_l_lines = []
        for ov in rm_list[:4]:
            tag = "🛟予備日" if ov["is_buffer_day"] else f"{ov['round_no']}周目"
            nb_str = f"\n   ・Gemini Notebook: {ov['notebook_url']}" if ov.get("notebook_url") else ""
            rm_d_lines.append(
                f"- **{ov['subject_name']}**（{tag}｜テスト {ov['exam_date'][5:].replace('-', '/')}）\n"
                f"   ・今日の範囲: **{ov['range_label']}**（目安 {format_minutes_ja(ov['estimated_minutes'])}）\n"
                f"   ・手順: {ov['study_procedure']}\n"
                f"   ・疲れた日(25分): {ov['low_energy_menu']}{nb_str}"
            )
            rm_l_lines.append(
                f"・{ov['subject_name']}({tag}): {ov['range_label']}({format_minutes_ja(ov['estimated_minutes'])})\n"
                f"  手順: {ov['study_procedure']}"
            )
        rm_section_discord = "\n\n📖 **テスト勉強ハブ：今日の詳細範囲**\n" + "\n".join(rm_d_lines)
        rm_section_line = "\n\n【テスト勉強ハブ(今日の範囲)】\n" + "\n".join(rm_l_lines)

    warn_lines = [f"⚠️ {w['message']}" for w in (overload_warnings or [])]
    warn_section = ("\n\n" + "\n".join(warn_lines)) if warn_lines else ""

    override_guide_d = (
        "\n\n💬 今日の予定や余力を変えたい時だけ返信してね（未返信ならこのまま進めます）："
        "「今日はバタバタ日」「今日は120分くらい」「今日は18時からバイト」／ 数字 `1`ほぼ無理(30分) `2`バタバタ(90分) `3`普通(150分) `4`がっつり"
    )
    override_guide_l = "\n\n※変更したい時だけDiscordで「今日は90分くらい」や1〜4を返信（未返信ならこのまま）"

    discord_msg = (
        f"☀️ **おはようございます！ {date_label} 朝の作戦会議（07:30）**\n\n"
        f"📅 **今日の予定（iPhoneカレンダー同期）**\n"
        + "\n".join(schedule_lines)
        + f"\n⏱️ 今日の余力モード: {_format_capacity_badge(availability)}｜空き目安: {slot_summary}"
        + ambig_d
        + rem_section_discord
        + rm_section_discord
        + f"\n\n{first_block_discord}\n\n"
        f"📚 **今日の勉強ミッション**\n"
        + "\n".join(mission_lines_discord)
        + warn_section
        + override_guide_d
    )

    line_msg = (
        f"☀️ {date_label} 朝の勉強プラン(07:30)\n\n"
        f"【今日の予定】\n"
        + "\n".join(schedule_lines)
        + f"\n余力: {cap_mode}（{format_minutes_ja(avail_mins)}）\n"
        f"空き目安: {slot_summary}"
        + ambig_l
        + rem_section_line
        + rm_section_line
        + f"\n\n{first_block_line}\n\n"
        f"【今日のミッション】\n"
        + "\n".join(mission_lines_line)
        + warn_section
        + override_guide_l
    )

    return {"discord": discord_msg, "line": _truncate_line(line_msg)}


def _format_triage_blocks(triage_tasks: list[dict[str, Any]]) -> tuple[str, str]:
    if not triage_tasks:
        return "", ""
    d_lines = []
    l_lines = []
    for t in triage_tasks[:3]:
        d_lines.append(
            f"- 🧹 **{t['title']}**（繰越 **{t['carryover_count']}回**）\n"
            f"  ① さらに小さく割る（2分着手→30分）／ ② 締切を見直す ／ ③ 思い切って捨てる（保留・削除）\n"
            f"  ▶ 返信例: `「{t['title'][:10]}は①で」` / `「② 1/10」` / `「③で」`"
        )
        l_lines.append(
            f"・{t['title']}(繰越{t['carryover_count']}回) → ①小さく割る / ②締切見直し / ③捨てる"
        )
    return (
        "\n\n🧹 **先延ばし常習タスクの仕分け（繰越3回以上）**\n" + "\n".join(d_lines),
        "\n\n【先延ばし仕分け(繰越3回+)】\n" + "\n".join(l_lines),
    )


def build_evening_messages(check_data: dict[str, Any]) -> dict[str, str]:
    """Build 18:00 evening progress & deadline check notification (pure minute-based)."""
    d = date.fromisoformat(check_data["target_date"])
    date_label = _fmt_date_ja(d)
    prog = check_data["progress"]
    urgents = check_data["urgent_tasks"]
    triage_discord, triage_line = _format_triage_blocks(check_data.get("triage_tasks") or [])

    urgent_lines = [
        f"- {_severity_icon(u.get('severity', 'urgent'))} **{u['title']}**（{u['risk_label']}｜残り {format_minutes_detail(u['remaining_minutes'])}）"
        for u in urgents
    ] or ["- 4日以内に迫った未完了タスクはありません"]

    urgent_lines_line = [
        f"・{u['title']}（{u['risk_label']} / 残{format_minutes_ja(u['remaining_minutes'])}）"
        for u in urgents
    ] or ["・4日以内の未完了タスクなし"]

    eve_cap_min = int(prog["evening_capacity_minutes"])
    if check_data["needs_adjustment"]:
        keep_str = (
            "\n".join(f"- 今夜やる: **{k['title']}**（{format_minutes_ja(k['minutes'])}）" for k in check_data["keep_tonight"])
            or "- 今夜は休息優先"
        )
        defer_str = "\n".join(
            f"- 明日へ回す案: **{df['title']}**（{format_minutes_ja(df['minutes'])}）"
            for df in check_data["defer_to_tomorrow"]
        )
        adjust_discord = (
            f"🔄 **今日中に終わりきらないため、明日へ回す調整案**\n"
            f"（今夜18:00〜22:00の使える目安: {format_minutes_detail(eve_cap_min)}）\n"
            f"{keep_str}\n{defer_str}"
        )
        keep_line = (
            "\n".join(f"  今夜: {k['title']}({format_minutes_ja(k['minutes'])})" for k in check_data["keep_tonight"])
            or "  今夜: 休息優先"
        )
        defer_line = "\n".join(
            f"  明日へ: {df['title']}({format_minutes_ja(df['minutes'])})"
            for df in check_data["defer_to_tomorrow"]
        )
        adjust_line = f"【明日へ回す調整案】(今夜目安 {format_minutes_ja(eve_cap_min)})\n{keep_line}\n{defer_line}"
    else:
        adjust_discord = (
            f"✅ **このまま今夜の空き時間（目安 {format_minutes_ja(eve_cap_min)}）で完走できるペースです！**"
        )
        adjust_line = f"【調整案】今夜の空き時間({format_minutes_ja(eve_cap_min)})で完走可能です！"

    discord_msg = (
        f"🌆 **{date_label} 夕方の進捗＆期限チェック（18:00）**\n\n"
        f"⚠️ **期限リマインド・要注意タスク（4日以内）**\n"
        + "\n".join(urgent_lines)
        + f"\n\n📊 **今日の進捗**\n"
        f"- 完了: **{format_minutes_ja(prog['completed_minutes'])} / {format_minutes_ja(prog['allocated_minutes'])}**\n"
        f"- 残り: **{prog['remaining_tasks_count']}タスク（あと {format_minutes_detail(prog['remaining_minutes'])}）**\n\n"
        f"{adjust_discord}"
        + triage_discord
    )

    line_msg = (
        f"🌆 {date_label} 夕方チェック(18:00)\n\n"
        f"【期限リマインド(4日以内)】\n"
        + "\n".join(urgent_lines_line)
        + f"\n\n【今日の進捗】\n"
        f"完了: {format_minutes_ja(prog['completed_minutes'])}/{format_minutes_ja(prog['allocated_minutes'])}\n"
        f"残り: {prog['remaining_tasks_count']}件（あと{format_minutes_ja(prog['remaining_minutes'])}）\n\n"
        f"{adjust_line}"
        + triage_line
    )

    return {"discord": discord_msg, "line": _truncate_line(line_msg)}


def build_night_messages(rollover: dict[str, Any]) -> dict[str, str]:
    """Build 23:00 night wrap-up, rollover result, Sunday weekly summary, and 1-line streak (pure minute-based)."""
    today_d = date.fromisoformat(rollover["target_date"])
    tomorrow_d = date.fromisoformat(rollover["tomorrow_date"])
    today_label = _fmt_date_ja(today_d)
    tomorrow_label = _fmt_date_ja(tomorrow_d)

    ach = rollover["achievements"]
    ach_lines = [
        f"- ✅ **{a['title']}**（{format_minutes_ja(a['completed_minutes'])}）"
        + (" 完走!" if a["fully_completed"] else " 前進!")
        for a in ach
    ] or ["- 本日の完了記録はまだありません（明日リスタートしましょう！）"]
    ach_lines_line = [
        f"・{a['title']}（{format_minutes_ja(a['completed_minutes'])}）"
        for a in ach
    ] or ["・本日の完了記録なし"]

    carried = rollover["carried_over"]
    carry_lines = [
        f"- ➡️ **{c['title']}**：残り {format_minutes_ja(c['remaining_minutes'])} を翌日以降へ自動再配分"
        for c in carried
    ] or ["- やり残しなし！完璧な1日でした 🎉"]
    carry_lines_line = [
        f"・{c['title']}：残{format_minutes_ja(c['remaining_minutes'])}を翌日以降へ再配分"
        for c in carried
    ] or ["・やり残しなし！"]

    tmr_avail = rollover["tomorrow_availability"]
    tmr_mode = tmr_avail.get("capacity_mode", "普通日")
    tmr_mins = int(tmr_avail.get("available_minutes", 0))
    tmr_ambig_d, tmr_ambig_l = _format_ambiguous_all_day_note(tmr_avail, "明日")
    tmr_busy = [f"- {b['time_range']} {b['summary']}" for b in tmr_avail.get("busy_summary", [])] or ["- 予定なし"]
    tmr_missions = rollover["tomorrow_missions"]
    tmr_mission_discord = [
        f"- {'⭐ ' if m.get('is_first_step') else ''}**{m['task_title']}**（{format_minutes_detail(m['allocated_minutes'])}）\n"
        f"  勉強法: {m['study_guide']}"
        for m in tmr_missions
    ] or ["- 明日の割当ミッションはありません"]
    tmr_mission_line = [
        f"・{'★' if m.get('is_first_step') else ''}{m['task_title']}({format_minutes_ja(m['allocated_minutes'])})"
        for m in tmr_missions
    ] or ["・明日のミッションなし"]

    warn_lines = [f"⚠️ {w['message']}" for w in rollover.get("overload_warnings", [])]
    warn_section = ("\n\n" + "\n".join(warn_lines)) if warn_lines else ""

    triage_discord, triage_line = _format_triage_blocks(rollover.get("triage_tasks") or [])

    weekly = rollover.get("weekly_summary")
    weekly_discord = ""
    weekly_line = ""
    if weekly:
        cat_d = " / ".join(f"{c['category']}: {format_minutes_ja(c['minutes'])}" for c in weekly["category_breakdown"]) or "記録なし"
        weekly_discord = (
            f"\n\n📊 **今週の達成まとめ（{weekly['week_start'][5:].replace('-', '/')}〜{weekly['week_end'][5:].replace('-', '/')}）**\n"
            f"- 完了タスク: **{weekly['completed_tasks_count']}件**｜稼働日数: **{weekly['active_days']}/7日**｜総作業時間: **{weekly['total_time_label']}**\n"
            f"- カテゴリ別: {cat_d}\n"
            f"- 一番頑張ったこと: **{weekly['top_effort']}**\n"
            f"- 💐 {weekly['encouragement']}"
        )
        weekly_line = (
            f"\n\n【今週の達成まとめ】\n"
            f"完了{weekly['completed_tasks_count']}件 / 稼働{weekly['active_days']}日 / 計{weekly['total_time_label']}\n"
            f"内訳: {cat_d}\n"
            f"一番頑張った: {weekly['top_effort']}\n"
            f"{weekly['encouragement']}"
        )

    streak_line = (rollover.get("streak") or {}).get("one_line", "")
    streak_footer = f"\n{streak_line}" if streak_line else ""
    tmr_override_d = (
        "\n💬 明日の予定をひと言送るだけで空き時間を再計算します（気が向いた時だけでOK・未返信なら自動推定のまま）：\n"
        "  例：`明日は3限まで授業で18時からバイト` / `明日はバタバタ日` / `明日は120分くらい`"
    )
    tmr_override_l = "\n※明日の予定をDiscordでひと言送れば空き時間を自動再計算（未返信ならこのまま）"

    total_done_label = format_minutes_detail(rollover["total_completed_minutes"])

    discord_msg = (
        f"🌙 **{today_label} 夜の締め＆明日の準備（23:00）**\n\n"
        f"🏆 **今日終わらせたこと（計 {total_done_label}）**\n"
        + "\n".join(ach_lines)
        + f"\n\n🔁 **やり残しの翌日自動繰り越し**\n"
        + "\n".join(carry_lines)
        + triage_discord
        + f"\n\n📅 **明日 {tomorrow_label} の予定**（余力: {_format_capacity_badge(tmr_avail)}）\n"
        + "\n".join(tmr_busy)
        + tmr_ambig_d
        + f"\n\n📝 **明日の勉強ミッション**\n"
        + "\n".join(tmr_mission_discord)
        + warn_section
        + weekly_discord
        + f"\n\nおつかれさまでした！しっかり休んで明日に備えましょう。{tmr_override_d}{streak_footer}"
    )

    line_msg = (
        f"🌙 {today_label} 夜の振り返り(23:00)\n\n"
        f"【今日の達成】計{format_minutes_ja(rollover['total_completed_minutes'])}\n"
        + "\n".join(ach_lines_line)
        + "\n\n【翌日への自動繰越】\n"
        + "\n".join(carry_lines_line)
        + triage_line
        + f"\n\n【明日 {tomorrow_label} の予定】({tmr_mode}・{format_minutes_ja(tmr_mins)})\n"
        + "\n".join(tmr_busy)
        + tmr_ambig_l
        + "\n\n【明日のミッション】\n"
        + "\n".join(tmr_mission_line)
        + warn_section
        + weekly_line
        + tmr_override_l
        + streak_footer
    )

    return {"discord": discord_msg, "line": _truncate_line(line_msg)}

"""Deterministic natural-language Japanese task memo parser (Asia/Tokyo)."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import date, datetime, timedelta
from typing import Any

from .config import JST, load_categories_config, now_jst, parse_iso_jst
from .study_advisor import recommend_study_method

WEEKDAY_MAP = {"月": 0, "火": 1, "水": 2, "木": 3, "金": 4, "土": 5, "日": 6}

AMBIGUOUS_PATTERNS = [
    r"来週くらい",
    r"来週あたり",
    r"来週中",
    r"来週(?![月火水木金土日])",
    r"今月中",
    r"来月中",
    r"テスト前(?:まで)?",
    r"試験前(?:まで)?",
    r"そのうち",
    r"いつか",
    r"近いうち",
    r"なるはや",
    r"なるべく早(?:く|め)",
    r"余裕(?:が)?ある(?:とき|時)",
    r"未定",
    r"\bTBD\b",
    r"\bTBA\b",
    r"くらい(?:まで)?",
    r"あたり(?:まで)?",
    r"頃(?:まで)?",
]


def _extract_time(text: str) -> tuple[int, int, str] | None:
    """Extract HH:MM or H時(MM分) from text."""
    # Explicit HH:MM
    m = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", text)
    if m:
        h, minute = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= minute <= 59:
            return h, minute, m.group(0)

    # Japanese H時MM分 or 午後H時
    m = re.search(r"(午前|午後)?(\d{1,2})時(?:(\d{1,2})分|半)?", text)
    if m:
        ampm = m.group(1)
        h = int(m.group(2))
        if m.group(0).endswith("半"):
            minute = 30
        elif m.group(3):
            minute = int(m.group(3))
        else:
            minute = 0
        if ampm == "午後" and 1 <= h <= 11:
            h += 12
        elif ampm == "午前" and h == 12:
            h = 0
        if 0 <= h <= 23 and 0 <= minute <= 59:
            return h, minute, m.group(0)

    if "昼まで" in text or "正午" in text:
        return 12, 0, "昼まで"
    return None


def parse_due_expression(text: str, base_now: datetime) -> dict[str, Any]:
    """
    Parse due date/time in Asia/Tokyo.
    If ambiguous, NEVER fabricate a date: return due_ambiguous=True + matched cue.
    """
    today = base_now.date()
    time_info = _extract_time(text)
    default_h, default_m = (time_info[0], time_info[1]) if time_info else (23, 59)

    time_token = time_info[2] if time_info else ""

    # 1. Explicit YYYY-MM-DD or YYYY/MM/DD
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})日?", text)
    if m:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        dt = datetime(d.year, d.month, d.day, default_h, default_m, tzinfo=JST)
        return {"due_at": dt.isoformat(), "due_ambiguous": False, "matched": m.group(0), "matched_time": time_token}

    # 2. Explicit M/D or M月D日
    m = re.search(r"(?<!\d)(\d{1,2})[月/](\d{1,2})日?(?:まで|締切|〆|テスト|試験)?", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            year = today.year
            try:
                candidate = date(year, month, day)
            except ValueError:
                candidate = None
            if candidate is not None:
                # Roll forward to next year if more than 60 days in the past
                if (today - candidate).days > 60:
                    try:
                        candidate = date(year + 1, month, day)
                    except ValueError:
                        pass
                dt = datetime(candidate.year, candidate.month, candidate.day, default_h, default_m, tzinfo=JST)
                return {"due_at": dt.isoformat(), "due_ambiguous": False, "matched": m.group(0), "matched_time": time_token}

    # 3. Relative N日後
    m = re.search(r"(\d{1,2})日後(?:まで)?", text)
    if m:
        d = today + timedelta(days=int(m.group(1)))
        dt = datetime(d.year, d.month, d.day, default_h, default_m, tzinfo=JST)
        return {"due_at": dt.isoformat(), "due_ambiguous": False, "matched": m.group(0), "matched_time": time_token}

    # 4. 今週/来週/次の + 曜日
    m = re.search(r"(今週|来週|次の)(月|火|水|木|金|土|日)(?:曜(?:日)?)?(?:まで|締切|〆)?", text)
    if m:
        scope, wd_char = m.group(1), m.group(2)
        target_wd = WEEKDAY_MAP[wd_char]
        monday_this_week = today - timedelta(days=today.weekday())
        if scope == "今週":
            d = monday_this_week + timedelta(days=target_wd)
            if d < today:
                d += timedelta(days=7)
        elif scope == "来週":
            d = monday_this_week + timedelta(days=7 + target_wd)
        else:  # 次の
            diff = (target_wd - today.weekday()) % 7
            diff = 7 if diff == 0 else diff
            d = today + timedelta(days=diff)
        dt = datetime(d.year, d.month, d.day, default_h, default_m, tzinfo=JST)
        return {"due_at": dt.isoformat(), "due_ambiguous": False, "matched": m.group(0), "matched_time": time_token}

    # 5. 今日 / 明日 / 明後日
    for kw, delta in (("明後日", 2), ("あさって", 2), ("明日", 1), ("あした", 1), ("今日", 0), ("本日", 0)):
        if kw in text:
            d = today + timedelta(days=delta)
            dt = datetime(d.year, d.month, d.day, default_h, default_m, tzinfo=JST)
            return {"due_at": dt.isoformat(), "due_ambiguous": False, "matched": kw, "matched_time": time_token}

    # 6. Ambiguous date expression detection -> DO NOT guess!
    for pat in AMBIGUOUS_PATTERNS:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return {
                "due_at": None,
                "due_ambiguous": True,
                "matched": m.group(0),
                "matched_time": time_token,
            }

    # No deadline mentioned at all -> also treat as ambiguous if it looks like a deadline-sensitive task
    return {
        "due_at": None,
        "due_ambiguous": True,
        "matched": "",
        "matched_time": time_token,
    }


def _round_minutes(minutes: float) -> int:
    return max(15, int(round(minutes / 15.0)) * 15)


def _extract_effort_and_volume(text: str, item_type: str, cfg: dict[str, Any]) -> tuple[int, str, list[str]]:
    """Extract estimated minutes (rounded to 15-min increments) and volume notes."""
    matched_tokens: list[str] = []
    volume_parts: list[str] = []
    minutes: int | None = None

    # Explicit hours (with optional 半 or minutes): 3時間 / 2.5h / 1時間半 / 1時間30分
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:時間|h|hr|hrs)(?:\s*(半|\d{1,2}\s*分))?(?:くらい|ぐらい|ほど)?",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        mins_f = float(m.group(1)) * 60.0
        tail = m.group(2) or ""
        if tail == "半":
            mins_f += 30.0
        elif tail:
            mins_f += float(re.sub(r"\D", "", tail))
        minutes = _round_minutes(mins_f)
        matched_tokens.append(m.group(0))

    # Explicit minutes: 90分 / 45min / 30分くらい
    if minutes is None:
        m = re.search(r"(\d{1,3})\s*(?:分|min)(?:くらい|ぐらい|ほど)?", text, flags=re.IGNORECASE)
        if m:
            # Avoid matching timestamps like 23時59分
            start_pos = m.start()
            if start_pos == 0 or text[start_pos - 1] != "時":
                minutes = _round_minutes(int(m.group(1)))
                matched_tokens.append(m.group(0))

    # Legacy fallback if someone still types Nポモ / Nコマ
    if minutes is None:
        m = re.search(r"(\d{1,2})\s*(?:ポモドーロ|ポモ|コマ)", text)
        if m:
            minutes = _round_minutes(int(m.group(1)) * 25)
            matched_tokens.append(m.group(0))

    # Volume hints (words / questions / pages / chapters / slides)
    for pat, label_fn, min_est_fn in (
        (r"(\d{3,5})\s*字(?:程度|くらい|以上)?", lambda m: f"{m.group(1)}字", lambda m: _round_minutes(max(45, int(m.group(1)) * 0.06))),
        (r"(\d{1,3})\s*問", lambda m: f"{m.group(1)}問", lambda m: _round_minutes(max(30, int(m.group(1)) * 6))),
        (r"(\d{1,3})\s*(?:ページ|頁|p\b)", lambda m: f"{m.group(1)}ページ", lambda m: _round_minutes(max(30, int(m.group(1)) * 4))),
        (r"第?(\d{1,2})\s*[〜~\-ー]\s*(\d{1,2})\s*章", lambda m: f"第{m.group(1)}〜{m.group(2)}章", lambda m: _round_minutes(max(45, (int(m.group(2)) - int(m.group(1)) + 1) * 45))),
        (r"スライド\s*(\d{1,2})\s*枚", lambda m: f"スライド{m.group(1)}枚", lambda m: _round_minutes(max(45, int(m.group(1)) * 8))),
    ):
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            volume_parts.append(label_fn(m))
            if minutes is None:
                minutes = min_est_fn(m)

    if minutes is None:
        default_map = cfg.get("default_minutes_by_type", {"タスク": 45, "勉強テーマ": 90})
        minutes = int(default_map.get(item_type, 45))

    return minutes, " / ".join(volume_parts), matched_tokens


def _classify_category_and_type(text: str, cfg: dict[str, Any]) -> tuple[str, str | None, str]:
    """Classify category, optional circle subcategory, and item_type."""
    lower = text.lower()

    # Check circle subcategory cues first (strong signal for サークル仕事)
    subcat_keywords: dict[str, list[str]] = cfg.get("circle_subcategory_keywords", {})
    matched_subcat: str | None = None
    for subcat, kws in subcat_keywords.items():
        if any(kw.lower() in lower for kw in kws):
            matched_subcat = subcat
            break

    scores: dict[str, int] = {cat: 0 for cat in cfg["categories"]}
    for cat, kws in cfg.get("category_keywords", {}).items():
        for kw in kws:
            if kw.lower() in lower:
                scores[cat] += 2 if len(kw) >= 2 else 1

    if matched_subcat:
        scores["サークル仕事"] += 5

    # Tie-break order: Acoustics > Circle > Study > ID/Other Univ > Life/Misc
    tie_order = [
        "大学音響課題",
        "サークル仕事",
        "大学自習復習",
        "大学IDその他課題",
        "家事バイト等その他",
    ]
    best_cat = max(tie_order, key=lambda c: (scores.get(c, 0), -tie_order.index(c)))
    if scores.get(best_cat, 0) == 0:
        best_cat = "家事バイト等その他"

    subcategory: str | None = None
    if best_cat == "サークル仕事":
        subcategory = matched_subcat or "その他"

    # Determine item_type: タスク vs 勉強テーマ
    study_kws = cfg.get("study_theme_keywords", [])
    is_study = best_cat == "大学自習復習" or any(kw.lower() in lower for kw in study_kws)
    # Explicit deliverable overrides to タスク unless it's a test/exam prep
    if any(w in text for w in ("提出", "レポート", "申請", "連絡", "シフト", "買い物")) and not any(
        w in text for w in ("テスト", "試験", "過去問", "暗記", "復習")
    ):
        is_study = False

    item_type = "勉強テーマ" if is_study else "タスク"
    return best_cat, subcategory, item_type


def _determine_priority(text: str, due_at: str | None, base_now: datetime) -> str:
    if any(w in text for w in ("優先度高", "優先:高", "重要", "至急", "急ぎ", "絶対", "必修", "テスト", "期末", "中間")):
        return "高"
    if any(w in text for w in ("優先度低", "優先:低", "余裕", "できれば", "任意")):
        return "低"
    if due_at:
        dt = parse_iso_jst(due_at)
        if dt is not None and (dt - base_now).total_seconds() <= 48 * 3600:
            return "高"
    return "中"


def _format_reminder_label(hours_before: int) -> str:
    if hours_before >= 24 and hours_before % 24 == 0:
        days = hours_before // 24
        if days == 1:
            return "期限前日"
        return f"期限{days}日前"
    return f"期限{hours_before}時間前"


def build_default_reminders(due_at: str | None, item_type: str, base_now: datetime) -> list[dict[str, str]]:
    """Generate default reminder timestamps (e.g. 4d, 3d, 1d, 3h before due) in Asia/Tokyo."""
    if not due_at:
        return []
    due_dt = parse_iso_jst(due_at)
    if not due_dt:
        return []
    cfg = load_categories_config()
    hours_list = cfg.get("default_reminders_hours_before", {}).get(item_type, [96, 72, 24, 3])
    reminders: list[dict[str, str]] = []
    for h in sorted({int(x) for x in hours_list}, reverse=True):
        remind_dt = due_dt - timedelta(hours=h)
        if remind_dt > base_now:
            reminders.append({"label": _format_reminder_label(h), "remind_at": remind_dt.isoformat()})
    if not reminders and due_dt > base_now:
        reminders.append({"label": "期限直前", "remind_at": (base_now + timedelta(minutes=30)).isoformat()})
    return reminders


def compute_dedupe_hash(title: str, category: str, due_at: str | None) -> str:
    """Create a stable hash to prevent duplicate registrations."""
    norm_title = re.sub(r"\s+", "", title).lower()
    due_day = due_at[:10] if due_at else "no-due"
    raw = f"{norm_title}|{category}|{due_day}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _clean_title(raw_text: str, strip_tokens: list[str]) -> str:
    title = raw_text.strip()
    for tok in strip_tokens:
        if tok:
            title = title.replace(tok, " ")
    # Remove explicit metadata tags
    title = re.sub(
        r"(?:優先度[:：]?(?:高|中|低)|(?:^|\s)(?:重要|至急|急ぎ)(?=$|\s)|締切|〆|まで|くらい|ぐらい|ほど|要確認)",
        " ",
        title,
    )
    title = re.sub(r"[\s　]+", " ", title).strip(" ・、。,-/()")
    return title if len(title) >= 2 else raw_text.strip()


def parse_memo(
    raw_text: str,
    now: datetime | None = None,
    source: str = "Discord",
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse a raw Japanese 1-line memo into a structured task/study payload."""
    base_now = (now or now_jst()).astimezone(JST)
    cfg = load_categories_config()
    overrides = overrides or {}

    due_info = parse_due_expression(raw_text, base_now)
    due_at = overrides.get("due_at", due_info["due_at"])
    due_ambiguous = bool(overrides.get("due_ambiguous", due_info["due_ambiguous"]))
    if overrides.get("due_at"):
        due_ambiguous = False

    category, subcategory, item_type = _classify_category_and_type(raw_text, cfg)
    category = overrides.get("category", category)
    if category == "サークル仕事":
        subcategory = overrides.get("subcategory", subcategory or "その他")
    else:
        subcategory = None
    item_type = overrides.get("item_type", item_type)

    est_minutes, volume_note, effort_tokens = _extract_effort_and_volume(raw_text, item_type, cfg)
    if overrides.get("estimated_minutes"):
        est_minutes = max(15, int(overrides["estimated_minutes"]))
    elif overrides.get("estimated_pomodoros"):
        est_minutes = max(15, int(overrides["estimated_pomodoros"]) * 25)
    if overrides.get("volume_note") is not None:
        volume_note = str(overrides["volume_note"])

    priority = overrides.get("priority") or _determine_priority(raw_text, due_at, base_now)
    status = overrides.get("status", "未着手")

    strip_tokens = list(effort_tokens)
    if due_info.get("matched"):
        strip_tokens.append(due_info["matched"])
    if due_info.get("matched_time"):
        strip_tokens.append(due_info["matched_time"])
    title = overrides.get("title") or _clean_title(raw_text, strip_tokens)

    advice = recommend_study_method(
        title=title,
        category=category,
        item_type=item_type,
        subcategory=subcategory,
        volume_note=volume_note,
        raw_input=raw_text,
    )
    reminders = build_default_reminders(due_at, item_type, base_now)
    dedupe_hash = compute_dedupe_hash(title, category, due_at)

    clarification_question = ""
    if due_ambiguous:
        cue = due_info.get("matched") or "期限未記載"
        clarification_question = (
            f"「{title}」（{category}）の期限表現（{cue}）が曖昧なため、勝手に日付を確定せず保留しました。"
            f"具体的な期限日（例：`12/30 23:59` や `2026-12-30`）を返信してください。"
        )

    return {
        "title": title,
        "item_type": item_type,
        "category": category,
        "subcategory": subcategory,
        "due_at": due_at,
        "due_ambiguous": due_ambiguous,
        "estimated_minutes": est_minutes,
        "estimated_pomodoros": max(1, (est_minutes + 24) // 25),
        "volume_note": volume_note,
        "priority": priority,
        "status": status,
        "study_method": advice["overall_method"],
        "study_profile_label": advice["label"],
        "reminders": reminders,
        "source": source,
        "raw_input": raw_text,
        "dedupe_hash": dedupe_hash,
        "clarification_question": clarification_question,
    }


def format_intake_reply(result: dict[str, Any]) -> str:
    """Format a user-friendly Discord / chat reply after intake (pure minute-based)."""
    from .db import format_minutes_detail

    status = result["status"]
    payload = result["payload"]
    if status == "pending_clarification":
        return (
            f"❓ **期限の確認が必要です**（ID: `{result['intake_id']}`）\n"
            f"{result['clarification_question']}\n"
            f"・推定分類: `{payload['category']}`"
            + (f" / `{payload['subcategory']}`" if payload.get("subcategory") else "")
            + f"（{payload['item_type']}・目安 {format_minutes_detail(payload['estimated_minutes'])}）"
        )

    task = result["task"]
    tag = "♻️ **重複検知（既存タスクを保持）**" if status == "duplicate" else "✅ **タスクを登録しました**"
    due_disp = task["due_at"][:16].replace("T", " ") if task.get("due_at") else "未設定"
    sub = f" / {task['subcategory']}" if task.get("subcategory") else ""
    rems = task.get("reminders") or []
    if rems:
        rem_parts = [
            f"{r['remind_at'][5:10].replace('-', '/')} {r['remind_at'][11:16]}({r['label']})"
            for r in rems[:4]
        ]
        next_rem = " / ".join(rem_parts)
    else:
        next_rem = "なし"
    cal_note = payload.get("calibration_note") or ""
    cal_suffix = f"（※{cal_note}）" if cal_note else ""
    return (
        f"{tag}\n"
        f"・**タイトル**: {task['title']}（`{task['id']}`）\n"
        f"・**種別 / カテゴリ**: {task['item_type']} / `{task['category']}{sub}`\n"
        f"・**期限（JST）**: {due_disp}｜**優先度**: {task['priority']}｜**状態**: {task['status']}\n"
        f"・**見積り**: {format_minutes_detail(task['estimated_minutes'])}{cal_suffix}"
        + (f"｜必要量: {task['volume_note']}" if task.get("volume_note") else "")
        + f"\n・**リマインド予定**: {next_rem}\n"
        f"・**おすすめ勉強法**: {task['study_method']}"
    )

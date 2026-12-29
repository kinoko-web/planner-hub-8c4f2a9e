"""
Natural-language Discord schedule hint & direct capacity override parser.

Supports:
  1. Direct mode overrides:
       - "1".."5", "明日2", "明日はバタバタ日", "今日ムリ", "明日はがっつり"
  2. Direct minute/hour overrides:
       - "明日は120分くらい", "明日は2時間くらい", "今日は45分だけ", "今日は1時間半"
  3. Natural-language schedule hints for today/tomorrow/day-after-tomorrow:
       - "明日は3限まで授業で18時からバイト"
       - "明日は昼から友達と遊ぶ"
       - "明日18時からバイト"
       - "明日は13時〜17時ゼミ"
       - "明日は全休" / "明日は予定なし"
  4. Reset:
       - "余力リセット" / "明日リセット"

Safety: Explicitly avoids hijacking normal task/study memos containing deliverable/deadline words.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .config import JST, load_schedule_rules, now_jst

FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９：", "0123456789:")

# Words that strongly indicate a task/study memo rather than a schedule availability hint
TASK_MEMO_GUARD_WORDS = (
    "課題",
    "レポート",
    "提出",
    "締切",
    "〆",
    "小テスト",
    "中間テスト",
    "期末テスト",
    "試験対策",
    "過去問",
    "復習",
    "予習",
    "暗記",
    "単語",
    "議事録",
    "シフト提出",
    "振込",
    "申請",
    "プロトタイプ",
    "スライド作成",
    "発表資料",
)

FREE_DAY_PATTERNS = (
    r"全休",
    r"予定(?:は)?なし",
    r"予定ない",
    r"何もない",
    r"一日フリー",
    r"終日フリー",
    r"フリー(?:です|だよ)?$",
    r"ずっと空き",
    r"完全オフ",
)

VAGUE_TIME_STARTS = [
    (r"朝から", (9, 0)),
    (r"午前中", (9, 30)),
    (r"昼過ぎから", (13, 0)),
    (r"(?:お)?昼から", (11, 30)),
    (r"午後から", (13, 0)),
    (r"夕方から", (17, 0)),
    (r"夜から|夜に", (18, 30)),
]


def _clamp_hm(h: int, m: int) -> tuple[int, int]:
    if h >= 23:
        return 23, 0
    if h < 0:
        return 0, 0
    return h, max(0, min(59, m))


def _make_iso(d: date, h: int, m: int) -> str:
    ch, cm = _clamp_hm(h, m)
    return datetime(d.year, d.month, d.day, ch, cm, tzinfo=JST).isoformat()


def _parse_hm_tokens(h_str: str, colon_m: str | None, jp_m: str | None, raw_match: str) -> tuple[int, int]:
    h = int(h_str)
    if colon_m:
        m = int(colon_m)
    elif "半" in raw_match:
        m = 30
    elif jp_m:
        m = int(jp_m)
    else:
        m = 0
    return _clamp_hm(h, m)


def _resolve_target_date(day_word: str | None, base_now: datetime) -> date:
    today = base_now.date()
    if day_word in ("明後日", "あさって"):
        return today + timedelta(days=2)
    if day_word in ("明日", "あした"):
        return today + timedelta(days=1)
    if day_word in ("今日", "本日"):
        return today
    # 21:00-23:59 JST: right around 23:00 tomorrow check -> default tomorrow
    return (today + timedelta(days=1)) if base_now.hour >= 21 else today


def _lookup_activity_duration(label: str, rules: dict[str, Any]) -> tuple[str, int]:
    durations: dict[str, int] = rules.get("hint_activity_durations_minutes", {})
    clean = label.strip(" ・、。でをはに")
    for kw, mins in sorted(durations.items(), key=lambda kv: -len(kv[0])):
        if kw.lower() in clean.lower():
            return clean or kw, int(mins)
    return clean or "予定", 150


def _contains_task_guard(text: str) -> bool:
    if any(w in text for w in TASK_MEMO_GUARD_WORDS):
        return True
    if re.search(r"(?:やる|やろう|終わらせる|おわらせる|進める|取り組む|だけにする|に変更|へ変更|宣言)", text):
        return True
    return False


def parse_capacity_or_schedule_input(
    raw_text: str,
    now: datetime | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Parse a Discord/chat message for:
      - `action == "reset"`
      - `action == "mode_override"` (explicit level 1..5 or mode keyword)
      - `action == "minutes_override"` (explicit minutes/hours like "明日は120分くらい")
      - `action == "schedule_hint"` (natural-language schedule like "明日は3限まで授業で18時からバイト")
    Returns `{"matched": False}` if the text should fall through to triage/recurring/roadmap/intake.
    """
    base_now = (now or now_jst()).astimezone(JST)
    rules = rules or load_schedule_rules()
    text = raw_text.strip().translate(FULLWIDTH_DIGITS)
    if not text or len(text) > 120:
        return {"matched": False}

    # 0. Explicit reset
    m_reset = re.match(r"^(今日|明日|明後日)?(?:の)?余力リセット$", text)
    if m_reset:
        return {
            "matched": True,
            "action": "reset",
            "target_date": _resolve_target_date(m_reset.group(1), base_now),
            "raw_text": raw_text.strip(),
        }

    # 1. Single digit or explicit `<今日|明日|明後日>? 余力? <1-5>`
    m_num = re.match(r"^(今日|明日|明後日)?(?:の)?(?:余力)?\s*([1-5])$", text)
    if m_num:
        target_date = _resolve_target_date(m_num.group(1), base_now)
        lvl = int(m_num.group(2))
        # On weekend/holiday, shortcut `4` maps to `がっつり日（休日）` (level 5)
        if lvl == 4 and target_date.weekday() >= 5:
            lvl = 5
        return {
            "matched": True,
            "action": "mode_override",
            "target_date": target_date,
            "level": lvl,
            "raw_text": raw_text.strip(),
        }

    # 2. Direct mode keyword override (e.g. "明日はバタバタ日", "今日ムリ", "明日はがっつり")
    mode_phrases = [
        (r"^(今日|本日|明日|あした|明後日|あさって)?(?:は|の余力は?)?(?:ムリ|無理|ほぼ無理|最低限|無理日|ほぼ無理日)(?:です|かな|かも|で)?$", 1),
        (r"^(今日|本日|明日|あした|明後日|あさって)?(?:は|の余力は?)?(?:バタバタ|ばたばた|バタバタ日|軽め|忙しめ)(?:です|かな|かも|で)?$", 2),
        (r"^(今日|本日|明日|あした|明後日|あさって)?(?:は|の余力は?)?(?:ふつう|普通|普通日|ふつう日|通常)(?:です|かな|かも|で)?$", 3),
        (r"^(今日|本日|明日|あした|明後日|あさって)?(?:は|の余力は?)?(?:がっつり|ガッツリ|がっつり日|集中日)(?:[（(]?平日[）)]?)?(?:です|かな|かも|で)?$", 4),
        (r"^(今日|本日|明日|あした|明後日|あさって)?(?:は|の余力は?)?(?:がっつり|ガッツリ|がっつり日)(?:[（(]?休日[）)]?)(?:です|かな|かも|で)?$", 5),
    ]
    for pat, lvl in mode_phrases:
        m_mode = re.match(pat, text)
        if m_mode:
            target_date = _resolve_target_date(m_mode.group(1), base_now)
            if lvl == 4 and "平日" not in text and target_date.weekday() >= 5:
                lvl = 5
            return {
                "matched": True,
                "action": "mode_override",
                "target_date": target_date,
                "level": lvl,
                "raw_text": raw_text.strip(),
            }

    # Safety guard: do not intercept task/study memos with deliverable/deadline words
    if _contains_task_guard(text):
        return {"matched": False}

    # 3. Direct minutes / hours override (e.g. "明日は120分くらい", "今日は45分だけ", "明日は2時間半使える")
    m_min_ov = re.match(
        r"^(今日|本日|明日|あした|明後日|あさって)(?:は|の空き時間は?|の余力は?)?\s*"
        r"(?:約|だいたい)?(?:(\d+(?:\.\d+)?)\s*時間(?:\s*(半|\d{1,2}\s*分))?|(\d{1,3})\s*分)"
        r"\s*(?:くらい|ぐらい|ほど|だけ|のみ|使える|いける|できそう|かな|かも|予定)?$",
        text,
    )
    if m_min_ov:
        target_date = _resolve_target_date(m_min_ov.group(1), base_now)
        if m_min_ov.group(2):
            mins = int(round(float(m_min_ov.group(2)) * 60))
            tail = m_min_ov.group(3) or ""
            if tail == "半":
                mins += 30
            elif tail:
                mins += int(re.sub(r"\D", "", tail))
        else:
            mins = int(m_min_ov.group(4))
        # Round cleanly to 15-minute steps, bounded [15, 360]
        rounded = max(15, min(360, int(round(mins / 15.0)) * 15))
        return {
            "matched": True,
            "action": "minutes_override",
            "target_date": target_date,
            "target_minutes": rounded,
            "raw_text": raw_text.strip(),
        }

    # 4. Natural-language schedule hint for today/tomorrow/day-after-tomorrow
    m_day_lead = re.match(r"^(今日|本日|明日|あした|明後日|あさって)(?:は|の予定は?|,|、|\s)?(.*)$", text)
    if not m_day_lead:
        return {"matched": False}

    day_word = m_day_lead.group(1)
    body = m_day_lead.group(2).strip()
    if not body:
        return {"matched": False}

    target_date = _resolve_target_date(day_word, base_now)
    hint_events: list[dict[str, Any]] = []
    consumed_spans: list[tuple[int, int]] = []

    def _overlaps_consumed(s: int, e: int) -> bool:
        return any(not (e <= cs or s >= ce) for cs, ce in consumed_spans)

    periods_cfg = rules.get("university_periods", {})

    # 4a. Explicit free-day phrase ("明日は全休", "明日は予定なし")
    if any(re.search(p, body) for p in FREE_DAY_PATTERNS):
        return {
            "matched": True,
            "action": "schedule_hint",
            "target_date": target_date,
            "hint_events": [],
            "is_explicit_free_day": True,
            "raw_text": raw_text.strip(),
        }

    # 4b. All-day hint ("明日は終日ライブ", "明日は一日中バイト")
    m_allday = re.search(r"(?:終日|一日中|1日中)\s*([^\s、。]{1,16})", body)
    if m_allday:
        label = m_allday.group(1).strip(" で")
        hint_events.append(
            {
                "summary": f"{label}（終日）",
                "start_at": _make_iso(target_date, 0, 0),
                "end_at": _make_iso(target_date + timedelta(days=1), 0, 0),
                "all_day": True,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m_allday.span())

    # 4c. University period ranges: "1限から3限まで授業", "1〜4限", "3限まで授業", "2限から授業", "3限授業"
    for m in re.finditer(r"([1-6])限?\s*[〜~\-ーから]\s*([1-6])限(?:まで)?(?:の)?(?:授業|講義|ゼミ|実験)?", body):
        if _overlaps_consumed(*m.span()):
            continue
        p1, p2 = int(m.group(1)), int(m.group(2))
        lo, hi = min(p1, p2), max(p1, p2)
        s_str = periods_cfg.get(str(lo), {"start": "09:00"})["start"]
        e_str = periods_cfg.get(str(hi), {"end": "18:00"})["end"]
        sh, sm = (int(x) for x in s_str.split(":"))
        eh, em = (int(x) for x in e_str.split(":"))
        hint_events.append(
            {
                "summary": f"{lo}〜{hi}限 授業",
                "start_at": _make_iso(target_date, sh, sm),
                "end_at": _make_iso(target_date, eh, em),
                "all_day": False,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m.span())

    for m in re.finditer(r"([1-6])限まで(?:の)?(?:授業|講義|大学)?", body):
        if _overlaps_consumed(*m.span()):
            continue
        hi = int(m.group(1))
        s_str = periods_cfg.get("1", {"start": "09:00"})["start"]
        e_str = periods_cfg.get(str(hi), {"end": "14:40"})["end"]
        sh, sm = (int(x) for x in s_str.split(":"))
        eh, em = (int(x) for x in e_str.split(":"))
        hint_events.append(
            {
                "summary": f"1〜{hi}限 授業",
                "start_at": _make_iso(target_date, sh, sm),
                "end_at": _make_iso(target_date, eh, em),
                "all_day": False,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m.span())

    for m in re.finditer(r"([1-6])限(?:の)?(授業|講義|ゼミ|実験)", body):
        if _overlaps_consumed(*m.span()):
            continue
        p = int(m.group(1))
        lbl = m.group(2)
        p_cfg = periods_cfg.get(str(p), {"start": "13:10", "end": "14:40"})
        sh, sm = (int(x) for x in p_cfg["start"].split(":"))
        eh, em = (int(x) for x in p_cfg["end"].split(":"))
        hint_events.append(
            {
                "summary": f"{p}限 {lbl}",
                "start_at": _make_iso(target_date, sh, sm),
                "end_at": _make_iso(target_date, eh, em),
                "all_day": False,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m.span())

    # 4d. Explicit time ranges: "13時〜17時ゼミ", "18:00-22:00 バイト", "14時から16時半まで打ち合わせ"
    range_pat = (
        r"(\d{1,2})(?::(\d{2})|時(?:(\d{1,2})分|半)?)\s*[〜~\-ーから]\s*"
        r"(\d{1,2})(?::(\d{2})|時(?:(\d{1,2})分|半)?)(?:まで)?\s*"
        r"([^、。\d]{0,16})"
    )
    for m in re.finditer(range_pat, body):
        if _overlaps_consumed(*m.span()):
            continue
        sh, sm = _parse_hm_tokens(m.group(1), m.group(2), m.group(3), m.group(0).split("〜")[0])
        # Parse end time safely from matched groups
        end_raw = m.group(0)[len(m.group(1)):]
        eh = int(m.group(4))
        if m.group(5):
            em = int(m.group(5))
        elif m.group(6):
            em = int(m.group(6))
        elif re.search(rf"{m.group(4)}時半", end_raw):
            em = 30
        else:
            em = 0
        if eh <= sh and eh < 12:
            eh += 12
        eh, em = _clamp_hm(eh, em)
        if (eh, em) <= (sh, sm):
            continue
        raw_lbl = (m.group(7) or "").strip(" で、。")
        raw_lbl = re.sub(r"(?:がある|あり|予定|だよ|です)$", "", raw_lbl).strip() or "予定"
        hint_events.append(
            {
                "summary": raw_lbl,
                "start_at": _make_iso(target_date, sh, sm),
                "end_at": _make_iso(target_date, eh, em),
                "all_day": False,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m.span())

    # 4e. Start time + activity: "18時からバイト", "19時半から飲み"
    start_pat = r"(\d{1,2})(?::(\d{2})|時(?:(\d{1,2})分|半)?)\s*(?:から|〜)\s*([^、。\d]{1,18})"
    for m in re.finditer(start_pat, body):
        if _overlaps_consumed(*m.span()):
            continue
        sh, sm = _parse_hm_tokens(m.group(1), m.group(2), m.group(3), m.group(0))
        raw_lbl = re.sub(r"(?:がある|あり|予定|だよ|です|する|に行く|行く)$", "", m.group(4)).strip(" で、。")
        if not raw_lbl:
            continue
        lbl, dur_min = _lookup_activity_duration(raw_lbl, rules)
        start_dt = datetime(target_date.year, target_date.month, target_date.day, sh, sm, tzinfo=JST)
        end_dt = min(
            start_dt + timedelta(minutes=dur_min),
            datetime(target_date.year, target_date.month, target_date.day, 23, 0, tzinfo=JST),
        )
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(minutes=60)
        hint_events.append(
            {
                "summary": lbl,
                "start_at": start_dt.isoformat(),
                "end_at": end_dt.isoformat(),
                "all_day": False,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m.span())

    # 4f. Vague time-of-day + activity: "昼から友達と遊ぶ", "夜から飲み", "午後から買い物"
    durations_map: dict[str, int] = rules.get("hint_activity_durations_minutes", {})
    for time_pat, (vh, vm) in VAGUE_TIME_STARTS:
        m_v = re.search(rf"{time_pat}\s*([^、。]{{1,20}})", body)
        if not m_v or _overlaps_consumed(*m_v.span()):
            continue
        raw_lbl = re.sub(r"(?:がある|あり|予定|だよ|です|に行く|行く)$", "", m_v.group(1)).strip(" で、。")
        # Require at least one recognized activity keyword so random sentences don't match
        matched_kw = next((kw for kw in sorted(durations_map.keys(), key=len, reverse=True) if kw.lower() in raw_lbl.lower()), None)
        if not matched_kw:
            continue
        dur_min = int(durations_map[matched_kw])
        # Hanging out from noon realistically takes morning prep + evening travel/dinner
        if matched_kw in ("遊び", "遊ぶ", "お出かけ", "デート") and vh <= 13:
            dur_min = max(dur_min, 480)
        start_dt = datetime(target_date.year, target_date.month, target_date.day, vh, vm, tzinfo=JST)
        end_dt = min(
            start_dt + timedelta(minutes=dur_min),
            datetime(target_date.year, target_date.month, target_date.day, 23, 0, tzinfo=JST),
        )
        hint_events.append(
            {
                "summary": raw_lbl,
                "start_at": start_dt.isoformat(),
                "end_at": end_dt.isoformat(),
                "all_day": False,
                "calendar_name": "Discord申告",
            }
        )
        consumed_spans.append(m_v.span())

    if not hint_events:
        return {"matched": False}

    return {
        "matched": True,
        "action": "schedule_hint",
        "target_date": target_date,
        "hint_events": hint_events,
        "is_explicit_free_day": False,
        "raw_text": raw_text.strip(),
    }

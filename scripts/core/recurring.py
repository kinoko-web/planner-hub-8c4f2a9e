"""
Deterministic recurring task rule manager and generator.

- Stores rules in `data/recurring_rules.json` (gitignored; template in `config/recurring_rules.example.json`).
- Supports frequencies: `weekly`, `biweekly`, `monthly`, `specific_dates`.
- Deduplicates generated tasks strictly via `recurring_occurrences` (`<rule_id>::<due_date>`).
- Supports natural-language rule add / stop / list commands from Discord or Antigravity chat.
"""

from __future__ import annotations

import calendar
import json
import re
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR, JST, now_jst, today_jst
from .db import PlannerDB
from .parser import WEEKDAY_MAP, parse_memo

DEFAULT_RULES_PATH = DATA_DIR / "recurring_rules.json"
WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]


def load_recurring_rules(rules_path: Path | None = None) -> dict[str, Any]:
    path = rules_path or DEFAULT_RULES_PATH
    if not path.exists():
        return {"version": 1, "rules": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save_recurring_rules(data: dict[str, Any], rules_path: Path | None = None) -> Path:
    path = rules_path or DEFAULT_RULES_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _matching_due_dates(rule: dict[str, Any], target_date: date) -> list[date]:
    """Return due_date(s) that should be generated on `target_date` given `lead_days`."""
    lead = max(0, int(rule.get("lead_days", 0)))
    freq = rule.get("frequency", "")
    candidates: list[date] = []

    for offset in range(lead + 1):
        d = target_date + timedelta(days=offset)
        if freq == "weekly":
            if d.weekday() == int(rule.get("weekday", 0)):
                candidates.append(d)
        elif freq == "biweekly":
            anchor = date.fromisoformat(rule.get("anchor_date", target_date.isoformat()))
            diff = (d - anchor).days
            if diff >= 0 and diff % 14 == 0:
                candidates.append(d)
        elif freq == "monthly":
            want_day = int(rule.get("day_of_month", 1))
            last_day = calendar.monthrange(d.year, d.month)[1]
            actual_day = min(want_day, last_day)
            if d.day == actual_day:
                candidates.append(d)
        elif freq == "specific_dates":
            if d.isoformat() in (rule.get("dates") or []):
                candidates.append(d)

    return sorted(set(candidates))


def generate_due_recurring_tasks(
    db: PlannerDB,
    target_date: date | None = None,
    rules_path: Path | None = None,
) -> dict[str, Any]:
    """Generate all due recurring tasks for `target_date` without creating duplicates."""
    from scripts.intake import intake_memo

    ref_date = target_date or today_jst()
    cfg = load_recurring_rules(rules_path)
    rules = cfg.get("rules", [])

    generated: list[dict[str, Any]] = []
    skipped_existing: list[str] = []

    for rule in rules:
        if not rule.get("active", True):
            continue
        due_dates = _matching_due_dates(rule, ref_date)
        for due_d in due_dates:
            occ_key = f"{rule['id']}::{due_d.isoformat()}"
            if db.has_recurring_occurrence(occ_key):
                skipped_existing.append(occ_key)
                continue

            due_time = rule.get("due_time", "23:59")
            hh, mm = (int(x) for x in due_time.split(":"))
            due_iso = datetime(due_d.year, due_d.month, due_d.day, hh, mm, tzinfo=JST).isoformat()

            est_min = int(rule.get("estimated_minutes") or (int(rule.get("estimated_pomodoros", 1)) * 25))
            res = intake_memo(
                db,
                raw_text=rule["title"],
                source="Antigravity",
                source_ref=f"recurring:{occ_key}",
                now=datetime(ref_date.year, ref_date.month, ref_date.day, 7, 25, tzinfo=JST),
                overrides={
                    "title": rule["title"],
                    "category": rule.get("category"),
                    "subcategory": rule.get("subcategory"),
                    "item_type": rule.get("item_type", "タスク"),
                    "priority": rule.get("priority", "中"),
                    "estimated_minutes": max(15, est_min),
                    "due_at": due_iso,
                    "due_ambiguous": False,
                },
            )
            task = res.get("task")
            if task:
                db.record_recurring_occurrence(occ_key, rule["id"], due_d.isoformat(), task["id"])
                generated.append(
                    {
                        "occurrence_key": occ_key,
                        "rule_id": rule["id"],
                        "task_id": task["id"],
                        "title": task["title"],
                        "due_at": task["due_at"],
                        "status": res["status"],
                    }
                )

    return {
        "target_date": ref_date.isoformat(),
        "rules_checked": len(rules),
        "generated": generated,
        "skipped_existing": skipped_existing,
    }


def add_recurring_rule(
    rule: dict[str, Any],
    rules_path: Path | None = None,
) -> dict[str, Any]:
    data = load_recurring_rules(rules_path)
    rules = data.setdefault("rules", [])
    rule_id = rule.get("id") or f"rec_{uuid.uuid4().hex[:8]}"
    est_min = int(rule.get("estimated_minutes") or (int(rule.get("estimated_pomodoros", 1)) * 25))
    entry = {
        "id": rule_id,
        "title": rule["title"],
        "category": rule.get("category", "家事バイト等その他"),
        "subcategory": rule.get("subcategory"),
        "item_type": rule.get("item_type", "タスク"),
        "priority": rule.get("priority", "中"),
        "estimated_minutes": max(15, est_min),
        "frequency": rule["frequency"],
        "due_time": rule.get("due_time", "23:59"),
        "lead_days": max(0, int(rule.get("lead_days", 1))),
        "active": bool(rule.get("active", True)),
    }
    for opt_k in ("weekday", "anchor_date", "day_of_month", "dates"):
        if opt_k in rule and rule[opt_k] is not None:
            entry[opt_k] = rule[opt_k]

    # Replace if same ID exists
    rules = [r for r in rules if r["id"] != rule_id]
    rules.append(entry)
    data["rules"] = rules
    save_recurring_rules(data, rules_path)
    return entry


def set_recurring_rule_active(
    query: str,
    active: bool,
    rules_path: Path | None = None,
) -> dict[str, Any] | None:
    data = load_recurring_rules(rules_path)
    q = query.strip()
    matched = None
    for r in data.get("rules", []):
        if r["id"] == q or q in r["title"] or r["title"] in q:
            r["active"] = active
            matched = r
            break
    if matched:
        save_recurring_rules(data, rules_path)
    return matched


def format_rule_summary(r: dict[str, Any]) -> str:
    freq = r.get("frequency")
    if freq == "weekly":
        when = f"毎週{WEEKDAYS_JA[int(r.get('weekday', 0))]}曜"
    elif freq == "biweekly":
        when = f"隔週（基準 {r.get('anchor_date')}）"
    elif freq == "monthly":
        when = f"毎月{r.get('day_of_month')}日"
    else:
        when = f"特定日({', '.join(r.get('dates', []))})"
    state = "稼働中" if r.get("active", True) else "停止中"
    return f"`{r['id']}` **{r['title']}**｜{when}（{r.get('lead_days', 0)}日前発生）｜`{r.get('category')}`｜{state}"


def detect_and_handle_recurring_command(
    db: PlannerDB,
    raw_text: str,
    target_date: date | None = None,
    rules_path: Path | None = None,
) -> dict[str, Any]:
    """Detect natural-language Discord/chat commands to add, stop, or list recurring rules."""
    text = raw_text.strip()
    if not text:
        return {"matched": False}

    # 1. List rules
    if re.match(r"^(?:定期タスク|定期ルール)一覧$", text):
        rules = load_recurring_rules(rules_path).get("rules", [])
        if not rules:
            return {"matched": True, "action": "list", "reply": "🔁 登録されている定期タスクルールはまだありません。"}
        lines = [f"- {format_rule_summary(r)}" for r in rules]
        return {"matched": True, "action": "list", "reply": "🔁 **定期タスクルール一覧**\n" + "\n".join(lines)}

    # 2. Stop / resume rule: `定期タスク シフト提出を停止` / `シフト提出の定期を止めて`
    m_stop = re.search(r"(?:定期(?:タスク|ルール)?\s*(.+?)(?:を)?(?:停止|止めて|オフ|削除)|(.+?)(?:の)?定期(?:タスク|ルール)?(?:を)?(?:停止|止めて|オフ))", text)
    if m_stop:
        target_name = (m_stop.group(1) or m_stop.group(2) or "").strip(" 「」『』")
        updated = set_recurring_rule_active(target_name, active=False, rules_path=rules_path)
        if not updated:
            return {
                "matched": True,
                "action": "stop_not_found",
                "reply": f"❓ 定期タスク「{target_name}」が見つかりませんでした。`定期タスク一覧` で登録名を確認してください。",
            }
        return {
            "matched": True,
            "action": "stopped",
            "rule": updated,
            "reply": f"⏸️ **定期タスクを停止しました**\n・{format_rule_summary(updated)}",
        }

    # 3. Add rule: `毎月20日にシフト提出を追加` / `毎週水曜に3研定例準備を追加` / `隔週金曜に...`
    m_month = re.search(r"毎月\s*(\d{1,2})日(?:に|の)?\s*(.+?)(?:を(?:追加|登録)|追加|登録)?$", text)
    m_week = re.search(r"(毎週|隔週)\s*([月火水木金土日])曜(?:日)?(?:に|の)?\s*(.+?)(?:を(?:追加|登録)|追加|登録)?$", text)

    if not m_month and not m_week:
        return {"matched": False}

    ref_date = target_date or today_jst()
    if m_month:
        day_num = min(31, max(1, int(m_month.group(1))))
        body = m_month.group(2).strip(" を")
        freq_fields: dict[str, Any] = {"frequency": "monthly", "day_of_month": day_num, "lead_days": 2}
    else:
        assert m_week is not None
        kind, wd_ch, body = m_week.group(1), m_week.group(2), m_week.group(3).strip(" を")
        wd = WEEKDAY_MAP[wd_ch]
        if kind == "毎週":
            freq_fields = {"frequency": "weekly", "weekday": wd, "lead_days": 1}
        else:
            diff = (wd - ref_date.weekday()) % 7
            anchor = ref_date + timedelta(days=diff)
            freq_fields = {"frequency": "biweekly", "anchor_date": anchor.isoformat(), "lead_days": 1}

    # Reuse existing deterministic parser for category/subcategory/minutes classification
    parsed = parse_memo(body, now=now_jst(), source="Discord")
    new_rule = add_recurring_rule(
        {
            "title": parsed["title"],
            "category": parsed["category"],
            "subcategory": parsed.get("subcategory"),
            "item_type": parsed["item_type"],
            "priority": parsed["priority"],
            "estimated_minutes": parsed["estimated_minutes"],
            **freq_fields,
        },
        rules_path=rules_path,
    )
    gen = generate_due_recurring_tasks(db, target_date=ref_date, rules_path=rules_path)
    extra = (
        f"\n✨ 本日分のタスクも自動生成しました（{len(gen['generated'])}件）！"
        if gen["generated"]
        else "\n📅 次回の該当日に `07:30` で自動生成されます。"
    )
    return {
        "matched": True,
        "action": "added",
        "rule": new_rule,
        "generated": gen["generated"],
        "reply": f"🔁 **定期タスクルールを追加しました**\n・{format_rule_summary(new_rule)}{extra}",
    }

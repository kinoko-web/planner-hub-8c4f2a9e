"""
Notion REST API adapter for the 2-database lightweight free-plan architecture:
  - DB 1: タスク＆勉強マスター (NOTION_TASKS_DB_ID)
  - DB 2: 日別ミッション＆ログ (NOTION_DAILY_DB_ID)

Minute-unification compatibility:
  - Always writes minute columns (`推定所要時間(分)` in DB①, `割当時間(分)` in DB②).
  - Inspects existing DB schema once per run (`GET /databases/{id}`) so optional new columns
    (`実績時間(分)`, `完了時間(分)`) are written automatically if the user adds them, while
    never deleting or breaking if legacy pomodoro columns still exist or were hidden/removed.
SAFETY INVARIANT: Never deletes or archives existing Notion pages or properties automatically.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date
from typing import Any

from scripts.core.config import get_env, now_jst
from scripts.core.db import PlannerDB, format_minutes_ja
from scripts.core.parser import build_default_reminders, compute_dedupe_hash
from scripts.core.study_advisor import recommend_study_method

NOTION_BASE = "https://api.notion.com/v1"
_DB_SCHEMA_CACHE: dict[str, set[str]] = {}


def _notion_request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = get_env("NOTION_API_TOKEN")
    version = get_env("NOTION_API_VERSION", "2022-06-28")
    if not token:
        raise ValueError("NOTION_API_TOKEN is not set in .env.")

    if method.upper() == "DELETE":
        raise PermissionError("Safety policy forbids DELETE requests against Notion.")
    if payload and payload.get("archived") is True:
        raise PermissionError("Safety policy forbids archiving Notion pages automatically.")

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{NOTION_BASE}{path}",
        data=data,
        method=method.upper(),
        headers={
            "Authorization": f"Bearer {token}",
            "Notion-Version": version,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Notion API {method} {path} failed ({exc.code}): {detail}") from exc


def _get_db_property_names(database_id: str) -> set[str] | None:
    """Fetch existing property names of a Notion database (cached per process)."""
    if database_id in _DB_SCHEMA_CACHE:
        return _DB_SCHEMA_CACHE[database_id]
    try:
        info = _notion_request("GET", f"/databases/{database_id}")
        names = set((info.get("properties") or {}).keys())
        _DB_SCHEMA_CACHE[database_id] = names
        return names
    except Exception:
        return None


def _rich_text(value: str) -> dict[str, Any]:
    return {"rich_text": [{"text": {"content": value[:1900]}}]} if value else {"rich_text": []}


def _title_prop(value: str) -> dict[str, Any]:
    return {"title": [{"text": {"content": value[:200]}}]}


def _select_prop(value: str | None) -> dict[str, Any]:
    return {"select": {"name": value}} if value else {"select": None}


def _date_prop(iso_str: str | None) -> dict[str, Any]:
    return {"date": {"start": iso_str}} if iso_str else {"date": None}


def _extract_plain(prop: dict[str, Any] | None) -> str:
    if not prop:
        return ""
    kind = prop.get("type")
    if kind in ("title", "rich_text"):
        return "".join(chunk.get("plain_text", "") for chunk in prop.get(kind, [])).strip()
    if kind == "select" and prop.get("select"):
        return prop["select"].get("name", "")
    if kind == "status" and prop.get("status"):
        return prop["status"].get("name", "")
    if kind == "date" and prop.get("date"):
        return prop["date"].get("start", "")
    return ""


def _extract_number(prop: dict[str, Any] | None, default: int | None = 0) -> int | None:
    if not prop or prop.get("type") != "number" or prop.get("number") is None:
        return default
    return int(prop["number"])


def build_task_notion_properties(
    task: dict[str, Any],
    existing_props: set[str] | None = None,
) -> dict[str, Any]:
    """Map local SQLite task record to Notion DB① properties (minute-first, legacy-safe)."""
    now_iso = now_jst().isoformat()
    upcoming = [
        r["remind_at"]
        for r in (task.get("reminders") or [])
        if r.get("remind_at") and r["remind_at"] >= now_iso
    ]
    next_rem = upcoming[0] if upcoming else (task["reminders"][0]["remind_at"] if task.get("reminders") else None)

    props: dict[str, Any] = {
        "タイトル": _title_prop(task["title"]),
        "種別": _select_prop(task["item_type"]),
        "カテゴリ": _select_prop(task["category"]),
        "サブカテゴリ": _select_prop(task.get("subcategory")),
        "期限・テスト日": _date_prop(task.get("due_at")),
        "ステータス": _select_prop(task["status"]),
        "優先度": _select_prop(task["priority"]),
        "推定所要時間(分)": {"number": int(task["estimated_minutes"])},
        "必要量メモ": _rich_text(task.get("volume_note", "")),
        "おすすめ勉強法": _rich_text(task.get("study_method", "")),
        "次回リマインド": _date_prop(next_rem),
        "入力元": _select_prop(task.get("source", "Antigravity")),
        "ローカルID": _rich_text(task["id"]),
    }

    # Optional minute actual column if user added it in Notion DB①
    if existing_props is not None:
        if "完了時間(分)" in existing_props:
            props["完了時間(分)"] = {"number": int(task.get("completed_minutes", 0))}
        if "実績時間(分)" in existing_props:
            props["実績時間(分)"] = {"number": int(task.get("completed_minutes", 0))}
        # Only send properties that actually exist in the user's DB
        props = {k: v for k, v in props.items() if k in existing_props}
    return props


def build_daily_plan_notion_properties(
    plan: dict[str, Any],
    availability_note: str = "",
    existing_props: set[str] | None = None,
) -> dict[str, Any]:
    """Map local daily_plan row to Notion DB② properties (minute-first, declaration-tagged, legacy-safe)."""
    d_short = plan["plan_date"][5:].replace("-", "/")
    origin = plan.get("plan_origin") or "auto"
    if origin == "user_locked":
        title_str = f"[{d_short}] [本人指定] {plan['task_title']}"
    elif origin == "optional":
        title_str = f"[{d_short}] [余裕があれば] {plan['task_title']}"
    else:
        title_str = f"[{d_short}] {plan['task_title']}"

    guide = plan.get("study_guide", "")
    if origin == "user_locked" and not guide.startswith("[本人指定"):
        goal = (plan.get("user_goal_note") or "").strip()
        prefix = f"[本人指定・固定] 目標: {goal}｜" if goal else "[本人指定・固定] "
        guide = f"{prefix}{guide}"
    elif origin == "auto" and guide and not guide.startswith("[たたき台]"):
        guide = f"[たたき台] {guide}"

    props: dict[str, Any] = {
        "ミッション名": _title_prop(title_str),
        "実施日": _date_prop(plan["plan_date"]),
        "カテゴリ": _select_prop(plan["category"]),
        "最初の一手": {"checkbox": bool(plan.get("is_first_step", False))},
        "割当時間(分)": {"number": int(plan["allocated_minutes"])},
        "実施ステータス": _select_prop(plan["status"]),
        "今日の勉強法ガイド": _rich_text(guide),
        "繰越回数": {"number": int(plan.get("carryover_count", 0))},
        "空き時間メモ": _rich_text(availability_note),
        "ミッションキー": _rich_text(plan["mission_key"]),
    }
    if plan.get("task_notion_page_id"):
        props["対象タスク"] = {"relation": [{"id": plan["task_notion_page_id"]}]}

    if existing_props is not None:
        if "実績時間(分)" in existing_props:
            props["実績時間(分)"] = {"number": int(plan.get("completed_minutes", 0))}
        props = {k: v for k, v in props.items() if k in existing_props}
    return props


def pull_tasks_from_notion(db: PlannerDB, dry_run: bool = False) -> dict[str, Any]:
    """Import directly-added or edited Notion DB① tasks into local SQLite (minute-first)."""
    tasks_db_id = get_env("NOTION_TASKS_DB_ID")
    if not tasks_db_id:
        raise ValueError("NOTION_TASKS_DB_ID is not set in .env.")

    if not dry_run:
        db.backup(reason="notion_pull")

    results: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        body: dict[str, Any] = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        resp = _notion_request("POST", f"/databases/{tasks_db_id}/query", body)
        results.extend(resp.get("results", []))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")

    imported = 0
    updated = 0
    for page in results:
        if page.get("archived"):
            continue
        props = page.get("properties", {})
        title = _extract_plain(props.get("タイトル"))
        if not title:
            continue
        category = _extract_plain(props.get("カテゴリ")) or "大学IDその他課題"
        subcat = _extract_plain(props.get("サブカテゴリ")) or None
        item_type = _extract_plain(props.get("種別")) or "タスク"
        due_at = _extract_plain(props.get("期限・テスト日")) or None
        status = _extract_plain(props.get("ステータス")) or "未着手"
        priority = _extract_plain(props.get("優先度")) or "中"

        # Prefer minute columns; gracefully fall back to legacy pomodoro columns if present
        est_min_val = _extract_number(props.get("推定所要時間(分)"), None)
        if est_min_val is not None and est_min_val > 0:
            est_minutes = max(15, est_min_val)
        else:
            legacy_p = _extract_number(props.get("必要ポモドーロ数"), None)
            est_minutes = max(15, (legacy_p * 25) if (legacy_p and legacy_p > 0) else (90 if item_type == "勉強テーマ" else 45))

        comp_min_val = _extract_number(props.get("完了時間(分)"), None)
        if comp_min_val is None:
            comp_min_val = _extract_number(props.get("実績時間(分)"), None)
        if comp_min_val is not None:
            comp_minutes = max(0, comp_min_val)
        else:
            legacy_cp = _extract_number(props.get("完了ポモドーロ数"), None)
            comp_minutes = max(0, (legacy_cp * 25) if legacy_cp else 0)

        volume_note = _extract_plain(props.get("必要量メモ"))
        study_method = _extract_plain(props.get("おすすめ勉強法"))
        local_id = _extract_plain(props.get("ローカルID")) or None
        source = _extract_plain(props.get("入力元")) or "Notion"

        if not study_method:
            study_method = recommend_study_method(title, category, item_type, subcat, volume_note)["overall_method"]

        payload = {
            "id": local_id,
            "notion_page_id": page["id"],
            "dedupe_hash": compute_dedupe_hash(title, category, due_at),
            "title": title,
            "item_type": item_type if item_type in ("タスク", "勉強テーマ") else "タスク",
            "category": category,
            "subcategory": subcat if category == "サークル仕事" else None,
            "due_at": due_at,
            "due_ambiguous": False,
            "estimated_minutes": est_minutes,
            "completed_minutes": comp_minutes,
            "volume_note": volume_note,
            "priority": priority if priority in ("高", "中", "低") else "中",
            "status": status if status in ("未着手", "進行中", "完了", "保留") else "未着手",
            "study_method": study_method,
            "reminders": build_default_reminders(due_at, item_type, now_jst()),
            "source": source,
            "source_ref": page["id"],
            "raw_input": title,
        }
        if not dry_run:
            saved_task, created = db.upsert_task(payload)
            if saved_task["status"] == "完了" and saved_task["completed_minutes"] > 0:
                db.record_estimation_completion(saved_task)
            if created:
                imported += 1
            else:
                updated += 1
        else:
            imported += 1

    return {"pulled_pages": len(results), "imported": imported, "updated": updated, "dry_run": dry_run}


def push_tasks_to_notion(db: PlannerDB, dry_run: bool = False) -> dict[str, Any]:
    """Push local SQLite tasks to Notion DB① (create or update; never delete)."""
    tasks_db_id = get_env("NOTION_TASKS_DB_ID")
    if not tasks_db_id and not dry_run:
        raise ValueError("NOTION_TASKS_DB_ID is not set in .env.")

    existing_props = _get_db_property_names(tasks_db_id) if (not dry_run and tasks_db_id) else None
    tasks = db.list_tasks()
    created = 0
    updated = 0
    previews: list[dict[str, Any]] = []

    for task in tasks:
        props = build_task_notion_properties(task, existing_props=existing_props)
        if dry_run:
            previews.append({"action": "update" if task.get("notion_page_id") else "create", "task_id": task["id"], "properties": props})
            continue
        if task.get("notion_page_id"):
            _notion_request("PATCH", f"/pages/{task['notion_page_id']}", {"properties": props})
            updated += 1
        else:
            resp = _notion_request(
                "POST",
                "/pages",
                {"parent": {"database_id": tasks_db_id}, "properties": props},
            )
            db.set_task_notion_id(task["id"], resp["id"])
            created += 1

    return {"created": created, "updated": updated, "dry_run": dry_run, "previews": previews[:5]}


def push_daily_plans_to_notion(
    db: PlannerDB,
    start_date: date,
    end_date: date,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Push daily missions for [start_date, end_date] to Notion DB②."""
    daily_db_id = get_env("NOTION_DAILY_DB_ID")
    if not daily_db_id and not dry_run:
        raise ValueError("NOTION_DAILY_DB_ID is not set in .env.")

    existing_props = _get_db_property_names(daily_db_id) if (not dry_run and daily_db_id) else None
    plans = db.list_daily_plans(start_date, end_date)
    created = 0
    updated = 0
    previews: list[dict[str, Any]] = []

    for plan in plans:
        avail = db.get_daily_availability(date.fromisoformat(plan["plan_date"]))
        avail_note = ""
        if avail:
            mode = avail.get("capacity_mode", "普通日")
            mins_label = format_minutes_ja(int(avail.get("available_minutes", 0)))
            slots = " / ".join(f"{s['start']}-{s['end']}" for s in avail.get("free_slots", [])[:3])
            avail_note = f"{mode}({mins_label})｜{slots}" if slots else f"{mode}({mins_label})"
        props = build_daily_plan_notion_properties(plan, avail_note, existing_props=existing_props)

        if dry_run:
            previews.append({"action": "update" if plan.get("notion_page_id") else "create", "mission_key": plan["mission_key"], "properties": props})
            continue

        if plan.get("notion_page_id"):
            _notion_request("PATCH", f"/pages/{plan['notion_page_id']}", {"properties": props})
            updated += 1
        else:
            resp = _notion_request(
                "POST",
                "/pages",
                {"parent": {"database_id": daily_db_id}, "properties": props},
            )
            db.set_daily_plan_notion_id(plan["mission_key"], resp["id"])
            created += 1

    return {"created": created, "updated": updated, "dry_run": dry_run, "previews": previews[:5]}

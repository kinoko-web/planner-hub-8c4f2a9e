"""
Notion Study Hub 3-tier page hierarchy & 5-block template renderer.

Hierarchy (Pages & Blocks API only — NEVER modifies existing DB① or DB② schemas):
  テスト勉強ハブ (NOTION_STUDY_HUB_PAGE_ID or created under NOTION_ROOT_PAGE_ID)
  └── <term_name> (e.g. 2026後期)
      └── <subject_name> (e.g. 音響信号処理)

Subject Page 5 Sections:
  1. 基本情報 (Callout + Gemini Notebook Bookmark)
  2. 周回プラン (Heading + numbered list with procedures & milestone deadlines)
  3. 到達ゴール (Heading + To-Do checklist blocks)
  4. 日毎の勉強範囲テーブル (Heading + 6-column Notion table)
  5. つまずき・×印メモ＆Notebook確認テストプロンプト (Heading + weak points + 1-click Copy code blocks)

SAFETY INVARIANT:
  - Never sends DELETE requests and never archives existing Notion pages.
  - Updates existing synced blocks in-place via PATCH so user-added manual notes stay intact.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from scripts.adapters.notion_client import _notion_request
from scripts.core.config import DATA_DIR, get_env, today_jst
from scripts.core.db import PlannerDB
from scripts.core.roadmap_planner import build_notebook_prompts, format_unit_range

BLOCK_MAP_FILE = DATA_DIR / "state" / "notion_study_hub_blocks.json"


def _rt(text: str, bold: bool = False, url: str | None = None) -> list[dict[str, Any]]:
    content = (text or "")[:1900]
    if not content:
        return []
    text_obj: dict[str, Any] = {"content": content}
    if url:
        text_obj["link"] = {"url": url}
    item: dict[str, Any] = {"type": "text", "text": text_obj}
    if bold:
        item["annotations"] = {"bold": True}
    return [item]


def _heading2(text: str) -> dict[str, Any]:
    return {"object": "block", "type": "heading_2", "heading_2": {"rich_text": _rt(text)}}


def _callout(text: str, emoji: str = "📘") -> dict[str, Any]:
    return {
        "object": "block",
        "type": "callout",
        "callout": {
            "icon": {"type": "emoji", "emoji": emoji},
            "rich_text": _rt(text),
        },
    }


def _numbered(text: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "numbered_list_item",
        "numbered_list_item": {"rich_text": _rt(text)},
    }


def _bullet(text: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": _rt(text)},
    }


def _todo(text: str, checked: bool = False) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "to_do",
        "to_do": {"rich_text": _rt(text), "checked": bool(checked)},
    }


def _code_block(text: str, caption: str = "") -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "code",
        "code": {
            "rich_text": _rt(text),
            "language": "plain text",
        },
    }
    if caption:
        block["code"]["caption"] = _rt(caption)
    return block


def _table_row(cells: list[str]) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "table_row",
        "table_row": {"cells": [_rt(c) for c in cells]},
    }


def _load_block_map() -> dict[str, Any]:
    if not BLOCK_MAP_FILE.exists():
        return {}
    try:
        return json.loads(BLOCK_MAP_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_block_map(data: dict[str, Any]) -> None:
    BLOCK_MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    BLOCK_MAP_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _format_basic_info_text(
    roadmap: dict[str, Any],
    days: list[dict[str, Any]],
    weak_points: list[dict[str, Any]],
) -> str:
    today = today_jst()
    exam_d = date.fromisoformat(roadmap["exam_date"])
    days_left = (exam_d - today).days
    full_range = format_unit_range(roadmap["unit_type"], 1, roadmap["total_units"])
    pct = int(round((roadmap["current_unit"] / max(1, roadmap["total_units"])) * 100))
    unresolved_cnt = sum(1 for w in weak_points if not w.get("resolved"))
    nb_line = roadmap["notebook_url"] if roadmap.get("notebook_url") else "（未連携：手動URLまたは Gemini Notebook API で追加可能）"
    return (
        f"テスト日: {roadmap['exam_date']}（あと{days_left}日）｜学期: {roadmap['term_name']}\n"
        f"目標: {roadmap.get('goal_text') or '試験範囲の完全定着'}\n"
        f"全体範囲: {full_range} × {roadmap['rounds_count']}周｜現在: {roadmap['current_round']}周目 {roadmap['current_unit']}/{roadmap['total_units']}（{pct}%）\n"
        f"未解消の×印: {unresolved_cnt}件｜計画日数: {len(days)}日\n"
        f"Gemini Notebook: {nb_line}"
    )


def _format_weak_points_summary(weak_points: list[dict[str, Any]]) -> str:
    if not weak_points:
        return "現在つまずき・×印メモは0件です。Discordで「問5が無理だった」と送るとここに自動追記されます。"
    lines = []
    for w in weak_points:
        mark = "✅" if w.get("resolved") else "❌"
        detail = f" — {w['detail']}" if w.get("detail") and w["detail"] != w["item_label"] else ""
        lines.append(f"{mark} {w['item_label']}{detail}")
    return "\n".join(lines)


def build_subject_page_blocks(
    roadmap: dict[str, Any],
    days: list[dict[str, Any]],
    weak_points: list[dict[str, Any]],
    target_date: date | None = None,
) -> dict[str, Any]:
    """Construct the complete 5-section Notion block payload for a subject page."""
    ref_date = target_date or today_jst()
    today_row = next((d for d in days if d["plan_date"] == ref_date.isoformat()), days[0] if days else None)
    prompts = build_notebook_prompts(roadmap, today_row, weak_points)

    # 1. 基本情報
    sec1_blocks: list[dict[str, Any]] = [
        _heading2("1. 基本情報"),
        _callout(_format_basic_info_text(roadmap, days, weak_points), emoji="📘"),
    ]
    if roadmap.get("notebook_url"):
        sec1_blocks.append(
            {
                "object": "block",
                "type": "bookmark",
                "bookmark": {
                    "url": roadmap["notebook_url"],
                    "caption": _rt(f"{roadmap['subject_name']} — Gemini Notebook を開く"),
                },
            }
        )

    # 2. 周回プラン
    sec2_blocks: list[dict[str, Any]] = [_heading2("2. 周回プラン（手順と中間締切）")]
    for rp in roadmap.get("round_plan", []):
        sec2_blocks.append(
            _numbered(
                f"{rp['title']}（期間: {rp['start_date']}〜{rp['milestone_deadline']} / 中間締切: {rp['milestone_deadline']}）\n"
                f"手順: {rp['procedure']}"
            )
        )

    # 3. 到達ゴール（To-Do チェックリスト）
    sec3_blocks: list[dict[str, Any]] = [_heading2("3. 到達ゴール（チェックリスト）")]
    for g in roadmap.get("goals", []):
        sec3_blocks.append(_todo(g["text"], checked=bool(g.get("checked", False))))

    # 4. 日毎の勉強範囲テーブル（6列）
    header_row = _table_row(["日付", "ページ・問題範囲", "周回", "所要時間", "予備日", "状態"])
    data_rows = [
        _table_row(
            [
                d["plan_date"],
                d["range_label"],
                f"{d['round_no']}周目",
                f"{d['estimated_minutes']}分",
                "予備日" if d["is_buffer_day"] else "-",
                d["status"],
            ]
        )
        for d in days[:95]
    ]
    table_block: dict[str, Any] = {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": 6,
            "has_column_header": True,
            "has_row_header": False,
            "children": [header_row] + data_rows,
        },
    }
    sec4_blocks: list[dict[str, Any]] = [
        _heading2("4. 日毎の勉強範囲テーブル"),
        table_block,
    ]

    # 5. つまずき・×印メモ＆ワンクリックプロンプト
    sec5_blocks: list[dict[str, Any]] = [
        _heading2("5. つまずき・×印メモ ＆ Gemini Notebook 確認プロンプト"),
        _callout(_format_weak_points_summary(weak_points), emoji="📌"),
    ]
    for p in prompts:
        sec5_blocks.append(_code_block(p["prompt"], caption=f"📋 ワンクリックコピー：{p['title']}"))

    all_blocks = sec1_blocks + sec2_blocks + sec3_blocks + sec4_blocks + sec5_blocks
    return {
        "subject": roadmap["subject_name"],
        "term": roadmap["term_name"],
        "blocks": all_blocks,
        "table_rows_count": len(data_rows),
        "prompts_count": len(prompts),
        "weak_points_text": _format_weak_points_summary(weak_points),
        "basic_info_text": _format_basic_info_text(roadmap, days, weak_points),
        "prompts": prompts,
        "data_rows": data_rows,
    }


def _create_child_page(parent_page_id: str, title: str, emoji: str = "📚") -> str:
    resp = _notion_request(
        "POST",
        "/pages",
        {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "icon": {"type": "emoji", "emoji": emoji},
            "properties": {
                "title": {
                    "title": [{"type": "text", "text": {"content": title[:200]}}]
                }
            },
        },
    )
    return resp["id"]


def ensure_study_hub_hierarchy(
    db: PlannerDB,
    term_name: str,
    subject_name: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Ensure 3-tier hierarchy exists in Notion & SQLite without duplicate pages:
      テスト勉強ハブ -> <term_name> -> <subject_name>
    """
    hub_key = "hub::root"
    term_key = f"term::{term_name}"
    subj_key = f"subject::{term_name}::{subject_name}"

    hub_node = db.get_hub_node(hub_key)
    env_hub_id = get_env("NOTION_STUDY_HUB_PAGE_ID")
    env_root_id = get_env("NOTION_ROOT_PAGE_ID")

    hub_page_id = env_hub_id or (hub_node["notion_page_id"] if hub_node else "")
    actions: list[str] = []

    if not hub_page_id:
        if dry_run:
            hub_page_id = "dry_run_hub_page_id"
            actions.append("create_hub_page(テスト勉強ハブ)")
        else:
            if not env_root_id:
                raise ValueError(
                    "Set NOTION_STUDY_HUB_PAGE_ID (existing 'テスト勉強ハブ' page ID) "
                    "or NOTION_ROOT_PAGE_ID in .env."
                )
            hub_page_id = _create_child_page(env_root_id, "テスト勉強ハブ", emoji="🎓")
            actions.append(f"created_hub_page({hub_page_id})")

    if not dry_run:
        hub_node = db.upsert_hub_node(
            node_type="hub",
            node_key=hub_key,
            title="テスト勉強ハブ",
            notion_page_id=hub_page_id,
        )

    term_node = db.get_hub_node(term_key)
    term_page_id = term_node["notion_page_id"] if term_node and term_node.get("notion_page_id") else ""
    if not term_page_id:
        if dry_run:
            term_page_id = f"dry_run_term_{term_name}"
            actions.append(f"create_term_page({term_name})")
        else:
            term_page_id = _create_child_page(hub_page_id, term_name, emoji="🗂️")
            actions.append(f"created_term_page({term_name}:{term_page_id})")

    if not dry_run:
        term_node = db.upsert_hub_node(
            node_type="term",
            node_key=term_key,
            title=term_name,
            term_name=term_name,
            parent_node_id=hub_node["id"] if hub_node else None,
            notion_page_id=term_page_id,
        )

    subj_node = db.get_hub_node(subj_key)
    subj_page_id = subj_node["notion_page_id"] if subj_node and subj_node.get("notion_page_id") else ""
    created_subject = False
    if not subj_page_id:
        created_subject = True
        if dry_run:
            subj_page_id = f"dry_run_subject_{subject_name}"
            actions.append(f"create_subject_page({subject_name})")
        else:
            subj_page_id = _create_child_page(term_page_id, subject_name, emoji="📖")
            actions.append(f"created_subject_page({subject_name}:{subj_page_id})")

    if not dry_run:
        subj_node = db.upsert_hub_node(
            node_type="subject",
            node_key=subj_key,
            title=subject_name,
            term_name=term_name,
            parent_node_id=term_node["id"] if term_node else None,
            notion_page_id=subj_page_id,
        )

    return {
        "hub_page_id": hub_page_id,
        "term_page_id": term_page_id,
        "subject_page_id": subj_page_id,
        "subject_node_id": subj_node["id"] if subj_node else None,
        "created_subject": created_subject,
        "actions": actions,
    }


def sync_roadmap_to_notion_hub(
    db: PlannerDB,
    roadmap_id: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Create or safely in-place update a subject page in Notion 'テスト勉強ハブ'.
    Never deletes pages or user notes. Creates local DB backup before mutating.
    """
    roadmap = db.get_roadmap(roadmap_id)
    if not roadmap:
        raise KeyError(f"Roadmap not found: {roadmap_id}")

    days = db.list_roadmap_days(roadmap_id)
    weak_points = db.list_weak_points(roadmap_id)
    rendered = build_subject_page_blocks(roadmap, days, weak_points)

    hierarchy = ensure_study_hub_hierarchy(
        db,
        term_name=roadmap["term_name"],
        subject_name=roadmap["subject_name"],
        dry_run=dry_run,
    )
    if dry_run:
        return {
            "dry_run": True,
            "hierarchy": hierarchy,
            "sections": 5,
            "blocks_count": len(rendered["blocks"]),
            "table_rows_count": rendered["table_rows_count"],
            "prompts_count": rendered["prompts_count"],
            "preview_basic_info": rendered["basic_info_text"],
            "preview_weak_points": rendered["weak_points_text"],
            "preview_first_prompt": rendered["prompts"][0] if rendered["prompts"] else None,
        }

    db.backup(reason="notion_study_hub_sync")
    page_id = hierarchy["subject_page_id"]
    block_map = _load_block_map()
    tracked = block_map.get(roadmap_id)

    if hierarchy["created_subject"] or not tracked:
        # Append all 5 sections cleanly (batch <= 100 blocks)
        created_blocks: list[dict[str, Any]] = []
        blocks = rendered["blocks"]
        for i in range(0, len(blocks), 90):
            resp = _notion_request("PATCH", f"/blocks/{page_id}/children", {"children": blocks[i : i + 90]})
            created_blocks.extend(resp.get("results", []))

        # Record key block IDs so future updates patch in-place without DELETE
        callout_ids = [b["id"] for b in created_blocks if b.get("type") == "callout"]
        table_id = next((b["id"] for b in created_blocks if b.get("type") == "table"), "")
        code_ids = [b["id"] for b in created_blocks if b.get("type") == "code"]

        table_row_ids: list[str] = []
        if table_id:
            t_children = _notion_request("GET", f"/blocks/{table_id}/children?page_size=100")
            # Skip index 0 (header row)
            table_row_ids = [r["id"] for r in t_children.get("results", [])[1:]]

        block_map[roadmap_id] = {
            "page_id": page_id,
            "basic_info_callout_id": callout_ids[0] if len(callout_ids) >= 1 else "",
            "weak_points_callout_id": callout_ids[-1] if len(callout_ids) >= 2 else "",
            "table_id": table_id,
            "table_row_ids": table_row_ids,
            "prompt_code_ids": code_ids,
        }
        _save_block_map(block_map)
        mode = "created_sections"
    else:
        # Safe in-place PATCH updates (zero DELETE calls!)
        if tracked.get("basic_info_callout_id"):
            _notion_request(
                "PATCH",
                f"/blocks/{tracked['basic_info_callout_id']}",
                {"callout": {"rich_text": _rt(rendered["basic_info_text"])}},
            )
        if tracked.get("weak_points_callout_id"):
            _notion_request(
                "PATCH",
                f"/blocks/{tracked['weak_points_callout_id']}",
                {"callout": {"rich_text": _rt(rendered["weak_points_text"])}},
            )
        for cid, p in zip(tracked.get("prompt_code_ids", []), rendered["prompts"]):
            _notion_request(
                "PATCH",
                f"/blocks/{cid}",
                {"code": {"rich_text": _rt(p["prompt"]), "language": "plain text"}},
            )
        # Update table rows in place, append any extra rows if needed
        existing_row_ids: list[str] = tracked.get("table_row_ids", [])
        new_rows = rendered["data_rows"]
        for idx, row_block in enumerate(new_rows):
            if idx < len(existing_row_ids):
                _notion_request(
                    "PATCH",
                    f"/blocks/{existing_row_ids[idx]}",
                    {"table_row": row_block["table_row"]},
                )
            elif tracked.get("table_id"):
                resp = _notion_request(
                    "PATCH",
                    f"/blocks/{tracked['table_id']}/children",
                    {"children": [row_block]},
                )
                for added in resp.get("results", []):
                    existing_row_ids.append(added["id"])
        tracked["table_row_ids"] = existing_row_ids
        block_map[roadmap_id] = tracked
        _save_block_map(block_map)
        mode = "patched_in_place"

    db.upsert_roadmap(
        {
            "id": roadmap_id,
            "hub_subject_node_id": hierarchy["subject_node_id"],
            "notion_page_id": page_id,
        }
    )
    db.export_dashboard_snapshot()
    return {
        "dry_run": False,
        "mode": mode,
        "hierarchy": hierarchy,
        "table_rows_synced": len(rendered["data_rows"]),
    }

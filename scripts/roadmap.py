#!/usr/bin/env python3
"""
CLI entrypoint for detailed exam study roadmaps, Notion 'テスト勉強ハブ' 3-tier sync,
and optional Gemini Notebook (formerly NotebookLM) API integration.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.gemini_notebook_client import (
    add_text_source,
    add_web_source,
    add_youtube_source,
    authorize_personal_oauth,
    create_notebook,
    is_gemini_notebook_configured,
    upload_file_source,
)
from scripts.adapters.notion_study_hub import sync_roadmap_to_notion_hub
from scripts.core.config import today_jst
from scripts.core.db import PlannerDB
from scripts.core.roadmap_feedback import detect_and_handle_feedback
from scripts.core.roadmap_planner import (
    activate_low_energy_mode,
    build_notebook_prompts,
    create_or_update_roadmap,
)


def _find_roadmap(db: PlannerDB, subject: str | None, roadmap_id: str | None, term: str | None = None) -> dict[str, Any]:
    if roadmap_id:
        rm = db.get_roadmap(roadmap_id)
        if rm:
            return rm
        raise SystemExit(f"Roadmap ID not found: {roadmap_id}")
    if subject:
        rm = db.find_roadmap_by_subject(subject, term_name=term)
        if rm:
            return rm
        raise SystemExit(f"Subject roadmap not found: {subject}")
    active = db.list_roadmaps(statuses=["未着手", "進行中"])
    if len(active) == 1:
        return active[0]
    raise SystemExit("Specify --subject or --roadmap-id.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Detailed exam study roadmap & Notion Study Hub CLI.")
    parser.add_argument("--db", help="Optional SQLite DB path override")
    sub = parser.add_subparsers(dest="command", required=True)

    # create
    p_create = sub.add_parser("create", help="Create/update a detailed subject study roadmap")
    p_create.add_argument("--term", required=True, help="Term name (e.g. 2026後期)")
    p_create.add_argument("--subject", required=True, help="Subject name (e.g. 音響信号処理)")
    p_create.add_argument("--exam-date", required=True, help="Exam date YYYY-MM-DD (Asia/Tokyo)")
    p_create.add_argument("--total-units", type=int, required=True, help="Total pages / problems / chapters")
    p_create.add_argument("--unit-type", default="page", choices=["page", "problem", "chapter"])
    p_create.add_argument("--rounds", type=int, default=3, help="Number of study rounds (default: 3)")
    p_create.add_argument("--goal", default="", help="Target score or concrete achievement goal")
    p_create.add_argument("--task-id", help="Optional existing SQLite tasks.id to link with DB② daily missions")
    p_create.add_argument("--start-date", help="Optional start date YYYY-MM-DD (default: today JST)")
    p_create.add_argument("--notebook-url", default="", help="Manual Gemini Notebook URL (optional)")
    p_create.add_argument("--create-notebook", action="store_true", help="Create a Gemini Notebook via official API")
    p_create.add_argument("--sync-notion", action="store_true", help="Immediately sync 3-tier page to Notion Study Hub")
    p_create.add_argument("--dry-run", action="store_true", help="Dry-run external Notion/Gemini Notebook API calls")

    # add-source
    p_src = sub.add_parser("add-source", help="Add a Web/YouTube/Text/PDF source to a subject's Gemini Notebook")
    p_src.add_argument("--subject", help="Subject name")
    p_src.add_argument("--roadmap-id", help="Roadmap ID")
    p_src.add_argument("--type", required=True, choices=["web", "youtube", "text", "file"])
    p_src.add_argument("--url", help="Web or YouTube URL (for type=web|youtube)")
    p_src.add_argument("--file", help="Local PDF/PPTX/DOCX/MD/TXT path (for type=file)")
    p_src.add_argument("--text", help="Inline text/Markdown content (for type=text)")
    p_src.add_argument("--title", default="", help="Display name for the source")
    p_src.add_argument("--dry-run", action="store_true")

    # feedback
    p_fb = sub.add_parser("feedback", help="Process natural-language progress, ×-mark, or fatigue report")
    p_fb.add_argument("--text", required=True, help="e.g. '音響信号処理 P.18まで終わった' or '問5が無理だった'")
    p_fb.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")
    p_fb.add_argument("--sync-notion", action="store_true", help="Sync updated subject page(s) to Notion Study Hub")
    p_fb.add_argument("--dry-run", action="store_true")

    # low-energy
    p_low = sub.add_parser("low-energy", help="Activate <=25 min low-energy mode for today and replan remaining days")
    p_low.add_argument("--subject", help="Optional subject name (default: all active today)")
    p_low.add_argument("--date", help="Date YYYY-MM-DD (default: today JST)")
    p_low.add_argument("--sync-notion", action="store_true")
    p_low.add_argument("--dry-run", action="store_true")

    # sync-hub
    p_hub = sub.add_parser("sync-hub", help="Sync roadmap(s) to Notion 'テスト勉強ハブ' 3-tier hierarchy")
    p_hub.add_argument("--subject", help="Optional subject name (omit to sync all active roadmaps)")
    p_hub.add_argument("--roadmap-id", help="Optional roadmap ID")
    p_hub.add_argument("--dry-run", action="store_true")

    # show / list
    p_show = sub.add_parser("show", help="Show a subject roadmap, daily table, weak points, and Notebook prompts")
    p_show.add_argument("--subject")
    p_show.add_argument("--roadmap-id")

    sub.add_parser("list", help="List all study roadmaps")

    # auth-notebook
    p_auth = sub.add_parser("auth-notebook", help="Run 1-time Personal-mode OAuth 2.0 login for Gemini Notebook API")
    p_auth.add_argument("--port", type=int, default=8765)

    args = parser.parse_args()
    db = PlannerDB(args.db)

    if args.command == "auth-notebook":
        tok_path = authorize_personal_oauth(port=args.port)
        print(json.dumps({"ok": True, "token_path": str(tok_path)}, ensure_ascii=False, indent=2))
        return

    if args.command == "list":
        print(json.dumps(db.list_roadmaps(), ensure_ascii=False, indent=2))
        return

    if args.command == "show":
        rm = _find_roadmap(db, args.subject, args.roadmap_id)
        days = db.list_roadmap_days(rm["id"])
        wps = db.list_weak_points(rm["id"])
        srcs = db.list_notebook_sources(rm["id"])
        today_row = next((d for d in days if d["plan_date"] == today_jst().isoformat()), days[0] if days else None)
        prompts = build_notebook_prompts(rm, today_row, wps)
        print(
            json.dumps(
                {
                    "roadmap": rm,
                    "days": days,
                    "weak_points": wps,
                    "notebook_sources": srcs,
                    "notebook_prompts": prompts,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.command == "create":
        nb_id = ""
        nb_url = args.notebook_url.strip()
        nb_result: dict[str, Any] | None = None
        if args.create_notebook:
            if args.dry_run or is_gemini_notebook_configured():
                nb_result = create_notebook(f"[{args.term}] {args.subject} テスト対策", dry_run=args.dry_run)
                nb_id = nb_result["notebook_id"]
                nb_url = nb_result["notebook_url"]
            else:
                nb_result = {"skipped": "gemini_notebook_oauth_not_configured"}

        start_d = date.fromisoformat(args.start_date) if args.start_date else today_jst()
        res = create_or_update_roadmap(
            db,
            term_name=args.term,
            subject_name=args.subject,
            exam_date=date.fromisoformat(args.exam_date),
            total_units=args.total_units,
            unit_type=args.unit_type,
            rounds_count=args.rounds,
            goal_text=args.goal,
            task_id=args.task_id,
            notebook_id=nb_id,
            notebook_url=nb_url,
            start_date=start_d,
        )
        out: dict[str, Any] = {
            "roadmap": res["roadmap"],
            "days_count": len(res["days"]),
            "buffer_days": [d["plan_date"] for d in res["days"] if d["is_buffer_day"]],
            "gemini_notebook": nb_result,
        }
        if args.sync_notion:
            out["notion_hub"] = sync_roadmap_to_notion_hub(db, res["roadmap"]["id"], dry_run=args.dry_run)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    if args.command == "add-source":
        rm = _find_roadmap(db, args.subject, args.roadmap_id)
        nb_id = rm.get("notebook_id") or ""
        if not nb_id and not args.dry_run:
            raise SystemExit(
                f"Subject '{rm['subject_name']}' does not have a Gemini Notebook ID yet. "
                "Re-run `roadmap.py create --create-notebook` first."
            )
        nb_target = nb_id or f"demo-{rm['id']}"

        if args.type == "web":
            if not args.url:
                parser.error("--url is required for --type web")
            api_res = add_web_source(nb_target, args.url, display_name=args.title or None, dry_run=args.dry_run)
            ref = args.url
            disp = args.title or args.url
        elif args.type == "youtube":
            if not args.url:
                parser.error("--url is required for --type youtube")
            api_res = add_youtube_source(nb_target, args.url, display_name=args.title or None, dry_run=args.dry_run)
            ref = args.url
            disp = args.title or args.url
        elif args.type == "text":
            if not args.text:
                parser.error("--text is required for --type text")
            disp = args.title or f"{rm['subject_name']} 学習メモ"
            api_res = add_text_source(nb_target, disp, args.text, dry_run=args.dry_run)
            ref = disp
        else:  # file
            if not args.file:
                parser.error("--file is required for --type file")
            api_res = upload_file_source(nb_target, args.file, display_name=args.title or None, dry_run=args.dry_run)
            ref = str(args.file)
            disp = args.title or Path(args.file).name

        rec = db.record_notebook_source(
            roadmap_id=rm["id"],
            source_type=args.type,
            display_name=disp,
            source_ref=ref,
            remote_source_name=str(api_res.get("name", "")),
            state="dry_run" if args.dry_run else "added",
        )
        print(json.dumps({"source_record": rec, "api_result": api_res}, ensure_ascii=False, indent=2))
        return

    if args.command == "feedback":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        fb = detect_and_handle_feedback(db, args.text, target_date=d)
        if args.sync_notion and fb.get("should_sync_notion_hub") and fb.get("roadmap_ids"):
            fb["notion_hub"] = [
                sync_roadmap_to_notion_hub(db, rid, dry_run=args.dry_run)
                for rid in fb["roadmap_ids"]
            ]
        print(json.dumps(fb, ensure_ascii=False, indent=2))
        return

    if args.command == "low-energy":
        d = date.fromisoformat(args.date) if args.date else today_jst()
        rm_id = None
        if args.subject:
            rm_id = _find_roadmap(db, args.subject, None)["id"]
        adjusted = activate_low_energy_mode(db, target_date=d, roadmap_id=rm_id)
        out_low: dict[str, Any] = {"adjusted": adjusted}
        if args.sync_notion:
            out_low["notion_hub"] = [
                sync_roadmap_to_notion_hub(db, item["roadmap_id"], dry_run=args.dry_run)
                for item in adjusted
            ]
        print(json.dumps(out_low, ensure_ascii=False, indent=2))
        return

    if args.command == "sync-hub":
        if args.subject or args.roadmap_id:
            targets = [_find_roadmap(db, args.subject, args.roadmap_id)]
        else:
            targets = db.list_roadmaps(statuses=["未着手", "進行中"])
        results = [sync_roadmap_to_notion_hub(db, rm["id"], dry_run=args.dry_run) for rm in targets]
        print(json.dumps({"synced": len(results), "results": results}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Always-on Discord Bot for REAL-TIME 1-line memo intake.

Features:
- Responds within ~1-2 seconds of posting a 1-line memo in DISCORD_INTAKE_CHANNEL_ID
- Automatically catches up missed messages on startup / Mac wake-from-sleep
- Shares `data/state/discord_poll_state.json` with `discord_poll.py` to prevent duplicate replies
- Re-runs backward study plan and pushes updates to Notion DB①/DB② (if Notion is configured)
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import traceback
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.adapters.notion_client import push_daily_plans_to_notion, push_tasks_to_notion
from scripts.core.config import DATA_DIR, get_env, now_jst, today_jst
from scripts.core.db import PlannerDB
from scripts.core.planner import generate_study_plan
from scripts.intake import intake_memo, resolve_pending_due

STATE_FILE = DATA_DIR / "state" / "discord_poll_state.json"


def _is_configured(key: str) -> bool:
    val = get_env(key)
    if not val:
        return False
    lower = val.lower()
    return not (lower.startswith("xxxx") or lower.startswith("0000") or "xxxxxxxx" in lower)


def _load_last_id() -> int | None:
    if not STATE_FILE.exists():
        return None
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("last_message_id")
        return int(raw) if raw else None
    except Exception:
        return None


def _save_last_id(message_id: int) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    prev = _load_last_id() or 0
    if message_id > prev:
        STATE_FILE.write_text(
            json.dumps({"last_message_id": str(message_id)}, indent=2),
            encoding="utf-8",
        )


def _sync_plan_and_notion(db: PlannerDB) -> str:
    """Regenerate study plan and push to Notion if configured. Returns a short status note."""
    today = today_jst()
    generate_study_plan(db, start_date=today)
    if not (_is_configured("NOTION_API_TOKEN") and _is_configured("NOTION_TASKS_DB_ID")):
        return ""
    try:
        push_tasks_to_notion(db, dry_run=False)
        if _is_configured("NOTION_DAILY_DB_ID"):
            push_daily_plans_to_notion(db, today, today + timedelta(days=6), dry_run=False)
        return "\n🔄 Notion（タスク＆今日のミッション）にも自動反映しました。"
    except Exception as exc:
        print(f"[{now_jst().isoformat()}] Notion sync warning: {exc}", flush=True)
        return "\n⚠️ ローカル登録は完了しましたが、Notion同期は次回定期同期で再試行します。"


def _sync_study_hub_pages(db: PlannerDB, roadmap_ids: list[str]) -> str:
    """Push updated subject pages to Notion Study Hub if configured."""
    if not _is_configured("NOTION_API_TOKEN"):
        return ""
    if not (_is_configured("NOTION_STUDY_HUB_PAGE_ID") or _is_configured("NOTION_ROOT_PAGE_ID")):
        return ""
    from scripts.adapters.notion_study_hub import sync_roadmap_to_notion_hub

    synced = 0
    for rid in roadmap_ids:
        try:
            sync_roadmap_to_notion_hub(db, rid, dry_run=False)
            synced += 1
        except Exception as exc:
            print(f"[{now_jst().isoformat()}] Notion Study Hub sync warning ({rid}): {exc}", flush=True)
    return "\n🔄 Notion「テスト勉強ハブ」科目ページも更新しました。" if synced else ""


def _process_text_sync(
    db: PlannerDB,
    message_id: str,
    content: str,
    ref_content: str | None = None,
    ref_message_id: str | None = None,
) -> dict[str, object]:
    """Run nightly check-in / capacity override / declaration / triage / recurring / roadmap feedback OR deterministic intake."""
    from scripts.core.capacity import detect_and_handle_capacity_override
    from scripts.core.daily_declaration import detect_and_handle_daily_declaration
    from scripts.core.nightly_checkin import detect_and_handle_nightly_checkin_reply
    from scripts.core.recurring import detect_and_handle_recurring_command
    from scripts.core.roadmap_feedback import detect_and_handle_feedback
    from scripts.core.triage import detect_and_handle_triage_reply

    clarify_match = re.match(r"^(in_[a-f0-9]{10})\s+(.+)$", content)
    if clarify_match:
        res = resolve_pending_due(db, clarify_match.group(1), clarify_match.group(2))
    else:
        ref_match = re.search(r"(in_[a-f0-9]{10})", ref_content or "")
        if ref_match:
            res = resolve_pending_due(db, ref_match.group(1), content)
        else:
            # -1. Reply to 23:00 "明日何する〜？" check-in (handles combined schedule + goals casually!)
            chk = detect_and_handle_nightly_checkin_reply(
                db,
                content,
                ref_message_id=ref_message_id,
                ref_content=ref_content,
            )
            if chk.get("matched"):
                reply = str(chk.get("reply", ""))
                if chk.get("action") == "answered":
                    if chk.get("roadmap_ids"):
                        reply += _sync_study_hub_pages(db, list(chk["roadmap_ids"]))
                    reply += _sync_plan_and_notion(db)
                return {"status": f"nightly_checkin_{chk.get('action')}", "reply": reply}

            # 0. Daily capacity override & schedule hints ("1".."5", "明日は3限まで授業で18時からバイト", "明日は120分くらい")
            cap = detect_and_handle_capacity_override(db, content)
            if cap.get("matched"):
                reply = str(cap.get("reply", ""))
                if cap.get("roadmap_ids"):
                    reply += _sync_study_hub_pages(db, list(cap["roadmap_ids"]))
                reply += _sync_plan_and_notion(db)
                return {"status": f"capacity_{cap.get('action')}", "reply": reply}

            # 0.5. Semi-auto daily goal declaration ("今日は音響レポートを60分だけやる", "やっぱり今日はP.15までに変更", "今日の宣言を取消")
            decl = detect_and_handle_daily_declaration(db, content)
            if decl.get("matched"):
                reply = str(decl.get("reply", ""))
                if decl.get("roadmap_ids"):
                    reply += _sync_study_hub_pages(db, list(decl["roadmap_ids"]))
                reply += _sync_plan_and_notion(db)
                return {"status": f"declaration_{decl.get('action')}", "reply": reply}

            # 1. Chronic postponement triage replies ("〇〇は①で", "削除確定 task_xxx")
            tri = detect_and_handle_triage_reply(db, content)
            if tri.get("matched"):
                reply = str(tri.get("reply", ""))
                if tri.get("status") in ("applied", "held", "deleted"):
                    reply += _sync_plan_and_notion(db)
                return {"status": f"triage_{tri.get('status')}", "reply": reply}

            # 2. Recurring task natural-language commands ("毎月20日にシフト提出を追加", "定期タスク一覧")
            rec = detect_and_handle_recurring_command(db, content)
            if rec.get("matched"):
                reply = str(rec.get("reply", ""))
                if rec.get("generated"):
                    reply += _sync_plan_and_notion(db)
                return {"status": f"recurring_{rec.get('action')}", "reply": reply}

            # 3. Exam roadmap progress / ×-mark / low-energy feedback
            fb = detect_and_handle_feedback(db, content)
            if fb.get("matched"):
                reply = str(fb.get("reply", ""))
                if fb.get("should_sync_notion_hub") and fb.get("roadmap_ids"):
                    hub_note = _sync_study_hub_pages(db, list(fb["roadmap_ids"]))
                    plan_note = _sync_plan_and_notion(db)
                    reply = reply + hub_note + plan_note
                return {"status": f"roadmap_{fb.get('action')}", "reply": reply}

            # 3.5. Casual task completion report ("音響レポート終わった" / "3研機材リスト完了")
            from scripts.core.daily_declaration import detect_and_handle_task_completion

            done_res = detect_and_handle_task_completion(db, content)
            if done_res.get("matched"):
                reply = str(done_res.get("reply", ""))
                reply += _sync_plan_and_notion(db)
                return {"status": "task_completed", "reply": reply}

            res = intake_memo(db, raw_text=content, source="Discord", source_ref=message_id)

    if res.get("status") == "registered":
        note = _sync_plan_and_notion(db)
        if note and res.get("reply"):
            res["reply"] = str(res["reply"]) + note
    return res


def run_bot() -> None:
    import os

    try:
        import certifi  # type: ignore[import-not-found]

        os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    except ImportError:
        pass

    try:
        import discord  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SystemExit(
            "discord.py is not installed. Run `bash scripts/mac_launchd/install_mac_automation.sh` "
            "or `pip install -r requirements.txt`."
        ) from exc

    token = get_env("DISCORD_BOT_TOKEN")
    channel_id_str = get_env("DISCORD_INTAKE_CHANNEL_ID")
    if not _is_configured("DISCORD_BOT_TOKEN") or not _is_configured("DISCORD_INTAKE_CHANNEL_ID"):
        raise SystemExit("DISCORD_BOT_TOKEN and DISCORD_INTAKE_CHANNEL_ID must be configured in .env.")

    target_channel_id = int(channel_id_str)
    db = PlannerDB()
    processing_lock = asyncio.Lock()

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)

    async def handle_one_message(message: "discord.Message") -> None:
        if message.author.bot or message.channel.id != target_channel_id:
            return
        content = (message.content or "").strip()
        if not content:
            _save_last_id(message.id)
            return

        async with processing_lock:
            if db.has_processed_source_ref("Discord", str(message.id)):
                _save_last_id(message.id)
                return

            ref_content = None
            ref_message_id = None
            if message.reference and message.reference.message_id:
                ref_message_id = str(message.reference.message_id)
                try:
                    ref_msg = await message.channel.fetch_message(message.reference.message_id)
                    ref_content = ref_msg.content or ""
                except Exception:
                    ref_content = None

            try:
                res = await asyncio.to_thread(
                    _process_text_sync,
                    db,
                    str(message.id),
                    content,
                    ref_content,
                    ref_message_id,
                )
                reply = res.get("reply")
                if reply and res.get("status") != "already_processed":
                    await message.reply(str(reply)[:1950], mention_author=False)
            except Exception:
                print(f"[{now_jst().isoformat()}] Error handling message {message.id}:", flush=True)
                traceback.print_exc()
            finally:
                _save_last_id(message.id)

    @client.event
    async def on_ready() -> None:
        print(
            f"[{now_jst().isoformat()}] Discord Real-Time Bot ready as {client.user} "
            f"(channel={target_channel_id})",
            flush=True,
        )
        # Catch up any messages sent from iPhone while Mac was asleep
        channel = client.get_channel(target_channel_id)
        if channel is None:
            try:
                channel = await client.fetch_channel(target_channel_id)
            except Exception as exc:
                print(f"[{now_jst().isoformat()}] Could not fetch intake channel: {exc}", flush=True)
                return

        last_id = _load_last_id()
        try:
            kwargs = {"limit": 20, "oldest_first": True}
            if last_id:
                kwargs["after"] = discord.Object(id=last_id)
            missed = [m async for m in channel.history(**kwargs)]  # type: ignore[union-attr]
            if missed:
                print(f"[{now_jst().isoformat()}] Catching up {len(missed)} missed message(s)...", flush=True)
                for m in missed:
                    await handle_one_message(m)
        except Exception as exc:
            print(f"[{now_jst().isoformat()}] Catch-up history skipped: {exc}", flush=True)

    @client.event
    async def on_message(message: "discord.Message") -> None:
        await handle_one_message(message)

    client.run(token)


if __name__ == "__main__":
    run_bot()

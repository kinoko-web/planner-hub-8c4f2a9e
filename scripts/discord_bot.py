#!/usr/bin/env python3
"""
Optional always-on Discord Bot for real-time 1-line memo intake.
Uses the exact same unified intake pipeline as `scripts/intake.py` and `scripts/discord_poll.py`.
Requires: `pip install discord.py` (see requirements.txt).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.core.config import get_env, today_jst
from scripts.core.db import PlannerDB
from scripts.core.planner import generate_study_plan
from scripts.intake import intake_memo, resolve_pending_due


def run_bot() -> None:
    try:
        import discord  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SystemExit(
            "discord.py is not installed. Run `pip install -r requirements.txt` "
            "or use the zero-dependency poller `python3 scripts/discord_poll.py`."
        ) from exc

    token = get_env("DISCORD_BOT_TOKEN")
    channel_id_str = get_env("DISCORD_INTAKE_CHANNEL_ID")
    if not token or not channel_id_str:
        raise SystemExit("DISCORD_BOT_TOKEN and DISCORD_INTAKE_CHANNEL_ID must be set in .env.")

    target_channel_id = int(channel_id_str)
    db = PlannerDB()

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready() -> None:
        print(f"Discord Intake Bot logged in as {client.user} (watching channel {target_channel_id})")

    @client.event
    async def on_message(message: "discord.Message") -> None:
        if message.author.bot or message.channel.id != target_channel_id:
            return
        content = (message.content or "").strip()
        if not content:
            return

        # Support resolving ambiguous dates either via `<intake_id> <date>` or replying to the bot prompt
        clarify_match = re.match(r"^(in_[a-f0-9]{10})\s+(.+)$", content)
        if clarify_match:
            res = resolve_pending_due(db, clarify_match.group(1), clarify_match.group(2))
        else:
            ref_intake_id = None
            if message.reference and message.reference.message_id:
                try:
                    ref_msg = await message.channel.fetch_message(message.reference.message_id)
                    m = re.search(r"(in_[a-f0-9]{10})", ref_msg.content or "")
                    if m:
                        ref_intake_id = m.group(1)
                except Exception:
                    ref_intake_id = None

            if ref_intake_id:
                res = resolve_pending_due(db, ref_intake_id, content)
            else:
                res = intake_memo(db, raw_text=content, source="Discord", source_ref=str(message.id))

        if res.get("status") == "registered":
            generate_study_plan(db, start_date=today_jst())

        if res.get("reply"):
            await message.reply(res["reply"], mention_author=False)

    client.run(token)


if __name__ == "__main__":
    run_bot()

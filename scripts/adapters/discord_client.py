"""Discord adapter for Webhook notifications and REST channel intake/replies."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from scripts.core.config import get_env

DISCORD_API_BASE = "https://discord.com/api/v10"


def _split_discord_chunks(text: str, max_len: int = 1900) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    cur = ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) > max_len:
            if cur:
                chunks.append(cur.rstrip())
                cur = ""
        cur += line
    if cur:
        chunks.append(cur.rstrip())
    return chunks


def send_webhook(content: str, webhook_url: str | None = None, username: str = "Study Planner Bot") -> dict[str, Any]:
    """Send a notification message via Discord Webhook."""
    url = (webhook_url or get_env("DISCORD_WEBHOOK_URL")).strip()
    if not url:
        raise ValueError("DISCORD_WEBHOOK_URL is not configured in .env.")

    sent_chunks = 0
    for chunk in _split_discord_chunks(content):
        body = json.dumps({"username": username, "content": chunk}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": "PlannerHubDiscordWebhook/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status not in (200, 204):
                    raise RuntimeError(f"Unexpected Discord Webhook status: {resp.status}")
                sent_chunks += 1
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Discord Webhook failed ({exc.code}): {detail}") from exc
    return {"ok": True, "chunks_sent": sent_chunks}


def fetch_channel_messages(
    channel_id: str | None = None,
    bot_token: str | None = None,
    after_id: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Fetch recent messages from the configured Discord intake channel via Bot REST API."""
    cid = (channel_id or get_env("DISCORD_INTAKE_CHANNEL_ID")).strip()
    token = (bot_token or get_env("DISCORD_BOT_TOKEN")).strip()
    if not cid or not token:
        raise ValueError("DISCORD_BOT_TOKEN and DISCORD_INTAKE_CHANNEL_ID are required.")

    query = f"?limit={min(100, max(1, limit))}"
    if after_id:
        query += f"&after={after_id}"

    req = urllib.request.Request(
        f"{DISCORD_API_BASE}/channels/{cid}/messages{query}",
        method="GET",
        headers={
            "Authorization": f"Bot {token}",
            "User-Agent": "PlannerHubDiscordIntake/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        messages = json.loads(resp.read().decode("utf-8"))
    # Return oldest-first for deterministic processing
    return list(reversed(messages))


def send_channel_reply(
    content: str,
    channel_id: str | None = None,
    bot_token: str | None = None,
    reply_to_message_id: str | None = None,
) -> dict[str, Any]:
    """Post a confirmation or clarification reply to a Discord channel."""
    cid = (channel_id or get_env("DISCORD_INTAKE_CHANNEL_ID")).strip()
    token = (bot_token or get_env("DISCORD_BOT_TOKEN")).strip()
    if not cid or not token:
        raise ValueError("DISCORD_BOT_TOKEN and DISCORD_INTAKE_CHANNEL_ID are required.")

    last_resp: dict[str, Any] = {}
    for idx, chunk in enumerate(_split_discord_chunks(content)):
        payload: dict[str, Any] = {"content": chunk}
        if idx == 0 and reply_to_message_id:
            payload["message_reference"] = {"message_id": reply_to_message_id}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{DISCORD_API_BASE}/channels/{cid}/messages",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bot {token}",
                "Content-Type": "application/json",
                "User-Agent": "PlannerHubDiscordIntake/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            last_resp = json.loads(resp.read().decode("utf-8"))
    return last_resp

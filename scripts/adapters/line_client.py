"""
LINE Messaging API adapter (Push Message API).
Explicitly does NOT use deprecated LINE Notify.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from scripts.core.config import get_env

LINE_PUSH_ENDPOINT = "https://api.line.me/v2/bot/message/push"


def send_push_message(
    text: str,
    user_id: str | None = None,
    channel_access_token: str | None = None,
) -> dict[str, Any]:
    """Send a single Push Message via LINE Messaging API (fits within free 200 msg/month quota)."""
    token = (channel_access_token or get_env("LINE_CHANNEL_ACCESS_TOKEN")).strip()
    to_user = (user_id or get_env("LINE_USER_ID")).strip()
    if not token or not to_user:
        raise ValueError("LINE_CHANNEL_ACCESS_TOKEN and LINE_USER_ID must be set in .env.")

    payload = {
        "to": to_user,
        "messages": [
            {
                "type": "text",
                "text": text[:5000],
            }
        ],
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        LINE_PUSH_ENDPOINT,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp_body = resp.read().decode("utf-8", errors="replace")
            return {"ok": True, "status": resp.status, "response": resp_body}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LINE Messaging API push failed ({exc.code}): {detail}") from exc

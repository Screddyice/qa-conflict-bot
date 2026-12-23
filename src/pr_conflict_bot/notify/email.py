"""Reviewer-notification email via Composio's GMAIL_SEND_EMAIL tool.

The bot has no SMTP of its own; it sends through a Composio Gmail
connection (the sender is whichever account is connected).
A failed send returns False and never raises, so one bad recipient can't crash
the notify step."""

from __future__ import annotations

from typing import Any

import aiohttp

_COMPOSIO_URL = "https://backend.composio.dev/api/v3/tools/execute/GMAIL_SEND_EMAIL"


async def send_email(
    session: aiohttp.ClientSession,
    *,
    api_key: str,
    user_id: str,
    recipient: str,
    subject: str,
    body: str,
) -> bool:
    """POST to Composio GMAIL_SEND_EMAIL. True on success, False on any error."""
    payload = {
        "user_id": user_id,
        "arguments": {
            "recipient_email": recipient,
            "subject": subject,
            "body": body,
        },
    }
    try:
        async with session.post(
            _COMPOSIO_URL, headers={"x-api-key": api_key}, json=payload
        ) as r:
            if r.status != 200:
                return False
            data: Any = await r.json()
    except aiohttp.ClientError:
        return False
    if not isinstance(data, dict) or data.get("error"):
        return False
    return bool(data.get("successful", data.get("successfull", True)))

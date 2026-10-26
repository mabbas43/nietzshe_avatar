"""Notify MCP server -- pushes the approve/reject package to the operator.

    uv run python -m mcp_servers.notify

Delivery is best-effort by design. The proposal is committed to Postgres before
any alert is attempted, so a failed notification is an inconvenience rather
than lost work; ``/operator/proposals`` is the durable queue.

Channels, tried in order and all optional:

* ``OPERATOR_WEBHOOK_URL`` -- an incoming webhook (Slack, Discord, or anything
  that accepts a JSON POST). The simplest thing that actually reaches a human.
* ``WHATSAPP_TOKEN`` + ``WHATSAPP_PHONE_NUMBER_ID`` + ``WHATSAPP_RECIPIENT``
  -- WhatsApp Cloud API.

With none configured the alert is logged and nothing else happens, which is the
correct behaviour for a local run.
"""

from __future__ import annotations

import logging

import httpx
from fastmcp import FastMCP

from app.config import get_settings

logger = logging.getLogger(__name__)

mcp = FastMCP("notify")

TIMEOUT = httpx.Timeout(10.0, connect=5.0)


def _post_webhook(url: str, summary: str, lead_id: str) -> dict:
    response = httpx.post(
        url,
        json={"text": summary, "lead_id": lead_id},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return {"delivered": True, "channel": "webhook", "status": response.status_code}


def _post_whatsapp(settings, summary: str) -> dict:
    response = httpx.post(
        f"https://graph.facebook.com/v21.0/{settings.whatsapp_phone_number_id}/messages",
        headers={"Authorization": f"Bearer {settings.whatsapp_token}"},
        json={
            "messaging_product": "whatsapp",
            "to": settings.whatsapp_recipient,
            "type": "text",
            "text": {"body": summary[:4000]},
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return {"delivered": True, "channel": "whatsapp", "status": response.status_code}


def send_handoff(lead_id: str, summary: str) -> dict:
    """Deliver one approve/reject package. Never raises."""
    settings = get_settings()

    # Always log: this is the channel that works with nothing configured, and
    # the one a local run watches.
    logger.info("ALERT -> operator (lead=%s)\n%s", lead_id, summary)

    attempts: list[tuple[str, object]] = []
    if settings.operator_webhook_url:
        attempts.append(("webhook", lambda: _post_webhook(
            settings.operator_webhook_url, summary, lead_id)))
    if settings.whatsapp_token and settings.whatsapp_phone_number_id and settings.whatsapp_recipient:
        attempts.append(("whatsapp", lambda: _post_whatsapp(settings, summary)))

    if not attempts:
        return {"delivered": True, "lead_id": lead_id, "channel": "log"}

    for name, attempt in attempts:
        try:
            result = attempt()
            logger.info("operator alert delivered over %s", name)
            return {**result, "lead_id": lead_id}
        except Exception as exc:
            logger.warning("operator alert over %s failed: %s", name, exc)

    return {"delivered": False, "lead_id": lead_id, "channel": "none"}


@mcp.tool
def send_handoff_tool(lead_id: str, summary: str) -> dict:
    """Push an approve/reject package to the operator."""
    return send_handoff(lead_id, summary)


if __name__ == "__main__":
    mcp.run()

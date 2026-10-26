"""Signed tokens.

HMAC-SHA256 over a compact JSON payload -- no new dependency, and nothing
secret inside, so a token is safe in a URL.

Four kinds are issued, and each says a different thing:

``VERIFY``   this link was emailed to an address, and whoever holds it read
             that inbox. The only token that establishes *identity*; every
             other one is issued downstream of it or of a payment.
``ACCESS``   this lead is entitled to a full interview.
``CHECKOUT`` this browser started this checkout, and may claim its result.
``TICKET``   this is the one call booked a moment ago; opens the socket.

The audience is signed and checked on every verify, so a thirty-minute email
link cannot be presented as a day-long entitlement, and a five-minute call
ticket cannot be replayed as either. Without it all four are interchangeable
blobs -- the signature proves *we* issued it, not what we issued it for.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

# Audiences. Kept short: they travel in every token.
VERIFY = "verify"
ACCESS = "access"
CHECKOUT = "checkout"
TICKET = "ticket"


class TokenError(Exception):
    """Token is malformed, tampered with, expired, or for another purpose."""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue(
    payload: dict[str, Any], *, secret: str, ttl_seconds: int, audience: str
) -> str:
    """Sign ``payload`` for one purpose. ``audience`` is mandatory by design."""
    if not secret:
        raise TokenError("SESSION_TOKEN_SECRET is not configured")
    if not audience:
        raise TokenError("an audience is required")

    body = {**payload, "aud": audience, "exp": int(time.time()) + ttl_seconds}
    encoded = _b64e(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    signature = hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest()
    return f"{encoded}.{_b64e(signature)}"


def verify(token: str, *, secret: str, audience: str) -> dict[str, Any]:
    """Check signature, expiry and purpose. All three, always."""
    if not secret:
        raise TokenError("SESSION_TOKEN_SECRET is not configured")
    if not audience:
        raise TokenError("an audience is required")
    if not token or token.count(".") != 1:
        raise TokenError("malformed token")

    encoded, presented = token.split(".", 1)
    expected = hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(expected, _b64d(presented)):
            raise TokenError("bad signature")
        body = json.loads(_b64d(encoded))
    except TokenError:
        raise
    except Exception as exc:
        raise TokenError(f"undecodable token: {exc}") from exc

    if not isinstance(body, dict):
        raise TokenError("token payload is not an object")
    if int(body.get("exp", 0)) < time.time():
        raise TokenError("token expired")

    # Compared constant-time for the same reason the signature is: this is the
    # check that keeps an email link from being spent as an entitlement.
    presented_audience = str(body.get("aud") or "")
    if not hmac.compare_digest(presented_audience, audience):
        raise TokenError(
            f"token is for {presented_audience or 'no audience'!r}, not {audience!r}"
        )
    return body

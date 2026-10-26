"""Paddle Billing wrapper: one-time interview fee via a Paddle transaction.

Two responsibilities:

* :class:`PaddleClient` -- thin httpx wrapper over the Paddle Billing REST API.
* module-level helpers -- webhook signature verification and payload reading.

Why not the SDK
---------------
Only three endpoints are needed (create a transaction, read one back, read a
customer) and the signature scheme is ten lines of HMAC, so a thin client keeps
the dependency list shorter.

Paddle vs Stripe, the parts that changed the code
-------------------------------------------------
* Paddle is a **merchant of record**. It is the seller, and it collects and
  remits VAT/sales tax itself, so ``grand_total`` on a transaction includes tax
  that never reaches us.
* There is no server-created redirect URL by default. The server creates a
  *transaction* and hands the id to the browser, which opens Paddle.js. The
  ``checkout.url`` Paddle returns is passed through for callers that would
  rather redirect.
* Metadata is ``custom_data``, and it is the only lead identifier that survives
  the round trip reliably -- a ``transaction.completed`` webhook carries a
  ``customer_id``, not an email.
* Money is a **string in the minor unit** ("25000" is $250.00).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any

import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

API_PRODUCTION = "https://api.paddle.com"
API_SANDBOX = "https://sandbox-api.paddle.com"

# Transaction statuses where the money has actually arrived. Paddle walks a
# transaction draft -> ready -> billed -> paid -> completed; "billed" means an
# invoice was issued, not that anyone paid it.
PAID_STATUSES = {"paid", "completed"}

TRANSACTION_PAID = "transaction.paid"
TRANSACTION_COMPLETED = "transaction.completed"
# Both fire for the same transaction. Marking a lead paid is idempotent, so
# accepting both just means we unlock on whichever lands first.
UNLOCK_EVENTS = {TRANSACTION_PAID, TRANSACTION_COMPLETED}

# How far out of date a Paddle-Signature timestamp may be. Paddle signs with a
# unix timestamp precisely so a captured request cannot be replayed later.
SIGNATURE_TOLERANCE_SECONDS = 300


class PaddleError(RuntimeError):
    """Paddle rejected the request or could not be reached."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PaddleClient:
    """Thin wrapper over the Paddle Billing REST API.

    Accepts an injected ``httpx.Client`` so tests can mock the transport
    without touching the request-building or auth logic.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._owns_client = client is None

    # -- lifecycle --

    def base_url(self) -> str:
        if self.settings.paddle_api_base:
            return self.settings.paddle_api_base
        return (
            API_PRODUCTION
            if self.settings.paddle_environment.lower() == "production"
            else API_SANDBOX
        )

    def _http(self) -> httpx.Client:
        if self._client is None:
            if not self.settings.paddle_api_key:
                raise PaddleError("PADDLE_API_KEY is not set")
            self._client = httpx.Client(
                base_url=self.base_url(),
                timeout=httpx.Timeout(30.0, connect=10.0),
            )
        return self._client

    def close(self) -> None:
        if self._client is not None and self._owns_client:
            self._client.close()
            self._client = None

    def __enter__(self) -> PaddleClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- api --

    def create_transaction(self, *, email: str, lead_id: str) -> dict[str, Any]:
        """Create a billable transaction for the interview fee.

        ``lead_id`` rides in ``custom_data`` so the webhook can find the lead
        without trusting anything the browser sends back. The buyer's email is
        prefilled in the browser by Paddle.js rather than here -- attaching it
        server-side would mean creating a Paddle customer first, and the email
        is not what we identify the lead by anyway.
        """
        payload: dict[str, Any] = {
            "items": [self._line_item()],
            "custom_data": {"lead_id": lead_id, "email": email},
        }
        return self._post("/transactions", payload)

    def get_transaction(self, transaction_id: str) -> dict[str, Any]:
        return self._get(f"/transactions/{transaction_id}")

    def get_customer(self, customer_id: str) -> dict[str, Any]:
        return self._get(f"/customers/{customer_id}")

    def _line_item(self) -> dict[str, Any]:
        """A catalogue price if one is configured, otherwise an inline one.

        Unlike Stripe, an inline ("non-catalog") price still has to hang off a
        product, because Paddle needs the product's tax category to work out
        what tax to charge as merchant of record. Creating the price in the
        dashboard and setting ``PADDLE_PRICE_ID`` is the simpler path.
        """
        settings = self.settings

        if settings.paddle_price_id:
            return {"price_id": settings.paddle_price_id, "quantity": 1}

        if not settings.paddle_product_id:
            raise PaddleError(
                "Set PADDLE_PRICE_ID (a pri_... from the dashboard), or "
                "PADDLE_PRODUCT_ID to build the line item from INTERVIEW_FEE_CENTS"
            )

        return {
            "quantity": 1,
            "price": {
                "description": settings.interview_fee_label,
                "product_id": settings.paddle_product_id,
                "unit_price": {
                    # Paddle takes amounts as strings in the minor unit.
                    "amount": str(settings.interview_fee_cents),
                    "currency_code": settings.interview_fee_currency.upper(),
                },
            },
        }

    # -- transport --

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", path, json=payload)

    def _get(self, path: str) -> dict[str, Any]:
        return self._request("GET", path)

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        # Auth per request, so an injected client (tests) is authenticated
        # exactly like one we built ourselves.
        headers = {
            "authorization": f"Bearer {self.settings.paddle_api_key}",
            "content-type": "application/json",
            **(kwargs.pop("headers", None) or {}),
        }
        try:
            response = self._http().request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise PaddleError(f"Paddle request failed: {exc}") from exc

        if response.status_code >= 400:
            raise PaddleError(
                f"Paddle {method} {path} -> {response.status_code}: {response.text[:400]}",
                status_code=response.status_code,
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise PaddleError(f"Paddle returned non-JSON body: {response.text[:200]}") from exc

        # Every Paddle response is wrapped as {"data": ..., "meta": ...}.
        if isinstance(body, dict) and "data" in body:
            data = body["data"]
            return dict(data) if isinstance(data, dict) else {"data": data}
        return dict(body)


# --- webhook authentication ----------------------------------------------


def parse_signature(header: str) -> tuple[int, str] | None:
    """Split a ``Paddle-Signature`` header into (timestamp, hmac).

    The header looks like ``ts=1671552777;h1=<hex digest>``.
    """
    if not header:
        return None

    parts: dict[str, str] = {}
    for chunk in header.split(";"):
        key, _, value = chunk.partition("=")
        if value:
            parts[key.strip()] = value.strip()

    timestamp, digest = parts.get("ts"), parts.get("h1")
    if not timestamp or not digest:
        return None
    try:
        return int(timestamp), digest.lower()
    except ValueError:
        return None


def verify_signature(
    body: bytes,
    header: str | None,
    secret: str,
    *,
    tolerance_seconds: int = SIGNATURE_TOLERANCE_SECONDS,
) -> bool:
    """Constant-time check of a Paddle webhook signature.

    Paddle signs ``"<ts>:<raw body>"`` with HMAC-SHA256 under the notification
    destination's secret. The timestamp is inside the signed payload, so
    checking its age is genuine replay protection rather than decoration.
    """
    if not header or not secret:
        return False

    parsed = parse_signature(header)
    if parsed is None:
        return False
    timestamp, presented = parsed

    if tolerance_seconds and abs(time.time() - timestamp) > tolerance_seconds:
        logger.warning("paddle signature timestamp is outside tolerance (ts=%s)", timestamp)
        return False

    signed_payload = f"{timestamp}:".encode() + body
    expected = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, presented)


def sign(body: bytes, secret: str, *, timestamp: int | None = None) -> str:
    """Build a valid ``Paddle-Signature`` header. Used by the acceptance test."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(
        secret.encode(), f"{timestamp}:".encode() + body, hashlib.sha256
    ).hexdigest()
    return f"ts={timestamp};h1={digest}"


# --- payload handling -----------------------------------------------------


def transaction_is_paid(transaction: dict[str, Any]) -> bool:
    """True only when Paddle says the money actually arrived."""
    return str(transaction.get("status") or "") in PAID_STATUSES


def transaction_totals(transaction: dict[str, Any]) -> tuple[int | None, str | None]:
    """Amount in the minor unit and the currency, as we store them.

    ``grand_total`` is what the buyer was charged, tax included. Paddle is the
    merchant of record, so part of that is tax it remits rather than revenue.
    """
    details = transaction.get("details")
    totals = details.get("totals") if isinstance(details, dict) else None
    if not isinstance(totals, dict):
        totals = {}

    raw = totals.get("grand_total") or totals.get("total")
    currency = totals.get("currency_code") or transaction.get("currency_code")

    try:
        amount = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        amount = None

    return amount, (str(currency).lower() if currency else None)


def checkout_url(transaction: dict[str, Any]) -> str | None:
    """Paddle's own checkout link, when the account has one configured.

    Only present if a default payment link is set in the dashboard. The overlay
    flow does not need it; it is passed through for callers that redirect.
    """
    checkout = transaction.get("checkout")
    if isinstance(checkout, dict):
        url = checkout.get("url")
        if isinstance(url, str) and url:
            return url
    return None

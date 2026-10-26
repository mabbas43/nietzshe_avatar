"""Acceptance test for the payment gate.

    uv run python -m evals.test_gate

Runs the whole entry flow against a real database:

    unpaid -> taster call booked (capped)
           -> taster quota exhausted, refused
           -> Paddle transaction -> signed webhook -> lead marked paid
           -> full call booked, at the full cap
           -> transcript recorded -> pipeline -> proposal -> operator review

Paddle is mocked at the network boundary -- no live keys needed -- and the
pipeline runs on the offline stub. The gate logic, the Paddle signature
verification, and every database write are real. No call is held: booking is
what the gate governs, and the transcript is fed in the way a finished call
feeds it.
"""

from __future__ import annotations

import json
import time
import uuid

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

RULE = "=" * 74
_checks: list[tuple[str, bool, str]] = []


def check(name: str, passed: bool, detail: str = "") -> None:
    _checks.append((name, passed, detail))
    print(f"  {'PASS' if passed else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}")


# --- fakes ----------------------------------------------------------------

TRANSACTIONS: dict[str, dict] = {}


def fake_paddle_transport(settings):
    """Stands in for the Paddle Billing API.

    Only the two endpoints the app uses: create a transaction, read one back.
    Responses are wrapped in {"data": ...} exactly as Paddle wraps them, so the
    client's unwrapping is under test too.
    """

    def transport(request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if request.method == "POST" and path == "/transactions":
            body = json.loads(request.content)
            transaction_id = f"txn_{uuid.uuid4().hex[:16]}"
            record = {
                "id": transaction_id,
                "status": "ready",
                "customer_id": f"ctm_{uuid.uuid4().hex[:12]}",
                "currency_code": settings.interview_fee_currency.upper(),
                "custom_data": dict(body.get("custom_data") or {}),
                "items": body.get("items"),
                "details": {
                    "totals": {
                        "total": str(settings.interview_fee_cents),
                        "grand_total": str(settings.interview_fee_cents),
                        "currency_code": settings.interview_fee_currency.upper(),
                    }
                },
                "checkout": {"url": f"https://pay.example.com/?_ptxn={transaction_id}"},
            }
            TRANSACTIONS[transaction_id] = record
            return httpx.Response(200, json={"data": record})

        if request.method == "GET" and path.startswith("/transactions/"):
            transaction_id = path.rsplit("/", 1)[-1]
            record = TRANSACTIONS.get(transaction_id)
            if record is None:
                return httpx.Response(404, json={"error": {"code": "not_found"}})
            return httpx.Response(200, json={"data": record})

        return httpx.Response(404, json={"error": {"code": "unhandled", "path": path}})

    return transport


def install_fakes(monkey_settings) -> None:
    import app.integrations.paddle_client as paddle_mod
    import app.routers.checkout as checkout_router

    real_paddle = paddle_mod.PaddleClient

    class FakePaddleClient(real_paddle):
        def __init__(self, settings=None, **kwargs):
            super().__init__(
                settings,
                client=httpx.Client(
                    transport=httpx.MockTransport(fake_paddle_transport(monkey_settings)),
                    base_url="https://sandbox-api.paddle.com",
                ),
            )

    checkout_router.PaddleClient = FakePaddleClient


def paddle_signed_headers(payload: bytes, secret: str) -> dict[str, str]:
    """A genuine Paddle-Signature header, so verification really verifies."""
    from app.integrations.paddle_client import sign

    return {"paddle-signature": sign(payload, secret)}


def _count_leads(session_factory, Lead) -> int:
    from sqlalchemy import func
    session = session_factory()
    try:
        return int(session.scalar(select(func.count()).select_from(Lead)) or 0)
    finally:
        session.close()


# --- the flow -------------------------------------------------------------


def main() -> int:
    from app.config import get_settings
    from app.main import app
    from db.base import SessionLocal
    from db.models import Interview, Lead, Proposal

    settings = get_settings()

    # Secrets the test signs with. Set here rather than read from .env so the
    # run does not depend on how the developer's environment happens to be
    # configured -- the verification paths are what is under test.
    settings.paddle_webhook_secret = "test-paddle-notification-secret"
    settings.operator_token = "test-operator-token"

    # Paddle is faked at the network boundary, so the gate is testable whether
    # or not the developer has payments switched on. Without this, a .env with
    # PAYMENTS_ENABLED=false sends /checkout down the fee-waiver path and the
    # transaction id never reaches the fake, which is a crash rather than a
    # failed check.
    settings.payments_enabled = True

    install_fakes(settings)
    client = TestClient(app)
    email = f"tyre.kicker+{uuid.uuid4().hex[:8]}@example.com"

    print(f"{RULE}\n1. UNPAID -> TASTER\n{RULE}")
    response = client.post("/voice/session", json={"email": email})
    check("taster call booked", response.status_code == 200, f"HTTP {response.status_code}")
    taster = response.json()
    check("tier is taster", taster["tier"] == "taster", taster["tier"])
    check(
        "cap returned to client",
        taster["max_duration_seconds"] == settings.taster_max_seconds,
        f"{taster['max_duration_seconds']}s",
    )
    check(
        "ticket issued, not the API key",
        bool(taster.get("ticket")) and settings.openai_api_key not in json.dumps(taster),
        f"ws_path={taster.get('ws_path')}",
    )
    check(
        "the nine discovery stages are advertised",
        len(taster.get("stages", [])) == 9,
        f"{len(taster.get('stages', []))} stages",
    )

    db = SessionLocal()
    try:
        booked = db.scalar(
            select(Interview).where(Interview.conversation_id == taster["session_id"])
        )
        check(
            "cap stored server-side, where the clock reads it",
            bool(booked) and booked.max_duration_seconds == settings.taster_max_seconds,
            f"{booked.max_duration_seconds if booked else None}s",
        )
        check("channel recorded as voice", bool(booked) and booked.channel == "voice",
              booked.channel if booked else "?")
    finally:
        db.close()

    print(f"\n{RULE}\n2. TASTER CAP CANNOT BE RAISED FROM THE BROWSER\n{RULE}")
    response = client.post(
        "/voice/session",
        json={"email": email, "max_duration_seconds": 99999, "tier": "full"},
    )
    check(
        "unknown fields ignored, second taster refused",
        response.status_code == 402,
        f"HTTP {response.status_code} {response.json().get('detail', {}).get('code')}",
    )

    response = client.post("/voice/session", json={"email": email})
    body = response.json()
    check(
        "taster quota enforced",
        response.status_code == 402 and body["detail"]["code"] == "taster_exhausted",
        body.get("detail", {}).get("code", ""),
    )

    print(f"\n{RULE}\n3. FORGED ACCESS TOKEN\n{RULE}")
    response = client.post(
        "/voice/session", json={"access_token": "bogus.token"}
    )
    check("forged token rejected", response.status_code == 401, f"HTTP {response.status_code}")

    print(f"\n{RULE}\n4. CHECKOUT\n{RULE}")
    response = client.post("/checkout", json={"email": email})
    check("paddle transaction created", response.status_code == 200, f"HTTP {response.status_code}")
    checkout = response.json()
    transaction_id = checkout["transaction_id"]
    check("transaction id returned", str(transaction_id).startswith("txn_"), str(transaction_id))
    check(
        "lead id travels in custom_data",
        TRANSACTIONS[transaction_id]["custom_data"].get("lead_id") is not None,
        str(TRANSACTIONS[transaction_id]["custom_data"]),
    )
    check(
        "client token served to the browser",
        checkout["client_token"] == settings.paddle_client_token,
    )

    print(f"\n{RULE}\n5. PADDLE WEBHOOK\n{RULE}")
    TRANSACTIONS[transaction_id]["status"] = "completed"
    event = {
        "event_id": f"evt_{uuid.uuid4().hex[:12]}",
        "event_type": "transaction.completed",
        "data": TRANSACTIONS[transaction_id],
    }
    payload = json.dumps(event).encode()

    response = client.post("/paddle/webhook", content=payload,
                           headers={"paddle-signature": "ts=1;h1=deadbeef"})
    check("bad signature rejected", response.status_code == 400, f"HTTP {response.status_code}")

    from app.integrations.paddle_client import sign

    stale = {"paddle-signature": sign(payload, settings.paddle_webhook_secret,
                                      timestamp=int(time.time()) - 3600)}
    response = client.post("/paddle/webhook", content=payload, headers=stale)
    check("replayed signature rejected", response.status_code == 400, f"HTTP {response.status_code}")

    response = client.post(
        "/paddle/webhook", content=payload,
        headers=paddle_signed_headers(payload, settings.paddle_webhook_secret),
    )
    check(
        "signed webhook accepted",
        response.status_code == 200 and response.json()["status"] == "paid",
        response.json().get("status", ""),
    )

    db = SessionLocal()
    try:
        lead = db.scalar(select(Lead).where(Lead.email == email))
        check("lead marked paid in Postgres", bool(lead and lead.is_paid),
              f"is_paid={lead.is_paid if lead else None}")
        check("amount recorded", bool(lead and lead.amount_paid_cents),
              f"{lead.amount_paid_cents if lead else None} {lead.currency if lead else ''}")
    finally:
        db.close()

    response = client.post(
        "/paddle/webhook", content=payload,
        headers=paddle_signed_headers(payload, settings.paddle_webhook_secret),
    )
    check("redelivery is idempotent", response.status_code == 200, f"HTTP {response.status_code}")

    print(f"\n{RULE}\n6. CLAIM -> FULL CALL\n{RULE}")
    response = client.post("/session/claim", json={"transaction_id": transaction_id})
    claim = response.json()
    check("claim returns access token", bool(claim.get("access_token")), f"paid={claim.get('paid')}")

    response = client.post(
        "/voice/session", json={"access_token": claim["access_token"]}
    )
    check("full call booked", response.status_code == 200, f"HTTP {response.status_code}")
    full = response.json()
    check("tier is full", full["tier"] == "full", full["tier"])
    check(
        "full cap applied",
        full["max_duration_seconds"] == settings.full_max_seconds,
        f"{full['max_duration_seconds']}s",
    )
    check(
        "the realtime model is the one configured",
        full["model"] == settings.openai_realtime_model,
        full["model"],
    )

    print(f"\n{RULE}\n7. PERSISTENCE\n{RULE}")
    db = SessionLocal()
    try:
        lead = db.scalar(select(Lead).where(Lead.email == email))
        calls = db.scalars(
            select(Interview).where(Interview.lead_id == lead.id).order_by(Interview.created_at)
        ).all()
        tiers = [r.tier for r in calls]
        check("one taster + one full recorded", tiers == ["taster", "full"], str(tiers))
        check(
            "caps stored per call",
            [r.max_duration_seconds for r in calls]
            == [settings.taster_max_seconds, settings.full_max_seconds],
            str([r.max_duration_seconds for r in calls]),
        )
        check("no double charge", db.scalar(
            select(Lead).where(Lead.email == email)
        ).amount_paid_cents == settings.interview_fee_cents)
    finally:
        db.close()

    print(f"\n{RULE}\n8. ANONYMOUS REQUESTS CANNOT FARM FREE CALLS\n{RULE}")
    response = client.post("/voice/session", json={})
    body = response.json()
    check(
        "no email is refused",
        response.status_code == 400
        and body.get("detail", {}).get("code") == "email_required",
        f"HTTP {response.status_code} {body.get('detail', {}).get('code')}",
    )
    before = _count_leads(SessionLocal, Lead)
    for _ in range(3):
        client.post("/voice/session", json={})
    check(
        "refused requests create no leads",
        _count_leads(SessionLocal, Lead) == before,
        f"{before} -> {_count_leads(SessionLocal, Lead)}",
    )

    print(f"\n{RULE}\n9. A FINISHED CALL COMPLETES THE ROW WE BOOKED\n{RULE}")
    # The regression that mattered: a call booked through our own API used to be
    # rejected as a duplicate when its transcript arrived, so the pipeline never
    # ran for a real conversation.
    from graph.llm import StubLLM
    from graph.nodes import set_llm

    set_llm(StubLLM())  # keep the gate test offline and free

    from app.services.interviews import (
        DuplicateInterview,
        process_interview,
        record_interview,
    )

    conversation_id = full["session_id"]
    transcript_payload = {
        "channel": "voice",
        "model": settings.openai_realtime_model,
        "ended": "ended",
        "transcript": [
            {"role": "assistant", "content": "What are you trying to build?"},
            {"role": "user", "content":
                "We need an AI agent that reads inbound tickets from our Postgres "
                "database and drafts replies. It must handle 500 tickets per day "
                "and meet a 2 second latency target."},
            {"role": "assistant", "content": "What systems must it reach into?"},
            {"role": "user", "content":
                "Zendesk and our internal API. We want a Python backend with an "
                "LLM pipeline. We do not need a mobile app."},
        ],
    }

    db = SessionLocal()
    try:
        recorded = record_interview(
            db, conversation_id=conversation_id, payload=transcript_payload
        )
        recorded_id = recorded.id
        accepted = recorded.status == "received" and bool(recorded.transcript)
    finally:
        db.close()
    check(
        "our own booked row is filled in, not rejected as duplicate",
        accepted,
        f"status={recorded.status}",
    )
    process_interview(recorded_id)

    db = SessionLocal()
    try:
        interview = db.scalar(
            select(Interview).where(Interview.conversation_id == conversation_id)
        )
        check("transcript stored on the existing row", bool(interview and interview.transcript),
              f"{len(interview.transcript or '') if interview else 0} chars")
        check("row kept its lead", bool(interview and interview.lead_id),
              f"lead_id={interview.lead_id if interview else None}")
        check("interview reached a terminal status",
              bool(interview and interview.status in {"complete", "declined"}),
              interview.status if interview else "?")
        proposal = db.scalar(
            select(Proposal).where(Proposal.interview_id == interview.id)
        ) if interview else None
        check("pipeline produced a proposal", proposal is not None,
              f"decision={proposal.decision if proposal else None}")
        check("proposal awaits the operator",
              bool(proposal and proposal.operator_decision == "pending"),
              proposal.operator_decision if proposal else "?")
        proposal_id = str(proposal.id) if proposal else None
        interview_id = str(interview.id) if interview else None
    finally:
        db.close()

    db = SessionLocal()
    try:
        record_interview(
            db, conversation_id=conversation_id, payload=transcript_payload
        )
        duplicate_refused = False
    except DuplicateInterview:
        duplicate_refused = True
    finally:
        db.close()
    check("a second recording of the same call IS a duplicate", duplicate_refused)

    print(f"\n{RULE}\n10. OPERATOR REVIEW\n{RULE}")
    auth = {"Authorization": f"Bearer {settings.operator_token}"}

    response = client.get("/operator/proposals")
    check("operator routes need a token", response.status_code == 401,
          f"HTTP {response.status_code}")
    response = client.get("/operator/proposals", headers={"Authorization": "Bearer wrong"})
    check("wrong operator token rejected", response.status_code == 401,
          f"HTTP {response.status_code}")

    response = client.get("/operator/proposals", headers=auth)
    listing = response.json()
    check("proposal queue readable", response.status_code == 200 and listing["total"] >= 1,
          f"total={listing.get('total')}")

    response = client.get(f"/operator/proposals/{proposal_id}", headers=auth)
    detail = response.json()
    check("proposal detail carries the PRD and transcript",
          response.status_code == 200
          and bool(detail.get("transcript"))
          and (detail.get("prd") is not None or detail.get("decision") == "declined"),
          f"HTTP {response.status_code}")

    response = client.post(
        f"/operator/proposals/{proposal_id}/decision",
        headers=auth, json={"decision": "approved", "note": "Looks good."},
    )
    check("operator can approve",
          response.status_code == 200 and response.json()["operator_decision"] == "approved",
          response.json().get("operator_decision", ""))

    response = client.post(
        f"/operator/proposals/{proposal_id}/decision",
        headers=auth, json={"decision": "nonsense"},
    )
    check("invalid decision refused", response.status_code == 422,
          f"HTTP {response.status_code}")

    response = client.get("/operator/proposals?operator_decision=approved", headers=auth)
    # Scoped to the proposal this run created: the database keeps rows from
    # earlier runs, so a global count of 1 only ever held on a virgin database.
    listed = response.json().get("proposals", []) if response.status_code == 200 else []
    check("queue filters by operator decision",
          response.status_code == 200
          and any(p["proposal_id"] == proposal_id for p in listed)
          and all(p["operator_decision"] == "approved" for p in listed),
          f"{len(listed)} approved, ours included={any(p['proposal_id'] == proposal_id for p in listed)}")

    print(f"\n{RULE}\n11. REPROCESSING RECOVERS LOST WORK\n{RULE}")
    response = client.post(f"/operator/interviews/{interview_id}/reprocess", headers=auth)
    check("reprocess accepted", response.status_code == 202, f"HTTP {response.status_code}")

    db = SessionLocal()
    try:
        proposals = db.scalars(
            select(Proposal).where(Proposal.interview_id == uuid.UUID(interview_id))
        ).all()
        check("reprocess replaces rather than duplicates", len(proposals) == 1,
              f"{len(proposals)} proposal(s)")
    finally:
        db.close()

    from app.services.interviews import recover_and_process, reset_for_reprocess
    check("recovery sweep finds nothing to do", recover_and_process() == [],
          "no stalled interviews")

    # Strand the interview, then race two workers at it. The server runs
    # multiple uvicorn workers and every one of them boots wanting to recover
    # the same rows -- without the advisory lock that means the same transcript
    # processed twice and a collision on the unique proposals.interview_id.
    import threading

    db = SessionLocal()
    try:
        interview = db.get(Interview, uuid.UUID(interview_id))
        reset_for_reprocess(db, interview)
    finally:
        db.close()

    results: list[list] = []
    lock = threading.Lock()

    def worker():
        got = recover_and_process()
        with lock:
            results.append(got)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    winners = [r for r in results if r]
    check("exactly one worker runs the recovery", len(winners) == 1,
          f"{len(winners)} of {len(results)} did work")

    db = SessionLocal()
    try:
        proposals = db.scalars(
            select(Proposal).where(Proposal.interview_id == uuid.UUID(interview_id))
        ).all()
        check("concurrent recovery produces exactly one proposal",
              len(proposals) == 1, f"{len(proposals)} proposal(s)")
    finally:
        db.close()

    print(f"\n{RULE}\n12. RATE LIMITING\n{RULE}")
    from app.services import ratelimit

    # Fresh addresses each run: a reused one still carries its spent taster
    # quota from last time, and the gate's 402 arrives before the limiter is
    # ever consulted.
    run = uuid.uuid4().hex[:8]
    ratelimit.reset()
    settings.rate_limit_conversation_per_hour = 3
    codes = [
        client.post(
            "/voice/session", json={"email": f"rl+{run}-{i}@example.com"}
        ).status_code
        for i in range(5)
    ]
    check("limit kicks in after the allowance",
          codes[:3] == [200, 200, 200] and codes[3:] == [429, 429], str(codes))
    ratelimit.reset()
    settings.rate_limit_conversation_per_hour = 0
    response = client.post("/voice/session", json={"email": f"rl-off+{run}@example.com"})
    check("limit of 0 disables it", response.status_code == 200,
          f"HTTP {response.status_code}")

    print(f"\n{RULE}\n13. READINESS\n{RULE}")
    response = client.get("/health")
    check("liveness ok", response.status_code == 200 and response.json()["status"] == "ok")
    response = client.get("/ready")
    check("readiness reports the database",
          response.status_code == 200 and response.json()["checks"]["database"] == "ok",
          response.json().get("status", ""))

    failed = [c for c in _checks if not c[1]]
    print(f"\n{RULE}\nSUMMARY\n{RULE}")
    print(f"  {len(_checks) - len(failed)}/{len(_checks)} checks passed")
    for name, _, detail in failed:
        print(f"    FAIL {name} {detail}")
    print(RULE)
    print("All checks passed." if not failed else f"{len(failed)} check(s) failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

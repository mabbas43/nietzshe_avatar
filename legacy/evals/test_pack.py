"""Acceptance test for the client pack.

    uv run python -m evals.test_pack

Ten documents written from one interview, stored, regenerated, and served to
the operator. Runs against the offline stub model, so it needs no API key and
spends nothing -- what is under test is the pack machinery, not the prose.

Writes to whatever ``DATABASE_URL`` points at and does not clean up. Point it
at a scratch database.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

RULE = "=" * 74
_checks: list[tuple[str, bool, str]] = []


def check(name: str, passed: bool, detail: str = "") -> None:
    _checks.append((name, passed, detail))
    print(f"  {'PASS' if passed else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}")


TRANSCRIPT = """**Consultant:** Thanks for making the time. Tell me what's going on.

**Client:** I run the order desk at a wholesale distributor. Every morning three
of us re-key orders out of email and PDFs into our ERP.

**Consultant:** How many, and how long does one take?

**Client:** About four hundred a week, five minutes each, and one in twenty goes
wrong which means a credit note and an angry call.
"""

DISCOVERY = {
    "coverage": {
        "who": "stated", "problem": "stated", "workflow": "stated",
        "quantify": "estimated", "outcome": "inferred", "constraints": "",
        "priorities": "", "assumptions": "", "playback": "unconfirmed",
    },
    "findings": [
        {"stage": "who", "confidence": "stated",
         "finding": "Runs the order desk at a wholesale distributor."},
        {"stage": "quantify", "confidence": "estimated",
         "finding": "Four hundred orders a week, five minutes each, one in twenty wrong.",
         "quote": "About four hundred a week, five minutes each"},
        {"stage": "outcome", "confidence": "inferred",
         "finding": "Orders would land in the ERP without anyone re-keying them."},
    ],
    "playback": {"problem": "Manual re-keying of orders", "confirmed": False},
}


def main() -> int:
    from app.config import get_settings
    from app.main import app
    from app.services.packs import evidence_for, generate_for_interview, read_pack
    from db.base import SessionLocal
    from db.models import Artifact, Interview, Lead, Proposal
    from graph.llm import StubLLM
    from graph.pack import PACK, build_evidence, build_pack

    settings = get_settings()
    settings.operator_token = "test-operator-token"
    settings.pack_enabled = True
    # What is under test is the pack machinery, not the prose. Pinning the stub
    # keeps the run free, offline and deterministic even on a machine that has
    # a key configured -- and section 9 sweeps the whole database, which is not
    # something to do with a billable model behind it.
    settings.llm_provider = "stub"
    headers = {"Authorization": f"Bearer {settings.operator_token}"}

    # --- a finished interview to write from ---
    session = SessionLocal()
    lead = Lead(email=f"pack+{uuid.uuid4().hex[:8]}@example.com",
                name="Sam", company="Northwind Foods")
    session.add(lead)
    session.commit()

    interview = Interview(
        lead_id=lead.id,
        conversation_id=f"voice_{uuid.uuid4().hex}",
        channel="voice",
        tier="full",
        transcript=TRANSCRIPT,
        raw_payload={"discovery": DISCOVERY, "duration_seconds": 1840, "ended": "ended"},
        status="complete",
    )
    session.add(interview)
    session.commit()

    proposal = Proposal(
        interview_id=interview.id, prd="# Scoped PRD\n\nOrder capture automation.",
        fit_score=0.85, effort_low_days=24, effort_high_days=48,
        currency="USD", price_low=29000, price_high=88500, decision="proceed",
    )
    session.add(proposal)
    session.commit()
    interview_id = interview.id
    session.close()

    print(f"{RULE}\n1. THE EVIDENCE THE PACK IS WRITTEN FROM\n{RULE}")
    with SessionLocal() as db:
        evidence = evidence_for(db, db.get(Interview, interview_id))

    check("the transcript is in it", "re-key orders" in evidence)
    check("so is what the lead said, verbatim",
          "About four hundred a week" in evidence)
    check("stage coverage travels with it", '"quantify": "estimated"' in evidence)
    check("and how each finding was established",
          "(inferred):" in evidence and "(stated):" in evidence)
    check("an unconfirmed playback is flagged as such",
          "NOT confirmed" in evidence, "")
    check("the price band is included for document 8", "29000" in evidence)
    check("the lead is named", "Northwind Foods" in evidence)

    print(f"\n{RULE}\n2. WRITING THE PACK\n{RULE}")
    rows = generate_for_interview(interview_id)
    check("ten documents", len(rows) == 10, str(len(rows)))
    check("in the pack's order",
          [row.number for row in rows] == list(range(1, 11)))
    check("titles come from the spec, not the model",
          [row.title for row in rows] == [spec.title for spec in PACK])
    check("every document has a body", all((row.body or "").strip() for row in rows))
    check("every document has a summary", all((row.summary or "").strip() for row in rows))
    check("none errored", not any(row.error for row in rows),
          ", ".join(row.slug for row in rows if row.error))
    check("the model that wrote it is recorded", all(row.model for row in rows),
          rows[0].model if rows else "")

    print(f"\n{RULE}\n3. REGENERATING ONE DOCUMENT LEAVES THE OTHERS ALONE\n{RULE}")
    with SessionLocal() as db:
        before = {row.slug: row.id for row in read_pack(db, interview_id)}

    again = generate_for_interview(interview_id, only=["prd"])
    with SessionLocal() as db:
        after = {row.slug: row.id for row in read_pack(db, interview_id)}

    check("only the named document was rewritten", len(again) == 1, str(len(again)))
    check("its row is new", after["prd"] != before["prd"])
    check("the other nine are untouched",
          all(after[slug] == before[slug] for slug in before if slug != "prd"))
    check("still exactly ten rows", len(after) == 10, str(len(after)))

    print(f"\n{RULE}\n4. A FAILING MODEL COSTS ONE DOCUMENT, NOT THE PACK\n{RULE}")

    class Broken(StubLLM):
        @property
        def name(self) -> str:
            return "broken"

        def structured(self, **kwargs):
            if kwargs["prompt_name"].endswith("05_data"):
                raise RuntimeError("model refused")
            return super().structured(**kwargs)

    documents = build_pack(build_evidence(transcript=TRANSCRIPT), llm=Broken())
    failed = [doc for doc in documents if not doc.ok]
    check("nine still written", len(documents) - len(failed) == 9, f"{len(failed)} failed")
    check("the failure is on the document, not an exception",
          len(failed) == 1 and "model refused" in (failed[0].error or ""))
    check("the failed document still carries an explanation",
          "could not be generated" in failed[0].markdown)

    print(f"\n{RULE}\n5. THE OPERATOR CAN READ IT\n{RULE}")
    client = TestClient(app)

    response = client.get(f"/operator/interviews/{interview_id}/pack")
    check("unauthenticated is refused", response.status_code == 401,
          f"HTTP {response.status_code}")

    response = client.get(f"/operator/interviews/{interview_id}/pack", headers=headers)
    body = response.json()
    check("the pack reads back", response.status_code == 200 and len(body["documents"]) == 10,
          f"HTTP {response.status_code}")
    check("open questions are collected across documents",
          len(body["open_questions"]) >= 10, str(len(body["open_questions"])))

    response = client.get(f"/operator/interviews/{interview_id}/pack.html", headers=headers)
    page = response.text
    check("it renders as a page", response.status_code == 200 and page.startswith("<!doctype html>"))
    check("all ten documents are on it",
          all(spec.title in page for spec in PACK))
    check("the provenance legend is on it", 'class="chip stated"' in page)
    check("the lead is named on it", "Northwind Foods" in page)
    check("the price band is on it, marked as an estimate",
          "29,000" in page and "not an offer" in page)
    check("the page carries what the pack could not settle",
          "could not settle" in page)

    print(f"\n{RULE}\n6. REGENERATION THROUGH THE API\n{RULE}")
    response = client.post(
        f"/operator/interviews/{interview_id}/pack/regenerate",
        headers=headers, json={"slugs": ["nonsense"]},
    )
    check("an unknown document is refused", response.status_code == 400,
          f"HTTP {response.status_code}")

    response = client.post(
        f"/operator/interviews/{interview_id}/pack/regenerate",
        headers=headers, json={"slugs": ["evaluation"]},
    )
    check("a named document is queued", response.status_code == 202,
          f"HTTP {response.status_code}")

    response = client.post(
        f"/operator/interviews/{interview_id}/pack/regenerate", headers=headers, json={},
    )
    check("the whole pack is queued", response.status_code == 202
          and len(response.json()["documents"]) == 10)

    print(f"\n{RULE}\n7. A DECLINED LEAD GETS NO PACK\n{RULE}")
    from app.services.interviews import _write_pack

    with SessionLocal() as db:
        other = Interview(
            conversation_id=f"voice_{uuid.uuid4().hex}",
            channel="voice", transcript="**Client:** Can you redesign my logo?",
            status="declined",
        )
        db.add(other)
        db.commit()
        other_id = other.id

    _write_pack(other_id, proposal_decision="declined")
    with SessionLocal() as db:
        check("nothing was written", read_pack(db, other_id) == [])

    print(f"\n{RULE}\n8. A FAILED DOCUMENT IS TRIED AGAIN BEFORE IT IS STORED\n{RULE}")
    from app.services.packs import _retry_failures

    class FlakyOnce(StubLLM):
        """Fails document 5 the first time it is asked, then behaves."""

        def __init__(self) -> None:
            self.seen: set[str] = set()

        @property
        def name(self) -> str:
            return "flaky"

        def structured(self, **kwargs):
            name = kwargs["prompt_name"]
            if name.endswith("05_data") and name not in self.seen:
                self.seen.add(name)
                raise RuntimeError("rate limited")
            return super().structured(**kwargs)

    flaky = FlakyOnce()
    evidence = build_evidence(transcript=TRANSCRIPT)
    first = build_pack(evidence, llm=flaky)
    check("the first pass loses one document",
          sum(1 for d in first if not d.ok) == 1)

    # The retry has to go back to the same model, so it is injected the same way
    # build_pack takes one -- through settings-driven concurrency and get_llm.
    import graph.pack as graph_pack

    original_get_llm = graph_pack.get_llm
    graph_pack.get_llm = lambda: flaky
    try:
        repaired = _retry_failures(first, evidence, retries=1, settings=settings)
    finally:
        graph_pack.get_llm = original_get_llm

    check("the retry recovers it", all(d.ok for d in repaired),
          ", ".join(d.spec.slug for d in repaired if not d.ok))
    check("and nothing else was rewritten",
          [d.spec.slug for d in repaired] == [s.slug for s in PACK])

    print(f"\n{RULE}\n9. A PACK THAT NEVER LANDED IS FOUND AND WRITTEN\n{RULE}")
    from app.services.packs import find_packless, pack_state, recover_packs

    # An interview that proceeded, whose pack died before it was written.
    with SessionLocal() as db:
        lost = Interview(
            conversation_id=f"voice_{uuid.uuid4().hex}", channel="voice", tier="full",
            transcript=TRANSCRIPT, raw_payload={"discovery": DISCOVERY},
            status="complete",
        )
        db.add(lost)
        db.commit()
        db.add(Proposal(
            interview_id=lost.id, prd="# PRD", fit_score=0.8,
            effort_low_days=10, effort_high_days=20, currency="USD",
            price_low=15000, price_high=30000, decision="proceed",
        ))
        db.commit()
        lost_id = lost.id

    with SessionLocal() as db:
        packless = find_packless(db, limit=50)
        state = pack_state(db, lost_id)

    check("an interview with no pack is found", lost_id in packless)
    check("the complete pack from section 3 is not", interview_id not in packless)
    check("the declined interview is not (it is correctly without one)",
          other_id not in packless)
    check("all ten documents are reported missing", len(state.missing) == 10
          and not state.complete, str(len(state.missing)))

    repaired_ids = recover_packs(limit=50)
    check("recovery writes it", lost_id in repaired_ids)
    with SessionLocal() as db:
        check("all ten documents landed", len(read_pack(db, lost_id)) == 10)
        check("and it is no longer reported missing",
              lost_id not in find_packless(db, limit=50))

    # One broken document out of ten is the same failure, cheaper to repair.
    with SessionLocal() as db:
        row = read_pack(db, lost_id)[5]
        row.error = "model refused"
        db.commit()
        state = pack_state(db, lost_id)
        check("a single errored document reopens the interview",
              lost_id in find_packless(db, limit=50))
        check("and only that one is rewritten", state.missing == [row.slug],
              ", ".join(state.missing))

    recover_packs(limit=50)
    with SessionLocal() as db:
        rows = read_pack(db, lost_id)
        check("the repaired pack is whole again",
              len(rows) == 10 and not any(r.error for r in rows))

    print(f"\n{RULE}\n10. THE OPERATOR CAN SEE PACK STATE\n{RULE}")
    response = client.get("/operator/packs/missing", headers=headers)
    body = response.json()
    check("missing packs read back", response.status_code == 200
          and body["expected"] == 10, f"HTTP {response.status_code}")
    outstanding = {row["interview_id"] for row in body["interviews"]}
    check("the repaired interview is not outstanding", str(lost_id) not in outstanding,
          f"{len(outstanding)} still outstanding")

    response = client.get("/operator/proposals", headers=headers, params={"limit": 200})
    rows = {r["interview_id"]: r for r in response.json()["proposals"]}
    check("the queue carries the pack count",
          rows[str(lost_id)]["pack_documents"] == 10)
    check("and says whether it is complete", rows[str(lost_id)]["pack_complete"] is True)

    response = client.post("/operator/packs/recover", headers=headers)
    check("a recovery sweep can be asked for", response.status_code == 202,
          f"HTTP {response.status_code}")

    response = client.get("/operator/packs/missing")
    check("unauthenticated is refused", response.status_code == 401,
          f"HTTP {response.status_code}")

    failed_checks = [c for c in _checks if not c[1]]
    print(f"\n{RULE}\nSUMMARY\n{RULE}")
    print(f"  {len(_checks) - len(failed_checks)}/{len(_checks)} checks passed")
    for name, _, detail in failed_checks:
        print(f"    FAIL {name} {detail}")
    print(RULE)
    print("All checks passed." if not failed_checks else f"{len(failed_checks)} check(s) failed.")
    return 1 if failed_checks else 0


if __name__ == "__main__":
    raise SystemExit(main())

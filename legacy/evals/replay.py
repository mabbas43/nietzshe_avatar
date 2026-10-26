"""Drive the pipeline over a fixture transcript, without holding a call.

    uv run python -m evals.replay              # good fit  -> PRD + price range
    uv run python -m evals.replay bad_fit      # bad fit   -> referral, no PRD

A voice interview captures its own transcript in-process and hands it straight
to ``app.services.interviews``, so there is no webhook to post at and nothing to
sign: this builds the same payload the call would have stored and takes the same
path. Only Postgres has to be up -- the server does not.

    --scenario     which transcript (default good_fit); see evals/transcripts/
    --conversation override the conversation_id (a fresh one is used by default)
    --keep         reuse the conversation_id verbatim rather than making it unique
"""

from __future__ import annotations

import argparse
import re
import uuid

from evals.scenarios import load_scenarios

SPEAKER = re.compile(r"^\*\*([^:*]+):\*\*\s*(.*)$", re.M)


def to_turns(transcript: str) -> list[dict]:
    """Split speaker-labelled markdown back into the turns a call would store."""
    turns: list[dict] = []
    for match in SPEAKER.finditer(transcript):
        speaker, first = match.group(1).strip(), match.group(2)
        nxt = SPEAKER.search(transcript, match.end())
        tail = transcript[match.end() : nxt.start() if nxt else len(transcript)]
        body = " ".join((first + " " + tail).split())
        if not body:
            continue
        turns.append({
            "role": "assistant" if "consultant" in speaker.lower() else "user",
            "content": body,
        })
    return turns


def build_payload(transcript: str) -> dict:
    """The shape ``VoiceInterview._finalise`` writes to ``interviews.raw_payload``."""
    turns = to_turns(transcript)
    return {
        "transcript": turns,
        "channel": "voice",
        "model": "replay",
        "ended": "ended",
        "duration_seconds": 0,
        "discovery": {"coverage": {}, "findings": [], "playback": None},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.replay", description=__doc__)
    parser.add_argument("scenario", nargs="?", default="good_fit")
    parser.add_argument("--scenario", dest="scenario_flag", default=None)
    parser.add_argument("--conversation", default=None)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)

    name = args.scenario_flag or args.scenario
    # "decline" is what scripts/replay.sh has always been called with.
    if name == "decline":
        name = "bad_fit"

    scenarios = {s.name: s for s in load_scenarios()}
    if name not in scenarios:
        print(f"unknown scenario {name!r}; have: {', '.join(sorted(scenarios))}")
        return 2
    scenario = scenarios[name]

    conversation_id = args.conversation or f"voice_replay_{uuid.uuid4().hex[:12]}"
    if args.conversation and not args.keep:
        conversation_id = f"{args.conversation}_{uuid.uuid4().hex[:6]}"

    from app.services.interviews import process_interview, record_interview
    from db.base import SessionLocal

    payload = build_payload(scenario.transcript)
    print(f"replaying {scenario.label!r} as {conversation_id}")
    print(f"  {len(payload['transcript'])} turns")

    session = SessionLocal()
    try:
        interview = record_interview(
            session, conversation_id=conversation_id, payload=payload
        )
        interview_id = interview.id
        transcript_chars = len(interview.transcript or "")
    finally:
        session.close()

    if not transcript_chars:
        print("the payload produced no transcript")
        return 1

    print(f"  interview {interview_id} recorded ({transcript_chars} chars)")
    print("\nrunning the pipeline (this is real model calls; give it a minute)...")
    process_interview(interview_id)

    return _report(interview_id)


def _report(interview_id) -> int:
    from sqlalchemy import select

    from db.base import SessionLocal
    from db.models import Artifact, Interview, Proposal

    rule = "=" * 74
    session = SessionLocal()
    try:
        interview = session.get(Interview, interview_id)
        proposal = session.scalar(
            select(Proposal).where(Proposal.interview_id == interview_id)
        )
        artifacts = list(
            session.scalars(
                select(Artifact)
                .where(Artifact.interview_id == interview_id)
                .order_by(Artifact.number)
            ).all()
        )

        print(f"\n{rule}\nPOSTGRES\n{rule}")
        print(f"  interviews.id                    {interview.id}")
        print(f"  interviews.conversation_id       {interview.conversation_id}")
        print(f"  interviews.channel               {interview.channel}")
        print(f"  interviews.status                {interview.status}")
        print(f"  interviews.transcript            {len(interview.transcript or '')} chars")
        print(f"  interviews.processed_at          {interview.processed_at}")

        if interview.status == "failed":
            print(f"  interviews.error                 {interview.error}")
            return 1
        if proposal is None:
            print("\nno proposal row written")
            return 1

        print(f"\n  proposals.id                     {proposal.id}")
        print(f"  proposals.decision               {proposal.decision}")
        print(f"  proposals.fit_score              {proposal.fit_score}")
        print(f"  proposals.effort_days            "
              f"{proposal.effort_low_days}-{proposal.effort_high_days}")
        if proposal.price_low:
            print(f"  proposals.price                  {proposal.currency} "
                  f"{proposal.price_low:,}-{proposal.price_high:,}")
        print(f"  proposals.prd                    {len(proposal.prd or '')} chars")
        print(f"  proposals.alerted_at             {proposal.alerted_at}")

        print(f"\n{rule}\nCLIENT PACK\n{rule}")
        if not artifacts:
            expected = proposal.decision == "proceed"
            print("  no artifacts"
                  + (" -- EXPECTED ten" if expected else " (declined, so none is correct)"))
        for artifact in artifacts:
            state = artifact.error or f"{len(artifact.body or '')} chars"
            print(f"  {artifact.number:2d}. {artifact.slug:<28} {state}")

        print(f"\n{rule}\nALERT\n{rule}")
        print("  operator alerted (see the log for the payload)" if proposal.alerted_at
              else "  NOT alerted")

        ok = (
            proposal.alerted_at is not None
            and proposal.decision in {"proceed", "declined"}
            and (proposal.decision != "proceed" or len(artifacts) == 10)
        )
        print(f"\n{'PASS' if ok else 'FAIL'}: transcript -> pipeline -> Postgres "
              "-> alert -> pack")
        return 0 if ok else 1
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())

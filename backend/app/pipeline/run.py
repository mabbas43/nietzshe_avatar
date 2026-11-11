"""Post-call pipeline (SPEC section 13): extract -> PRD -> save lead -> email -> done.

Idempotent: a `done` conversation is skipped, a saved lead is reused rather than
regenerated, and `leads.email_sent_at` (backed by a Resend idempotency key) stops a
second lead email. On any failure the status becomes `failed` and Muhammad still
gets the raw transcript.

Run by hand: `uv run python -m app.pipeline.run --fixture evals/fixtures/01_hot_lead_clear.json`
"""

import argparse
import asyncio
import logging
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db.models import Channel, Conversation, ConversationStatus, Lead, Message, MessageRole
from app.llm.client import LLMClient, LLMError, ProviderResponse
from app.logging_setup import conversation_context, setup_logging
from app.pipeline.extractor import extract_requirements
from app.pipeline.notify import EmailSender, failure_email, lead_email, make_sender
from app.pipeline.prd import generate_prd
from app.schemas.requirements import LeadRequirements
from app.schemas.transcript import TranscriptMessage

logger = logging.getLogger(__name__)

# `processing` is re-runnable so a job lost to a restart can be picked up again (SPEC 17).
_RUNNABLE = (ConversationStatus.ENDED, ConversationStatus.PROCESSING, ConversationStatus.FAILED)


@dataclass(frozen=True)
class PipelineResult:
    status: ConversationStatus
    ran: bool  # False when there was nothing to do (already done, or not ended yet)
    seconds: float
    error: str | None = None


async def _claim(session: AsyncSession, conversation_id: uuid.UUID) -> ConversationStatus | None:
    """Move a runnable conversation to `processing`. Returns the current status if it isn't."""
    claimed = await session.scalar(
        update(Conversation)
        .where(Conversation.id == conversation_id, Conversation.status.in_(_RUNNABLE))
        .values(status=ConversationStatus.PROCESSING)
        .returning(Conversation.id)
    )
    await session.commit()
    if claimed is not None:
        return None
    current = await session.scalar(
        select(Conversation.status).where(Conversation.id == conversation_id)
    )
    if current is None:
        raise LookupError(f"conversation {conversation_id} not found")
    return current


async def _load_transcript(
    session: AsyncSession, conversation_id: uuid.UUID
) -> list[TranscriptMessage]:
    rows = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return [TranscriptMessage(role=m.role.value, content=m.content) for m in rows]


async def _set_status(
    session: AsyncSession, conversation_id: uuid.UUID, status: ConversationStatus
) -> None:
    await session.execute(
        update(Conversation).where(Conversation.id == conversation_id).values(status=status)
    )
    await session.commit()


async def run_pipeline(
    conversation_id: uuid.UUID,
    *,
    sessions: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    sender: EmailSender,
) -> PipelineResult:
    with conversation_context(conversation_id):
        return await _run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=sender)


async def _run_pipeline(
    conversation_id: uuid.UUID,
    *,
    sessions: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    sender: EmailSender,
) -> PipelineResult:
    started = time.monotonic()
    # The doc-model calls get their own budget: the visitor's chat budget is spent by now, and
    # a long conversation must still get its PRD.
    budget = llm.new_budget()
    async with sessions() as session:
        current = await _claim(session, conversation_id)
        if current is not None:
            logger.info("pipeline skipped: conversation %s is %s", conversation_id, current)
            return PipelineResult(current, ran=False, seconds=time.monotonic() - started)

        messages = await _load_transcript(session, conversation_id)
        try:
            lead_row = await session.scalar(
                select(Lead).where(Lead.conversation_id == conversation_id)
            )
            if lead_row is None:
                requirements = await extract_requirements(messages, llm, budget=budget)
                prd = await generate_prd(requirements, llm, budget=budget)
                await session.execute(
                    insert(Lead)
                    .values(
                        conversation_id=conversation_id,
                        requirements=requirements.model_dump(mode="json"),
                        prd_markdown=prd,
                    )
                    .on_conflict_do_nothing(index_elements=[Lead.conversation_id])
                )
                await session.commit()
                lead_row = await session.scalar(
                    select(Lead).where(Lead.conversation_id == conversation_id)
                )
                if lead_row is None:
                    raise RuntimeError("lead row missing right after insert")

            if lead_row.email_sent_at is None:
                requirements = LeadRequirements.model_validate(lead_row.requirements)
                await sender.send(
                    lead_email(conversation_id, requirements, lead_row.prd_markdown, messages)
                )
                lead_row.email_sent_at = datetime.now(UTC)
                await session.commit()

            await _set_status(session, conversation_id, ConversationStatus.DONE)
        except Exception as exc:  # any failure: mark failed, still send the transcript
            logger.exception("pipeline failed for conversation %s", conversation_id)
            await session.rollback()
            await _set_status(session, conversation_id, ConversationStatus.FAILED)
            try:
                await sender.send(failure_email(conversation_id, repr(exc), messages))
            except Exception:
                logger.exception("failure email also failed for %s", conversation_id)
            return PipelineResult(
                ConversationStatus.FAILED,
                ran=True,
                seconds=time.monotonic() - started,
                error=repr(exc),
            )

    seconds = time.monotonic() - started
    logger.info(
        "pipeline done in %.1fs tokens=%d cost_usd=%s",
        seconds,
        budget.used,
        f"{budget.cost_usd:.6f}" if budget.cost_known else "unknown",
    )
    return PipelineResult(ConversationStatus.DONE, ran=True, seconds=seconds)


async def run_pipeline_if_ended(
    conversation_id: uuid.UUID,
    *,
    sessions: async_sessionmaker[AsyncSession],
    llm: LLMClient,
    sender: EmailSender,
) -> None:
    """Background-task entry point: run the pipeline only if the conversation just ended."""
    try:
        async with sessions() as session:
            status = await session.scalar(
                select(Conversation.status).where(Conversation.id == conversation_id)
            )
        if status is ConversationStatus.ENDED:
            await run_pipeline(conversation_id, sessions=sessions, llm=llm, sender=sender)
    except Exception:  # a background task has nobody to raise to
        logger.exception("background pipeline crashed for %s", conversation_id)


# --- CLI ----------------------------------------------------------------------------


class _OutageProvider:
    """Every call fails, to exercise the failure path end to end."""

    async def complete(self, **_: Any) -> ProviderResponse:
        raise LLMError("simulated LLM outage")


async def _insert_fixture(sessions: async_sessionmaker[AsyncSession], path: Path) -> uuid.UUID:
    from evals.scorers import Fixture  # evals are dev tooling; only the CLI needs them

    fixture = Fixture.model_validate_json(await asyncio.to_thread(path.read_text))
    async with sessions() as session:
        conversation = Conversation(
            channel=Channel.TEXT, status=ConversationStatus.ENDED, ended_at=datetime.now(UTC)
        )
        session.add(conversation)
        await session.flush()
        for i, m in enumerate(fixture.transcript):
            session.add(
                Message(
                    conversation_id=conversation.id,
                    role=MessageRole(m.role),
                    content=m.content,
                    # Distinct timestamps keep the transcript order.
                    created_at=datetime.fromtimestamp(time.time() + i * 0.001, UTC),
                )
            )
        await session.commit()
        return conversation.id


async def _main(argv: list[str]) -> int:
    from app.db.session import SessionLocal

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--fixture", type=Path, help="insert this eval fixture as an ended conversation"
    )
    target.add_argument("--conversation-id", type=uuid.UUID, help="re-run an existing conversation")
    parser.add_argument(
        "--simulate-llm-outage", action="store_true", help="make every LLM call fail"
    )
    args = parser.parse_args(argv)
    setup_logging(json_output=False)

    settings = get_settings()
    providers: dict[str, Any] | None = None
    if args.simulate_llm_outage:
        providers = {"openai": _OutageProvider(), "deepseek": _OutageProvider()}
    llm = LLMClient(settings, providers=providers)
    sender = make_sender(settings)

    conversation_id = args.conversation_id or await _insert_fixture(SessionLocal, args.fixture)
    print(f"conversation {conversation_id}")
    result = await run_pipeline(conversation_id, sessions=SessionLocal, llm=llm, sender=sender)
    print(
        f"status={result.status.value} ran={result.ran} seconds={result.seconds:.1f}"
        + (f" error={result.error}" if result.error else "")
    )
    return 0 if result.status is ConversationStatus.DONE else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))

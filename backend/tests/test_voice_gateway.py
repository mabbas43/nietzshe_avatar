import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable, MutableMapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent import prompts
from app.agent.service import start_conversation
from app.config import Settings
from app.db.models import Channel, Conversation, ConversationStatus, Message, MessageRole
from app.llm.client import LLMClient
from app.voice.gateway import VoiceSession
from app.voice.stt import STTEvent
from tests.fakes import FakeProvider, FakeSender, sample_prd

Sessions = async_sessionmaker[AsyncSession]

CHUNK = b"\x00\x00" * 1600  # 0.1s of 16 kHz PCM16
EXTRACTION = json.dumps({"name": "Sarah", "problem_summary": "Invoices.", "lead_quality": "warm"})


class FakeSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[MutableMapping[str, Any]] = asyncio.Queue()
        self.sent: list[tuple[str, Any]] = []
        self.closed = False

    async def receive(self) -> MutableMapping[str, Any]:
        return await self.incoming.get()

    async def send_text(self, data: str) -> None:
        self.sent.append(("json", json.loads(data)))

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(("audio", len(data)))

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = True
        await self.incoming.put({"type": "websocket.disconnect"})

    def json_events(self) -> list[dict[str, Any]]:
        return [payload for kind, payload in self.sent if kind == "json"]


class FakeSTTStream:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self.frames = 0

    async def send(self, pcm: bytes) -> None:
        self.frames += 1

    async def events(self) -> AsyncIterator[STTEvent]:
        while (event := await self.queue.get()) is not None:
            yield event

    async def close(self) -> None:
        await self.queue.put(None)


class FakeSTT:
    def __init__(self) -> None:
        self.stream = FakeSTTStream()

    async def open(self) -> FakeSTTStream:
        return self.stream


class FakeTTS:
    """`chunks` 0.1s chunks per sentence, with a small delay so audio is 'in flight'."""

    def __init__(self, chunks: int = 2, delay: float = 0.01) -> None:
        self.chunks = chunks
        self.delay = delay
        self.texts: list[str] = []

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        self.texts.append(text)
        for _ in range(self.chunks):
            await asyncio.sleep(self.delay)
            yield CHUNK


async def wait_until(predicate: Callable[[], bool], within: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + within
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


class Call:
    def __init__(self, sessions: Sessions, tts: FakeTTS, *responses: str, **kw: Any) -> None:
        self.sessions = sessions
        self.socket = FakeSocket()
        self.stt = FakeSTT()
        self.tts = tts
        self.provider = FakeProvider(*responses)
        self.sender = FakeSender()
        settings = Settings(
            llm_chat_model="deepseek:deepseek-chat", llm_doc_model="deepseek:deepseek-chat"
        )
        self.llm = LLMClient(settings, providers={"deepseek": self.provider})
        self.kw = kw
        self.session: VoiceSession | None = None
        self.task: asyncio.Task[None] | None = None
        self.conversation_id: uuid.UUID | None = None

    async def start(self) -> VoiceSession:
        self.conversation_id = await start_conversation(self.sessions, Channel.VOICE)
        self.session = VoiceSession(
            self.socket,
            self.conversation_id,
            self.sessions,
            self.llm,
            self.sender,
            self.stt,
            self.tts,
            **self.kw,
        )
        self.task = asyncio.create_task(self.session.run())
        await wait_until(lambda: self.tts.texts == [prompts.GREETING])
        return self.session

    async def say(self, event: STTEvent) -> None:
        await self.stt.stream.queue.put(event)

    async def messages(self) -> list[tuple[MessageRole, str]]:
        async with self.sessions() as session:
            rows = await session.scalars(
                select(Message)
                .where(Message.conversation_id == self.conversation_id)
                .order_by(Message.created_at)
            )
            return [(m.role, m.content) for m in rows]

    async def status(self) -> ConversationStatus | None:
        async with self.sessions() as session:
            return await session.scalar(
                select(Conversation.status).where(Conversation.id == self.conversation_id)
            )

    async def stop(self) -> None:
        if self.task is not None and not self.task.done():
            await self.socket.incoming.put({"type": "websocket.disconnect"})
            await asyncio.wait_for(self.task, 5)


async def test_greeting_is_spoken_with_its_transcript(sessions: Sessions) -> None:
    call = Call(sessions, FakeTTS())
    await call.start()
    await wait_until(lambda: ("audio", len(CHUNK)) in call.socket.sent)
    assert call.socket.json_events()[0] == {
        "type": "transcript",
        "role": "assistant",
        "text": prompts.GREETING,
        "final": True,
    }
    await call.stop()


async def test_utterance_runs_a_turn_and_speaks_each_sentence(sessions: Sessions) -> None:
    call = Call(
        sessions,
        FakeTTS(chunks=1),
        json.dumps({"name": "Sarah"}),
        "Hi Sarah. What would you like to build?",
    )
    session = await call.start()
    await call.say(STTEvent("partial", "I'm"))
    await call.say(STTEvent("final", "I'm Sarah"))
    await wait_until(lambda: len(call.tts.texts) == 3)
    await wait_until(lambda: not session.busy())

    assert call.tts.texts[1:] == ["Hi Sarah.", "What would you like to build?"]
    events = call.socket.json_events()
    assert {"type": "transcript", "role": "user", "text": "I'm", "final": False} in events
    assert {"type": "transcript", "role": "user", "text": "I'm Sarah", "final": True} in events
    assert len(session.latencies_ms) == 1
    assert await call.messages() == [
        (MessageRole.ASSISTANT, prompts.GREETING),
        (MessageRole.USER, "I'm Sarah"),
        (MessageRole.ASSISTANT, "Hi Sarah. What would you like to build?"),
    ]
    await call.stop()


async def test_barge_in_stops_audio_and_keeps_only_spoken_text(sessions: Sessions) -> None:
    # Each sentence is 1s of audio, so the second can't have started when the visitor cuts in.
    call = Call(
        sessions,
        FakeTTS(chunks=10, delay=0.005),
        json.dumps({}),
        "First sentence here. Second sentence that never plays. Third one.",
    )
    session = await call.start()
    await wait_until(lambda: not session.busy())
    await call.say(STTEvent("final", "Tell me more"))
    await wait_until(lambda: "First sentence here." in call.tts.texts)
    await wait_until(lambda: session.assistant_audible())
    generation = session.generation

    await call.say(STTEvent("partial", "wait"))
    await wait_until(lambda: {"type": "interrupt"} in call.socket.json_events())
    assert session.generation == generation + 1
    sent_at_interrupt = len(call.socket.sent)
    await asyncio.sleep(0.1)
    audio_after = [s for s in call.socket.sent[sent_at_interrupt:] if s[0] == "audio"]
    assert audio_after == []
    assert not session.assistant_audible()

    await wait_until(lambda: session._settle is not None and session._settle.done())
    messages = await call.messages()
    assert messages[-1] == (MessageRole.ASSISTANT, "First sentence here.")
    await call.stop()


async def test_new_utterance_while_thinking_replaces_the_pending_reply(sessions: Sessions) -> None:
    call = Call(
        sessions,
        FakeTTS(chunks=1),
        json.dumps({}),
        "Reply to the first.",
        json.dumps({}),
        "Reply to the second.",
    )
    session = await call.start()
    await wait_until(lambda: not session.busy())
    await call.say(STTEvent("final", "first"))
    await call.say(STTEvent("final", "second"))
    await wait_until(lambda: "Reply to the second." in call.tts.texts)
    await wait_until(lambda: not session.busy())
    await wait_until(lambda: session._settle is None or session._settle.done())
    contents = [c for _, c in await call.messages()]
    assert contents[-2:] == ["second", "Reply to the second."]
    assert "first" in contents
    await call.stop()


async def test_visitor_ending_the_call_runs_the_pipeline(sessions: Sessions) -> None:
    extraction = json.dumps(
        {"name": "Sarah", "problem_summary": "Invoices.", "lead_quality": "warm"}
    )
    call = Call(
        sessions,
        FakeTTS(chunks=1),
        json.dumps({"name": "Sarah"}),
        "Hi Sarah.",
        extraction,
        sample_prd(),
    )
    session = await call.start()
    await call.say(STTEvent("final", "I'm Sarah"))
    await wait_until(lambda: "Hi Sarah." in call.tts.texts)
    await wait_until(lambda: not session.busy())
    await call.socket.incoming.put({"type": "websocket.receive", "text": '{"type": "end"}'})

    await wait_until(lambda: {"type": "ended"} in call.socket.json_events())
    await wait_until(lambda: len(call.sender.sent) == 1)
    assert call.socket.closed
    assert await call.status() is ConversationStatus.DONE
    await call.stop()


async def test_agent_ending_the_call_closes_after_playback(sessions: Sessions) -> None:
    extraction = json.dumps(
        {"name": "Sarah", "problem_summary": "Invoices.", "lead_quality": "warm"}
    )
    call = Call(
        sessions,
        FakeTTS(chunks=2),
        json.dumps({"confirmed_summary": True}),
        "Great, Muhammad will email you within 24 hours.",
        extraction,
        sample_prd(),
    )
    session = await call.start()
    assert call.conversation_id is not None
    async with sessions() as db:
        conversation = await db.get(Conversation, call.conversation_id)
        assert conversation is not None
        conversation.agent_state = {
            "collected": {"name": "Sarah"},
            "missing": [],
            "summary_given": True,
        }
        await db.commit()

    await call.say(STTEvent("final", "Yes that's right"))
    await wait_until(lambda: {"type": "ended"} in call.socket.json_events())
    assert session.ended
    await wait_until(lambda: len(call.sender.sent) == 1)
    assert await call.status() is ConversationStatus.DONE
    await call.stop()


async def test_time_limit_ends_the_call(sessions: Sessions) -> None:
    call = Call(sessions, FakeTTS(chunks=1), max_seconds=0.3)
    await call.start()
    await wait_until(lambda: {"type": "ended"} in call.socket.json_events())
    assert prompts.VOICE_TIME_LIMIT in call.tts.texts
    # Nobody spoke, so there's nothing to process.
    assert await call.status() is ConversationStatus.DONE
    assert call.sender.sent == []
    await call.stop()


async def test_audio_frames_reach_stt_and_vad_triggers_barge_in(sessions: Sessions) -> None:
    import math
    import struct

    loud = struct.pack("<320h", *(int(8000 * math.sin(i / 5)) for i in range(320)))
    call = Call(sessions, FakeTTS(chunks=30, delay=0.001))
    session = await call.start()
    await wait_until(lambda: session.assistant_audible())
    for _ in range(12):  # 240ms of speech
        await call.socket.incoming.put({"type": "websocket.receive", "bytes": loud})
    await wait_until(lambda: {"type": "interrupt"} in call.socket.json_events())
    assert call.stt.stream.frames >= 10
    await call.stop()

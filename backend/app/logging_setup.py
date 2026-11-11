"""Structured logging. JSON lines in prod (one object per record, easy to search in Render's
log viewer); readable lines in dev. Every record carries the current conversation_id, set via
`conversation_context` wherever work for a conversation happens."""

import contextlib
import json
import logging
import sys
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

conversation_id_var: ContextVar[str | None] = ContextVar("conversation_id", default=None)


@contextlib.contextmanager
def conversation_context(conversation_id: object) -> Iterator[None]:
    token = conversation_id_var.set(str(conversation_id))
    try:
        yield
    finally:
        conversation_id_var.reset(token)


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.conversation_id = conversation_id_var.get()
        return True


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        conversation_id = getattr(record, "conversation_id", None)
        if conversation_id:
            payload["conversation_id"] = conversation_id
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class DevFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        conversation_id = getattr(record, "conversation_id", None)
        return f"{line} [conv={conversation_id[:8]}]" if conversation_id else line


def setup_logging(json_output: bool, level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(ContextFilter())
    handler.setFormatter(
        JSONFormatter() if json_output else DevFormatter("%(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    # Per-request HTTP client noise; our own llm/pipeline lines carry what matters.
    for noisy in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

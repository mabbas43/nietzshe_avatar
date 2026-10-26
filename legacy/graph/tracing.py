"""Langfuse tracing for the pipeline.

Langfuse 4.x is OpenTelemetry-based: observations nest automatically inside
whatever span is current, so wrapping the graph run in :func:`trace_run` and each
node in :func:`observe_node` gives one trace per lead with a span per node.

Tracing is optional. With no Langfuse keys configured, every helper here is a
no-op and the pipeline runs unchanged.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Iterator

from app.config import get_settings

logger = logging.getLogger(__name__)


@lru_cache
def get_client():
    """Return a configured Langfuse client, or None if tracing is off."""
    settings = get_settings()
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return None

    try:
        from langfuse import Langfuse
    except ImportError:  # pragma: no cover - langfuse is a hard dependency
        logger.warning("langfuse not installed; tracing disabled")
        return None

    try:
        return Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
            environment=settings.environment,
        )
    except Exception as exc:  # never let telemetry break the pipeline
        logger.warning("langfuse init failed, tracing disabled: %s", exc)
        return None


@contextmanager
def observe(
    name: str,
    *,
    as_type: str = "span",
    input: Any = None,
    metadata: dict[str, Any] | None = None,
) -> Iterator[Any]:
    """Open a Langfuse observation, or yield None when tracing is off.

    The yielded object accepts ``.update(output=...)``; callers should guard on
    it being None.
    """
    client = get_client()
    if client is None:
        yield None
        return

    try:
        with client.start_as_current_observation(
            name=name,
            as_type=as_type,  # type: ignore[arg-type]
            input=input,
            metadata=metadata,
        ) as span:
            yield span
    except Exception as exc:  # pragma: no cover
        logger.warning("langfuse span %r failed, continuing untraced: %s", name, exc)
        yield None


@contextmanager
def trace_run(name: str, *, input: Any = None, metadata: dict | None = None) -> Iterator[Any]:
    """Root observation for one pipeline run. Flushes on exit."""
    with observe(name, as_type="chain", input=input, metadata=metadata) as span:
        try:
            yield span
        finally:
            client = get_client()
            if client is not None:
                try:
                    client.flush()
                except Exception:  # pragma: no cover
                    logger.debug("langfuse flush failed", exc_info=True)


def record_output(span: Any, output: Any) -> None:
    """Attach an output payload to a span, if tracing is on."""
    if span is None:
        return
    try:
        span.update(output=output)
    except Exception:  # pragma: no cover
        logger.debug("langfuse span update failed", exc_info=True)

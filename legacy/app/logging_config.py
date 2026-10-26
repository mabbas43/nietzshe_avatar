"""Logging setup.

Uvicorn only configures its own loggers, so without this the application's own
INFO lines -- including the operator alert -- never reach the console. That
makes the webhook->pipeline->alert path impossible to watch, which is the whole
point of running it locally.
"""

from __future__ import annotations

import logging
import sys

# Our packages. Third-party loggers keep their own levels.
APP_LOGGERS = ("app", "graph", "db", "evals")


def configure_logging(level: str = "INFO") -> None:
    resolved = getattr(logging, level.upper(), logging.INFO)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            "%(levelname)-8s %(name)-28s %(message)s",
        )
    )

    for name in APP_LOGGERS:
        logger = logging.getLogger(name)
        logger.setLevel(resolved)
        logger.propagate = False
        # Idempotent: uvicorn --reload re-imports this module.
        if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
            logger.addHandler(handler)

    # Langfuse's exporter is chatty when the host is unreachable.
    logging.getLogger("langfuse").setLevel(logging.ERROR)
    logging.getLogger("opentelemetry").setLevel(logging.ERROR)

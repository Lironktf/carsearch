"""Structured logging via structlog. Console-friendly by default, JSON with CARSEARCH_LOG_JSON=1.

Also writes JSON lines to logs/carsearch.log so crawls are auditable after the fact.
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

import structlog

_configured = False


def setup_logging(level: str = "INFO", json_console: bool = False, log_dir: Path | None = None, quiet_console: bool = False) -> None:
    global _configured
    if _configured:
        return
    _configured = True

    handlers: list[logging.Handler] = []
    if not quiet_console:
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(level)
        handlers.append(console)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_dir / "carsearch.log", maxBytes=20_000_000, backupCount=5)
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(
            structlog.stdlib.ProcessorFormatter(processor=structlog.processors.JSONRenderer(), foreign_pre_chain=[structlog.processors.TimeStamper(fmt="iso")])
        )
        handlers.append(fh)

    console_renderer = structlog.processors.JSONRenderer() if json_console else structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())
    for h in handlers:
        if h.formatter is None:
            h.setFormatter(structlog.stdlib.ProcessorFormatter(processor=console_renderer, foreign_pre_chain=[structlog.processors.TimeStamper(fmt="iso")]))

    root = logging.getLogger()
    root.handlers = handlers
    root.setLevel(logging.DEBUG)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)

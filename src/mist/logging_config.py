"""File-based logging setup so TUI screens are never corrupted by stderr output."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

from platformdirs import user_log_dir

APP_NAME = "mist"
LOG_DIR_ENV = "MIST_LOG_DIR"
DEFAULT_LOG_FILENAME = "mist.log"


def get_log_dir() -> Path:
    """Resolve the directory for log files (overridable via MIST_LOG_DIR)."""
    override = os.environ.get(LOG_DIR_ENV)
    if override:
        return Path(override)
    return Path(user_log_dir(APP_NAME))


def configure_logging(
    *,
    level: int = logging.INFO,
    log_dir: Path | None = None,
    filename: str = DEFAULT_LOG_FILENAME,
) -> Path:
    """Configure the 'mist' package logger with a rotating file handler.

    Returns the resolved log file path.
    """
    target_dir = log_dir if log_dir is not None else get_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = target_dir / filename

    logger = logging.getLogger("mist")
    logger.setLevel(level)
    logger.propagate = False

    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logger.addHandler(handler)

    # Route brominecore ("Bromine") logs to the same file handler so TUI output stays clean.
    bromine_logger = logging.getLogger("Bromine")
    bromine_logger.setLevel(level)
    bromine_logger.propagate = False
    for existing in list(bromine_logger.handlers):
        bromine_logger.removeHandler(existing)
    bromine_logger.addHandler(handler)

    return log_path

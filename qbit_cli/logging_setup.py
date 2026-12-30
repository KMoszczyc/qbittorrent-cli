"""Rotating file and optional stderr logging setup for qbit CLI."""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys

from qbit_cli.config import default_qbit_log_path

LOGGER_NAME = "qbit_cli"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 3
LOG_FORMAT = "%(asctime)s %(levelname)-5s [%(name)s] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def resolve_log_path(log_path: str | None = None) -> str:
    """Resolve the diagnostic log file path from flag, env var, or default."""
    return log_path or os.environ.get("QBIT_LOG_PATH") or default_qbit_log_path()


def configure_logging(
    log_path: str | None = None, *, verbose: bool = False
) -> logging.Logger:
    """Configure the qbit_cli logger with rotating file output and optional stderr."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
    target = resolve_log_path(log_path)

    try:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        file_handler: logging.Handler = logging.handlers.RotatingFileHandler(
            target,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        logger.addHandler(logging.NullHandler())

    if verbose:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setLevel(logging.DEBUG)
        stderr_handler.setFormatter(formatter)
        logger.addHandler(stderr_handler)

    return logger

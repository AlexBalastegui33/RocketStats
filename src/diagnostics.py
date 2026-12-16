"""Lightweight rotating diagnostic logger for RocketStats."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src.config import default_app_data_dir

LOGGER_NAME = "rocketstats"
_CONFIGURED_LOG_PATH: Path | None = None


def default_log_file_path(base_dir: Path | None = None) -> Path:
    """Return the path to the rotating diagnostic log file."""
    root = base_dir if base_dir is not None else default_app_data_dir()
    return root / "logs" / "rocketstats.log"


def get_logger() -> logging.Logger:
    """Return the shared RocketStats logger."""
    return logging.getLogger(LOGGER_NAME)


def get_active_log_path() -> Path:
    """Return the currently configured log file path."""
    if _CONFIGURED_LOG_PATH is not None:
        return _CONFIGURED_LOG_PATH
    return default_log_file_path()


def setup_diagnostics(
    log_path: Path | None = None,
    *,
    console_echo: bool = False,
) -> Path:
    """Configure rotating file logging (2 MB x 3 backups) for diagnosing real RL sessions."""
    global _CONFIGURED_LOG_PATH

    target = log_path if log_path is not None else default_log_file_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    _CONFIGURED_LOG_PATH = target

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Avoid duplicating handlers if called more than once.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        target,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if console_echo:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

    logger.info("=== RocketStats diagnóstico iniciado (log=%s) ===", target)
    return target

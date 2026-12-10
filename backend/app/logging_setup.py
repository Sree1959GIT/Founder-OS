"""loguru configuration: one human-readable stderr sink, level from the `LOG_LEVEL` setting, and a UTF-8 log file.

F122 (founder, 7 Dec): a recovery ("Sorry, I lost my thread…") was heard but the backend log showed no error. On a
Windows console the error's text (its "…", "₹" or a name) could not be encoded, so the record was lost in the sink.
Now stderr never fails on a character (it is replaced), and every record also goes to `data/logs/backend.log` in
UTF-8, with the full traceback of every error.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

from loguru import logger

FORMAT = "<green>{time:HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | {name}:{line} - {message}"
FILE_FORMAT = "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{line} - {message}"


def _safe_stderr() -> None:
    """A console that cannot encode a character replaces it instead of dropping the whole record (Windows cp1252)."""
    reconfigure = getattr(sys.stderr, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(Exception):
            reconfigure(errors="backslashreplace")


def configure_logging(level: str = "INFO", log_file: Path | None = None) -> None:
    logger.remove()
    _safe_stderr()
    logger.add(sys.stderr, level=level.upper(), format=FORMAT, backtrace=True, diagnose=False)
    if log_file is not None:
        with contextlib.suppress(OSError):
            log_file.parent.mkdir(parents=True, exist_ok=True)
            logger.add(
                log_file,
                level=level.upper(),
                format=FILE_FORMAT,
                encoding="utf-8",
                rotation="10 MB",
                retention=5,
                backtrace=True,
                diagnose=False,
                enqueue=False,
            )

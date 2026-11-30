"""
log_decorator — Plug-and-play thread-safe function-call logger.

Drop this package into any project and use:

    from components.database.log_decorator import log_function_call

    @log_function_call
    def my_function(a, b, c=3):
        ...

Optionally configure with setup_logger(), or just let it auto-initialise
on first use.  Call shutdown() at application exit to flush the queue.

Thread‑safety
-------------
Uses a logging.handlers.QueueHandler + QueueListener so that every thread
enqueues records and a single dedicated thread writes them to disk.  No
interleaved lines, no lock contention — safe for ThreadPoolExecutor and
asyncio concurrent workloads.
"""

import logging
import logging.handlers
import functools
import traceback
import os
import sys
import atexit
from datetime import datetime
from queue import Queue
from typing import List, Optional

# ---------------------------------------------------------------------------
# Module‑level state (lazy initialisation)
# ---------------------------------------------------------------------------
_logger: Optional[logging.Logger] = None
_listener: Optional[logging.handlers.QueueListener] = None
_initialized: bool = False

_LOG_DIR_DEFAULT: str = os.path.join(os.getcwd(), "detailed_logs")
_LOG_LEVEL_DEFAULT: int = logging.INFO
_LOG_FORMAT_DEFAULT: str = (
    "[%(levelname)s    ||    %(asctime)s    ||    %(threadName)s    ||    "
    "Line:%(lineno)s - %(funcName)15s() ] %(message)s"
)
_MAX_BYTES: int = 10 * 1024 * 1024   # 10 MiB per file
_BACKUP_COUNT: int = 5               # keep 5 rotated files


# ---------------------------------------------------------------------------
# Resilient file handler — falls back to stderr if file I/O fails
# ---------------------------------------------------------------------------

class _ResilientFileHandler(logging.Handler):
    """Wraps a RotatingFileHandler. If emit() raises an OSError the
    handler transparently switches to stderr for the rest of the
    process lifetime."""

    def __init__(self, file_handler: logging.Handler) -> None:
        super().__init__(level=file_handler.level)
        self._file_handler = file_handler
        self._stderr_handler = logging.StreamHandler(sys.stderr)
        self._stderr_handler.setFormatter(file_handler.formatter)
        self._file_failed: bool = False

    def emit(self, record: logging.LogRecord) -> None:
        if not self._file_failed:
            try:
                self._file_handler.emit(record)
                return
            except OSError:
                self._file_failed = True
                self._stderr_handler.emit(record)
                return
        self._stderr_handler.emit(record)

    def flush(self) -> None:
        try:
            self._file_handler.flush()
        except Exception:
            pass

    def close(self) -> None:
        try:
            self._file_handler.close()
        except Exception:
            pass
        self._stderr_handler.close()
        super().close()


# ---------------------------------------------------------------------------
# Lazy logger proxy
# ---------------------------------------------------------------------------

class _LazyLogger:
    """Proxy that initialises the real logger on first attribute access."""
    def __getattr__(self, name):
        return getattr(_get_logger(), name)


logger: _LazyLogger = _LazyLogger()
"""Thread‑safe logger instance."""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def setup_logger(
    log_dir: Optional[str] = None,
    log_level: int = logging.INFO,
    log_format: Optional[str] = None,
    max_bytes: int = _MAX_BYTES,
    backup_count: int = _BACKUP_COUNT,
) -> logging.Logger:
    """Optional explicit setup. Auto-configures on first use if not called."""
    global _logger, _listener, _initialized
    if _initialized:
        return _logger

    if log_dir is None:
        log_dir = _LOG_DIR_DEFAULT
    os.makedirs(log_dir, exist_ok=True)

    now = datetime.now()
    log_file = os.path.join(log_dir, f"log_{now.day:02d}_{now.month:02d}_{now.year}.txt")

    if log_format is None:
        log_format = _LOG_FORMAT_DEFAULT

    log_queue: Queue = Queue()
    queue_handler = logging.handlers.QueueHandler(log_queue)

    rotating_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=max_bytes, backupCount=backup_count,
        encoding="utf-8", delay=True,
    )
    rotating_handler.setFormatter(logging.Formatter(log_format))

    resilient_handler = _ResilientFileHandler(rotating_handler)

    _listener = logging.handlers.QueueListener(log_queue, resilient_handler, respect_handler_level=True)
    _listener.start()

    _logger = logging.getLogger("log_decorator")
    _logger.addHandler(queue_handler)
    _logger.setLevel(log_level)
    _logger.propagate = False

    _initialized = True
    atexit.register(shutdown)
    return _logger


def shutdown() -> None:
    """Stop the QueueListener thread gracefully."""
    global _listener, _initialized
    if _listener is not None:
        _listener.stop()
        _listener = None
    _initialized = False


def log_function_call(func):
    """Decorator — logs function entry, exit, and exceptions."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        logger = _get_logger()
        func_name = func.__name__
        start_time = datetime.now()

        param_parts: List[str] = []
        start_idx = 1 if (args and hasattr(args[0], "__dict__")) else 0
        for arg in args[start_idx:]:
            param_parts.append(_format_param(arg))
        for k, v in kwargs.items():
            param_parts.append(f"{k}={_format_param(v)}")

        params_str = ", ".join(param_parts) if param_parts else "(no params)"
        logger.info(f"[START]  {func_name} | {params_str}")

        try:
            result = func(*args, **kwargs)
            end_time = datetime.now()
            duration = (end_time - start_time).total_seconds()
            logger.info(
                f"[END]    {func_name} | result={_format_result(result)} | {duration:.3f}s"
            )
            return result
        except Exception as exc:
            end_time = datetime.now()
            duration = (end_time - start_time).total_seconds()
            logger.error(
                f"[ERROR]  {func_name} | {type(exc).__name__}: {exc} | {duration:.3f}s"
            )
            logger.error(f"[TRACE]  {func_name}\n{traceback.format_exc()}")
            raise

    return wrapper


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_logger() -> logging.Logger:
    """Lazy‑initialise on first use."""
    global _logger
    if _logger is None:
        setup_logger()
    return _logger


def _format_param(value) -> str:
    """Summarise a single parameter value."""
    if value is None:
        return "None"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        if len(value) > 300:
            return f"str(len={len(value)})"
        return f"'{value}'"
    if isinstance(value, (list, tuple, set)):
        return f"{type(value).__name__}(len={len(value)})"
    if isinstance(value, dict):
        return f"dict(len={len(value)})"
    if hasattr(value, "__dict__"):
        return f"{type(value).__name__}(...)"
    return repr(value)[:200]


def _format_result(value) -> str:
    """Summarise a return value."""
    if value is None:
        return "None"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        if len(value) > 200:
            return f"str(len={len(value)})"
        return f"'{value}'"
    if isinstance(value, tuple):
        parts = [_format_result(v) for v in value]
        return f"tuple({', '.join(parts)})"
    if isinstance(value, (list, set)):
        return f"{type(value).__name__}(len={len(value)})"
    if isinstance(value, dict):
        return f"dict(len={len(value)})"
    return f"{type(value).__name__}(...)"

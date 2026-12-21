from __future__ import annotations

import logging
import os
import re
import sys
import threading
from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TextIO

from app.config import Settings, get_settings
from utils.logger.event_writer import EventWriter


class LogLevel(IntEnum):
    DEBUG = logging.DEBUG
    INFO = logging.INFO
    WARNING = logging.WARNING
    ERROR = logging.ERROR
    CRITICAL = logging.CRITICAL


class Color(StrEnum):
    BLACK = "30"
    RED = "31"
    GREEN = "32"
    YELLOW = "33"
    BLUE = "34"
    MAGENTA = "35"
    CYAN = "36"
    WHITE = "37"
    BRIGHT_BLACK = "90"
    BRIGHT_RED = "91"
    BRIGHT_GREEN = "92"
    BRIGHT_YELLOW = "93"
    BRIGHT_BLUE = "94"
    BRIGHT_MAGENTA = "95"
    BRIGHT_CYAN = "96"
    BRIGHT_WHITE = "97"


class TextStyle(StrEnum):
    BOLD = "1"
    DIM = "2"
    ITALIC = "3"
    UNDERLINE = "4"
    BLINK = "5"
    INVERSE = "7"
    STRIKETHROUGH = "9"


class STYLE(StrEnum):
    reset = "0"
    bold = "1"
    mute = "2"
    italic = "3"
    underline = "4"
    red = "31"
    green = "32"
    yellow = "33"
    blue = "34"
    magenta = "35"
    cyan = "36"
    white = "37"
    default_debug = "2;36"
    default_info = "36"
    default_success = "32;1"
    default_warning = "33;1"
    default_error = "31;1"
    default_critical = "1;37;41"


_SECRET_PATTERNS = (
    re.compile(
        r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\s*([=:])\s*([^\s,;]+)"
    ),
    re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?[^\s,;]+"),
    re.compile(r"(?i)(://[^:/@\s]+:)[^@/\s]+(@)"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)
_RESET = "\x1b[0m"
_ANSI = "\x1b[{}m"
_LOGGER_NAME = "application"
_lock = threading.RLock()
_logger: logging.Logger | None = None
_event_writer: EventWriter | None = None
_config_signature: tuple[Any, ...] | None = None
_debug_enabled = get_settings().debug
_log_trace_default = get_settings().log_trace_default


class _EventQueueHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        writer = _event_writer
        if writer is None:
            return
        attributes = getattr(record, "attributes", {})
        if getattr(record, "redact_secrets", True) and isinstance(attributes, dict):
            attributes = _redact_attributes(attributes)
        event = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "event": getattr(record, "event_name", "log.message"),
            "tag": getattr(record, "tag", ""),
            "request_id": getattr(record, "request_id", None),
            "source_file": record.pathname,
            "source_line": record.lineno,
            "process_id": record.process,
            "thread_id": record.thread,
            "attributes": attributes if isinstance(attributes, dict) else {},
        }
        writer.emit(event)


class _PrintLikeStreamHandler(logging.StreamHandler):
    """Console handler that honours custom_print's per-call end/file options."""

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "target_file", None) is not None:
            return
        try:
            message = self.format(record)
            self.stream.write(message + getattr(record, "print_end", "\n"))
            self.flush()
        except Exception:
            self.handleError(record)


class _PrintLikeFileHandler(RotatingFileHandler):
    """Rotating file sink with owner-only permissions and print-like end handling."""

    def _open(self):
        flags = os.O_WRONLY | os.O_CREAT
        flags |= os.O_APPEND if "a" in self.mode else os.O_TRUNC
        descriptor = os.open(self.baseFilename, flags, 0o600)
        try:
            os.chmod(self.baseFilename, 0o600)
            return os.fdopen(
                descriptor,
                self.mode,
                encoding=self.encoding,
                errors=self.errors,
            )
        except Exception:
            os.close(descriptor)
            raise

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if self.shouldRollover(record):
                self.doRollover()
            self.stream.write(self.format(record) + getattr(record, "print_end", "\n"))
            self.flush()
        except Exception:
            self.handleError(record)


class _ConsoleFormatter(logging.Formatter):
    def __init__(self, *, colors: bool) -> None:
        super().__init__()
        self.colors = (
            colors
            and hasattr(sys.stdout, "isatty")
            and sys.stdout.isatty()
            and "NO_COLOR" not in os.environ
        )

    @staticmethod
    def _default_style(level: int) -> str:
        if level >= logging.CRITICAL:
            return STYLE.default_critical.value
        if level >= logging.ERROR:
            return STYLE.default_error.value
        if level >= logging.WARNING:
            return STYLE.default_warning.value
        if level <= logging.DEBUG:
            return STYLE.default_debug.value
        return STYLE.default_info.value

    def format(self, record: logging.LogRecord) -> str:
        tag = getattr(record, "tag", "")
        if getattr(record, "include_trace", True):
            location = f"[{Path(record.pathname).as_posix()}:{record.lineno}]"
        else:
            location = ""
        parts = [f"[{record.levelname}]", f"[{tag}]" if tag else "", location, record.getMessage()]
        message = " ".join(part for part in parts if part)
        if not self.colors:
            return message
        style = getattr(record, "style_code", None) or self._default_style(record.levelno)
        return f"{_ANSI.format(style)}{message}{_RESET}"


def _level_number(level: int | str | LogLevel) -> int:
    if isinstance(level, int):
        return level
    name = level.name if isinstance(level, LogLevel) else str(level)
    value = logging.getLevelName(name.upper())
    if not isinstance(value, int):
        raise ValueError(f"unknown log level: {level!r}")
    return value


def _style_code(
    style: STYLE | Color | TextStyle | str | tuple[Any, ...] | list[Any] | None,
) -> str | None:
    if style is None:
        return None
    items = style if isinstance(style, (tuple, list)) else (style,)
    codes: list[str] = []
    for item in items:
        if isinstance(item, (STYLE, Color, TextStyle)):
            codes.append(item.value)
        elif isinstance(item, str):
            codes.append(item)
        else:
            raise TypeError(f"unsupported style value: {item!r}")
    return ";".join(code for code in codes if code)


def _redact(text: str) -> str:
    result = text
    for pattern in _SECRET_PATTERNS:
        if pattern.pattern.startswith("(?i)(password"):
            result = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}********", result)
        elif pattern.pattern.startswith("(?i)(authorization"):
            result = pattern.sub(lambda m: f"{m.group(1)}Bearer ********", result)
        elif pattern.pattern.startswith("(?i)(://"):
            result = pattern.sub(lambda m: f"{m.group(1)}********{m.group(2)}", result)
        else:
            result = pattern.sub("********", result)
    return result


def _redact_attributes(value: Any) -> Any:
    if isinstance(value, dict):
        safe: dict[str, Any] = {}
        for key, item in value.items():
            if re.search(
                r"(?i)(password|passwd|secret|token|api[_-]?key|authorization|credential)", str(key)
            ):
                safe[str(key)] = "********"
            else:
                safe[str(key)] = _redact_attributes(item)
        return safe
    if isinstance(value, (list, tuple)):
        return [_redact_attributes(item) for item in value]
    if isinstance(value, str):
        return _redact(value)
    return value


def _caller_location() -> tuple[str, int]:
    """Resolve the first external callsite without inspect/Path.resolve overhead."""
    frame = sys._getframe(1)
    try:
        while frame is not None:
            module = frame.f_globals.get("__name__", "")
            if module != __name__ and module != "utils.logger.event_writer":
                filename = frame.f_code.co_filename
                try:
                    filename = os.path.relpath(filename, os.getcwd())
                except (OSError, ValueError):
                    pass
                return filename.replace(os.sep, "/"), frame.f_lineno
            frame = frame.f_back
        return "<unknown>", 0
    finally:
        del frame


def configure_logging(settings: Settings | None = None) -> logging.Logger:
    """Initialize the logger once. Safe to call repeatedly from startup paths."""
    global _logger, _event_writer, _config_signature, _debug_enabled, _log_trace_default
    config = settings or get_settings()
    signature = (
        config.log_level,
        config.log_to_console,
        config.log_to_file,
        str(config.log_dir),
        config.log_file_name,
        config.log_file_max_bytes,
        config.log_file_backup_count,
        config.log_colors,
        config.log_events_enabled,
        str(config.log_events_dir),
        config.log_event_queue_size,
        config.log_event_flush_interval,
    )
    with _lock:
        if _logger is not None and _config_signature == signature:
            return _logger
        if _event_writer is not None:
            _event_writer.close()
            _event_writer = None
        logger = logging.getLogger(_LOGGER_NAME)
        for old_handler in tuple(logger.handlers):
            try:
                old_handler.flush()
                old_handler.close()
            except Exception:
                pass
        logger.handlers.clear()
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        if config.log_to_console:
            stream_handler = _PrintLikeStreamHandler(sys.stdout)
            stream_handler.setLevel(_level_number(config.log_level))
            stream_handler.setFormatter(_ConsoleFormatter(colors=config.log_colors))
            logger.addHandler(stream_handler)
        if config.log_to_file:
            config.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                config.log_dir.chmod(0o700)
            except OSError:
                pass
            file_handler = _PrintLikeFileHandler(
                config.log_dir / config.log_file_name,
                maxBytes=config.log_file_max_bytes,
                backupCount=config.log_file_backup_count,
                encoding="utf-8",
                delay=True,
            )
            file_handler.setLevel(_level_number(config.log_level))
            file_handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s %(levelname)s %(name)s [%(tag)s] %(pathname)s:%(lineno)d %(message)s",
                    datefmt="%Y-%m-%dT%H:%M:%S%z",
                )
            )
            logger.addHandler(file_handler)
        if config.log_events_enabled:
            _event_writer = EventWriter(
                config.log_events_dir,
                max_queue_size=config.log_event_queue_size,
                flush_interval=config.log_event_flush_interval,
            )
            _event_writer.start()
            logger.addHandler(_EventQueueHandler())
        _logger = logger
        _config_signature = signature
        _debug_enabled = config.debug
        _log_trace_default = config.log_trace_default
        return logger


def _emit(
    *objects: Any,
    sep: str | None = " ",
    end: str | None = "\n",
    file: TextIO | None = None,
    flush: bool = False,
    endl: str = "",
    style: STYLE | Color | TextStyle | str | tuple[Any, ...] | list[Any] | None = None,
    tag: str | None = None,
    redact_secrets: bool = True,
    include_trace: bool | None = None,
    level: int | str | LogLevel = LogLevel.INFO,
    event_name: str = "log.message",
    request_id: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> None:
    if sep is None:
        sep = " "
    elif not isinstance(sep, str):
        raise TypeError("sep must be None or a string")
    if end is None:
        end = "\n"
    elif not isinstance(end, str):
        raise TypeError("end must be None or a string")
    if not objects:
        message = ""
    elif len(objects) > 1 and isinstance(objects[0], str) and "%" in objects[0]:
        try:
            message = objects[0] % tuple(objects[1:])
        except (TypeError, ValueError, KeyError):
            message = sep.join(str(item) for item in objects)
    else:
        message = sep.join(str(item) for item in objects)
    message = message + endl
    if redact_secrets:
        message = _redact(message)

    logger = configure_logging()
    level_no = _level_number(level)
    trace = _log_trace_default if include_trace is None else include_trace
    source_file, source_line = _caller_location() if trace else ("", 0)
    source_path = source_file if source_file else "<suppressed>"
    extra = {
        "tag": (tag or "").upper(),
        "include_trace": bool(trace),
        "style_code": _style_code(style),
        "event_name": event_name,
        "request_id": request_id,
        "attributes": attributes or {},
        "redact_secrets": bool(redact_secrets),
        "print_end": end,
        "target_file": file,
    }
    # Use Logger.makeRecord so the public print-like API can preserve the caller site.
    record = logger.makeRecord(
        logger.name, level_no, source_path, source_line, message, (), None, extra=extra
    )
    logger.handle(record)
    if file is not None:
        # `file=` has built-in print semantics: write an additional copy to that stream.
        file.write(message + end)
        if flush:
            file.flush()


def custom_print(
    *objects: Any,
    sep: str | None = " ",
    end: str | None = "\n",
    file: TextIO | None = None,
    flush: bool = False,
    endl: str = "",
    style: STYLE | Color | TextStyle | str | tuple[Any, ...] | list[Any] | None = None,
    tag: str | None = None,
    redact_secrets: bool = True,
    include_trace: bool | None = None,
    level: int | str | LogLevel = LogLevel.INFO,
) -> None:
    """Print-like styled logger with printf interpolation and structured event output."""
    _emit(
        *objects,
        sep=sep,
        end=end,
        file=file,
        flush=flush,
        endl=endl,
        style=style,
        tag=tag,
        redact_secrets=redact_secrets,
        include_trace=include_trace,
        level=level,
    )


def debug_print(
    *objects: Any,
    sep: str | None = " ",
    end: str | None = "\n",
    file: TextIO | None = None,
    flush: bool = False,
    endl: str = "",
    style: STYLE | Color | TextStyle | str | tuple[Any, ...] | list[Any] | None = None,
    tag: str | None = None,
    redact_secrets: bool = True,
    include_trace: bool | None = None,
) -> None:
    """Debug logger. A disabled DEBUG setting exits before formatting or stack inspection."""
    if not _debug_enabled:
        return None
    _emit(
        *objects,
        sep=sep,
        end=end,
        file=file,
        flush=flush,
        endl=endl,
        style=style,
        tag=tag,
        redact_secrets=redact_secrets,
        include_trace=include_trace,
        level=LogLevel.DEBUG,
        event_name="log.debug",
    )


def log_event(
    event_name: str,
    *,
    level: int | str | LogLevel = LogLevel.INFO,
    tag: str | None = None,
    request_id: str | None = None,
    attributes: dict[str, Any] | None = None,
    message: str | None = None,
    redact_secrets: bool = True,
) -> None:
    """Emit a normalized event without formatting a human-readable prefix."""
    logger = configure_logging()
    level_no = _level_number(level)
    source_file, source_line = _caller_location()
    extra = {
        "tag": (tag or "").upper(),
        "include_trace": True,
        "style_code": None,
        "event_name": event_name,
        "request_id": request_id,
        "attributes": attributes or {},
        "redact_secrets": bool(redact_secrets),
    }
    record = logger.makeRecord(
        logger.name,
        level_no,
        source_file,
        source_line,
        _redact(message or event_name) if redact_secrets else (message or event_name),
        (),
        None,
        extra=extra,
    )
    logger.handle(record)


def shutdown_logging(*, timeout_seconds: float = 2.0) -> None:
    global _event_writer, _logger, _config_signature
    with _lock:
        writer = _event_writer
        _event_writer = None
        logger = _logger
        if logger is not None:
            for handler in tuple(logger.handlers):
                try:
                    handler.flush()
                    handler.close()
                except Exception:
                    pass
            logger.handlers.clear()
        _logger = None
        _config_signature = None
    if writer is not None:
        writer.close(timeout_seconds=timeout_seconds)

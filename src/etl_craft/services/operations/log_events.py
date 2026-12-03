"""Pages of one attempt's log as events: each log record with its continuation lines.

A text or JSON log record starts an event; indented lines, blank lines and a traceback
continue it. Any other line (script output, a legacy or foreign format) is its own event
with severity ``UNKNOWN``. A page reads one stream from one byte offset and holds at most
``BACK_BYTES`` of it plus the events it returns. Cursors are line starts: a byte offset and
its line number, so paging never re-counts lines from the start.
"""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from itertools import chain
from typing import ClassVar

from etl_craft.core.enums_logs import LogSeverity, LogWindow
from etl_craft.core.errors import ConfigurationError, TransientError, UsageError
from etl_craft.core.time import as_utc
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.inspect import open_log
from etl_craft.services.operations.requests import LogEventsInput

PAGE_EVENTS = 200
CONTEXT_EVENTS = 20
BACK_BYTES = 256 * 1024
SCAN_BYTES = 8 * 1024 * 1024
PAGE_TEXT_BYTES = 512 * 1024
LINE_BYTES = 16 * 1024
EVENT_LINES = 400

# A text line starts with its time, local ("2026-12-03 05:19:04,245") or UTC as an agent writes it
# ("2026-12-03T05:19:04.245Z"), then its level and its logger.
_TEXT = re.compile(
    rb"(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d[,.]\d{3}Z?) "
    rb"(DEBUG|INFO|WARNING|ERROR|CRITICAL) ([^\s\[:]+)"
)
_TIMED = re.compile(rb"\(\d+(?:\.\d+)?s\)\s*$")
_TRACEBACK = b"Traceback ("
_SEVERITY = {
    "DEBUG": LogSeverity.DEBUG,
    "INFO": LogSeverity.INFO,
    "WARNING": LogSeverity.WARNING,
    "ERROR": LogSeverity.ERROR,
    "CRITICAL": LogSeverity.ERROR,
}


@dataclass(frozen=True)
class LogCursor:
    """A line start in an attempt's log."""

    offset: int
    line: int


@dataclass(frozen=True)
class LogEvent:
    """One log record or unrecognised line, with the lines that continue it."""

    offset: int
    line: int
    lines: int
    severity: LogSeverity
    time: str | None
    logger: str | None
    text: str
    timed: bool


@dataclass(frozen=True)
class LogEventsView:
    """A page of events; ``earlier`` and ``later`` continue it, ``end`` is the log's end."""

    SCHEMA: ClassVar[str] = "etl-craft/log-events/1"
    attempt_id: int
    attempt_number: int
    window: LogWindow
    events: tuple[LogEvent, ...]
    earlier: LogCursor | None
    later: LogCursor | None
    end: LogCursor | None
    expired_on: date | None = None


def log_events(ctx: OperationContext, request: LogEventsInput) -> LogEventsView:
    """Read one page of an attempt's log events from one stream, in two Engine DB statements."""
    start = {
        LogWindow.TAIL: 0,
        LogWindow.AFTER: request.offset,
    }.get(request.window, max(0, request.offset - BACK_BYTES))
    opened = open_log(ctx, request.attempt_id, start)
    number = opened.row.attempt_number
    if opened.removed_at is not None:
        return LogEventsView(
            request.attempt_id, number, request.window, (), None, None, None,
            as_utc(opened.removed_at).date(),
        )  # fmt: skip
    try:
        events, scanned, later, end = _page(request, _matcher(request), opened.chunks, start)
    except (OSError, ConfigurationError) as error:
        raise TransientError(
            f"attempt_id={request.attempt_id}: attempt {number} log stopped while reading "
            f"({error}); expected the stored log to stay readable; retry the read"
        ) from error
    finally:
        close = getattr(opened.chunks, "close", None)
        if close is not None:
            close()
    # Only what lies before the scan is unread: filtered-out events after it never match.
    return LogEventsView(
        request.attempt_id,
        number,
        request.window,
        tuple(events),
        scanned if scanned.offset > 0 else None,
        later,
        end,
    )


# The events, where the scan began, the cursor after the page and the log's end when reached.
Page = tuple[list[LogEvent], LogCursor, LogCursor | None, LogCursor | None]


def _page(
    request: LogEventsInput, keep: Callable[[LogEvent], bool], chunks: Iterator[bytes], start: int
) -> Page:
    target = LogCursor(request.offset, request.line)
    if request.window == LogWindow.AFTER:
        at = _Position(target.offset, target.line)
        found, later = _forward(_events(_lines(chunks, at)), target.offset, keep, PAGE_EVENTS)
        return found, target, later, None if later else LogCursor(at.offset, at.line)
    if request.window == LogWindow.TAIL:
        # ponytail: the tail reads the whole stream once to count lines; store a line index
        # with the published log if multi-gigabyte logs make this slow.
        head, begins, end = _tail(chunks)
        tail = _before(head, begins, end)
        return _last(tail, keep, PAGE_EVENTS), _start(tail, end), None, end
    head, rest = _take(chunks, target.offset - start)
    if len(head) < target.offset - start:
        raise UsageError(
            f"attempt_id={request.attempt_id}: cursor offset {target.offset} is past the end of "
            f"the log ({start + len(head)} bytes); reload the log and page from its cursors"
        )
    before = _before(head, start, target)
    if request.window == LogWindow.BEFORE:
        return _last(before, keep, PAGE_EVENTS), _start(before, target), target, None
    context = _last(before, keep, CONTEXT_EVENTS)
    at = _Position(target.offset, target.line)
    after, later = _forward(
        _events(_lines(rest, at)), target.offset, keep, PAGE_EVENTS - len(context)
    )
    final = None if later else LogCursor(at.offset, at.line)
    return context + after, _start(before, target), later, final


def _start(events: list[LogEvent], otherwise: LogCursor) -> LogCursor:
    return LogCursor(events[0].offset, events[0].line) if events else otherwise


def _matcher(request: LogEventsInput) -> Callable[[LogEvent], bool]:
    severities = frozenset(request.severity)
    needle = request.find.casefold() if request.find else None

    def keep(event: LogEvent) -> bool:
        return (
            (not severities or event.severity in severities)
            and (not request.timed or event.timed)
            and (needle is None or needle in event.text.casefold())
        )

    return keep


def _forward(
    events: Iterator[LogEvent], start: int, keep: Callable[[LogEvent], bool], limit: int
) -> tuple[list[LogEvent], LogCursor | None]:
    """Keep matching events until the page, its text or its scan budget is full."""
    found: list[LogEvent] = []
    size = 0
    for event in events:
        if len(found) >= limit or size >= PAGE_TEXT_BYTES or event.offset - start >= SCAN_BYTES:
            return found, LogCursor(event.offset, event.line)
        if keep(event):
            found.append(event)
            size += len(event.text)
    return found, None


def _last(events: list[LogEvent], keep: Callable[[LogEvent], bool], limit: int) -> list[LogEvent]:
    """Keep the last matching events that fit one page."""
    found: deque[LogEvent] = deque()
    size = 0
    for event in reversed(events):
        if len(found) >= limit or size >= PAGE_TEXT_BYTES:
            break
        if keep(event):
            found.appendleft(event)
            size += len(event.text)
    return list(found)


def _before(head: bytes, start: int, target: LogCursor) -> list[LogEvent]:
    """Parse ``head``, the bytes from ``start`` up to the line start ``target``.

    Away from the log's start the window drops its first partial line and begins at its
    first log record, when it has one: lines before it may continue a record further back.
    """
    if start > 0:
        cut = head.find(b"\n")
        head = b"" if cut < 0 else head[cut + 1 :]
    at = _Position(target.offset - len(head), target.line - head.count(b"\n"))
    events = list(_events(_lines([head], at)))
    if start > 0:
        first = next((i for i, e in enumerate(events) if e.severity != LogSeverity.UNKNOWN), 0)
        return events[first:]
    return events


def _tail(chunks: Iterable[bytes]) -> tuple[bytes, int, LogCursor]:
    """Return the last ``BACK_BYTES`` of the stream, where they start, and its end."""
    kept: deque[bytes] = deque()
    total = newlines = held = 0
    for chunk in chunks:
        total += len(chunk)
        newlines += chunk.count(b"\n")
        kept.append(chunk)
        held += len(chunk)
        while held - len(kept[0]) >= BACK_BYTES:
            held -= len(kept.popleft())
    head = b"".join(kept)[-BACK_BYTES:]
    return head, total - len(head), LogCursor(total, newlines + 1)


def _take(chunks: Iterator[bytes], size: int) -> tuple[bytes, Iterator[bytes]]:
    """Split off the first ``size`` bytes from the rest of the stream."""
    head = bytearray()
    for chunk in chunks:
        need = size - len(head)
        if len(chunk) >= need:
            head += chunk[:need]
            return bytes(head), chain([chunk[need:]], chunks)
        head += chunk
    return bytes(head), iter(())


@dataclass
class _Position:
    offset: int
    line: int


def _lines(chunks: Iterable[bytes], at: _Position) -> Iterator[tuple[int, int, bytes]]:
    """Yield each line's offset, number and first ``LINE_BYTES``; ``at`` ends at the end."""
    pending = bytearray()
    size = 0
    for chunk in chunks:
        start = 0
        while (end := chunk.find(b"\n", start)) >= 0:
            pending += chunk[start : start + max(0, min(end - start, LINE_BYTES - len(pending)))]
            size += end - start
            yield at.offset, at.line, bytes(pending)
            at.offset += size + 1
            at.line += 1
            pending.clear()
            size = 0
            start = end + 1
        pending += chunk[start : start + max(0, LINE_BYTES - len(pending))]
        size += len(chunk) - start
    if size:
        yield at.offset, at.line, bytes(pending)
        at.offset += size


@dataclass
class _Draft:
    offset: int
    line: int
    severity: LogSeverity
    time: str | None
    logger: str | None
    lines: list[bytes]
    traceback: bool

    def event(self) -> LogEvent:
        return LogEvent(
            self.offset,
            self.line,
            len(self.lines),
            self.severity,
            self.time,
            self.logger,
            b"\n".join(self.lines).decode("utf-8", errors="replace"),
            bool(_TIMED.search(self.lines[0])),
        )


def _events(lines: Iterator[tuple[int, int, bytes]]) -> Iterator[LogEvent]:
    current: _Draft | None = None
    for offset, number, content in lines:
        head = _header(content)
        if (
            current is not None
            and head is None
            and len(current.lines) < EVENT_LINES
            and _continues(content, traceback=current.traceback)
        ):
            current.lines.append(content)
            current.traceback = current.traceback or content.startswith(_TRACEBACK)
            continue
        if current is not None:
            yield current.event()
        severity, time, logger = head or (LogSeverity.UNKNOWN, None, None)
        current = _Draft(
            offset, number, severity, time, logger, [content], content.startswith(_TRACEBACK)
        )
    if current is not None:
        yield current.event()


def _continues(content: bytes, *, traceback: bool) -> bool:
    return (
        traceback
        or not content.strip()
        or content[:1] in (b" ", b"\t")
        or content.startswith(_TRACEBACK)
    )


def _header(content: bytes) -> tuple[LogSeverity, str | None, str | None] | None:
    if match := _TEXT.match(content):
        logger = match[3].decode(errors="replace")
        return _SEVERITY[match[2].decode()], match[1].decode(), logger
    if not content.startswith(b"{"):
        return None
    try:
        record = json.loads(content)
    except (ValueError, RecursionError):
        return None
    level = record.get("level") if isinstance(record, dict) else None
    if not isinstance(level, str) or level not in _SEVERITY:
        return None
    time, logger = record.get("time"), record.get("logger")
    return (
        _SEVERITY[level],
        time if isinstance(time, str) else None,
        logger if isinstance(logger, str) else None,
    )

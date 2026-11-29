"""Attempt log events: records, continuation lines and windows read from any chunking."""

import pytest

from etl_craft.core.enums_logs import LogSeverity, LogWindow
from etl_craft.services.operations import log_events
from etl_craft.services.operations.log_events import LogCursor
from etl_craft.services.operations.requests import LogEventsInput

pytestmark = pytest.mark.unit


def record(second: int, level: str, message: str) -> bytes:
    return f"2026-11-29 10:00:{second:02d},000 {level} etl_craft.x [task=T]: {message}\n".encode()


LOG = (
    record(0, "INFO", "opening")
    + b"script output\n"
    + record(1, "CRITICAL", "failed")
    + b"Traceback (most recent call last):\n"
    + b'  File "a.py", line 1\n'
    + b"\n"
    + b"ValueError: bad\n"
    + b'{"time": "2026-11-29T10:00:02", "level": "WARNING", "logger": "j", "message": "m"}\n'
    + b"{not json\n"
    + record(3, "INFO", "merge (0.47s)")
    + b"partial"
)


def page(log: bytes, size: int, **fields: object) -> log_events.Page:
    request = LogEventsInput(attempt_id=1, **fields)
    start = {LogWindow.TAIL: 0, LogWindow.AFTER: request.offset}.get(
        request.window, max(0, request.offset - log_events.BACK_BYTES)
    )
    data = log[start:]
    chunks = iter([data[i : i + size] for i in range(0, len(data), size)])
    return log_events._page(request, log_events._matcher(request), chunks, start)


def shape(events):
    return [(event.line, event.severity, event.lines) for event in events]


EXPECTED = [
    (1, LogSeverity.INFO, 1),
    (2, LogSeverity.UNKNOWN, 1),
    (3, LogSeverity.ERROR, 5),
    (8, LogSeverity.WARNING, 1),
    (9, LogSeverity.UNKNOWN, 1),
    (10, LogSeverity.INFO, 1),
    (11, LogSeverity.UNKNOWN, 1),
]


@pytest.mark.parametrize("size", [1, 7, 65536])
def test_every_chunking_reads_the_same_events_and_offsets(size):
    events, scanned, later, end = page(LOG, size, window=LogWindow.AFTER)
    assert shape(events) == EXPECTED
    for event in events:
        assert LOG[event.offset :].startswith(event.text.encode())
    assert scanned == LogCursor(0, 1) and later is None
    assert end == LogCursor(len(LOG), 11)
    tail, _, _, tail_end = page(LOG, size)
    assert tail == events and tail_end == end


def test_filters_keep_severity_text_and_step_timings():
    def lines(**fields):
        return [event.line for event in page(LOG, 64, window=LogWindow.AFTER, **fields)[0]]

    assert lines(severity=(LogSeverity.ERROR,)) == [3]
    assert lines(severity=(LogSeverity.UNKNOWN, LogSeverity.WARNING)) == [2, 8, 9, 11]
    assert lines(find="valueerror") == [3]
    assert lines(timed=True) == [10]


def test_windows_page_both_ways_from_a_line_start():
    error = LOG.index(record(1, "CRITICAL", "failed"))
    after, _, later, _ = page(LOG, 5, window=LogWindow.AFTER, offset=error, line=3)
    assert [event.line for event in after] == [3, 8, 9, 10, 11] and later is None
    before, scanned, later, end = page(LOG, 5, window=LogWindow.BEFORE, offset=error, line=3)
    assert [event.line for event in before] == [1, 2]
    assert later == LogCursor(error, 3) and end is None and scanned == LogCursor(0, 1)
    around = page(LOG, 5, window=LogWindow.AROUND, offset=error, line=3, severity=("ERROR",))[0]
    assert [event.line for event in around] == [3]


def test_a_window_away_from_the_start_drops_partial_and_continued_lines(monkeypatch):
    monkeypatch.setattr(log_events, "BACK_BYTES", 40)
    warning = LOG.index(b'{"time"')
    # Forty bytes back from the warning land inside the traceback: with no record to start
    # from, the window keeps its whole lines, marked unknown.
    before = page(LOG, 3, window=LogWindow.BEFORE, offset=warning, line=8)[0]
    assert shape(before) == [(5, LogSeverity.UNKNOWN, 2), (7, LogSeverity.UNKNOWN, 1)]
    output = b"".join(f"printed {n}\n".encode() for n in range(20))
    tail = page(output, 3)[0]
    assert [event.text for event in tail] == [f"printed {n}" for n in range(17, 20)]
    # The tail starts inside the JSON record and begins at the next text record.
    monkeypatch.setattr(log_events, "BACK_BYTES", 100)
    tail, scanned, _, end = page(LOG, 3)
    assert shape(tail) == [(10, LogSeverity.INFO, 1), (11, LogSeverity.UNKNOWN, 1)]
    assert scanned == LogCursor(tail[0].offset, 10) and end == LogCursor(len(LOG), 11)


def test_long_lines_are_cut_but_keep_exact_offsets(monkeypatch):
    monkeypatch.setattr(log_events, "LINE_BYTES", 10)
    log = b"x" * 50 + b"\n" + record(0, "INFO", "next")
    events = page(log, 7, window=LogWindow.AFTER)[0]
    assert [(event.offset, event.line, event.text) for event in events] == [
        (0, 1, "x" * 10),
        (51, 2, "2026-11-29"),
    ]


def test_a_page_returns_a_cursor_when_its_events_or_scan_budget_run_out(monkeypatch):
    monkeypatch.setattr(log_events, "PAGE_EVENTS", 2)
    events, _, later, end = page(LOG, 64, window=LogWindow.AFTER)
    assert [event.line for event in events] == [1, 2] and end is None
    assert later == LogCursor(LOG.index(record(1, "CRITICAL", "failed")), 3)
    monkeypatch.setattr(log_events, "PAGE_EVENTS", 200)
    monkeypatch.setattr(log_events, "SCAN_BYTES", 100)
    # A sparse filter stops after the scan budget and continues from the next event.
    events, _, later, _ = page(LOG, 64, window=LogWindow.AFTER, severity=("WARNING",))
    assert events == [] and later is not None and later.line == 8
    events, _, later, _ = page(
        LOG, 64, window=LogWindow.AFTER, offset=later.offset, line=later.line, severity=("WARNING",)
    )
    assert [event.line for event in events] == [8]


def test_a_cursor_must_name_a_line_start_inside_the_log():
    with pytest.raises(Exception, match="past the end of the log"):
        page(LOG, 64, window=LogWindow.AROUND, offset=len(LOG) + 5, line=40)
    with pytest.raises(Exception, match="give the cursor a previous page returned"):
        LogEventsInput(attempt_id=1, line=0)

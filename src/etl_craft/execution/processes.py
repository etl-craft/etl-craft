"""Run child processes with a time limit, captured output and bounded parallelism.

Every child is a freshly started interpreter or program, never a fork of the engine, so it
inherits no open connections, locks or threads. Each child leads its own process group; on
timeout the whole group is stopped, including anything the child started.
"""

from __future__ import annotations

import logging
import os
import resource
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from etl_craft.core import interrupts
from etl_craft.core.error_anchors import MARKER_NONCE_ENV, ErrorPosition
from etl_craft.core.errors import ConfigurationError, RunStateError
from etl_craft.core.faults import fault_point
from etl_craft.core.redaction import remembered_values
from etl_craft.engine.attempt_resources import AttemptResources
from etl_craft.execution.leases import process_start
from etl_craft.execution.log_positions import LogPositions
from etl_craft.execution.reconcile import stop_process

logger = logging.getLogger(__name__)

CANCEL_POLL_SECONDS = 0.5
"""How often a child that can be cancelled checks whether it has been."""

TAIL_BYTES = 64 * 1024
"""How much of the end of a child's output ``ChildResult.output_tail`` keeps."""

KILL_GRACE_SECONDS = 10.0
"""How long a timed-out child's process group has to exit after SIGTERM before SIGKILL."""

MIN_FREE_LOG_BYTES = 64 * 1024 * 1024
"""The free space a child's log folder needs before the child starts."""


@dataclass(frozen=True)
class ChildSpec:
    """One child process to run.

    ``timeout_seconds`` of ``None`` or 0 means no limit. The child's standard output and
    standard error are appended to ``log_path`` when given, and to a temporary file otherwise.
    """

    argv: tuple[str, ...]
    timeout_seconds: float | None = None
    log_path: Path | None = None
    env: Mapping[str, str] | None = None
    cwd: Path | None = None
    input_data: bytes | None = field(default=None, repr=False)
    redacted_values: tuple[str, ...] = field(default=(), repr=False)
    track_error_positions: bool = False


@dataclass(frozen=True)
class ChildResult:
    """How a child process ended.

    ``returncode`` is negative when a signal ended the child. ``output_tail`` is the end of
    what it wrote during this run, decoded as UTF-8 with invalid bytes replaced. ``cancelled``
    is true when the caller stopped it.
    """

    spec: ChildSpec
    returncode: int
    timed_out: bool
    elapsed_seconds: float
    output_tail: str
    cancelled: bool = False
    queries_ended: bool = False
    pid: int | None = None
    process_start: str | None = None
    peak_rss_bytes: int | None = None
    cpu_seconds: float | None = None
    first_error_position: ErrorPosition | None = None
    last_error_position: ErrorPosition | None = None

    @property
    def resources(self) -> AttemptResources:
        """Return the resource observation for persistence."""
        return AttemptResources(
            self.peak_rss_bytes,
            self.cpu_seconds,
            self.first_error_position,
            self.last_error_position,
        )

    @property
    def succeeded(self) -> bool:
        """Whether the child exited with status 0 within its time limit."""
        return self.returncode == 0 and not self.timed_out

    def describe(self) -> str:
        """Say how the child ended, for example ``exited with code 3``."""
        if self.timed_out:
            return f"timed out after {self.spec.timeout_seconds:g}s and was killed"
        if self.cancelled:
            return "was interrupted and stopped by its supervisor"
        if self.returncode < 0:
            return f"was killed by signal {_signal_name(-self.returncode)}"
        return f"exited with code {self.returncode}"


def run_child(
    spec: ChildSpec,
    *,
    tail_bytes: int = TAIL_BYTES,
    kill_grace_seconds: float = KILL_GRACE_SECONDS,
    cancel: threading.Event | None = None,
    on_started: Callable[[int], None] | None = None,
) -> ChildResult:
    """Run ``spec`` to completion and return how it ended.

    When the time limit passes, or ``cancel`` is set, the child's process group gets SIGTERM,
    then SIGKILL after ``kill_grace_seconds``. If waiting is interrupted, for example by Ctrl-C,
    the group is stopped the same way before the exception propagates.
    """
    with _output_file(spec.log_path) as output:
        start_offset = output.tell()
        started = time.monotonic()
        interrupts.checkpoint()
        nonce = secrets.token_hex(16) if spec.track_error_positions else None
        positions = LogPositions(output) if nonce is not None or spec.redacted_values else None
        process = _launch(spec, output, nonce)
        birth = process_start(process.pid)
        logger.debug("started pid %s: %s", process.pid, " ".join(spec.argv))
        timed_out = cancelled = False
        status = None
        peak_rss = cpu_seconds = None
        with _task_pipes(process, spec, positions, cancel, nonce=nonce) as task_cancel:
            try:
                if on_started is not None:
                    on_started(process.pid)
                fault_point("supervisor.after_popen")
                status, peak_rss, cpu_seconds, cancelled, timed_out = _reap_child(
                    process,
                    birth,
                    spec.timeout_seconds or None,
                    task_cancel,
                    kill_grace_seconds,
                )
                if cancelled:
                    logger.warning("stopping pid %s: cancellation was requested", process.pid)
            except BaseException:
                _stop_group(process, birth, kill_grace_seconds)
                status, peak_rss, cpu_seconds = _reap_after_stop(process)
                raise
        elapsed = time.monotonic() - started
        tail = _read_tail(output, start_offset, tail_bytes)
    result = ChildResult(
        spec=spec,
        returncode=_returncode(status),
        timed_out=timed_out,
        elapsed_seconds=elapsed,
        output_tail=tail,
        cancelled=cancelled,
        pid=process.pid,
        process_start=birth,
        peak_rss_bytes=peak_rss,
        cpu_seconds=cpu_seconds,
        first_error_position=None if positions is None else positions.first,
        last_error_position=None if positions is None else positions.last,
    )
    logger.debug("pid %s %s after %.1fs", process.pid, result.describe(), elapsed)
    return result


@contextmanager
def _task_pipes(
    process: subprocess.Popen[bytes],
    spec: ChildSpec,
    positions: LogPositions | None,
    cancel: threading.Event | None,
    *,
    nonce: str | None,
) -> Iterator[threading.Event | None]:
    """Drain output and feed credentials while supervision retains its timeout and cancellation."""
    from etl_craft.execution.channel_credentials import RedactedOutput, capture_output, send_input

    threads = []
    finished = threading.Event()
    failures: list[OSError] = []
    if positions is not None or spec.input_data is not None:
        cancel = cancel or threading.Event()
    if positions is not None:
        assert process.stdout is not None and cancel is not None
        threads.append(
            threading.Thread(
                target=capture_output,
                args=(
                    process.stdout,
                    RedactedOutput(positions, spec.redacted_values + remembered_values(), nonce),
                    cancel,
                    failures,
                    finished,
                ),
                daemon=True,
            )
        )
    if spec.input_data is not None:
        assert process.stdin is not None and cancel is not None
        threads.append(
            threading.Thread(
                target=send_input,
                args=(process.stdin, spec.input_data, cancel, failures, finished),
                daemon=True,
            )
        )
    for thread in threads:
        thread.start()
    try:
        yield cancel
    finally:
        finished.set()
        for thread in threads:
            thread.join()
    if failures:
        raise RunStateError(
            f"child log {spec.log_path}: pipe I/O failed ({type(failures[0]).__name__}); "
            "restore writable log storage and retry the task"
        )


def _launch(spec: ChildSpec, output: IO[bytes], nonce: str | None) -> subprocess.Popen[bytes]:
    """Keep input private and canonicalize output for tracked or credential-bearing tasks."""
    env = None if spec.env is None else dict(spec.env)
    if nonce is not None:
        env = {**(os.environ if env is None else env), MARKER_NONCE_ENV: nonce}
    return subprocess.Popen(
        spec.argv,
        stdin=subprocess.PIPE if spec.input_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if nonce is not None or spec.redacted_values else output,
        stderr=subprocess.STDOUT,
        env=env,
        cwd=spec.cwd,
        start_new_session=True,
    )


def _reap_child(
    process: subprocess.Popen[bytes],
    birth: str | None,
    timeout: float | None,
    cancel: threading.Event | None,
    grace_seconds: float,
) -> tuple[int | None, int | None, float | None, bool, bool]:
    """Observe, stop when needed, and reap the child exactly once with ``wait4``."""
    deadline = None if timeout is None else time.monotonic() + timeout
    cancelled = timed_out = False
    stopped = False
    while True:
        try:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        except ChildProcessError:
            logger.error(
                "pid %s could not be reaped; resource evidence is unavailable", process.pid
            )
            return None, None, None, cancelled, timed_out
        if pid == process.pid:
            process.returncode = _returncode(status)
            return status, _rss_bytes(usage), usage.ru_utime + usage.ru_stime, cancelled, timed_out
        if not stopped and cancel is not None and cancel.is_set():
            cancelled, stopped = True, True
            _stop_group(process, birth, min(grace_seconds, 1))
        if not stopped and deadline is not None and time.monotonic() >= deadline:
            timed_out, stopped = True, True
            logger.warning("pid %s exceeded its %gs limit; stopping it", process.pid, timeout)
            _stop_group(process, birth, grace_seconds)
        remaining = (
            CANCEL_POLL_SECONDS if deadline is None or stopped else deadline - time.monotonic()
        )
        interrupts.sleep(max(0, min(CANCEL_POLL_SECONDS, remaining)))


def _reap_after_stop(
    process: subprocess.Popen[bytes],
) -> tuple[int | None, int | None, float | None]:
    """Reap after an interrupted supervisor without touching ``Popen.wait``."""
    try:
        _, status, usage = os.wait4(process.pid, 0)
    except ChildProcessError:
        logger.error("pid %s could not be reaped after supervisor failure", process.pid)
        return None, None, None
    process.returncode = _returncode(status)
    return status, _rss_bytes(usage), usage.ru_utime + usage.ru_stime


def _rss_bytes(usage: resource.struct_rusage) -> int | None:
    """Normalize wait4's peak RSS units, returning NULL for unsupported values."""
    value = usage.ru_maxrss
    if value is None or value < 0:
        return None
    return int(value * 1024) if sys.platform.startswith("linux") else int(value)


def _returncode(status: int | None) -> int:
    if status is None:
        return -1
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return -os.WTERMSIG(status)
    return -1


@contextmanager
def _output_file(path: Path | None) -> Iterator[IO[bytes]]:
    """Open the log file for appending, or a temporary file that is removed afterwards."""
    if path is None:
        with tempfile.TemporaryFile() as handle:
            yield handle
        return
    require_log_folder(path.parent)
    fault_point("supervisor.after_mkdir")
    with path.open("a+b") as handle:
        yield handle


def require_log_folder(folder: Path) -> None:
    """Refuse to start a child whose log folder cannot be written or has too little free space.

    The check runs before the child starts, so a full or read-only disk never interrupts a task
    halfway through its work.
    """
    remedy = "or point Orchestration.Log_dir at a writable disk with free space"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ConfigurationError(
            f"cannot create the log folder {folder}: {error.strerror}; "
            f"fix its permissions, {remedy}"
        ) from error
    if not os.access(folder, os.W_OK | os.X_OK):
        raise ConfigurationError(
            f"the log folder {folder} is not writable by this user; fix its permissions, {remedy}"
        )
    free = shutil.disk_usage(folder).free
    if free < MIN_FREE_LOG_BYTES:
        raise ConfigurationError(
            f"the disk holding the log folder {folder} has {free // 2**20} MiB free; a task needs "
            f"at least {MIN_FREE_LOG_BYTES // 2**20} MiB before it starts; free space, {remedy}"
        )


def _read_tail(output: IO[bytes], start_offset: int, tail_bytes: int) -> str:
    output.flush()
    end = output.seek(0, os.SEEK_END)
    output.seek(max(start_offset, end - tail_bytes))
    return output.read().decode("utf-8", errors="replace")


def _signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return str(number)


def _stop_group(process: subprocess.Popen[bytes], birth: str | None, grace_seconds: float) -> None:
    """Stop only the recorded process birth and its observed descendants, then reap it."""
    if birth is None:
        raise RunStateError(
            f"pid={process.pid}: process birth could not be verified; no signal sent. "
            "Inspect the host process before retrying or acknowledging cancellation."
        )
    if birth is not None:
        stop_process(process.pid, birth, grace_seconds=grace_seconds)

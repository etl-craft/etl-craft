"""Ask the warehouse a question without waiting for ever for its answer.

A server can accept a connection and then stay silent, no driver bounds that wait as a whole, and
a waiting thread cannot be interrupted. A caller that serves other runs or requests as well asks
in a thread of its own, and goes on without the answer when it takes too long.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, wait
from contextvars import copy_context
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.errors import EtlCraftError, LockTimeoutError

T = TypeVar("T")

ANSWER_SECONDS = 30
"""How long a caller waits for an answer, counted from when the question was first asked."""

LOST_SECONDS = 15 * 60
"""After this long no answer comes any more: every driver gives up sooner by itself, unless
something keeps the connection to a server open that is gone, as a proxy can."""

KEPT_SECONDS = 120
"""How long an answer that came too late is kept; whoever needs it asks again within a minute."""


@dataclass(frozen=True)
class Question(Generic[T]):
    """A question on its way to the warehouse, and when it was first asked."""

    about: str
    answer: Future[T] = field(default_factory=Future)
    asked_at: float = field(default_factory=time.monotonic)

    def waited(self) -> float:
        """Seconds since the question was first asked."""
        return time.monotonic() - self.asked_at

    def awaited(self) -> bool:
        """Whether an answer may still come in time."""
        return not self.answer.done() and self.waited() < ANSWER_SECONDS

    def result(self) -> T:
        """Return the answer, or raise once ``ANSWER_SECONDS`` have passed without one."""
        wait([self.answer], timeout=max(0.0, ANSWER_SECONDS - self.waited()))
        if not self.answer.done():
            raise LockTimeoutError(
                f"{self.about}: the warehouse has not answered within {ANSWER_SECONDS} s; "
                "check the warehouse server"
            )
        return self.answer.result()


_open: dict[object, Question[Any]] = {}
_changing = threading.Lock()


def ask(key: object, about: str, question: Callable[[], T]) -> Question[T]:
    """Ask in a thread of its own, or join the same question while it waits for its answer.

    A silent warehouse therefore costs one thread per question, however often a supervisor or an
    agent repeats it. The thread ends with the driver's own patience and never holds up an exit.
    An answer that came after everyone had stopped waiting goes to the next one who asks, once;
    not a problem, raised or named by a string, because it may be solved by then. A question whose
    answer got lost is asked again.
    """
    with _changing:
        waiting = _open.get(key)
        if waiting is not None and waiting.answer.done():
            return _open.pop(key)
        if waiting is not None and waiting.waited() < LOST_SECONDS:
            return waiting
        asked: Question[T] = Question(about)
        _open[key] = asked

    def run() -> None:
        try:
            answer = question()
            asked.answer.set_result(answer)
            if asked.waited() >= ANSWER_SECONDS and not isinstance(answer, str):
                time.sleep(KEPT_SECONDS)
        except (EtlCraftError, SQLAlchemyError) as error:
            asked.answer.set_exception(error)
        finally:
            _forget(key, asked)
            if not asked.answer.done():  # A defect: the thread reports it, and no caller hangs.
                asked.answer.set_exception(sys.exc_info()[1])

    thread = threading.Thread(
        target=copy_context().run, args=(run,), name="etl-craft-warehouse-question", daemon=True
    )
    try:
        thread.start()
    except RuntimeError as error:
        _forget(key, asked)
        asked.answer.set_exception(
            LockTimeoutError(
                f"{about}: cannot ask the warehouse ({error}); raise the limit on this process's "
                "threads, such as the container's `pids` limit, or stop other work on this host"
            )
        )
    return asked


def _forget(key: object, asked: Question[Any]) -> None:
    """Take a question off the list, unless a newer one has replaced it."""
    with _changing:
        if _open.get(key) is asked:
            del _open[key]

"""A question to a silent warehouse costs one thread, and nobody waits for it for ever."""

import threading
import time
from concurrent.futures import wait
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from etl_craft.core.errors import ConnectionTestError, LockTimeoutError
from etl_craft.handlers.resources import LocalLocker
from etl_craft.warehouse import fencing, questions
from etl_craft.warehouse.questions import ANSWER_SECONDS, Question, ask
from fixtures.cancellation import wait_for

pytestmark = pytest.mark.unit


def test_a_repeated_question_joins_the_one_still_open_and_a_later_one_is_asked_again():
    asked, answer = [], threading.Event()

    def question():
        asked.append(threading.current_thread().daemon)
        assert answer.wait(10)
        return len(asked)

    first = ask("key", "warehouse", question)
    again = ask("key", "warehouse", question)
    other = ask("another key", "warehouse", lambda: "answered at once")
    assert again is first and other.result() == "answered at once"
    assert not first.answer.done()
    answer.set()
    assert first.result() == again.result() == 1
    # The thread forgets the question before it ends, so an answer never becomes a cache.
    deadline = time.monotonic() + 10
    while (later := ask("key", "warehouse", question)) is first:
        assert time.monotonic() < deadline
    assert later.result() == 2
    assert asked == [True, True]


def test_a_silent_warehouse_is_reported_without_another_wait():
    since = time.monotonic() - ANSWER_SECONDS
    question = Question("jdbc:postgresql://db.example/sales", asked_at=since)
    with pytest.raises(LockTimeoutError) as error:
        question.result()
    assert str(error.value) == (
        "jdbc:postgresql://db.example/sales: the warehouse has not answered within 30 s; "
        "check the warehouse server"
    )
    question.answer.set_result("late")
    assert question.result() == "late"


def test_a_question_whose_answer_got_lost_is_asked_again(monkeypatch):
    """A proxy can keep a connection open to a server that is gone: that thread never returns."""
    first_answers, second_answers = threading.Event(), threading.Event()
    others = set(threading.enumerate())
    lost = ask("lost", "warehouse", lambda: first_answers.wait(10))
    (thread,) = set(threading.enumerate()) - others
    monkeypatch.setattr(questions, "LOST_SECONDS", 0, raising=False)
    second = ask("lost", "warehouse", lambda: second_answers.wait(10))
    try:
        assert second is not lost
        monkeypatch.undo()
        first_answers.set()
        thread.join(10)
        assert lost.result()
        # The late answer does not make anybody forget the question that is still open.
        assert ask("lost", "warehouse", lambda: False) is second
    finally:
        first_answers.set()
        second_answers.set()
    assert second.result()


def test_an_answer_that_came_too_late_goes_to_the_next_one_who_asks(monkeypatch):
    """A warehouse that always needs a little longer would otherwise never confirm a stop."""
    forgotten, failure = threading.Event(), LockTimeoutError("1 statement still runs")
    problem = "db.example: connection timed out"
    answers = iter([1, 2, failure, problem, 3, 4, 5])

    def answer():
        given = next(answers)
        if given is failure:
            raise given
        return given

    def answered():
        question = ask("late", "warehouse", answer)
        wait([question.answer], timeout=10)
        return question

    def let_go():
        return "late" not in questions._open

    monkeypatch.setattr(questions, "ANSWER_SECONDS", 0)
    clock = SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: forgotten.wait(10))
    monkeypatch.setattr(questions, "time", clock)
    others = set(threading.enumerate())
    try:
        first = answered()
        assert first.result() == 1
        # Once: whoever asks after that wants to know how things stand now.
        assert answered() is first
        second = answered()
        assert second is not first and answered() is second
        # A problem may be solved by now, so nobody hears of an old one.
        failed = answered()
        with pytest.raises(LockTimeoutError, match="1 statement still runs"):
            failed.result()
        wait_for(let_go, seconds=5)
        assert answered().result() == problem
        wait_for(let_go, seconds=5)
        after = answered()
        assert after.result() == 3 and answered() is after
        kept = answered()
    finally:
        forgotten.set()
        for thread in set(threading.enumerate()) - others:
            thread.join(10)
    # The answer is let go after a while, also when nobody asked again.
    assert kept.result() == 4 and answered().result() == 5


def test_a_question_without_a_thread_to_ask_it_fails_and_can_be_asked_again(monkeypatch):
    """A container may limit its processes and threads."""

    def refuse(_):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as limited:
        limited.setattr(threading.Thread, "start", refuse)
        question = ask("no thread", "jdbc:postgresql://db.example/sales", lambda: "never asked")
    with pytest.raises(LockTimeoutError) as error:
        question.result()
    for part in ("jdbc:postgresql://db.example/sales", "can't start new thread", "limit"):
        assert part in str(error.value)
    assert ask("no thread", "warehouse", lambda: "asked").result() == "asked"


def test_a_supervisor_hears_which_statements_still_run(monkeypatch):
    """The stop's own wait ends first, or the supervisor would send people to the server."""
    scale = 0.05
    for module, name in (
        (questions, "ANSWER_SECONDS"),
        (fencing, "STOP_WAIT_SECONDS"),
        (fencing, "POLL_SECONDS"),
    ):
        monkeypatch.setattr(module, name, getattr(module, name) * scale)
    stubborn = SimpleNamespace(
        process_local_queries=False,
        session_fencing=True,
        stop_ends_sessions=False,
        stop_tagged=lambda conn, tag: 1,
        running_tagged=lambda conn, tag: 1,
    )
    engine = SimpleNamespace(begin=nullcontext, dispose=lambda: None)
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda config: stubborn)
    monkeypatch.setattr(fencing, "build_warehouse_engine", lambda config: engine)
    locker = LocalLocker(None, SimpleNamespace(warehouse=object()), supervising=True)
    with pytest.raises(LockTimeoutError, match=r"1 warehouse statement\(s\) .* still run after"):
        locker.confirm("attempt:1:gone")


def test_the_questions_own_error_reaches_whoever_asked():
    def refused():
        raise ConnectionTestError("password rejected")

    with pytest.raises(ConnectionTestError, match="password rejected"):
        ask("refused", "warehouse", refused).result()


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_defect_in_a_question_is_raised_and_leaves_nobody_waiting():
    def defect():
        raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError):
        ask("defect", "warehouse", defect).result()
    for thread in threading.enumerate():
        if thread.name == "etl-craft-warehouse-question":
            thread.join(timeout=10)

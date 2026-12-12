"""Run two callers together at a named function boundary."""

import importlib
import os
import selectors
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from functools import wraps

import psutil
import pytest

from etl_craft.execution.leases import process_start


def two_at_once(fn_a, fn_b, *, at, timeout=10):
    """Pause both callers at a function path or (object, method), then return their results."""
    if isinstance(at, tuple):
        module, name = at
    else:
        module_name, name = at.rsplit(".", 1)
        module = importlib.import_module(module_name)
    original = getattr(module, name)
    barrier = threading.Barrier(2, timeout=timeout)
    local = threading.local()

    @wraps(original)
    def together(*args, **kwargs):
        if not getattr(local, "arrived", False):
            local.arrived = True
            barrier.wait()
        return original(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(module, name, together)
        futures = [pool.submit(copy_context().run, fn) for fn in (fn_a, fn_b)]
        try:
            # Future waits include scheduling time before a caller reaches the barrier.
            return tuple(future.result(timeout=max(1, timeout * 2)) for future in futures)
        finally:
            barrier.abort()


@contextmanager
def paused_after(fn, *, owner, name, when):
    """Run a change and pause after a selected method call until the observer releases it."""
    reached, resume = threading.Event(), threading.Event()
    original = getattr(owner, name)

    @wraps(original)
    def paused(*args, **kwargs):
        result = original(*args, **kwargs)
        if when(*args, **kwargs):
            reached.set()
            assert resume.wait(timeout=10), f"observer did not release {name}"
        return result

    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
        patch.setattr(owner, name, paused)
        future = pool.submit(copy_context().run, fn)
        try:
            assert reached.wait(timeout=10), f"change did not reach {name}"
            yield resume
        finally:
            resume.set()
            future.result(timeout=20)


@contextmanager
def watch_process_exit(pid, birth):
    """Pin an identified process before shutdown and wait for all its threads to exit."""
    assert birth is not None, f"pid={pid}: missing process birth identity"
    if not hasattr(os, "pidfd_open"):
        process = psutil.Process(pid)
        assert process_start(pid) == birth, f"pid={pid}: process birth identity changed"

        def exited(timeout):
            try:
                process.wait(timeout)
            except psutil.TimeoutExpired:
                return False
            return True

        yield exited
        return

    descriptor = os.pidfd_open(pid)
    try:
        assert process_start(pid) == birth, f"pid={pid}: process birth identity changed"
        with selectors.DefaultSelector() as selector:
            selector.register(descriptor, selectors.EVENT_READ)
            yield lambda timeout: bool(selector.select(timeout))
    finally:
        os.close(descriptor)

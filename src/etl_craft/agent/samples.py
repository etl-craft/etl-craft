"""Live memory and CPU of an agent's children, sampled on Linux at each heartbeat."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field

import psutil

from etl_craft.core.agent_resources import AttemptSample
from etl_craft.execution.leases import process_start


@dataclass
class SampledChild:
    """A started child's identity and its previous CPU reading."""

    attempt_id: int
    pid: int
    birth: str
    previous: tuple[float, float] | None = field(default=None)


def sample(children: list[SampledChild]) -> tuple[AttemptSample, ...] | None:
    """Sample each child whose process identity still matches; ``None`` off Linux.

    A child counts its own resident memory and CPU, not tools it detached from itself.
    """
    if not sys.platform.startswith("linux"):
        return None
    samples = []
    for child in children:
        if process_start(child.pid) != child.birth:
            continue
        try:
            process = psutil.Process(child.pid)
            with process.oneshot():
                rss = process.memory_info().rss
                times = process.cpu_times()
        except psutil.Error:
            continue
        cpu, now = times.user + times.system, time.monotonic()
        cores = None
        if child.previous is not None and now > child.previous[1]:
            cores = round(max(0.0, cpu - child.previous[0]) / (now - child.previous[1]), 2)
        child.previous = (cpu, now)
        samples.append(AttemptSample(child.attempt_id, child.pid, rss, cores))
    return tuple(samples)

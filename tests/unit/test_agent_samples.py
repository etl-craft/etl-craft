"""Agents sample a child only while its recorded process identity still matches."""

import subprocess
import sys

import pytest

from etl_craft.agent import samples
from etl_craft.agent.samples import SampledChild, sample
from etl_craft.execution.leases import process_start

pytestmark = pytest.mark.unit


@pytest.fixture
def child():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        birth = process_start(process.pid)
        assert birth is not None
        yield process.pid, birth
    finally:
        process.kill()
        process.wait()


def test_a_child_is_sampled_with_interval_cpu_from_its_second_heartbeat(monkeypatch, child):
    # Live samples are offered on Linux; the mechanism itself runs on every supported host.
    monkeypatch.setattr(samples.sys, "platform", "linux")
    pid, birth = child
    tracked = SampledChild(7, pid, birth)
    [first] = sample([tracked])
    assert (first.attempt_id, first.pid) == (7, pid)
    assert first.rss_bytes > 0 and first.cpu_cores is None
    [second] = sample([tracked])
    assert second.cpu_cores is not None and second.cpu_cores >= 0


def test_a_reused_pid_or_a_gone_child_is_not_sampled(monkeypatch, child):
    monkeypatch.setattr(samples.sys, "platform", "linux")
    pid, birth = child
    assert sample([SampledChild(7, pid, birth + "-other")]) == ()
    assert sample([SampledChild(8, 2**22 + 7, birth)]) == ()


def test_other_platforms_report_no_sampling(monkeypatch, child):
    monkeypatch.setattr(samples.sys, "platform", "darwin")
    pid, birth = child
    assert sample([SampledChild(7, pid, birth)]) is None

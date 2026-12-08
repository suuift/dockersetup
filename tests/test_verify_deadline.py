"""verification has an overall wall-clock deadline: probe time, backoff pauses
and docker-logs fetches all draw on one budget (VERIFY_DEADLINE_SECONDS).

A fake clock is advanced by the injected sleep, by each probe (PROBE_COST) and
by each `docker logs` call (as long as its timeout), so nothing really waits.
"""

import os
import subprocess

import pytest

from src.modules import verify_deploy as vd
from tests.gui.fake_docker import FakeDocker

PROBE_COST = 7  # a probe that hits docker inspect (5 s) + TCP (2 s) timeouts


class Clock:
    def __init__(self):
        self.now = 0.0


@pytest.fixture(autouse=True)
def isolated_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    for k in list(os.environ):
        if k.endswith("_PORT"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(vd, "_container_name", lambda svc: svc)


@pytest.fixture
def world(monkeypatch):
    """Fake docker + fake clock. Returns an object exposing the clock, the
    sleeps and the timeouts passed to `docker logs`."""
    fake = FakeDocker().install(monkeypatch)
    clock = Clock()
    sleeps, log_timeouts = [], []

    def sleep(seconds):
        sleeps.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(vd, "_clock", lambda: clock.now, raising=False)
    monkeypatch.setattr(vd, "_sleep", sleep)

    real_probe = vd._probe

    def slow_probe(*a, **k):
        clock.now += world.probe_cost
        return real_probe(*a, **k)

    monkeypatch.setattr(vd, "_probe", slow_probe)

    fake_run = subprocess.run

    def run(argv, *a, **k):
        if list(argv)[1:2] == ["logs"]:
            log_timeouts.append(k.get("timeout"))
            clock.now += k.get("timeout") or 10  # a hung `docker logs` runs to its timeout
        return fake_run(argv, *a, **k)

    monkeypatch.setattr(subprocess, "run", run)

    class World:
        pass

    world = World()
    world.docker, world.clock, world.sleeps, world.log_timeouts = fake, clock, sleeps, log_timeouts
    world.probe_cost = PROBE_COST
    return world


def _fail_all(world, names):
    for n in names:
        world.docker.inspect_states[n] = [False]
        world.docker.container_logs[n] = f"{n} crashed\n"


def test_total_time_stays_within_the_deadline_with_many_slow_failing_services(world):
    names = [f"svc{i}" for i in range(8)]
    _fail_all(world, names)

    rows = vd.verify_services([(n, "8080") for n in names], {})

    assert [r["status"] for r in rows] == [vd.STATUS_FAIL] * 8  # every service still gets a row
    assert world.clock.now <= vd.VERIFY_DEADLINE_SECONDS
    assert any(r.get("logs_tail") for r in rows)  # logs are still attached while budget remains


def test_backoff_pause_is_cut_to_the_remaining_probe_budget(world, monkeypatch):
    monkeypatch.setattr(vd, "VERIFY_DEADLINE_SECONDS", 20, raising=False)
    monkeypatch.setattr(vd, "_LOG_RESERVE_SECONDS", 5, raising=False)
    world.probe_cost = 0
    _fail_all(world, ["sonarr"])

    vd.verify_services([("sonarr", "8989")], {})

    assert world.sleeps == [2, 4, 8, 1]  # 16 s pause shortened to the 1 s left before the probe deadline
    assert world.clock.now <= 20


def test_logs_are_skipped_once_the_deadline_is_spent(world):
    world.probe_cost = vd.VERIFY_DEADLINE_SECONDS + 1  # first round alone overruns
    _fail_all(world, ["sonarr"])

    row = vd.verify_services([("sonarr", "8989")], {})[0]

    assert row["status"] == vd.STATUS_FAIL
    assert "logs_tail" not in row
    assert world.log_timeouts == []
    assert world.sleeps == []  # and no retry round either


def test_logs_timeout_never_exceeds_the_time_left(world, monkeypatch):
    monkeypatch.setattr(vd, "VERIFY_DEADLINE_SECONDS", 30, raising=False)
    monkeypatch.setattr(vd, "_LOG_RESERVE_SECONDS", 15, raising=False)
    world.probe_cost = 12
    _fail_all(world, ["a", "b"])

    vd.verify_services([("a", "1"), ("b", "2")], {})

    assert world.log_timeouts and all(t <= 10 for t in world.log_timeouts)
    assert world.clock.now <= 30


def test_healthy_service_uses_no_budget_beyond_one_probe(world, monkeypatch):
    world.docker.inspect_states["sonarr"] = [True]
    monkeypatch.setattr(vd, "_http_responds", lambda port, timeout=2: True)

    row = vd.verify_services([("sonarr", "8989")], {})[0]

    assert row["status"] == vd.STATUS_OK
    assert world.sleeps == []
    assert world.clock.now == PROBE_COST


def test_retry_round_stops_probing_services_once_the_probe_deadline_passes_mid_round(world, monkeypatch):
    monkeypatch.setattr(vd, "VERIFY_DEADLINE_SECONDS", 40, raising=False)
    monkeypatch.setattr(vd, "_LOG_RESERVE_SECONDS", 10, raising=False)  # probes stop at t=30
    names = ["a", "b", "c", "d"]
    _fail_all(world, names)
    world.probe_cost = 0
    probed = []
    inner = vd._probe

    def counting_probe(svc, *a, **k):
        probed.append(svc)
        if len(probed) > len(names):  # first retry probe overruns the whole budget
            world.probe_cost = 40
        return inner(svc, *a, **k)

    monkeypatch.setattr(vd, "_probe", counting_probe)

    rows = vd.verify_services([(n, "1") for n in names], {})

    assert probed == names + ["a"]  # b, c, d are not re-probed after the clock passed t=30
    assert [r["status"] for r in rows] == [vd.STATUS_FAIL] * 4  # they keep their first result
    assert world.clock.now <= 40 + 40  # bounded by the one overrunning probe, not by every service

"""verify_deploy retries slow first boots with a bounded backoff and attaches
the container's log tail to FAIL rows.

Docker goes through the fake_docker boundary (inspect / logs answers are
scripted); the TCP probe is patched; `_sleep` is replaced so nothing waits.
"""

import os

import pytest

from src.modules import verify_deploy as vd
from tests.gui.fake_docker import FakeDocker


@pytest.fixture(autouse=True)
def isolated_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    for k in list(os.environ):
        if k.endswith("_PORT"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(vd, "_container_name", lambda svc: svc)


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker().install(monkeypatch)
    yield fake
    assert not fake.unexpected, f"unexpected subprocess calls: {fake.unexpected}"


@pytest.fixture
def sleeps(monkeypatch):
    recorded = []
    monkeypatch.setattr(vd, "_sleep", recorded.append)
    return recorded


def _http(monkeypatch, answers):
    """_http_responds answers from `answers` in order; the last one repeats."""
    seq = list(answers)
    calls = []

    def fake(port, timeout=2):
        calls.append(port)
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(vd, "_http_responds", fake)
    return calls


def test_slow_start_then_ok_is_pass(docker, sleeps, monkeypatch):
    docker.inspect_states["sonarr"] = [False, False, True]
    _http(monkeypatch, [False, True])

    report = vd.run_verification(selected_services=["sonarr"], print_report=False)

    row = report["services"][0]
    assert report["summary"] == "PASS"
    assert row["status"] == vd.STATUS_OK
    assert row["attempts"] == 4
    assert sleeps == list(vd.VERIFY_BACKOFF_SECONDS[:3])
    assert "logs_tail" not in row
    assert docker.commands("logs") == []


def test_persistent_failure_is_fail_with_log_tail(docker, sleeps):
    docker.inspect_states["sonarr"] = [False]
    docker.container_logs["sonarr"] = "".join(f"line {i}\n" for i in range(1, 31))

    report = vd.run_verification(selected_services=["sonarr"], print_report=False)

    row = report["services"][0]
    assert report["summary"] == "FAIL"
    assert row["status"] == vd.STATUS_FAIL
    assert row["logs_tail"].splitlines() == [f"line {i}" for i in range(11, 31)]
    assert [c.argv[1:] for c in docker.commands("logs")] == [["logs", "--tail", "20", "sonarr"]]
    assert sleeps == list(vd.VERIFY_BACKOFF_SECONDS)


def test_backoff_total_is_bounded_across_many_failing_services(docker, sleeps):
    names = ["sonarr", "radarr", "prowlarr"]
    for n in names:
        docker.inspect_states[n] = [False]

    report = vd.run_verification(selected_services=names, print_report=False)

    assert [r["status"] for r in report["services"]] == [vd.STATUS_FAIL] * 3
    assert sum(sleeps) == sum(vd.VERIFY_BACKOFF_SECONDS)


def test_healthy_service_is_probed_once_without_sleeping(docker, sleeps, monkeypatch):
    docker.inspect_states["sonarr"] = [True]
    _http(monkeypatch, [True])

    row = vd.verify_service("sonarr", "8989", {})

    assert row["status"] == vd.STATUS_OK
    assert row["attempts"] == 1
    assert sleeps == []


def test_port_closed_is_retried_then_warns_without_logs(docker, sleeps, monkeypatch):
    docker.inspect_states["sonarr"] = [True]
    # The container has log output, so attaching logs to a WARN row would show
    # up here (in the row and as a `docker logs` call), not only in the guard.
    docker.container_logs["sonarr"] = "ready\nlistening on a different port\n"
    calls = _http(monkeypatch, [False])

    row = vd.verify_service("sonarr", "8989", {})

    assert row["status"] == vd.STATUS_WARN
    assert len(calls) == 1 + len(vd.VERIFY_BACKOFF_SECONDS)
    assert sleeps == list(vd.VERIFY_BACKOFF_SECONDS)
    assert "logs_tail" not in row
    assert docker.commands("logs") == []


def test_documented_manual_step_is_not_retried(docker, sleeps):
    docker.inspect_states["kopia"] = [False]
    docker.container_logs["kopia"] = "waiting for repository init\n"
    md = {"auto_config_failures": ["kopia: repository initialization needs one manual step - run it"]}

    row = vd.verify_service("kopia", "51515", md)

    assert row["status"] == vd.STATUS_INFO
    assert sleeps == []
    assert "logs_tail" not in row
    assert docker.commands("logs") == []


def test_log_tail_failure_does_not_break_the_report(docker, sleeps, monkeypatch):
    import subprocess
    docker.inspect_states["sonarr"] = [False]
    run = subprocess.run

    def run_logs_fail(argv, *a, **k):
        if argv[1:2] == ["logs"]:
            raise OSError("docker went away")
        return run(argv, *a, **k)

    monkeypatch.setattr(subprocess, "run", run_logs_fail)

    row = vd.verify_service("sonarr", "8989", {})

    assert row["status"] == vd.STATUS_FAIL
    assert not row.get("logs_tail")


def test_report_table_shows_the_log_tail(docker, sleeps, capsys):
    docker.inspect_states["sonarr"] = [False]
    docker.container_logs["sonarr"] = "boom: cannot bind port\n"

    vd.run_verification(selected_services=["sonarr"], print_report=True)

    assert "boom: cannot bind port" in capsys.readouterr().out

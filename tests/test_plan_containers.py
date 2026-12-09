"""Build-order step 5 of the apply design: the container snapshot. `snapshot(containers=True)`
asks docker (read-only `docker ps -a`) which compose containers exist, and the plan lists
`start_container` for a service of a stack on disk whose container is not running. Docker is
the scripted fake: no real docker, and `ps` is the only call made.
"""
import pytest

from src.modules.current_state import snapshot
from src.modules.plan import START_CONTAINER, format_plan, make_plan
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker, records every call)
from tests.test_plan import _answer, _run, _tree, deploy  # noqa: F401  (deploy: fixture)

COMPOSE = "services:\n  sonarr:\n    image: x\n  radarr:\n    image: x\n"


@pytest.fixture
def stacked(deploy):  # noqa: F811
    stack = deploy / "stacks" / "media-pvr"
    stack.mkdir(parents=True)
    (stack / "docker-compose.yml").write_text(COMPOSE, encoding="utf-8")
    return deploy


def _kinds(plan):
    return sorted((c.kind, c.target) for c in plan.changes)


def test_snapshot_without_the_flag_never_calls_docker(stacked, docker):
    state = snapshot(str(stacked))
    assert state.containers is None and docker.calls == []


def test_snapshot_reads_the_containers_with_one_read_only_ps(stacked, docker):
    docker.containers = [("media-pvr", "sonarr", "running", "sonarr"), ("media-pvr", "radarr", "exited", "radarr")]
    state = snapshot(str(stacked), containers=True)
    assert [(c.project, c.service, c.state, c.is_up) for c in state.containers] == [
        ("media-pvr", "sonarr", "running", True), ("media-pvr", "radarr", "exited", False)]
    assert len(docker.calls) == 1 and docker.calls[0].argv[1:3] == ["ps", "-a"]


def test_all_running_plans_nothing(stacked, docker):
    docker.containers = [("media-pvr", "sonarr", "running", "sonarr"), ("media-pvr", "radarr", "restarting", "radarr")]
    plan = make_plan(_answer(stacked), snapshot(str(stacked), containers=True))
    assert plan.changes == []


def test_a_stopped_or_missing_container_is_planned_to_start(stacked, docker):
    docker.containers = [("media-pvr", "sonarr", "exited", "sonarr")]
    plan = make_plan(_answer(stacked), snapshot(str(stacked), containers=True))
    assert _kinds(plan) == [(START_CONTAINER, "radarr"), (START_CONTAINER, "sonarr")]
    details = {c.target: c.detail for c in plan.changes}
    assert details["sonarr"] == "start sonarr (stack 'media-pvr' is on disk but its container is exited)"
    assert details["radarr"] == "start radarr (stack 'media-pvr' is on disk but it has no container)"
    assert not any(c.destructive for c in plan.changes)
    lines = format_plan(plan)
    assert lines[0] == "Will start:" and "  - start radarr (stack 'media-pvr' is on disk but it has no container)" in lines


def test_a_container_of_another_project_does_not_count(stacked, docker):
    docker.containers = [("other", "sonarr", "running", "sonarr"), ("media-pvr", "radarr", "running", "radarr")]
    plan = make_plan(_answer(stacked), snapshot(str(stacked), containers=True))
    assert _kinds(plan) == [(START_CONTAINER, "sonarr")]


def test_a_service_being_removed_is_not_started(stacked, docker):
    docker.containers = [("media-pvr", "sonarr", "running", "sonarr")]
    plan = make_plan(_answer(stacked, ("sonarr",)), snapshot(str(stacked), containers=True))
    assert [c.kind for c in plan.changes] == ["remove_service"]


def test_unreachable_docker_is_unknown_not_stopped(stacked, docker):
    docker.daemon_down()
    state = snapshot(str(stacked), containers=True)
    assert state.containers is None
    assert make_plan(_answer(stacked), state).changes == []


def test_without_docker_installed_the_containers_are_unknown(stacked, monkeypatch):
    import subprocess

    def boom(*a, **k):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(subprocess, "run", boom)
    assert snapshot(str(stacked), containers=True).containers is None


def test_plan_command_exits_2_for_a_stopped_container_and_changes_nothing(stacked, monkeypatch, docker, capsys):
    docker.containers = [("media-pvr", "sonarr", "running", "sonarr")]
    before = _tree(stacked)
    assert _run(monkeypatch, "--plan") == 2
    assert "Will start:" in capsys.readouterr().out
    assert _tree(stacked) == before
    assert [c.argv[1] for c in docker.calls] == ["ps"]


def test_plan_fast_leaves_docker_alone(stacked, monkeypatch, docker, capsys):
    docker.containers = []
    assert _run(monkeypatch, "--plan", "--fast") == 0
    assert docker.calls == []


def test_plan_exit_0_when_everything_runs(stacked, monkeypatch, docker):
    docker.containers = [("media-pvr", "sonarr", "running", "sonarr"), ("media-pvr", "radarr", "running", "radarr")]
    assert _run(monkeypatch, "--plan") == 0

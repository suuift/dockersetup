"""Removing the last selected app of a stack must stop that stack on deploy.

Before, the stack's containers kept running and its compose file stayed, so a
later `docker compose up` (or the stack list) brought the removed apps back.
"""

import os

import pytest

from src.modules import compose_build, deploy_start
from src.utils import stack_ops
from src.utils.state import get_metadata, save_env_vars, set_metadata
from tests.gui.fake_docker import FakeDocker


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setattr(deploy_start.time, "sleep", lambda s: None)
    save_env_vars({"PUID": "1000", "PGID": "1000", "TZ": "UTC"}, file_path=str(tmp_path / ".env"))
    return tmp_path


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker().install(monkeypatch)
    yield fake
    assert not fake.unexpected, f"unexpected subprocess calls: {fake.unexpected}"


def build_and_deploy(selected):
    set_metadata({**get_metadata(), "selected_services": selected, "tier": "1"})
    assert compose_build.build_compose_stacks() is True
    assert deploy_start.deploy_stacks() is True


def downs(docker):
    return [c for c in docker.calls if c.argv[1:3] == ["compose", "-p"] and "down" in c.argv]


def test_stack_with_no_selected_app_is_stopped_and_its_compose_file_retired(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    stacks = deploy / "stacks"
    assert (stacks / "media-pvr" / "docker-compose.yml").exists()
    docker.calls.clear()

    build_and_deploy(["jellyfin"])  # sonarr (the whole media-pvr stack) removed

    calls = downs(docker)
    assert [c.argv[3] for c in calls] == ["media-pvr"]
    assert calls[0].argv[-2:] == ["down", "--remove-orphans"] and "-v" not in calls[0].argv
    assert not (stacks / "media-pvr").exists()
    retired = [p for p in (stacks / ".removed").iterdir()]
    assert len(retired) == 1 and retired[0].name.startswith("media-pvr-")
    assert (retired[0] / "docker-compose.yml").exists()
    assert (stacks / "media-server" / "docker-compose.yml").exists()


def test_the_stop_is_printed(deploy, docker, capsys):
    build_and_deploy(["sonarr", "jellyfin"])
    build_and_deploy(["jellyfin"])
    out = capsys.readouterr().out
    assert "media-pvr" in out and "Stopped and removed stack" in out and "sonarr" in out


def test_nothing_is_stopped_when_every_stack_is_still_selected(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    docker.calls.clear()
    build_and_deploy(["sonarr", "jellyfin"])
    assert downs(docker) == []
    assert not (deploy / "stacks" / ".removed").exists()


def test_an_empty_selection_never_retires_every_stack(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    docker.calls.clear()
    set_metadata({**get_metadata(), "selected_services": []})
    compose_build.build_compose_stacks()
    assert get_metadata()["generated_stacks"] == []
    assert deploy_start.deploy_stacks() is True
    assert downs(docker) == []
    assert (deploy / "stacks" / "media-pvr" / "docker-compose.yml").exists()
    assert (deploy / "stacks" / "media-server" / "docker-compose.yml").exists()
    assert not (deploy / "stacks" / ".removed").exists()


def test_retire_stale_stacks_refuses_an_empty_active_list_directly(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    docker.calls.clear()
    messages = []
    assert stack_ops.retire_stale_stacks(str(deploy), [], progress_cb=messages.append) == ([], [])
    assert downs(docker) == [] and (deploy / "stacks" / "media-pvr").exists()
    assert any("empty" in m.lower() for m in messages)


def test_failed_down_keeps_the_folder_for_the_next_run(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    docker.compose_down_fails("media-pvr")
    build_and_deploy(["jellyfin"])
    assert (deploy / "stacks" / "media-pvr" / "docker-compose.yml").exists()
    assert not (deploy / "stacks" / ".removed").exists()


def test_metadata_without_a_stack_list_stops_nothing(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    docker.calls.clear()
    md = dict(get_metadata())
    md.pop("generated_stacks")
    set_metadata(md)
    deploy_start.deploy_stacks()
    assert downs(docker) == []
    assert (deploy / "stacks" / "media-pvr").exists()


def test_a_folder_we_did_not_generate_is_left_alone(deploy, docker):
    foreign = deploy / "stacks" / "my-own"
    foreign.mkdir(parents=True)
    (foreign / "docker-compose.yml").write_text("services:\n  x:\n    image: x\n", encoding="utf-8")
    build_and_deploy(["jellyfin"])
    assert downs(docker) == [] and foreign.exists()


def test_retired_folders_are_skipped_by_teardown_all_stacks(deploy, docker):
    build_and_deploy(["sonarr", "jellyfin"])
    build_and_deploy(["jellyfin"])
    docker.calls.clear()
    ok, failed = stack_ops.teardown_all_stacks(str(deploy))
    assert ok and failed == []
    assert [c.stack for c in docker.calls] == ["media-server"]


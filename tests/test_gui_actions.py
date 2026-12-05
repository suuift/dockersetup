"""Tests for src/gui/actions.py (GUI wrappers around uninstall / force-update).

The filesystem work runs for real against tmp_path; only the docker
subprocess boundary is mocked.
"""

import json
import os
from unittest.mock import MagicMock

import pytest

from src.gui import actions
from src.utils import stack_ops
from src.utils.state import MANAGED_BY_MARKER


@pytest.fixture(autouse=True)
def isolated_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))


def _make_deployment(root, managed=True, with_env=True, stacks=("sonarr", "radarr")):
    root.mkdir(parents=True, exist_ok=True)
    meta = {"managed_by": MANAGED_BY_MARKER} if managed else {"something": "else"}
    (root / ".metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    if with_env:
        (root / ".env").write_text("HTTP_PASSWORD=secret\n", encoding="utf-8")
    for s in stacks:
        d = root / "stacks" / s
        d.mkdir(parents=True)
        (d / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# is_managed_deployment
# ---------------------------------------------------------------------------

def test_managed_true_with_marker(tmp_path):
    _make_deployment(tmp_path / "d")
    assert actions.is_managed_deployment(str(tmp_path / "d")) is True


def test_managed_false_without_metadata_file(tmp_path):
    (tmp_path / "d").mkdir()
    assert actions.is_managed_deployment(str(tmp_path / "d")) is False


def test_managed_false_with_wrong_or_missing_marker(tmp_path):
    _make_deployment(tmp_path / "d", managed=False)
    assert actions.is_managed_deployment(str(tmp_path / "d")) is False


def test_managed_false_with_corrupt_json(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / ".metadata.json").write_text("{not json", encoding="utf-8")
    assert actions.is_managed_deployment(str(d)) is False


# ---------------------------------------------------------------------------
# uninstall_all
# ---------------------------------------------------------------------------

def test_uninstall_rejects_dir_without_stacks(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / ".metadata.json").write_text(json.dumps({"managed_by": MANAGED_BY_MARKER}))
    ok, msg = actions.uninstall_all(str(d), remove_volumes=False)
    assert ok is False
    assert "valid DockerSetup directory" in msg
    assert (d / ".metadata.json").exists()


def test_uninstall_rejects_unmanaged_dir_and_deletes_nothing(tmp_path):
    d = _make_deployment(tmp_path / "d", managed=False)
    ok, msg = actions.uninstall_all(str(d), remove_volumes=True)
    assert ok is False
    assert "valid DockerSetup directory" in msg
    assert (d / "stacks" / "sonarr").exists()
    assert (d / ".env").exists()


def test_uninstall_docker_offline_removes_stacks_metadata_keeps_env_and_backup(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d")
    monkeypatch.setattr(actions, "is_docker_online", lambda: False)
    teardown = MagicMock()
    monkeypatch.setattr(actions, "teardown_all_stacks", teardown)
    logs = []

    ok, msg = actions.uninstall_all(str(d), remove_volumes=False, log=logs.append)

    assert ok is True
    assert "Uninstall complete" in msg
    teardown.assert_not_called()
    assert not (d / "stacks").exists()
    assert not (d / ".metadata.json").exists()
    # .env is preserved and a backup written next to it
    assert (d / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=secret\n"
    assert (d / ".env.bak").read_text(encoding="utf-8") == "HTTP_PASSWORD=secret\n"
    assert any("Docker daemon is not running" in m for m in logs)
    assert any("Saved backup" in m for m in logs)


def test_uninstall_without_env_skips_backup(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d", with_env=False)
    monkeypatch.setattr(actions, "is_docker_online", lambda: False)
    ok, _ = actions.uninstall_all(str(d), remove_volumes=False)
    assert ok is True
    assert not (d / ".env.bak").exists()


@pytest.mark.parametrize("remove_volumes", [True, False])
def test_uninstall_docker_online_forwards_remove_volumes(tmp_path, monkeypatch, remove_volumes):
    d = _make_deployment(tmp_path / "d")
    monkeypatch.setattr(actions, "is_docker_online", lambda: True)
    teardown = MagicMock(return_value=(True, []))
    monkeypatch.setattr(actions, "teardown_all_stacks", teardown)

    ok, _ = actions.uninstall_all(str(d), remove_volumes=remove_volumes)

    assert ok is True
    teardown.assert_called_once()
    assert teardown.call_args.args[0] == os.path.abspath(str(d))
    assert teardown.call_args.kwargs["remove_volumes"] is remove_volumes
    assert not (d / "stacks").exists()


def test_uninstall_failed_teardown_leaves_everything_in_place(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d")
    monkeypatch.setattr(actions, "is_docker_online", lambda: True)
    monkeypatch.setattr(actions, "teardown_all_stacks", lambda *a, **k: (False, ["radarr"]))

    ok, msg = actions.uninstall_all(str(d), remove_volumes=True)

    assert ok is False
    assert "radarr" in msg
    assert (d / "stacks" / "sonarr").exists()
    assert (d / ".metadata.json").exists()


def test_uninstall_delete_error_is_reported_not_raised(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d")
    monkeypatch.setattr(actions, "is_docker_online", lambda: False)

    def boom(*a, **k):
        raise OSError("locked")

    monkeypatch.setattr(actions, "delete_stack_directories", boom)
    ok, msg = actions.uninstall_all(str(d), remove_volumes=False)
    assert ok is False
    assert "Error during file deletion" in msg and "locked" in msg
    assert (d / ".metadata.json").exists()


def test_uninstall_backup_failure_does_not_abort(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d")
    monkeypatch.setattr(actions, "is_docker_online", lambda: False)

    def boom(*a, **k):
        raise PermissionError("nope")

    monkeypatch.setattr(actions.shutil, "copy2", boom)
    logs = []
    ok, _ = actions.uninstall_all(str(d), remove_volumes=False, log=logs.append)
    assert ok is True
    assert any("Could not create .env backup" in m for m in logs)


# ---------------------------------------------------------------------------
# force_update_all (real stack_ops logic, docker subprocess mocked)
# ---------------------------------------------------------------------------

def test_force_update_without_stacks_dir(tmp_path):
    logs = []
    ok, failed = actions.force_update_all(str(tmp_path), log=logs.append)
    assert (ok, failed) == (False, [])
    assert any("No stacks directory" in m for m in logs)


def test_force_update_runs_compose_per_stack_and_reports_failures(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d", stacks=("alpha", "beta", "gamma"))
    # A directory without a compose file and a stray file must both be skipped.
    (d / "stacks" / "empty").mkdir()
    (d / "stacks" / "note.txt").write_text("x")
    calls = []

    def fake_run(args, cwd=None, **kw):
        calls.append((args, os.path.basename(cwd)))
        proc = MagicMock()
        proc.returncode = 1 if os.path.basename(cwd) == "beta" else 0
        proc.stderr = b"pull failed"
        return proc

    monkeypatch.setattr(stack_ops.subprocess, "run", fake_run)
    logs = []

    ok, failed = actions.force_update_all(str(d), log=logs.append)

    assert [name for _, name in calls] == ["alpha", "beta", "gamma"]
    assert all(a[:3] == ["docker", "compose", "up"] and "--pull" in a for a, _ in calls)
    assert ok is False
    assert failed == ["beta"]
    assert any("Failed to update stack 'beta': pull failed" in m for m in logs)
    assert any("Stack 'alpha' updated" in m for m in logs)


def test_force_update_all_ok(tmp_path, monkeypatch):
    d = _make_deployment(tmp_path / "d", stacks=("alpha",))
    proc = MagicMock(returncode=0, stderr=b"")
    monkeypatch.setattr(stack_ops.subprocess, "run", lambda *a, **k: proc)
    assert actions.force_update_all(str(d)) == (True, [])

"""state.py hardening: icacls list-form, atomic writes, corrupt-metadata backup."""

import glob
import os
import subprocess

import pytest

from src.utils import state


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "get_deploy_dir", lambda: str(tmp_path))
    return tmp_path


def test_icacls_uses_list_form_without_shell(tmp_path, monkeypatch):
    target = tmp_path / "secret"
    target.write_text("x")
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(state.platform, "system", lambda: "Windows")
    monkeypatch.setattr(state.subprocess, "run", fake_run)
    state.restrict_file_permissions(str(target))
    assert isinstance(seen["cmd"], list) and seen["cmd"][0] == "icacls"
    assert str(target) in seen["cmd"]
    assert not seen["kwargs"].get("shell")


def test_icacls_failure_logged_at_warn(tmp_path, monkeypatch):
    target = tmp_path / "secret"
    target.write_text("x")
    logs = []
    monkeypatch.setattr(state.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        state.subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 5, "", "Access is denied"),
    )
    monkeypatch.setattr(state, "write_log", lambda msg, level="INFO": logs.append((level, msg)))
    state.restrict_file_permissions(str(target))
    assert any(lvl == "WARN" and "Access is denied" in msg for lvl, msg in logs)


def test_set_metadata_roundtrip_leaves_no_temp_files(deploy):
    state.set_metadata({"a": 1})
    state.clear_metadata_cache()
    assert state.get_metadata()["a"] == 1
    assert state.get_metadata()["managed_by"] == state.MANAGED_BY_MARKER
    assert glob.glob(str(deploy / "*.tmp")) == []


def test_atomic_write_failure_keeps_original(deploy, monkeypatch):
    env = deploy / ".env"
    env.write_text("A=1\n")

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(state.os, "replace", boom)
    with pytest.raises(OSError):
        state.set_env_var("A", "2", str(env))
    assert env.read_text() == "A=1\n"
    assert glob.glob(str(deploy / "*.tmp")) == []


def test_env_writes_update_and_append(deploy):
    env = str(deploy / ".env")
    state.set_env_var("A", "1", env)
    state.set_env_var("B", "2", env)
    state.set_env_var("A", "3", env)
    state.save_env_vars({"B": "4", "C": "5"}, env)
    assert sorted(open(env, encoding="utf-8").read().split()) == ["A=3", "B=4", "C=5"]
    assert glob.glob(str(deploy / "*.tmp")) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_env_and_metadata_created_0600(deploy):
    env = deploy / ".env"
    state.set_env_var("A", "1", str(env))
    state.set_metadata({})
    assert (os.stat(env).st_mode & 0o777) == 0o600
    assert (os.stat(state.get_metadata_path()).st_mode & 0o777) == 0o600


def test_corrupt_metadata_backed_up_not_overwritten(deploy, monkeypatch):
    logs = []
    monkeypatch.setattr(state, "write_log", lambda msg, level="INFO": logs.append((level, msg)))
    meta = deploy / ".metadata.json"
    meta.write_text("{not json", encoding="utf-8")
    assert state.get_metadata() == {}
    backups = glob.glob(str(deploy / ".metadata.json.corrupt-*"))
    assert len(backups) == 1
    assert open(backups[0], encoding="utf-8").read() == "{not json"
    assert any(lvl == "WARN" and "corrupt" in msg for lvl, msg in logs)
    # A later save must not destroy the backup.
    state.set_metadata({"x": 1})
    assert os.path.exists(backups[0])


def test_non_object_metadata_treated_as_corrupt(deploy):
    (deploy / ".metadata.json").write_text("[1, 2]", encoding="utf-8")
    assert state.get_metadata() == {}
    assert len(glob.glob(str(deploy / ".metadata.json.corrupt-*"))) == 1

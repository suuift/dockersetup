"""G4: on Linux, continue in this run after `usermod -aG docker` (sg docker re-run)
instead of requiring a re-login. sg, subprocess, which and geteuid are mocked;
nothing here may touch the real machine."""
import os
import sys
import pytest
from unittest.mock import MagicMock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# --- G4: Linux continues in this run after usermod -aG docker --------------------

@pytest.fixture
def as_user(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(preflight, "_DOCKER_GROUP_ADDED", True)
    monkeypatch.delenv(preflight.SG_REEXEC_ENV, raising=False)
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml"])
    monkeypatch.setenv("DS_HEADLESS", "false")  # a successful re-run sets it to true; monkeypatch undoes that
    return preflight


def test_g4_reruns_under_the_docker_group_and_exits_with_its_status(as_user, monkeypatch):
    preflight = as_user
    monkeypatch.setattr(preflight.shutil, "which", lambda n: "/usr/bin/sg" if n == "sg" else None)
    run = MagicMock(return_value=MagicMock(returncode=3))
    monkeypatch.setattr(preflight.subprocess, "run", run)

    with pytest.raises(SystemExit) as exit_info:
        preflight._continue_with_docker_group()

    assert exit_info.value.code == 3
    cmd = run.call_args[0][0]
    assert cmd[:3] == ["/usr/bin/sg", "docker", "-c"]
    assert "--config" in cmd[3] and "a.yml" in cmd[3]
    assert run.call_args[1]["env"][preflight.SG_REEXEC_ENV] == "1"


def test_g4_the_rerun_does_not_rerun_again(as_user, monkeypatch):
    preflight = as_user
    monkeypatch.setenv(preflight.SG_REEXEC_ENV, "1")
    run = MagicMock()
    monkeypatch.setattr(preflight.subprocess, "run", run)
    preflight._continue_with_docker_group()
    run.assert_not_called()


def test_g4_nothing_to_do_without_a_fresh_group_change_or_as_root(as_user, monkeypatch):
    preflight = as_user
    run = MagicMock()
    monkeypatch.setattr(preflight.subprocess, "run", run)
    monkeypatch.setattr(preflight, "_DOCKER_GROUP_ADDED", False)
    preflight._continue_with_docker_group()
    monkeypatch.setattr(preflight, "_DOCKER_GROUP_ADDED", True)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    preflight._continue_with_docker_group()
    run.assert_not_called()


def test_g4_without_sg_it_stops_with_relogin_advice_and_registers_a_resume(as_user, monkeypatch):
    preflight = as_user
    monkeypatch.setattr(preflight.shutil, "which", lambda n: None)
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("AUTO_INSTALL", "true")
    registered = []
    monkeypatch.setattr(preflight, "register_resume", lambda: registered.append(1) or True)
    with pytest.raises(RuntimeError, match="log out and back in"):
        preflight._continue_with_docker_group()
    assert registered == [1]


def test_g4_off_the_main_thread_it_does_not_exit_the_process(as_user, monkeypatch):
    import threading
    preflight = as_user
    monkeypatch.setattr(preflight.shutil, "which", lambda n: "/usr/bin/sg")
    monkeypatch.setenv("AUTO_INSTALL", "false")
    run = MagicMock()
    monkeypatch.setattr(preflight.subprocess, "run", run)
    seen = []

    def worker():
        try:
            preflight._continue_with_docker_group()
        except BaseException as e:  # noqa: BLE001 - record whatever the worker raised
            seen.append(e)

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert len(seen) == 1 and isinstance(seen[0], RuntimeError)
    run.assert_not_called()


def test_g4_full_preflight_installs_docker_then_continues_under_sg(monkeypatch):
    """Docker missing -> install script -> usermod -> this run is re-run under `sg docker`
    (nothing real: which/subprocess/geteuid are all mocked)."""
    from src.modules import preflight
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(preflight, "_DOCKER_GROUP_ADDED", False)
    monkeypatch.delenv(preflight.SG_REEXEC_ENV, raising=False)
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml"])
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.setenv("DS_HEADLESS", "true")  # undone by monkeypatch after the re-run
    monkeypatch.setenv("AUTO_INSTALL", "true")
    monkeypatch.setenv("USER", "alice")
    monkeypatch.delenv("SUDO_USER", raising=False)
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(preflight, "_detect_linux_distro", lambda: "ubuntu")
    installed = {"docker": False}

    def which(name):
        if name == "docker":
            return "/usr/bin/docker" if installed["docker"] else None
        return {"curl": "/usr/bin/curl", "sg": "/usr/bin/sg"}.get(name)

    calls = []

    def run(cmd, **kw):
        calls.append(list(cmd))
        if cmd[0] == "sudo" and "get-docker.sh" in cmd[-1]:
            installed["docker"] = True
        return MagicMock(returncode=0)

    monkeypatch.setattr(preflight.shutil, "which", which)
    monkeypatch.setattr(preflight.subprocess, "run", run)

    with pytest.raises(SystemExit) as exit_info:
        preflight.run_system_preflight()

    assert exit_info.value.code == 0
    assert ["sudo", "usermod", "-aG", "docker", "alice"] in calls
    assert calls[-1][:3] == ["/usr/bin/sg", "docker", "-c"]
    assert not any(c[:2] == ["docker", "info"] for c in calls)  # never probed the socket without the group

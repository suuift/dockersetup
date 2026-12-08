"""C3: Kopia repository init runs through the docker exec boundary (no real docker)."""
import os
import subprocess

import pytest

from src.apps import stitch_helpers
from src.modules.verify_deploy import _is_action_needed
from src.utils.state import set_metadata
from tests.scripted_docker import docker  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("DS_HEADLESS", "true")
    for key in ("PLEX_TOKEN", "KOPIA_PASSWORD", "HTTP_USERNAME", "HTTP_PASSWORD", "DEPLOY_TIER"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def _run_kopia(deploy_dir):
    from src.apps.kopia import KopiaApp
    return KopiaApp().run_stitching({}, str(deploy_dir), lambda *a, **k: None)


@pytest.fixture
def kopia_env(monkeypatch, docker, tmp_path):
    monkeypatch.setenv("KOPIA_PASSWORD", "kopia-secret-123")
    set_metadata({"selected_services": ["kopia"]})
    docker.when(_is_status, 1)                         # `kopia repository status`: not connected
    return tmp_path


def _is_status(args):
    return args[:1] == ["exec"] and args[-2:] == ["repository", "status"]


def _is_setup(args):
    return args[:1] == ["exec"] and args[-1] == "/app/config/kopia-setup.sh"


def _execs(docker):
    return [c.argv for c in docker.commands("exec")]


def test_kopia_runs_setup_script_non_interactively(kopia_env, docker):
    results = _run_kopia(kopia_env)

    assert stitch_helpers.pop_failures() == []
    assert any("initialised" in r.lower() or "initialized" in r.lower() for r in results)
    execs = _execs(docker)
    setup = [a for a in execs if _is_setup(a[1:])]
    assert len(setup) == 1
    for argv in execs:
        assert "-it" not in argv and "-t" not in argv and "-i" not in argv
        assert not any("kopia-secret-123" in a for a in argv)       # secret never on the command line
    assert "KOPIA_PASSWORD" in setup[0]                              # forwarded by name (-e KOPIA_PASSWORD)
    setup_idx = docker.calls.index(next(c for c in docker.calls if c.argv == setup[0]))
    assert docker.envs[setup_idx]["KOPIA_PASSWORD"] == "kopia-secret-123"
    # the running server only opens the repository at start-up
    assert docker.commands("restart") and docker.commands("restart")[0].argv[-1] == "kopia"


def test_kopia_skips_init_when_repository_already_exists(kopia_env, docker):
    docker.rules.clear()
    docker.when(_is_status, 0)                         # `kopia repository status` succeeds
    results = _run_kopia(kopia_env)

    assert stitch_helpers.pop_failures() == []
    assert not any(a[-1] == "/app/config/kopia-setup.sh" for a in _execs(docker))
    assert docker.commands("restart") == []
    assert any("already" in r.lower() for r in results)


def test_kopia_records_action_needed_only_when_init_fails(kopia_env, docker):
    docker.when(_is_setup, 1)                          # the setup script fails
    _run_kopia(kopia_env)

    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    assert "kopia: repository initialization needs one manual step" in failures[0]
    assert _is_action_needed(failures[0]) is True
    assert docker.commands("restart") == []


def test_kopia_records_action_needed_when_docker_is_unreachable(kopia_env, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(subprocess, "run", boom)
    _run_kopia(kopia_env)

    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1 and "manual step" in failures[0]


def test_kopia_compose_passes_repository_password_to_the_server():
    """persist-credentials is off in the image, so `kopia server start` can only
    reopen the freshly created repository if KOPIA_PASSWORD is in its env."""
    from src.apps.kopia import KopiaApp
    assert "KOPIA_PASSWORD: $KOPIA_PASSWORD" in KopiaApp().get_compose_template()


CONFIG_FILE = "--config-file=/app/config/repository.config"


def test_kopia_exec_commands_use_the_servers_config_file_explicitly(kopia_env, docker):
    """The server keeps its repository in /app/config/repository.config; an exec
    that relied on the image's default config path could connect somewhere else
    and then report "not connected" or create a second repository."""
    _run_kopia(kopia_env)

    status = next(a for a in _execs(docker) if _is_status(a[1:]))
    assert CONFIG_FILE in status
    script = open(os.path.join(kopia_env, "appdata", "kopia", "config", "kopia-setup.sh"), encoding="utf-8").read()
    kopia_lines = [l for l in script.splitlines() if l.startswith("kopia ")]
    assert kopia_lines and all(CONFIG_FILE in l for l in kopia_lines)
    from src.apps.kopia import KopiaApp
    assert CONFIG_FILE in KopiaApp().get_compose_template()

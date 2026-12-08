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


def _is_snapshot(args):
    return args[:1] == ["exec"] and "/app/config/kopia-snapshot.sh" in args[-1]


def test_first_snapshot_is_detached_and_not_part_of_the_awaited_setup(kopia_env, docker):
    """A first snapshot of a large appdata can outlast any exec timeout; the repo
    create/connect is what has to succeed, the snapshot just runs in the background."""
    results = _run_kopia(kopia_env)

    cfg = os.path.join(kopia_env, "appdata", "kopia", "config")
    setup = open(os.path.join(cfg, "kopia-setup.sh"), encoding="utf-8").read()
    assert "snapshot create" not in setup
    snap = open(os.path.join(cfg, "kopia-snapshot.sh"), encoding="utf-8").read()
    assert "snapshot create /source/appdata" in snap and "snapshot create /source/env/.env" in snap
    with open(os.path.join(cfg, "kopia-snapshot.sh"), "rb") as f:
        assert b"\r" not in f.read()

    execs = _execs(docker)
    snapshots = [a for a in execs if _is_snapshot(a[1:])]
    assert len(snapshots) == 1 and "-d" in snapshots[0]                  # detached: not awaited
    assert "-it" not in snapshots[0] and "-t" not in snapshots[0]
    assert "KOPIA_PASSWORD" in snapshots[0]
    # after the server restart (a restart would kill a detached exec) and after the setup script
    order = [c.argv for c in docker.calls]
    assert order.index(snapshots[0]) > order.index(docker.commands("restart")[0].argv)
    assert stitch_helpers.pop_failures() == []
    assert any("snapshot" in r.lower() and "background" in r.lower() for r in results)


def test_snapshot_start_failure_is_not_a_setup_failure(kopia_env, docker):
    docker.when(_is_snapshot, 1)
    results = _run_kopia(kopia_env)

    assert stitch_helpers.pop_failures() == []
    assert any("Initialized the Kopia repository" in r for r in results)


def test_snapshot_start_timeout_is_not_a_setup_failure(kopia_env, docker, monkeypatch):
    real_run = subprocess.run

    def run(argv, *a, **k):
        if _is_snapshot(list(argv)[1:]):
            raise subprocess.TimeoutExpired(argv, 60)
        return real_run(argv, *a, **k)
    monkeypatch.setattr(subprocess, "run", run)
    _run_kopia(kopia_env)

    assert stitch_helpers.pop_failures() == []


def test_setup_script_applies_the_daily_snapshot_interval(kopia_env):
    """snapshot-policy.json says 86400 s, but only kopia-setup.sh reaches kopia: the
    interval has to be on the `policy set --global` line or the server never
    snapshots on a schedule (`--snapshot-interval` is a Go duration flag)."""
    _run_kopia(kopia_env)

    cfg = os.path.join(kopia_env, "appdata", "kopia", "config")
    script = open(os.path.join(cfg, "kopia-setup.sh"), encoding="utf-8").read()
    # as sh reads it: continuation lines joined, so a dropped backslash is caught
    logical = script.replace("\\\n", " ").splitlines()
    policy_set = next(l for l in logical if "policy set --global" in l)
    assert "--snapshot-interval=24h" in policy_set and "--keep-monthly=6" in policy_set
    import json
    assert json.load(open(os.path.join(cfg, "snapshot-policy.json"), encoding="utf-8"))["scheduling"]["intervalSeconds"] == 86400


SNAPSHOT_LOG = "/app/logs/dockersetup-first-snapshot.log"


def test_detached_snapshot_output_goes_to_a_log_under_the_mounted_logs_dir(kopia_env, docker):
    """`docker exec -d` discards stdout/stderr, so a failing first snapshot would
    leave no trace; the output goes to a file in the mounted /app/logs, and the
    results line names where to find it."""
    from src.apps.kopia import KopiaApp
    assert "appdata/kopia/logs:/app/logs" in KopiaApp().get_compose_template().replace("$DOCKERDIR/", "")
    results = _run_kopia(kopia_env)

    snap = next(a for a in _execs(docker) if _is_snapshot(a[1:]))
    assert "-d" in snap and snap[-3] == "sh" and snap[-2] == "-c"
    assert f">>{SNAPSHOT_LOG} 2>&1" in snap[-1] and "sh /app/config/kopia-snapshot.sh" in snap[-1]
    assert any("appdata/kopia/logs/dockersetup-first-snapshot.log" in r for r in results)


def test_manual_action_needed_text_names_the_snapshot_log(kopia_env, docker):
    docker.when(_is_setup, 1)
    _run_kopia(kopia_env)

    failure = stitch_helpers.pop_failures()[0]
    assert "dockersetup-first-snapshot.log" in failure


def _is_policy_set(args):
    return args[:1] == ["exec"] and "policy" in args and "set" in args


def test_existing_repository_still_gets_the_global_policy_and_interval(kopia_env, docker):
    """Older installs created the repository before the daily interval existed;
    the already-connected path must still apply retention + --snapshot-interval."""
    docker.rules.clear()
    docker.when(_is_status, 0)
    _run_kopia(kopia_env)

    policy = [c for c in docker.commands("exec") if _is_policy_set(c.argv[1:])]
    assert len(policy) == 1
    argv = policy[0].argv
    assert "--snapshot-interval=24h" in argv and "--keep-monthly=6" in argv and "--global" in argv
    assert CONFIG_FILE in argv and "KOPIA_PASSWORD" in argv
    assert not any("kopia-secret-123" in a for a in argv)
    idx = docker.calls.index(policy[0])
    assert docker.envs[idx]["KOPIA_PASSWORD"] == "kopia-secret-123"
    assert "-it" not in argv and "-t" not in argv and "-i" not in argv
    assert not any(a[-1] == "/app/config/kopia-setup.sh" for a in _execs(docker))
    assert stitch_helpers.pop_failures() == []


def test_failed_policy_apply_on_existing_repository_is_not_a_setup_failure(kopia_env, docker):
    docker.rules.clear()
    docker.when(_is_status, 0)
    docker.when(_is_policy_set, 1)
    results = _run_kopia(kopia_env)

    assert stitch_helpers.pop_failures() == []
    assert any("already" in r.lower() for r in results)


def test_manual_text_tells_how_to_run_the_snapshot_and_where_its_output_goes(kopia_env, docker):
    docker.when(_is_setup, 1)
    _run_kopia(kopia_env)

    msg = stitch_helpers.pop_failures()[0]
    assert "kopia-snapshot.sh" in msg
    assert "did not start" in msg and "terminal" in msg
    assert "dockersetup-first-snapshot.log" in msg

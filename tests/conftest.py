"""Shared test isolation.

Several src modules keep module-level caches (metadata/env state, the loaded
app registry, stitch-helper accumulators). Under pytest-randomly's shuffled
ordering, state leaked by one test can poison another (e.g. the cached
.metadata.json dict, or app instances mutated in place by
test_port_conflict_resolution). Reset all of it around every test so the
suite passes under any seed.
"""

import pytest


@pytest.fixture(autouse=True)
def reset_module_state():
    from src.utils import state
    from src.apps import loader, stitch_helpers

    def _reset():
        state._metadata_cache = None
        state._env_cache.clear()
        loader._loaded_apps.clear()
        stitch_helpers._stitch_failures.clear()
        stitch_helpers._seed_opt_in_cache = None

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def restore_logger_state():
    """A run that clears its log (write_log(clear=True), as main() does) drops the file handler
    and set_log_path moves the log: without this the next test's log lines never reach its own
    setup.log. Put the logger back the way the test found it."""
    from src.utils import logger

    saved = (logger._custom_log_path, logger._file_handler, list(logger._logger.handlers))
    yield
    for h in list(logger._logger.handlers):
        if h not in saved[2]:
            logger._logger.removeHandler(h)
            h.close()
    for h in saved[2]:
        if h not in logger._logger.handlers:
            logger._logger.addHandler(h)
    logger._custom_log_path, logger._file_handler = saved[0], saved[1]


@pytest.fixture(autouse=True)
def no_verify_backoff_waits(monkeypatch):
    """verify_deploy pauses between probe rounds; no test may really wait.
    Tests that assert on the pauses replace this with a recorder."""
    from src.modules import verify_deploy

    monkeypatch.setattr(verify_deploy, "_sleep", lambda seconds: None)


@pytest.fixture(autouse=True, scope="session")
def block_real_docker_session(tmp_path_factory):
    """The owner's real Docker must be unreachable from every test: DOCKER_HOST
    points at a dead address and a `docker` shim that exits 97 comes first on
    PATH, so a leak past the mocks fails loudly and harmlessly."""
    from tests.docker_block import block_real_docker

    overrides = block_real_docker(tmp_path_factory.mktemp("docker-shim"))
    mp = pytest.MonkeyPatch()
    for key, value in overrides.items():
        mp.setenv(key, value)
    yield
    mp.undo()


_docker_guard = None


@pytest.fixture(autouse=True, scope="session")
def real_docker_popen_guard():
    """Python-boundary layer: subprocess.Popen refuses docker / docker.exe
    (the PATH shim is bypassed by CreateProcess on Windows). Any hit fails the
    session at teardown even if the code under test swallowed the error."""
    global _docker_guard
    from tests.docker_block import DockerGuard

    _docker_guard = DockerGuard().install()
    yield _docker_guard
    _docker_guard.uninstall()
    assert not _docker_guard.hits, f"real docker was invoked: {_docker_guard.hits}"


@pytest.fixture
def docker_guard(real_docker_popen_guard):
    return real_docker_popen_guard


_host_guard = None


@pytest.fixture(autouse=True, scope="session")
def host_action_guard():
    """No test may reach real elevation (UAC), the network self-update, a console
    prompt (input / questionary) or the real GUI window (tests/host_block.py).
    A hit raises HostActionBlocked at the call and fails the session at teardown."""
    global _host_guard
    from tests.host_block import HostGuard

    _host_guard = HostGuard().install()
    yield _host_guard
    _host_guard.uninstall()
    assert not _host_guard.hits, f"a test reached a blocked host action: {_host_guard.hits}"


@pytest.fixture
def host_guard(host_action_guard):
    return host_action_guard


def pytest_terminal_summary(terminalreporter):
    if _docker_guard is not None:
        terminalreporter.write_line(f"real-docker guard hits: {len(_docker_guard.hits)}")
    if _host_guard is not None:
        terminalreporter.write_line(f"host-action guard hits: {len(_host_guard.hits)}")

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

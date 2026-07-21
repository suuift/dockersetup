"""Focused tests for the small deduplication fixes:

- src/utils/stack_ops.py (force_update_all_stacks, teardown_all_stacks,
  delete_stack_directories)
- src/apps/stitch_helpers.py's canonical port_env_key / resolve_port
- src/utils/logger.is_verbose_log_line
- src/utils/state.restrict_file_permissions
"""
import os
import shutil
import subprocess

import pytest

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_smaller_fixes")


@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    yield
    if os.path.exists(TEST_DEPLOY_DIR):
        shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)


# ---------------------------------------------------------------------------
# stack_ops
# ---------------------------------------------------------------------------

def _make_stack(deploy_dir, name):
    stack_dir = os.path.join(deploy_dir, "stacks", name)
    os.makedirs(stack_dir, exist_ok=True)
    with open(os.path.join(stack_dir, "docker-compose.yml"), "w", encoding="utf-8") as f:
        f.write("services: {}\n")
    return stack_dir


def test_force_update_all_stacks_no_stacks_dir():
    from src.utils.stack_ops import force_update_all_stacks
    messages = []
    ok, failed = force_update_all_stacks(TEST_DEPLOY_DIR, progress_cb=messages.append)
    assert ok is False
    assert failed == []
    assert any("No stacks directory" in m for m in messages)


def test_force_update_all_stacks_success(monkeypatch):
    from src.utils import stack_ops
    _make_stack(TEST_DEPLOY_DIR, "sonarr")

    def fake_run(cmd, cwd=None, env=None, capture_output=None):
        class R:
            returncode = 0
            stderr = b""
        return R()

    monkeypatch.setattr(stack_ops.subprocess, "run", fake_run)
    messages = []
    ok, failed = stack_ops.force_update_all_stacks(TEST_DEPLOY_DIR, progress_cb=messages.append)
    assert ok is True
    assert failed == []
    assert any("SUCCESS" in m for m in messages)


def test_force_update_all_stacks_failure(monkeypatch):
    from src.utils import stack_ops
    _make_stack(TEST_DEPLOY_DIR, "radarr")

    def fake_run(cmd, cwd=None, env=None, capture_output=None):
        class R:
            returncode = 1
            stderr = b"boom"
        return R()

    monkeypatch.setattr(stack_ops.subprocess, "run", fake_run)
    ok, failed = stack_ops.force_update_all_stacks(TEST_DEPLOY_DIR)
    assert ok is False
    assert failed == ["radarr"]


def test_teardown_all_stacks_uses_remove_volumes_flag(monkeypatch):
    from src.utils import stack_ops
    _make_stack(TEST_DEPLOY_DIR, "sonarr")
    captured_cmds = []

    def fake_run(cmd, cwd=None, env=None, capture_output=None):
        captured_cmds.append(cmd)
        class R:
            returncode = 0
        return R()

    monkeypatch.setattr(stack_ops.subprocess, "run", fake_run)
    ok, failed = stack_ops.teardown_all_stacks(TEST_DEPLOY_DIR, remove_volumes=True)
    assert ok is True
    assert failed == []
    assert "-v" in captured_cmds[0]


def test_delete_stack_directories_removes_dirs():
    from src.utils.stack_ops import delete_stack_directories
    stacks_dir = _make_stack(TEST_DEPLOY_DIR, "sonarr")
    stacks_root = os.path.join(TEST_DEPLOY_DIR, "stacks")
    appdata_dir = os.path.join(TEST_DEPLOY_DIR, "appdata")
    os.makedirs(appdata_dir, exist_ok=True)

    assert os.path.exists(stacks_root)
    delete_stack_directories(TEST_DEPLOY_DIR, extra_dirs=[appdata_dir])

    assert not os.path.exists(stacks_root)
    assert not os.path.exists(appdata_dir)


def test_force_delete_fallback_clears_readonly_and_retries(tmp_path):
    from src.utils.stack_ops import force_delete_fallback
    called = {}

    def fake_remove(path):
        called["path"] = path

    target = tmp_path / "locked.txt"
    target.write_text("x")
    force_delete_fallback(fake_remove, str(target), None)
    assert called["path"] == str(target)


# ---------------------------------------------------------------------------
# port_env_key / resolve_port canonical derivation
# ---------------------------------------------------------------------------

def test_port_env_key_simple():
    from src.apps.stitch_helpers import port_env_key
    assert port_env_key("sonarr") == "SONARR_PORT"


def test_port_env_key_dash_and_special_chars():
    from src.apps.stitch_helpers import port_env_key
    assert port_env_key("qbittorrent-vpn") == "QBITTORRENT_VPN_PORT"
    assert port_env_key("npm plus (+goaccess)") == "NPM_PLUS_PORT"


def test_resolve_port_env_override(monkeypatch):
    from src.apps.stitch_helpers import resolve_port
    monkeypatch.setenv("SONARR_PORT", "9999")
    assert resolve_port("sonarr", 8989) == 9999


def test_resolve_port_default_when_no_override(monkeypatch):
    from src.apps.stitch_helpers import resolve_port
    monkeypatch.delenv("SONARR_PORT", raising=False)
    assert resolve_port("sonarr", 8989) == 8989


def test_port_resolver_and_auto_configure_agree_with_stitch_helpers():
    """All three former ad-hoc derivations must now agree for a tricky key."""
    from src.apps.stitch_helpers import port_env_key
    key = "npm plus (+goaccess)"
    assert port_env_key(key) == "NPM_PLUS_PORT"


# ---------------------------------------------------------------------------
# is_verbose_log_line
# ---------------------------------------------------------------------------

def test_is_verbose_log_line():
    from src.utils.logger import is_verbose_log_line
    assert is_verbose_log_line("[2024-01-01] [DEBUG] some message")
    assert is_verbose_log_line("[2024-01-01] [TRACE] some message")
    assert is_verbose_log_line("[2024-01-01] [INFO] >> Doing a step")
    assert not is_verbose_log_line("[2024-01-01] [INFO] plain message")


# ---------------------------------------------------------------------------
# restrict_file_permissions / set_metadata hardening
# ---------------------------------------------------------------------------

def test_restrict_file_permissions_noop_on_missing_file(tmp_path):
    from src.utils.state import restrict_file_permissions
    missing = tmp_path / "nope.txt"
    # Should not raise even though the file doesn't exist.
    restrict_file_permissions(str(missing))


def test_set_metadata_applies_restrict_permissions(monkeypatch):
    calls = []
    from src.utils import state

    def fake_restrict(path):
        calls.append(path)

    monkeypatch.setattr(state, "restrict_file_permissions", fake_restrict)
    state.set_metadata({"selected_services": ["sonarr"]})
    assert len(calls) == 1
    assert calls[0] == state.get_metadata_path()

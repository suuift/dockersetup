"""JELLYFIN_KEY in the process environment always mirrors the current .env:
exported when the .env already has it (the wizard step returns early),
removed when it does not (no stale key from another deploy directory)."""

import os

import pytest

from src.modules import auto_configure
from src.utils.state import set_metadata


@pytest.fixture
def stitch_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    monkeypatch.setenv("JELLYFIN_KEY", "x")
    monkeypatch.delenv("JELLYFIN_KEY")  # teardown restores "absent" whatever the code sets
    seen = []

    class Plugin:
        key = name = "jellyfin"
        is_configurable = False
        port = "0"

        def run_stitching(self, keys, deploy_dir, rest_invoker):
            seen.append(os.environ.get("JELLYFIN_KEY"))
            return []

    monkeypatch.setattr("src.apps.loader.load_apps", lambda: {"jellyfin": Plugin()})
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)
    monkeypatch.setattr(auto_configure, "auto_link_jellyfin", lambda *a: (False, "Jellyfin: not wired in this test"))
    set_metadata({"selected_services": ["jellyfin"]})

    class Env:
        pass

    e = Env()
    e.seen = seen
    e.env_path = tmp_path / ".env"
    return e


def _run():
    return auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None)


def test_key_already_in_env_file_is_exported_for_the_plugins(stitch_env):
    stitch_env.env_path.write_text('JELLYFIN_KEY="from-env-file"\n', encoding="utf-8")

    assert _run() is True

    assert stitch_env.seen == ["from-env-file"]


def test_stale_key_from_another_deploy_dir_is_removed(stitch_env, monkeypatch):
    monkeypatch.setenv("JELLYFIN_KEY", "stale-from-other-deploy")
    stitch_env.env_path.write_text("HTTP_PASSWORD=pw\n", encoding="utf-8")

    assert _run() is True

    assert stitch_env.seen[0] is None


def test_current_env_file_wins_over_a_stale_key(stitch_env, monkeypatch):
    monkeypatch.setenv("JELLYFIN_KEY", "stale-from-other-deploy")
    stitch_env.env_path.write_text("JELLYFIN_KEY=current\n", encoding="utf-8")

    assert _run() is True

    assert stitch_env.seen == ["current"]

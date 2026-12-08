"""C1: Plex without a token records an Action Needed entry (no real docker or network)."""
from unittest.mock import MagicMock, patch

import pytest

from src.apps import stitch_helpers
from src.modules.verify_deploy import STATUS_INFO, _is_action_needed, verify_service
from src.utils.state import set_metadata


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("DS_HEADLESS", "true")
    for key in ("PLEX_TOKEN", "KOPIA_PASSWORD", "HTTP_USERNAME", "HTTP_PASSWORD", "DEPLOY_TIER"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def test_plex_without_token_records_action_needed():
    from src.apps.plex import PlexApp

    invoker = MagicMock()
    results = PlexApp().run_stitching({}, "/deploy", invoker)

    assert results == []
    invoker.assert_not_called()
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    msg = failures[0]
    assert msg.startswith("plex:")
    assert "PLEX_TOKEN" in msg and ".env" in msg
    assert "support.plex.tv/articles/204059436" in msg
    assert _is_action_needed(msg) is True


def test_plex_blank_token_also_records_action_needed(monkeypatch):
    from src.apps.plex import PlexApp

    monkeypatch.setenv("PLEX_TOKEN", "   ")
    PlexApp().run_stitching({}, "/deploy", MagicMock())
    assert len(stitch_helpers.pop_failures()) == 1


def test_plex_with_token_records_no_token_failure(monkeypatch):
    from src.apps.plex import PlexApp

    monkeypatch.setenv("PLEX_TOKEN", "tok")
    set_metadata({"selected_services": ["plex"]})
    PlexApp().run_stitching({}, "/deploy", lambda *a, **k: {})
    assert stitch_helpers.pop_failures() == []


def test_plex_missing_token_shows_info_not_warn_in_verification():
    from src.apps.plex import PlexApp

    PlexApp().run_stitching({}, "/deploy", MagicMock())
    metadata = {"auto_config_failures": stitch_helpers.pop_failures(), "resolved_ports": {}}
    from unittest.mock import patch
    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=True):
        row = verify_service("plex", "32400", metadata)
    assert row["status"] == STATUS_INFO

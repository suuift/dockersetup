"""A failed Plex Watchlist import list in Sonarr/Radarr is a recorded stitch
failure (shown in the run report), not only a log warning."""

import pytest

from src.apps.radarr import RadarrApp
from src.apps.sonarr import SonarrApp
from src.apps.stitch_helpers import pop_failures


def _invoker(fail_import_list_post):
    def invoke(url, method="GET", json_payload=None, headers=None, max_retries=3):
        if "qualityprofile" in url:
            return [{"id": 1, "name": "Any"}]
        if method == "GET":
            return []
        if fail_import_list_post and "importlist" in url:
            raise RuntimeError("HTTP 400 Bad Request")
        return {"id": 1}
    return invoke


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", "ptoken")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.delenv("JELLYFIN_KEY", raising=False)


@pytest.mark.parametrize("app_cls,key", [(SonarrApp, "sonarr"), (RadarrApp, "radarr")])
def test_plex_watchlist_failure_is_recorded(app_cls, key):
    app_cls().run_stitching({key: "k"}, "/deploy", _invoker(True))

    failures = [f for f in pop_failures() if "Plex Watchlist" in f]
    assert len(failures) == 1
    assert failures[0].lower().startswith(f"{key}:")
    assert "HTTP 400" in failures[0]


@pytest.mark.parametrize("app_cls,key", [(SonarrApp, "sonarr"), (RadarrApp, "radarr")])
def test_plex_watchlist_success_records_nothing(app_cls, key):
    results = app_cls().run_stitching({key: "k"}, "/deploy", _invoker(False))

    assert [f for f in pop_failures() if "Plex Watchlist" in f] == []
    assert any("Plex Watchlist" in r for r in results)

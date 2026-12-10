"""
Tests for the v2 stitching work: Seerr full auto-setup, Plex/Jellyfin library
creation, the shared quality-profile resolver, recyclarr config generation,
*arr -> media-server refresh notifications, and the new-plugin config writers
(autobrr/cleanuparr/cross-seed).
"""
import os
import json
import pytest
from unittest.mock import MagicMock

from src.apps.stitch_helpers import resolve_quality_profile_id, ensure_media_server_notification, pop_failures
from src.apps.seerr import SeerrApp
from src.apps.plex import PlexApp
from src.apps.jellyfin import JellyfinApp
from src.apps.recyclarr import RecyclarrApp
from src.apps.autobrr import AutobrrApp
from src.apps.cleanuparr import CleanuparrApp
from src.apps.cross_seed import CrossSeedApp
from src.apps.sonarr import SonarrApp
from src.apps.radarr import RadarrApp


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ["PLEX_TOKEN", "JELLYFIN_KEY", "JELLYFIN_USERNAME", "JELLYFIN_PASSWORD",
                "HTTP_USERNAME", "HTTP_PASSWORD"]:
        monkeypatch.delenv(var, raising=False)
    yield


# --- resolve_quality_profile_id ---

def test_resolve_quality_profile_id_prefers_named_match():
    profiles = [{"id": 3, "name": "Any"}, {"id": 7, "name": "HD-1080p"}]
    invoker = MagicMock(return_value=profiles)
    result = resolve_quality_profile_id("http://x/api/v3", {}, invoker)
    assert result == 7


def test_resolve_quality_profile_id_falls_back_to_first():
    profiles = [{"id": 5, "name": "SomethingElse"}]
    invoker = MagicMock(return_value=profiles)
    result = resolve_quality_profile_id("http://x/api/v3", {}, invoker)
    assert result == 5


def test_resolve_quality_profile_id_falls_back_to_1_on_error():
    invoker = MagicMock(side_effect=Exception("boom"))
    result = resolve_quality_profile_id("http://x/api/v3", {}, invoker)
    assert result == 1


# --- ensure_media_server_notification ---

def test_ensure_media_server_notification_idempotent():
    invoker = MagicMock(return_value=[{"name": "Plex (Auto)"}])
    results = []
    ensure_media_server_notification("http://x/api/v3", {}, invoker, results, "Sonarr", "plex", "plex", 32400, "tok")
    assert results == []
    # only the GET should have been called, no POST
    assert invoker.call_count == 1


def test_ensure_media_server_notification_creates_when_absent():
    calls = []

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        calls.append((url, method))
        if method == "GET":
            return []
        return {"id": 1}

    results = []
    ensure_media_server_notification("http://x/api/v3", {}, fake_invoker, results, "Sonarr", "jellyfin", "jellyfin", 8096, "key")
    assert len(results) == 1
    assert any(m == "POST" for _, m in calls)


def test_ensure_media_server_notification_noop_without_token():
    invoker = MagicMock()
    results = []
    ensure_media_server_notification("http://x/api/v3", {}, invoker, results, "Sonarr", "plex", "plex", 32400, "")
    assert results == []
    invoker.assert_not_called()


# --- Sonarr/Radarr use resolved quality profile + notifications ---

def test_sonarr_stitching_resolves_quality_profile_and_notifies(monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", "ptoken")
    app = SonarrApp()
    calls = []

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        calls.append((url, method, json_payload))
        if "qualityprofile" in url:
            return [{"id": 9, "name": "HD-1080p"}]
        if "importlist" in url and method == "GET":
            return []
        if "notification" in url and method == "GET":
            return []
        if "rootfolder" in url and method == "GET":
            return []
        if "config/host" in url:
            return {}
        if "config/naming" in url:
            return {}
        return {"id": 1}

    results = app.run_stitching({"sonarr": "abc123"}, "/deploy", fake_invoker)
    quality_calls = [c for c in calls if "importlist" in c[0] and c[1] == "POST"]
    assert quality_calls and quality_calls[0][2]["qualityProfileId"] == 9
    notif_calls = [c for c in calls if "notification" in c[0] and c[1] == "POST"]
    assert notif_calls, "expected a Plex notification connection to be created"


def test_radarr_stitching_resolves_quality_profile(monkeypatch):
    monkeypatch.delenv("PLEX_TOKEN", raising=False)
    app = RadarrApp()
    calls = []

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        calls.append((url, method, json_payload))
        if "qualityprofile" in url:
            return [{"id": 4, "name": "HD-1080p"}]
        if method == "GET":
            return []
        return {"id": 1}

    monkeypatch.setenv("DS_HEADLESS", "true")
    results = app.run_stitching({"radarr": "xyz"}, "/deploy", fake_invoker)
    stevenlu_calls = [c for c in calls if "importlist" in c[0] and c[1] == "POST"]
    assert any(c[2].get("qualityProfileId") == 4 for c in stevenlu_calls)


# --- Seerr full auto-setup ---

def test_seerr_links_plex_and_arrs(monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", "ptoken")
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["plex", "sonarr", "radarr", "seerr"]})

    # Seerr auth now runs on a persistent requests.Session (cookies survive),
    # then pulls Seerr's API key from /settings/main - mock the session.
    import requests
    class FakeResponse:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            return {"apiKey": "seerr-key"}
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: FakeResponse())
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **kw: FakeResponse())

    app = SeerrApp()
    calls = []

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        calls.append((url, method, json_payload))
        if "qualityprofile" in url:
            return [{"id": 2, "name": "HD-1080p"}]
        if "settings/radarr" in url and method == "GET":
            return []
        if "settings/sonarr" in url and method == "GET":
            return []
        if "status" in url:
            return {"version": "1.0"}
        return {"ok": True}

    results = app.run_stitching({"sonarr": "sk", "radarr": "rk"}, "/deploy", fake_invoker)
    assert any("Plex" in r for r in results)
    assert any("sonarr" in r for r in results)
    assert any("radarr" in r for r in results)
    arr_posts = [c for c in calls if c[0].endswith("settings/radarr") and c[1] == "POST"]
    assert arr_posts and arr_posts[0][2]["activeProfileId"] == 2


def test_seerr_skips_already_linked_arr():
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["sonarr", "seerr"]})
    app = SeerrApp()

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        if "settings/sonarr" in url and method == "GET":
            return [{"name": "SONARR (Auto)"}]
        if "qualityprofile" in url:
            return [{"id": 1, "name": "Any"}]
        return {"ok": True}

    results = app.run_stitching({"sonarr": "sk"}, "/deploy", fake_invoker)
    assert not any("Linked sonarr" in r for r in results)


# --- Plex / Jellyfin library creation ---

def test_plex_creates_missing_libraries(monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", "ptoken")
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["plex", "lidarr"]})
    app = PlexApp()
    calls = []

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        calls.append((url, method))
        if method == "GET":
            return {"MediaContainer": {"Directory": [{"Location": [{"path": "/movies"}]}]}}
        return {}

    results = app.run_stitching({}, "/deploy", fake_invoker)
    # Movies already exists, TV and Music should be created
    assert any("TV Shows" in r for r in results)
    assert any("Music" in r for r in results)
    assert not any("'Movies'" in r for r in results)


def test_plex_noop_without_token(monkeypatch):
    monkeypatch.delenv("PLEX_TOKEN", raising=False)
    app = PlexApp()
    invoker = MagicMock()
    results = app.run_stitching({}, "/deploy", invoker)
    assert results == []
    invoker.assert_not_called()


def test_jellyfin_creates_missing_libraries(monkeypatch):
    monkeypatch.setenv("JELLYFIN_KEY", "jkey")
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["jellyfin"]})
    app = JellyfinApp()

    def fake_invoker(url, method="GET", json_payload=None, headers=None):
        if method == "GET":
            return [{"Name": "Movies", "Locations": ["/movies"]}]
        return {}

    results = app.run_stitching({}, "/deploy", fake_invoker)
    assert any("TV" in r for r in results)
    assert not any("'Movies'" in r for r in results)
    assert not any("Music" in r for r in results)  # lidarr/navidrome not selected


# --- Recyclarr config generation ---

def test_recyclarr_generates_config(tmp_path):
    app = RecyclarrApp()
    results = app.run_stitching({"sonarr": "skey", "radarr": "rkey"}, str(tmp_path), MagicMock())
    config_path = tmp_path / "appdata" / "recyclarr" / "config" / "recyclarr.yml"
    assert config_path.exists()
    content = config_path.read_text(encoding="utf-8")
    assert "skey" in content and "rkey" in content
    assert results


def test_recyclarr_does_not_overwrite_user_config(tmp_path):
    config_dir = tmp_path / "appdata" / "recyclarr" / "config"
    config_dir.mkdir(parents=True)
    config_path = config_dir / "recyclarr.yml"
    config_path.write_text("sonarr:\n  hand_written: true\n", encoding="utf-8")

    app = RecyclarrApp()
    results = app.run_stitching({"sonarr": "skey"}, str(tmp_path), MagicMock())
    assert results == []
    assert "hand_written" in config_path.read_text(encoding="utf-8")


def test_recyclarr_is_idempotent_on_own_config(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))  # digests of our files are kept in its metadata
    app = RecyclarrApp()
    app.run_stitching({"sonarr": "skey"}, str(tmp_path), MagicMock())
    results_second = app.run_stitching({"sonarr": "skey2"}, str(tmp_path), MagicMock())
    # Still exactly what we wrote -> refreshed with the new key; a file the user edited is
    # left alone (tests/test_link_config_files.py).
    config_path = tmp_path / "appdata" / "recyclarr" / "config" / "recyclarr.yml"
    assert "skey2" in config_path.read_text(encoding="utf-8")
    assert results_second


# --- New plugin config writers ---

def test_autobrr_generates_config(tmp_path):
    app = AutobrrApp()
    results = app.run_stitching({"sonarr": "skey"}, str(tmp_path), MagicMock())
    config_path = tmp_path / "appdata" / "autobrr" / "config.toml"
    assert config_path.exists()
    assert results


def test_cleanuparr_generates_config(tmp_path):
    app = CleanuparrApp()
    results = app.run_stitching({"sonarr": "skey", "radarr": "rkey"}, str(tmp_path), MagicMock())
    config_path = tmp_path / "appdata" / "cleanuparr" / "config.json"
    assert config_path.exists()
    data = json.loads(config_path.read_text(encoding="utf-8"))
    assert data["_generated_by"] == "dockersetup"
    assert len(data["arrInstances"]) == 2
    assert results


def test_cleanuparr_respects_existing_user_config(tmp_path):
    config_dir = tmp_path / "appdata" / "cleanuparr"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text(json.dumps({"hand_written": True}), encoding="utf-8")
    app = CleanuparrApp()
    results = app.run_stitching({"sonarr": "skey"}, str(tmp_path), MagicMock())
    assert results == []


def test_cross_seed_generates_config(tmp_path, monkeypatch):
    from src.utils.state import set_metadata
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    set_metadata({"selected_services": ["cross-seed", "qbittorrent", "prowlarr"]})
    monkeypatch.setattr("src.apps.stitch_helpers._docker_lifecycle", lambda action, name: True)  # no real docker
    app = CrossSeedApp()
    indexers = [{"id": 3, "enable": True, "protocol": "torrent"}]
    results = app.run_stitching({"prowlarr": "pkey"}, str(tmp_path), lambda *a, **k: indexers)
    config_path = tmp_path / "appdata" / "cross-seed" / "config.js"
    assert config_path.exists()
    content = config_path.read_text(encoding="utf-8")
    assert "http://prowlarr:9696/3/api?apikey=pkey" in content
    assert results


# --- Notifiarr config model wiring ---

def test_notifiarr_has_api_key_config_model():
    from src.apps.notifiarr import NotifiarrApp
    app = NotifiarrApp()
    assert app.config_model is not None
    fields = app.config_model.model_fields
    assert "NOTIFIARR_API_KEY" in fields

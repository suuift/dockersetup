"""Jellyfin gets Anime and Audiobooks libraries when the matching media
folders exist (the folder setup creates /anime with Sonarr and /audiobooks
with Audiobookshelf), checked before create so a re-run adds nothing."""

import pytest

from src.apps.jellyfin import JellyfinApp
from src.apps.stitch_helpers import pop_failures
from src.utils.state import set_metadata


class FakeJellyfin:
    """REST boundary: serves the existing virtual folders and records POSTs."""

    def __init__(self, folders=None):
        self.folders = list(folders or [])
        self.created = []

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        if method == "GET":
            return list(self.folders)
        self.created.append(url)
        return {}


def _run(selected, folders=None):
    set_metadata({"selected_services": selected})
    server = FakeJellyfin(folders)
    results = JellyfinApp().run_stitching({}, "/deploy", server)
    return server, results


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("JELLYFIN_KEY", "jf-key")
    pop_failures()


def _urls(server, name):
    return [u for u in server.created if f"name={name}&" in u]


def test_anime_library_is_created_when_sonarr_is_selected():
    server, results = _run(["jellyfin", "sonarr"])

    anime = _urls(server, "Anime")
    assert len(anime) == 1
    assert "collectionType=tvshows" in anime[0] and "paths=/anime" in anime[0]
    assert any("Anime" in r for r in results)


def test_audiobooks_library_uses_the_books_type_when_audiobookshelf_is_selected():
    server, _ = _run(["jellyfin", "audiobookshelf"])

    audio = _urls(server, "Audiobooks")
    assert len(audio) == 1
    assert "collectionType=books" in audio[0] and "paths=/audiobooks" in audio[0]


def test_no_extra_libraries_without_their_media_folders():
    server, _ = _run(["jellyfin", "radarr"])

    assert _urls(server, "Anime") == []
    assert _urls(server, "Audiobooks") == []


def test_existing_libraries_are_not_created_again():
    folders = [
        {"Name": "Anime", "Locations": ["/anime"]},
        {"Name": "Audiobooks", "Locations": ["/audiobooks"]},
        {"Name": "Movies", "Locations": ["/movies"]},
        {"Name": "TV", "Locations": ["/tv"]},
    ]
    server, results = _run(["jellyfin", "sonarr", "audiobookshelf"], folders)

    assert server.created == []
    assert results == []


def test_a_library_with_the_same_name_but_another_path_is_left_alone():
    folders = [{"Name": "anime", "Locations": ["/data/my-anime"]}]
    server, _ = _run(["jellyfin", "sonarr"], folders)

    assert _urls(server, "Anime") == []
    assert pop_failures() == []

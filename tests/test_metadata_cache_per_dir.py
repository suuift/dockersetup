"""The metadata cache is per deploy directory: switching DEPLOY_DIR in one
process (GUI: type another path on the welcome page, then Fast Upgrade) must
never serve the previous directory's selection."""

import json

from src.utils import state


def _deploy(tmp_path, name, selected):
    d = tmp_path / name
    d.mkdir()
    (d / ".metadata.json").write_text(json.dumps({"selected_services": selected}), encoding="utf-8")
    return str(d)


def test_switching_deploy_dir_reads_the_new_directorys_metadata(tmp_path, monkeypatch):
    a = _deploy(tmp_path, "A", ["sonarr"])
    b = _deploy(tmp_path, "B", ["plex", "seerr"])
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))

    monkeypatch.setenv("DEPLOY_DIR", a)
    assert state.get_metadata()["selected_services"] == ["sonarr"]
    monkeypatch.setenv("DEPLOY_DIR", b)
    assert state.get_metadata()["selected_services"] == ["plex", "seerr"]
    monkeypatch.setenv("DEPLOY_DIR", a)
    assert state.get_metadata()["selected_services"] == ["sonarr"]


def test_same_directory_still_uses_the_cached_object(tmp_path, monkeypatch):
    a = _deploy(tmp_path, "A", ["sonarr"])
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("DEPLOY_DIR", a)

    first = state.get_metadata()
    assert state.get_metadata() is first


def test_set_metadata_in_one_dir_is_not_visible_in_another(tmp_path, monkeypatch):
    a = _deploy(tmp_path, "A", ["sonarr"])
    b = _deploy(tmp_path, "B", ["plex"])
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))

    monkeypatch.setenv("DEPLOY_DIR", a)
    state.set_metadata({"selected_services": ["lidarr"]})
    monkeypatch.setenv("DEPLOY_DIR", b)
    assert state.get_metadata()["selected_services"] == ["plex"]

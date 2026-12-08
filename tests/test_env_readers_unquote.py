"""fix/rerun-safety: every .env reader unquotes values the way read_env_file does.

directories.setup_directories and the Summary page's manual-token fields used
to read the file with their own regex and kept quotes and inline comments, so a
quoted DOCKERDIR/DATADRIVE or a quoted token was used or shown with its quotes.
"""
import os

import pytest

from src.modules.directories import setup_directories


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    d = tmp_path / "deploy"
    d.mkdir()
    monkeypatch.setenv("DEPLOY_DIR", str(d))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    return d


def test_setup_directories_unquotes_dockerdir_and_datadrive(deploy, tmp_path, monkeypatch):
    dock = (tmp_path / "dock dir").as_posix()
    media = (tmp_path / "media").as_posix()
    (deploy / ".env").write_text(
        f'DOCKERDIR="{dock}"\nDATADRIVE={media} # the media drive\n', encoding="utf-8")
    monkeypatch.setattr("src.modules.directories.get_metadata", lambda: {"selected_services": ["sonarr"]})
    assert setup_directories() is True
    assert os.path.isdir(os.path.join(dock, "appdata", "sonarr", "config"))
    assert os.path.isdir(os.path.join(media, "downloads"))

"""Mylar: qBittorrent / SABnzbd and the API key written into config.ini (container stop/start
and the qBittorrent login are faked; scratch dirs only, no docker)."""
import pytest

from src.apps import stitch_helpers
from src.apps.mylar import MylarApp
from src.modules import auto_configure
from src.utils.state import get_metadata, set_metadata

SKEY = "s" * 32
INI_DEFAULT = """[General]
config_version = 14
encrypt_passwords = False

[Interface]
http_port = 8090

[API]
api_enabled = False
api_key = None

[Client]
nzb_downloader = 3
torrent_downloader = 0

[SABnzbd]
sab_host = None
sab_apikey = None

[qBittorrent]
qbittorrent_host = None
qbittorrent_username = None
qbittorrent_password = None

[Torrents]
enable_torrents = False
"""


class FakeLogin:
    accepts = ("admin", "Http-Pass")

    def post(self, url, data=None, **kw):
        ok = (data["username"], data["password"]) == type(self).accepts
        return type("R", (), {"text": "Ok." if ok else "Fails."})()


@pytest.fixture
def mylar(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("HTTP_USERNAME", "admin")
    monkeypatch.setenv("HTTP_PASSWORD", "Http-Pass")
    monkeypatch.delenv("DS_RELINK", raising=False)
    calls = []
    monkeypatch.setattr("src.apps.stitch_helpers._docker_lifecycle", lambda action, name: calls.append((action, name)) or True)
    monkeypatch.setattr("requests.Session", FakeLogin)
    ini = tmp_path / "appdata" / "mylar" / "config" / "mylar" / "config.ini"
    ini.parent.mkdir(parents=True)
    ini.write_text(INI_DEFAULT, encoding="utf-8")
    set_metadata({"selected_services": ["mylar", "qbittorrent", "sabnzbd", "prowlarr"]})
    stitch_helpers.pop_failures()
    return type("M", (), {"dir": tmp_path, "ini": ini, "calls": calls})


def _run(m, keys=None):
    keys = {"sabnzbd": SKEY} if keys is None else keys
    return MylarApp().run_stitching(keys, str(m.dir), lambda *a, **k: {}), keys


def test_clients_and_api_key_are_written_and_the_container_is_restarted(mylar):
    results, keys = _run(mylar)
    text = mylar.ini.read_text(encoding="utf-8")
    assert "qbittorrent_host = http://qbit:8081" in text
    assert "qbittorrent_password = Http-Pass" in text and "torrent_downloader = 5" in text
    assert "enable_torrents = True" in text
    assert "sab_host = http://sabnzbd:8080" in text and f"sab_apikey = {SKEY}" in text and "nzb_downloader = 0" in text
    assert "api_enabled = True" in text and len(keys["mylar"]) == 32 and f"api_key = {keys['mylar']}" in text
    assert "config_version = 14" in text and "http_port = 8090" in text  # the rest is untouched
    assert mylar.calls == [("stop", "mylar"), ("start", "mylar")]
    assert sorted(get_metadata()["links_created"]) == ["mylar->qbittorrent", "mylar->sabnzbd"]
    assert SKEY not in " ".join(results) and "Http-Pass" not in " ".join(results)
    assert not stitch_helpers.pop_failures()


def test_a_setting_saved_while_mylar_runs_survives_the_edit(mylar, monkeypatch):
    """Mylar rewrites config.ini when it is stopped (and on every save): the file is read again after
    the stop, so what it saved last is not overwritten by a copy read earlier."""
    def lifecycle(action, name):
        mylar.calls.append((action, name))
        if action == "stop":  # the last thing Mylar saves before it exits
            mylar.ini.write_text(mylar.ini.read_text(encoding="utf-8").replace("http_port = 8090", "http_port = 9999"),
                                 encoding="utf-8")
        return True
    monkeypatch.setattr("src.apps.stitch_helpers._docker_lifecycle", lifecycle)
    _run(mylar)
    text = mylar.ini.read_text(encoding="utf-8")
    assert "http_port = 9999" in text and "http_port = 8090" not in text
    assert "qbittorrent_host = http://qbit:8081" in text and "sab_host = http://sabnzbd:8080" in text
    assert mylar.calls == [("stop", "mylar"), ("start", "mylar")]


def test_a_client_added_by_the_user_while_mylar_runs_is_not_replaced(mylar, monkeypatch):
    """The user picked their own torrent client before Mylar stopped: the second read sees it."""
    def lifecycle(action, name):
        mylar.calls.append((action, name))
        if action == "stop":
            mylar.ini.write_text(mylar.ini.read_text(encoding="utf-8")
                                 .replace("qbittorrent_host = None", "qbittorrent_host = http://elsewhere:8081"),
                                 encoding="utf-8")
        return True
    monkeypatch.setattr("src.apps.stitch_helpers._docker_lifecycle", lifecycle)
    _run(mylar)
    text = mylar.ini.read_text(encoding="utf-8")
    assert "qbittorrent_host = http://elsewhere:8081" in text and "torrent_downloader = 0" in text
    assert "mylar->qbittorrent" not in get_metadata().get("links_created", [])


def test_a_rerun_changes_nothing_and_does_not_restart(mylar):
    _, first = _run(mylar)
    mylar.calls.clear()
    before = mylar.ini.read_bytes()
    results, keys = _run(mylar)
    assert mylar.ini.read_bytes() == before and mylar.calls == [] and results == []
    assert keys["mylar"] == first["mylar"]  # the existing key is published again, not replaced


def test_a_client_the_user_chose_is_left_alone(mylar):
    text = mylar.ini.read_text(encoding="utf-8").replace("torrent_downloader = 0", "torrent_downloader = 4") \
        .replace("sab_host = None", "sab_host = http://elsewhere:8080")
    mylar.ini.write_text(text, encoding="utf-8")
    _run(mylar)
    after = mylar.ini.read_text(encoding="utf-8")
    assert "torrent_downloader = 4" in after and "sab_host = http://elsewhere:8080" in after
    assert "qbittorrent_host = None" in after and f"sab_apikey = {SKEY}" not in after
    assert not get_metadata().get("links_created")


def test_a_watch_folder_the_user_set_up_is_not_replaced_by_qbittorrent(mylar):
    """torrent_downloader = 0 is both mylar3's default and the watch-folder choice; a local_watchdir tells them apart."""
    text = mylar.ini.read_text(encoding="utf-8") + "[Watchdir]\nlocal_watchdir = /downloads/watch\n"
    mylar.ini.write_text(text, encoding="utf-8")
    _run(mylar, keys={})
    after = mylar.ini.read_text(encoding="utf-8")
    assert "torrent_downloader = 0" in after and "qbittorrent_host = None" in after
    assert "mylar->qbittorrent" not in get_metadata().get("links_created", [])


def test_a_missing_or_empty_downloader_key_is_filled_and_other_usenet_clients_are_kept(mylar):
    text = mylar.ini.read_text(encoding="utf-8").replace("torrent_downloader = 0\n", "torrent_downloader = \n") \
        .replace("nzb_downloader = 3\n", "nzb_downloader = 1\n")
    mylar.ini.write_text(text, encoding="utf-8")
    _run(mylar)
    after = mylar.ini.read_text(encoding="utf-8")
    assert "torrent_downloader = 5" in after and "qbittorrent_host = http://qbit:8081" in after
    assert "nzb_downloader = 1" in after and "sab_host = None" in after  # an NZBGet choice stays


def test_a_deleted_link_stays_deleted_until_relink(mylar, monkeypatch):
    _run(mylar)
    mylar.ini.write_text(INI_DEFAULT, encoding="utf-8")
    results, _ = _run(mylar)
    assert "qbittorrent_host = None" in mylar.ini.read_text(encoding="utf-8")
    assert any("--relink" in r for r in results)
    monkeypatch.setenv("DS_RELINK", "true")
    _run(mylar)
    assert "qbittorrent_host = http://qbit:8081" in mylar.ini.read_text(encoding="utf-8")


def test_qbittorrent_that_rejects_the_login_is_recorded_and_nothing_is_written(mylar):
    FakeLogin.accepts = ("nobody", "nothing")
    try:
        _run(mylar, keys={})
    finally:
        FakeLogin.accepts = ("admin", "Http-Pass")
    assert "qbittorrent_host = None" in mylar.ini.read_text(encoding="utf-8")
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1 and "Http-Pass" not in failures[0]


def test_encrypted_ini_is_not_touched(mylar):
    mylar.ini.write_text(INI_DEFAULT.replace("encrypt_passwords = False", "encrypt_passwords = True"), encoding="utf-8")
    before = mylar.ini.read_bytes()
    _run(mylar)
    assert mylar.ini.read_bytes() == before and mylar.calls == []


def test_container_that_cannot_be_stopped_leaves_the_file_alone(mylar, monkeypatch):
    monkeypatch.setattr("src.apps.stitch_helpers._docker_lifecycle", lambda action, name: False)
    before = mylar.ini.read_bytes()
    _run(mylar)
    assert mylar.ini.read_bytes() == before and len(stitch_helpers.pop_failures()) == 1


def test_mylar_runs_before_prowlarr_and_is_not_key_extracted():
    assert auto_configure.stitch_order(["prowlarr", "seerr", "mylar"]) == ["mylar", "prowlarr", "seerr"]
    assert "mylar" in auto_configure.KEYLESS_APPS
    assert "mylar" in stitch_helpers.CONFIG_FILE_LINK_SOURCES

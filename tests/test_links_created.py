"""Build-order step 9 of the apply design: metadata `links_created` and `--relink`.
A link setup made (or found) is recorded. When the user later deletes it inside the app, a
re-run leaves it deleted and says so; `--relink` (DS_RELINK) creates it again. A list that
cannot be read is not a deleted link. Fake REST invoker, no docker.
"""
import sys

import pytest

import dockersetup
from src.modules import auto_configure
from src.utils.state import get_metadata, set_metadata
from tests.test_stitch_existing_link import (DownloadClientApp, FakeArr, ProwlarrLinkApp,  # noqa: F401
                                             stitch_env)

LINK = "qBittorrent->sonarr"


class UnreadableArr(FakeArr):
    """GET (listing) fails; POSTs and /test work."""

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        if method == "GET" and not url.split("?")[0].endswith("/test"):
            raise RuntimeError("cannot reach the app")
        return super().__call__(url, method=method, json_payload=json_payload, headers=headers, **kw)


@pytest.fixture(autouse=True)
def _no_relink(monkeypatch):
    monkeypatch.delenv("DS_RELINK", raising=False)


def _run():
    auto_configure.auto_stitch_services(retry_delay=0)
    return get_metadata()


def _results():
    return get_metadata()["auto_config_results"]


def test_a_created_link_is_recorded(stitch_env):
    server = FakeArr(test_ok=True)
    stitch_env(DownloadClientApp(server))
    assert _run()["links_created"] == [LINK]
    assert server.posts == 1


def test_a_link_deleted_in_the_app_is_not_created_again(stitch_env):
    server = FakeArr(test_ok=True)
    stitch_env(DownloadClientApp(server))
    _run()
    server.items.clear()  # the user removed it in the app
    meta = _run()
    assert server.posts == 1
    assert meta["links_created"] == [LINK]
    assert any("removed in the app" in line and LINK in line and "--relink" in line for line in _results())
    assert meta["auto_config_failures"] == []


def test_relink_creates_the_deleted_link_again(stitch_env, monkeypatch):
    server = FakeArr(test_ok=True)
    stitch_env(DownloadClientApp(server))
    _run()
    server.items.clear()
    monkeypatch.setenv("DS_RELINK", "true")
    meta = _run()
    assert server.posts == 2 and len(server.items) == 1
    assert meta["links_created"] == [LINK]  # recorded once, not twice


def test_an_existing_link_is_recorded_so_its_deletion_is_respected(stitch_env):
    server = FakeArr(test_ok=True)
    server.items.append({"id": 3, "name": "qBittorrent", "fields": []})  # made by an earlier run
    stitch_env(DownloadClientApp(server))
    assert _run()["links_created"] == [LINK]
    assert server.posts == 0
    server.items.clear()
    _run()
    assert server.posts == 0


def test_an_unreadable_list_is_not_a_deleted_link(stitch_env):
    server = UnreadableArr(test_ok=True)
    stitch_env(DownloadClientApp(server))
    set_metadata({**get_metadata(), "links_created": [LINK]})
    _run()
    assert server.posts == 1  # same as before this feature: try to create it


def test_a_link_we_never_made_is_created(stitch_env):
    server = FakeArr(test_ok=True)
    stitch_env(DownloadClientApp(server))
    set_metadata({**get_metadata(), "links_created": ["Prowlarr->sonarr"]})
    _run()
    assert server.posts == 1


def test_the_prowlarr_link_follows_the_same_rule(stitch_env, monkeypatch):
    server = FakeArr(test_ok=True)
    stitch_env(ProwlarrLinkApp(server), extra_selected=("sonarr",))
    assert _run()["links_created"] == ["Prowlarr->sonarr"]
    server.items.clear()
    _run()
    assert server.posts == 1
    assert any("Prowlarr->sonarr: removed in the app" in line for line in _results())
    monkeypatch.setenv("DS_RELINK", "true")
    _run()
    assert server.posts == 2


class _Idle(DownloadClientApp):
    def run_stitching(self, keys, deploy_dir, rest_invoker):
        return []


def _stub(key):
    class Stub(_Idle):
        pass
    Stub.key = Stub.name = key
    return Stub(None)


@pytest.mark.parametrize("selected,kept", [
    (["qbittorrent"], []),                       # sonarr dropped: both links forgotten
    (["qbittorrent", "sonarr"], [LINK]),         # sonarr stays: its link stays, radarr's goes
])
def test_links_of_a_deselected_app_are_forgotten(stitch_env, monkeypatch, selected, kept):
    apps = {"qbittorrent": _stub("qbittorrent"), "sonarr": _stub("sonarr"), "radarr": _stub("radarr")}
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: apps)
    set_metadata({"selected_services": selected, "links_created": [LINK, "qBittorrent->radarr", "Someone->else"]})
    meta = _run()
    # "Someone->else" names no known app, so it is kept; the others follow their apps.
    assert meta["links_created"] == kept + ["Someone->else"]


def test_main_sets_relink_for_the_flag(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DS_RELINK", "false")  # restored at teardown, whatever main() sets
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--relink", "--plan"])
    monkeypatch.setattr(dockersetup, "run_plan", lambda root: 0)
    with pytest.raises(SystemExit):
        dockersetup.main()
    import os
    assert os.environ.get("DS_RELINK") == "true"


def test_an_unreadable_prowlarr_application_list_is_not_a_deleted_link(stitch_env):
    server = UnreadableArr(test_ok=True)
    stitch_env(ProwlarrLinkApp(server), extra_selected=("sonarr",))
    set_metadata({**get_metadata(), "links_created": ["Prowlarr->sonarr"]})
    _run()
    assert server.posts == 1  # same as before this feature: try to create it


def test_a_relink_variable_from_the_shell_is_not_honoured(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DS_RELINK", "true")  # inherited from the environment, no --relink flag
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--plan"])
    seen = []
    import os
    monkeypatch.setattr(dockersetup, "run_plan", lambda root: seen.append(os.environ.get("DS_RELINK")) or 0)
    with pytest.raises(SystemExit):
        dockersetup.main()
    assert seen == [None]


def test_relink_does_not_reach_the_gui(monkeypatch, capsys):
    """A window deploys again and again; --relink is for one command-line run, so the GUI never sees it."""
    import os
    import src.gui
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_RELINK", "false")  # restored at teardown, whatever main() does
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--relink"])
    monkeypatch.setattr(dockersetup.sys, "platform", "win32")
    seen = []

    class FakeGui:
        def mainloop(self):
            seen.append(os.environ.get("DS_RELINK"))
    monkeypatch.setattr(src.gui, "DockerSetupGUI", FakeGui)
    with pytest.raises(SystemExit):
        dockersetup.main()
    assert seen == [None]
    assert "command-line runs only" in capsys.readouterr().out

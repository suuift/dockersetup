"""autobrr: onboarding, qBittorrent and *arr download clients through its REST API (fake
requests session and REST invoker, no network, no docker)."""
import pytest

from src.modules.verify_deploy import _is_action_needed

from src.apps import stitch_helpers
from src.apps.autobrr import AutobrrApp
from src.utils.state import get_metadata, set_metadata

SKEY = "s" * 32


class FakeResponse:
    def __init__(self, status=204):
        self.status_code = status


class FakeAutobrr:
    """requests.Session stand-in for /api/auth/*: `users` is the account list."""
    users = []
    cookie_jar = {}

    def __init__(self):
        self.cookies = type(self).cookie_jar

    def get(self, url, **kw):
        return FakeResponse(204 if not type(self).users else 503)

    def post(self, url, json=None, **kw):
        if url.endswith("/auth/onboard"):
            type(self).users.append((json["username"], json["password"]))
            return FakeResponse(200)
        if url.endswith("/auth/login"):
            if (json["username"], json["password"]) in type(self).users:
                type(self).cookie_jar["autobrr_user_session"] = "cookie-value"
                return FakeResponse(204)
            return FakeResponse(403)
        raise AssertionError(url)


class FakeRest:
    def __init__(self, existing=None):
        self.clients = list(existing or [])
        self.calls = []

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        self.calls.append((method, url, json_payload, headers))
        if url.endswith("/downloaders") and method == "GET":
            return list(self.clients)
        if url.endswith("/downloaders") and method == "POST":
            self.clients.append(json_payload)
            return dict(json_payload, id=len(self.clients))
        if url.endswith("/downloaders/test"):
            return {}
        raise AssertionError(url)


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("HTTP_USERNAME", "admin")
    monkeypatch.setenv("HTTP_PASSWORD", "Http-Pass")
    monkeypatch.delenv("DS_RELINK", raising=False)
    FakeAutobrr.users = []
    FakeAutobrr.cookie_jar = {}
    monkeypatch.setattr("requests.Session", FakeAutobrr)
    set_metadata({"selected_services": ["autobrr", "qbittorrent", "sonarr", "radarr"]})
    stitch_helpers.pop_failures()
    return tmp_path


def _run(deploy, rest, keys=None):
    return AutobrrApp().run_stitching(keys if keys is not None else {"sonarr": SKEY, "radarr": SKEY}, str(deploy), rest)


def test_first_start_creates_the_account_and_links_qbittorrent_and_the_arr_apps(deploy):
    rest = FakeRest()
    results = _run(deploy, rest)
    assert FakeAutobrr.users == [("admin", "Http-Pass")]
    posted = {c["name"]: c for c in rest.clients}
    assert set(posted) == {"qBittorrent", "Sonarr", "Radarr"}
    assert posted["qBittorrent"]["type"] == "QBITTORRENT" and posted["qBittorrent"]["host"] == "http://qbit:8081"
    assert posted["qBittorrent"]["password"] == "Http-Pass"
    assert posted["Sonarr"]["type"] == "SONARR" and posted["Sonarr"]["host"] == "http://sonarr:8989"
    assert posted["Sonarr"]["settings"] == {"apikey": SKEY}
    # every call carries the session cookie
    assert all(c[3] == {"Cookie": "autobrr_user_session=cookie-value"} for c in rest.calls)
    assert any(c[1].endswith("/downloaders/test") for c in rest.calls)
    assert sorted(get_metadata()["links_created"]) == ["autobrr->qbittorrent", "autobrr->radarr", "autobrr->sonarr"]
    assert SKEY not in " ".join(results) and "Http-Pass" not in " ".join(results)
    assert not stitch_helpers.pop_failures()


def test_vpn_variant_uses_its_container_name(deploy):
    set_metadata({"selected_services": ["autobrr", "qbittorrent-vpn"]})
    rest = FakeRest()
    _run(deploy, rest, keys={})
    assert [c["host"] for c in rest.clients] == ["http://qbit-vpn:8081"]
    assert get_metadata()["links_created"] == ["autobrr->qbittorrent-vpn"]


def test_existing_entries_are_kept_and_not_duplicated(deploy):
    FakeAutobrr.users = [("admin", "Http-Pass")]
    mine = {"name": "my qbit", "type": "QBITTORRENT", "host": "http://qbit:9999"}
    rest = FakeRest(existing=[mine])
    _run(deploy, rest, keys={"sonarr": SKEY})
    assert [c["name"] for c in rest.clients] == ["my qbit", "Sonarr"]
    assert rest.clients[0] == mine
    assert FakeAutobrr.users == [("admin", "Http-Pass")]  # no second onboarding
    assert "autobrr->qbittorrent" in get_metadata()["links_created"]
    _run(deploy, rest, keys={"sonarr": SKEY})
    assert len(rest.clients) == 2


def test_a_deleted_link_stays_deleted_until_relink(deploy, monkeypatch):
    FakeAutobrr.users = [("admin", "Http-Pass")]
    rest = FakeRest()
    _run(deploy, rest, keys={})
    rest.clients.clear()
    results = _run(deploy, rest, keys={})
    assert rest.clients == [] and any("--relink" in r for r in results)
    monkeypatch.setenv("DS_RELINK", "true")
    _run(deploy, rest, keys={})
    assert [c["name"] for c in rest.clients] == ["qBittorrent"]


def test_account_with_other_credentials_is_an_action_item_and_nothing_is_created(deploy):
    FakeAutobrr.users = [("someone", "else")]
    rest = FakeRest()
    _run(deploy, rest)
    failures = stitch_helpers.pop_failures()
    assert rest.clients == [] and len(failures) == 1
    assert _is_action_needed(failures[0]) and "Http-Pass" not in failures[0]
    assert not get_metadata().get("links_created")


def test_probe_ignores_autobrr_links(deploy):
    assert "autobrr" in stitch_helpers.CONFIG_FILE_LINK_SOURCES

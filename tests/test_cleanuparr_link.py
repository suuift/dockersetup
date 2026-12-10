"""Cleanuparr v2: account setup, qBittorrent and *arr instances through its REST API (fake requests
session and REST invoker, no network, no docker)."""
import pytest

from src.apps import stitch_helpers
from src.apps.cleanuparr import CleanuparrApp
from src.modules.verify_deploy import _is_action_needed
from src.utils.state import get_metadata, set_metadata

SKEY = "s" * 32


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}

    def json(self):
        return self._body


class FakeCleanuparr:
    """requests.Session stand-in for /api/auth/*."""
    account = None      # (user, password) once created
    completed = False
    two_factor = False
    account_conflict = False  # setup/account answers 409: an account exists, setup was never completed
    posts = []

    def get(self, url, **kw):
        assert url.endswith("/auth/status")
        return Resp(200, {"setupCompleted": type(self).completed})

    def post(self, url, json=None, **kw):
        cls = type(self)
        cls.posts.append(url.rsplit("/api/", 1)[1])
        if url.endswith("/auth/setup/account"):
            if cls.account_conflict:
                return Resp(409)
            cls.account = (json["username"], json["password"])
            return Resp(201)
        if url.endswith("/auth/setup/complete"):
            cls.completed = True
            return Resp(200)
        if url.endswith("/auth/login"):
            if (json["username"], json["password"]) != cls.account:
                return Resp(401)
            if cls.two_factor:
                return Resp(200, {"requiresTwoFactor": True, "loginToken": "x"})
            return Resp(200, {"requiresTwoFactor": False, "tokens": {"accessToken": "jwt-token"}})
        raise AssertionError(url)


class FakeRest:
    def __init__(self, clients=None, instances=None):
        self.clients = list(clients or [])
        self.instances = {k: list(v) for k, v in (instances or {}).items()}
        self.calls = []

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        self.calls.append((method, url, json_payload, headers))
        path = url.split("/api/configuration/")[1]
        if path == "download_client":
            if method == "GET":
                return {"clients": list(self.clients)}
            self.clients.append(json_payload)
            return json_payload
        if path == "download_client/test":
            return {"message": "ok"}
        app = path.split("/")[0]
        if path == app and method == "GET":
            return {"type": app, "instances": list(self.instances.get(app, []))}
        if path.endswith("/instances/test"):
            return {"message": "ok"}
        if path.endswith("/instances"):
            self.instances.setdefault(app, []).append(json_payload)
            return json_payload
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
    FakeCleanuparr.account = None
    FakeCleanuparr.completed = False
    FakeCleanuparr.two_factor = False
    FakeCleanuparr.account_conflict = False
    FakeCleanuparr.posts = []
    monkeypatch.setattr("requests.Session", FakeCleanuparr)
    set_metadata({"selected_services": ["cleanuparr", "qbittorrent", "sonarr", "radarr", "lidarr"]})
    stitch_helpers.pop_failures()
    return tmp_path


def _run(deploy, rest, keys=None):
    keys = {"sonarr": SKEY, "radarr": SKEY, "lidarr": SKEY} if keys is None else keys
    return CleanuparrApp().run_stitching(keys, str(deploy), rest)


def test_first_start_creates_the_account_and_links_qbittorrent_and_the_arr_apps(deploy):
    rest = FakeRest()
    results = _run(deploy, rest)
    assert FakeCleanuparr.account == ("admin", "Http-Pass") and FakeCleanuparr.completed
    assert [c["typeName"] for c in rest.clients] == ["qBittorrent"]
    assert rest.clients[0]["host"] == "http://qbit:8081" and rest.clients[0]["password"] == "Http-Pass"
    versions = {app: rest.instances[app][0] for app in ("sonarr", "radarr", "lidarr")}
    assert versions["sonarr"]["url"] == "http://sonarr:8989" and versions["sonarr"]["version"] == 4
    assert versions["radarr"]["url"] == "http://radarr:7878" and versions["radarr"]["version"] == 6
    assert versions["lidarr"]["url"] == "http://lidarr:8686" and versions["lidarr"]["version"] == 3
    assert versions["sonarr"]["apiKey"] == SKEY
    assert all(c[3] == {"Authorization": "Bearer jwt-token"} for c in rest.calls)
    assert sorted(get_metadata()["links_created"]) == [
        "cleanuparr->lidarr", "cleanuparr->qbittorrent", "cleanuparr->radarr", "cleanuparr->sonarr"]
    assert SKEY not in " ".join(results) and "Http-Pass" not in " ".join(results)
    assert not stitch_helpers.pop_failures()
    assert not (deploy / "appdata" / "cleanuparr" / "config.json").exists()  # v2 ignores a config file


def test_existing_entries_are_kept_and_nothing_is_added_twice(deploy):
    FakeCleanuparr.account, FakeCleanuparr.completed = ("admin", "Http-Pass"), True
    mine = {"name": "my sonarr", "url": "http://sonarr:8989/", "apiKey": "mine", "version": 4}
    rest = FakeRest(instances={"sonarr": [mine]})
    _run(deploy, rest, keys={"sonarr": SKEY})
    assert rest.instances["sonarr"] == [mine]
    assert [c["typeName"] for c in rest.clients] == ["qBittorrent"]
    assert "setup/account" not in " ".join(FakeCleanuparr.posts)
    _run(deploy, rest, keys={"sonarr": SKEY})
    assert len(rest.clients) == 1 and rest.instances["sonarr"] == [mine]
    assert "cleanuparr->sonarr" in get_metadata()["links_created"]


def test_a_deleted_link_stays_deleted_until_relink(deploy, monkeypatch):
    rest = FakeRest()
    _run(deploy, rest, keys={})
    rest.clients.clear()
    results = _run(deploy, rest, keys={})
    assert rest.clients == [] and any("--relink" in r for r in results)
    monkeypatch.setenv("DS_RELINK", "true")
    _run(deploy, rest, keys={})
    assert len(rest.clients) == 1


def test_failing_connectivity_test_adds_nothing_and_is_recorded(deploy):
    class Down(FakeRest):
        def __call__(self, url, method="GET", **kw):
            if url.endswith("/test"):
                raise RuntimeError("cannot reach http://sonarr:8989?apikey=" + SKEY)
            return super().__call__(url, method=method, **kw)
    rest = Down()
    _run(deploy, rest, keys={"sonarr": SKEY})
    failures = stitch_helpers.pop_failures()
    assert rest.clients == [] and rest.instances == {}
    assert len(failures) == 2 and all(SKEY not in f for f in failures)


@pytest.mark.parametrize("password", ["", "short"])
def test_a_password_cleanuparr_would_refuse_is_an_action_item(deploy, monkeypatch, password):
    monkeypatch.setenv("HTTP_PASSWORD", password)
    rest = FakeRest()
    _run(deploy, rest)
    assert rest.calls == [] and FakeCleanuparr.account is None
    assert len(stitch_helpers.pop_failures()) == 1


def test_account_with_other_credentials_is_an_action_item(deploy):
    FakeCleanuparr.account, FakeCleanuparr.completed = ("someone", "else-entirely"), True
    rest = FakeRest()
    _run(deploy, rest)
    failures = stitch_helpers.pop_failures()
    assert rest.calls == [] and len(failures) == 1 and _is_action_needed(failures[0])
    assert "Http-Pass" not in failures[0]


def test_an_account_whose_setup_is_unfinished_is_not_completed_and_is_an_action_item(deploy):
    FakeCleanuparr.account_conflict = True  # setup/account answers 409
    rest = FakeRest()
    results = _run(deploy, rest)
    failures = stitch_helpers.pop_failures()
    assert "auth/setup/complete" not in FakeCleanuparr.posts and not FakeCleanuparr.completed
    assert rest.calls == [] and not results
    assert len(failures) == 1 and _is_action_needed(failures[0]) and "Http-Pass" not in failures[0]
    assert not get_metadata().get("links_created")


def test_an_account_with_two_factor_login_is_not_linked_and_says_why(deploy):
    FakeCleanuparr.account, FakeCleanuparr.completed, FakeCleanuparr.two_factor = ("admin", "Http-Pass"), True, True
    rest = FakeRest()
    results = _run(deploy, rest)
    failures = stitch_helpers.pop_failures()
    assert rest.calls == [] and not results
    assert len(failures) == 1 and "two-factor" in failures[0] and "Http-Pass" not in failures[0]
    assert not get_metadata().get("links_created")


def test_probe_ignores_cleanuparr_links():
    assert "cleanuparr" in stitch_helpers.CONFIG_FILE_LINK_SOURCES

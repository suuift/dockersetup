"""The qBittorrent -> Sonarr/Radarr/Lidarr link uses the credential that is really in
effect, on every tier and with SSO (no real docker or network)."""
import os
from unittest.mock import MagicMock

import pytest

from src.apps import stitch_helpers
from src.modules.verify_deploy import _is_action_needed
from src.utils.state import set_metadata
from tests.scripted_docker import docker  # noqa: F401  (fixture)

HTTP = ("admin", "Http-Pass")
LEGACY = ("admin", "adminadmin")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("DS_HEADLESS", "true")
    for key in ("PLEX_TOKEN", "KOPIA_PASSWORD", "HTTP_USERNAME", "HTTP_PASSWORD", "DEPLOY_TIER"):
        monkeypatch.delenv(key, raising=False)
    stitch_helpers.pop_failures()
    return tmp_path


class FakeQbit:
    """requests.Session stand-in modelling qBittorrent: a random first-boot
    password nobody knows; the HTTP credentials work once the container was
    restarted after seeding; `accepts` lists logins that always work."""
    docker = None
    accepts = ()
    after_change = None          # login accepted after setPreferences changed the password
    lockout_after_change = False  # no login (old or new) works once setPreferences ran
    state = {}

    def post(self, url, data=None, timeout=None, verify=None, **kw):
        resp = MagicMock()
        if url.endswith("/auth/login"):
            cred = (data["username"], data["password"])
            ok = cred in type(self).accepts or (self.docker.commands("start") and cred == HTTP)
            if type(self).state.get("changed"):
                ok = cred == HTTP and not type(self).lockout_after_change
            resp.text = "Ok." if ok else "Fails."
        elif url.endswith("/app/setPreferences"):
            type(self).state["changed"] = True
            resp.text = ""
        return resp


class FakePvr:
    def __init__(self):
        self.links = []

    def __call__(self, url, method="GET", json_payload=None, **kw):
        if method == "GET":
            return []
        if "/downloadclient/test" in url:
            return {}
        self.links.append(json_payload)
        return dict(json_payload, id=1)

    def link_credentials(self):
        return [{f["name"]: f["value"] for f in p["fields"]}["password"] for p in self.links]


@pytest.fixture
def qbit(monkeypatch, docker, tmp_path):
    monkeypatch.setenv("HTTP_USERNAME", "admin")
    monkeypatch.setenv("HTTP_PASSWORD", "Http-Pass")
    FakeQbit.docker = docker
    FakeQbit.accepts = ()
    FakeQbit.lockout_after_change = False
    FakeQbit.state = {}
    monkeypatch.setattr("requests.Session", FakeQbit)
    monkeypatch.setattr(stitch_helpers.time, "sleep", lambda s: None)
    monkeypatch.setattr("src.modules.auto_configure.wait_for_service", lambda *a, **k: True)
    return tmp_path


def _setup(monkeypatch, tier="1", sso=False):
    monkeypatch.setenv("DEPLOY_TIER", tier)
    selected = ["qbittorrent", "sonarr"] + (["authelia"] if sso else [])
    set_metadata({"selected_services": selected, "tier": tier})


def _first_boot_conf(deploy_dir, content="[Preferences]\nWebUI\\Address=*\n"):
    cfg = os.path.join(deploy_dir, "appdata", "qbit", "config")
    os.makedirs(os.path.join(cfg, "qBittorrent"))
    with open(os.path.join(cfg, "qBittorrent", "qBittorrent.conf"), "w", encoding="utf-8") as f:
        f.write(content)
    return cfg


def _run(deploy_dir, seed=True):
    from src.apps.qbittorrent import QbittorrentApp
    app = QbittorrentApp()
    pvr, results = FakePvr(), []
    stitch_helpers.stitch_qbittorrent(
        app, {"sonarr": "key"}, pvr, results, qbit_host="qbit", client_name=app.name,
        deploy_dir=str(deploy_dir), seed_credentials=seed)
    return pvr, results


@pytest.mark.parametrize("tier,sso", [("1", False), ("2", True), ("1", True)], ids=["tier1", "sso", "tier1-sso"])
def test_first_boot_is_seeded_and_linked_with_the_seeded_password(qbit, docker, monkeypatch, tier, sso):
    _setup(monkeypatch, tier, sso)
    _first_boot_conf(qbit)

    pvr, _ = _run(qbit)

    assert [c.argv[1] for c in docker.calls if c.argv[1] in ("stop", "start")] == ["stop", "start"]
    assert pvr.link_credentials() == ["Http-Pass"]
    assert stitch_helpers.pop_failures() == []


@pytest.mark.parametrize("tier,sso", [("1", False), ("2", True)], ids=["tier1", "sso"])
def test_user_managed_password_skips_the_link_and_records_action_needed(qbit, docker, monkeypatch, tier, sso):
    _setup(monkeypatch, tier, sso)
    _first_boot_conf(qbit, '[Preferences]\nWebUI\\Password_PBKDF2="@ByteArray(AAAA:BBBB)"\n')

    pvr, _ = _run(qbit)

    assert pvr.links == []                       # never linked with a password nobody verified
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    assert _is_action_needed(failures[0])
    assert "Sonarr" in failures[0] and "link" in failures[0].lower()


@pytest.mark.parametrize("tier,sso", [("1", False), ("2", True)], ids=["tier1", "sso"])
def test_legacy_login_is_used_for_the_link_only_when_it_really_works(qbit, monkeypatch, tier, sso):
    _setup(monkeypatch, tier, sso)
    FakeQbit.accepts = (LEGACY,)

    pvr, _ = _run(qbit)

    assert pvr.link_credentials() == ["adminadmin"]
    assert stitch_helpers.pop_failures() == []


def test_vpn_variant_without_a_working_login_is_not_linked(qbit, monkeypatch):
    _setup(monkeypatch, "2")
    pvr, _ = _run(qbit, seed=False)
    assert pvr.links == []
    assert len(stitch_helpers.pop_failures()) == 1


def test_tier2_legacy_login_is_secured_and_linked_with_the_new_password(qbit, monkeypatch):
    _setup(monkeypatch, "2")
    FakeQbit.accepts = (LEGACY,)

    pvr, results = _run(qbit)

    assert "Secured qBittorrent with management credentials" in results
    assert pvr.link_credentials() == ["Http-Pass"]


def test_failed_relogin_after_securing_does_not_fall_back_to_the_old_credential(qbit, monkeypatch):
    """The legacy login worked, setPreferences then changed the password, and the new
    login is not accepted: the old credential is stale, so it must not be handed to the
    PVRs. The link is skipped with the single docker-logs Action Needed entry."""
    _setup(monkeypatch, "2")
    FakeQbit.accepts = (LEGACY,)
    FakeQbit.lockout_after_change = True

    pvr, results = _run(qbit)

    assert pvr.links == []
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    assert "docker logs" in failures[0] and _is_action_needed(failures[0])
    # the change may have gone through: say so, point at .env, and do not claim success
    assert "may have applied" in failures[0] and "HTTP_PASSWORD" in failures[0] and ".env" in failures[0]
    assert "Secured qBittorrent with management credentials" not in results

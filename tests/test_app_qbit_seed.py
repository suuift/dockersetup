"""C2: qBittorrent first-boot password is seeded into the conf (no real docker or network)."""
import base64
import hashlib
import os
from unittest.mock import MagicMock

import pytest

from src.apps import stitch_helpers
from src.utils.state import set_metadata
from tests.scripted_docker import docker  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("DS_HEADLESS", "true")
    for key in ("PLEX_TOKEN", "KOPIA_PASSWORD", "HTTP_USERNAME", "HTTP_PASSWORD", "DEPLOY_TIER"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def _pbkdf2_matches(value: str, password: str) -> bool:
    salt_b64, key_b64 = value.split(":")
    salt, key = base64.b64decode(salt_b64), base64.b64decode(key_b64)
    return (len(salt) == 16 and len(key) == 64
            and hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 100000, 64) == key)


def test_qbit_pbkdf2_format_matches_upstream_scheme():
    """qBittorrent: PBKDF2-HMAC-SHA512, 100000 iterations, 16-byte salt, 64-byte
    key, stored as base64(salt):base64(key) (src/base/utils/password.cpp)."""
    value = stitch_helpers.qbittorrent_pbkdf2("s3cret")
    assert _pbkdf2_matches(value, "s3cret")
    assert not _pbkdf2_matches(value, "other")
    assert stitch_helpers.qbittorrent_pbkdf2("s3cret") != value  # random salt


def _conf(config_dir):
    return os.path.join(config_dir, "qBittorrent", "qBittorrent.conf")


def _password_value(text: str) -> str:
    line = next(l for l in text.splitlines() if l.startswith("WebUI\\Password_PBKDF2="))
    return line.split("@ByteArray(", 1)[1].rsplit(")", 1)[0]


def test_seed_writes_defaults_credentials_and_marker(tmp_path):
    cfg = str(tmp_path / "qbit-config")
    assert stitch_helpers.seed_qbittorrent_credentials(cfg, "admin", "pw1") == "seeded"

    text = open(_conf(cfg), encoding="utf-8").read()
    assert text.count("[Preferences]") == 1
    assert "Downloads\\SavePath=/downloads/" in text      # linuxserver defaults kept
    assert "WebUI\\Username=admin" in text
    assert 'WebUI\\Password_PBKDF2="@ByteArray(' in text
    assert _pbkdf2_matches(_password_value(text), "pw1")
    assert os.path.exists(os.path.join(cfg, stitch_helpers.QBIT_SEED_MARKER))


def test_seed_inserts_into_existing_conf_and_keeps_user_lines(tmp_path):
    cfg = str(tmp_path / "cfg")
    os.makedirs(os.path.dirname(_conf(cfg)))
    original = ("[BitTorrent]\nSession\\Port=9999\n\n[Preferences]\nDownloads\\SavePath=/mine/\n"
                "WebUI\\Username=old\n\n[RSS]\nAutoDownloader\\Enabled=true\n")
    with open(_conf(cfg), "w", encoding="utf-8", newline="") as f:
        f.write(original)

    assert stitch_helpers.seed_qbittorrent_credentials(cfg, "bob", "pw2") == "seeded"
    text = open(_conf(cfg), encoding="utf-8").read()
    assert "Session\\Port=9999" in text and "Downloads\\SavePath=/mine/" in text
    assert "AutoDownloader\\Enabled=true" in text
    assert "WebUI\\Username=bob" in text and "WebUI\\Username=old" not in text
    assert text.index("WebUI\\Password_PBKDF2") < text.index("[RSS]")
    assert _pbkdf2_matches(_password_value(text), "pw2")


def test_seed_never_overwrites_a_user_set_password(tmp_path):
    cfg = str(tmp_path / "cfg")
    os.makedirs(os.path.dirname(_conf(cfg)))
    original = '[Preferences]\nWebUI\\Username=me\nWebUI\\Password_PBKDF2="@ByteArray(AAAA:BBBB)"\n'
    with open(_conf(cfg), "w", encoding="utf-8", newline="") as f:
        f.write(original)

    assert stitch_helpers.qbittorrent_seed_needed(cfg) is False
    assert stitch_helpers.seed_qbittorrent_credentials(cfg, "admin", "pw") == "user-managed"
    assert open(_conf(cfg), encoding="utf-8", newline="").read() == original
    assert not os.path.exists(os.path.join(cfg, stitch_helpers.QBIT_SEED_MARKER))


def test_seed_is_marker_gated_and_never_runs_twice(tmp_path):
    cfg = str(tmp_path / "cfg")
    assert stitch_helpers.seed_qbittorrent_credentials(cfg, "admin", "pw") == "seeded"
    # The user later removes the password line (e.g. to reset it) - we must not re-seed.
    text = open(_conf(cfg), encoding="utf-8").read()
    stripped = "\n".join(l for l in text.splitlines() if "Password_PBKDF2" not in l) + "\n"
    with open(_conf(cfg), "w", encoding="utf-8", newline="") as f:
        f.write(stripped)

    assert stitch_helpers.qbittorrent_seed_needed(cfg) is False
    assert stitch_helpers.seed_qbittorrent_credentials(cfg, "admin", "pw") == "marker"
    assert open(_conf(cfg), encoding="utf-8", newline="").read() == stripped


class _FakeSession:
    """requests.Session stand-in: logs in with the HTTP creds only once the
    container has been restarted after seeding; legacy creds never work."""
    docker = None
    http = ("admin", "Http-Pass")
    posts = []

    def post(self, url, data=None, timeout=None, verify=None, **kw):
        type(self).posts.append((url, data))
        resp = MagicMock()
        ok = (url.endswith("/auth/login") and self.docker.commands("start")
              and (data["username"], data["password"]) == self.http)
        resp.text = "Ok." if ok else "Fails."
        return resp


@pytest.fixture
def qbit_env(monkeypatch, docker, tmp_path):
    monkeypatch.setenv("DEPLOY_TIER", "2")
    monkeypatch.setenv("HTTP_USERNAME", "admin")
    monkeypatch.setenv("HTTP_PASSWORD", "Http-Pass")
    set_metadata({"selected_services": ["qbittorrent"], "tier": "2"})
    _FakeSession.docker = docker
    _FakeSession.posts = []
    monkeypatch.setattr("requests.Session", _FakeSession)
    monkeypatch.setattr(stitch_helpers.time, "sleep", lambda s: None)
    monkeypatch.setattr("src.modules.auto_configure.wait_for_service", lambda *a, **k: True)
    return tmp_path


def _run_qbit(deploy_dir, seed=True):
    from src.apps.qbittorrent import QbittorrentApp
    app = QbittorrentApp()
    results = []
    stitch_helpers.stitch_qbittorrent(
        app, {}, MagicMock(), results, qbit_host="qbit", client_name=app.name,
        deploy_dir=str(deploy_dir), seed_credentials=seed)
    return results


def test_qbit_first_boot_is_seeded_via_stop_write_start(qbit_env, docker):
    cfg = os.path.join(qbit_env, "appdata", "qbit", "config")
    os.makedirs(os.path.join(cfg, "qBittorrent"))
    with open(_conf(cfg), "w", encoding="utf-8") as f:
        f.write("[Preferences]\nWebUI\\Address=*\n")   # what qBittorrent wrote on first boot

    results = _run_qbit(qbit_env)

    assert "Secured qBittorrent with management credentials" in results
    assert stitch_helpers.pop_failures() == []
    order = [c.argv[1] for c in docker.calls if c.argv[1] in ("stop", "start")]
    assert order == ["stop", "start"]
    assert all("qbit" in c.argv for c in docker.calls if c.argv[1] in ("stop", "start"))
    assert _pbkdf2_matches(_password_value(open(_conf(cfg), encoding="utf-8").read()), "Http-Pass")


def test_qbit_user_managed_password_is_not_touched_and_records_failure(qbit_env, docker):
    cfg = os.path.join(qbit_env, "appdata", "qbit", "config")
    os.makedirs(os.path.join(cfg, "qBittorrent"))
    original = '[Preferences]\nWebUI\\Password_PBKDF2="@ByteArray(AAAA:BBBB)"\n'
    with open(_conf(cfg), "w", encoding="utf-8", newline="") as f:
        f.write(original)

    _run_qbit(qbit_env)

    assert docker.commands("stop") == [] and docker.commands("start") == []
    assert open(_conf(cfg), encoding="utf-8", newline="").read() == original
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1 and "docker logs qbit" in failures[0]


def test_qbit_seeding_failure_restarts_container_and_records_failure(qbit_env, docker, monkeypatch):
    cfg = os.path.join(qbit_env, "appdata", "qbit", "config")
    os.makedirs(os.path.join(cfg, "qBittorrent"))
    with open(_conf(cfg), "w", encoding="utf-8") as f:
        f.write("[Preferences]\n")
    monkeypatch.setattr(stitch_helpers, "seed_qbittorrent_credentials",
                        MagicMock(side_effect=PermissionError("denied")))

    _run_qbit(qbit_env)

    assert [c.argv[1] for c in docker.calls if c.argv[1] in ("stop", "start")] == ["stop", "start"]
    assert len(stitch_helpers.pop_failures()) == 1


def test_qbit_vpn_variant_is_not_seeded(qbit_env, docker):
    """binhex's image keeps its VPN-interface settings in its own default conf,
    so a minimal seeded conf would drop them; the VPN variant stays as before."""
    _run_qbit(qbit_env, seed=False)
    assert docker.commands("stop") == []
    assert len(stitch_helpers.pop_failures()) == 1


def test_legacy_password_ha1_line_counts_as_a_user_password(tmp_path):
    cfg = str(tmp_path / "cfg")
    os.makedirs(os.path.join(cfg, "qBittorrent"))
    conf = os.path.join(cfg, "qBittorrent", "qBittorrent.conf")
    original = '[Preferences]\nWebUI\\Username=me\nWebUI\\Password_ha1=@ByteArray(0123456789abcdef0123456789abcdef)\n'
    with open(conf, "w", encoding="utf-8", newline="") as f:
        f.write(original)

    assert stitch_helpers.qbittorrent_seed_needed(cfg) is False
    assert stitch_helpers.seed_qbittorrent_credentials(cfg, "admin", "pw") == "user-managed"
    assert open(conf, encoding="utf-8", newline="").read() == original

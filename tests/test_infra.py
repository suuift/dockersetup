"""Tests for the reverse-proxy / local-DNS / backup infra plugins:
npm_plus_goaccess.py, caddy.py, pihole.py, adguardhome.py, kopia.py, and
their shared src/apps/infra_helpers.py.
"""
import os
import json
import shutil
import pytest

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_infra")


@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    for key in ("HOME_DOMAIN", "LAN_NETWORK", "NPM_ADMIN_EMAIL", "NPM_ADMIN_PASSWORD", "KOPIA_PASSWORD"):
        monkeypatch.delenv(key, raising=False)

    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    yield
    if os.path.exists(TEST_DEPLOY_DIR):
        shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)


def _set_selected(monkeypatch, selected):
    from src.utils.state import set_metadata
    set_metadata({"selected_services": selected})


# ---------------------------------------------------------------------------
# infra_helpers
# ---------------------------------------------------------------------------

def test_slugify():
    from src.apps.infra_helpers import slugify
    assert slugify("npm plus (+goaccess)") == "npm-plus-goaccess"
    assert slugify("sonarr") == "sonarr"
    assert slugify("qbittorrent-vpn") == "qbittorrent-vpn"


def test_get_home_domain_default_and_override(monkeypatch):
    from src.apps.infra_helpers import get_home_domain
    assert get_home_domain() == "home.lan"
    monkeypatch.setenv("HOME_DOMAIN", "example.internal")
    assert get_home_domain() == "example.internal"


def test_get_container_name_parses_compose_template():
    from src.apps.infra_helpers import get_container_name
    from src.apps.loader import load_apps
    apps = load_apps()
    assert get_container_name(apps["qbittorrent"]) == "qbit"
    assert get_container_name(apps["sonarr"]) == "sonarr"


def test_get_host_lan_ip_falls_back_to_lan_network(monkeypatch):
    from src.apps import infra_helpers

    def fail_socket(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(infra_helpers.socket, "socket", fail_socket)
    monkeypatch.setenv("LAN_NETWORK", "10.20.30.0/24")
    assert infra_helpers.get_host_lan_ip() == "10.20.30.1"


def test_get_host_lan_ip_ultimate_fallback(monkeypatch):
    from src.apps import infra_helpers

    def fail_socket(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(infra_helpers.socket, "socket", fail_socket)
    monkeypatch.delenv("LAN_NETWORK", raising=False)
    assert infra_helpers.get_host_lan_ip() == "127.0.0.1"


def test_is_reverse_proxy_selected(monkeypatch):
    from src.apps.infra_helpers import is_reverse_proxy_selected
    _set_selected(monkeypatch, ["sonarr"])
    assert is_reverse_proxy_selected() is False
    _set_selected(monkeypatch, ["sonarr", "caddy"])
    assert is_reverse_proxy_selected() is True


def test_get_web_service_targets_excludes_infra_apps(monkeypatch):
    from src.apps.infra_helpers import get_web_service_targets
    _set_selected(monkeypatch, ["sonarr", "caddy", "pihole", "kopia", "radarr"])
    targets = get_web_service_targets()
    keys = {t["key"] for t in targets}
    assert keys == {"sonarr", "radarr"}
    for t in targets:
        assert t["port"] > 0
        assert t["container"]


# ---------------------------------------------------------------------------
# npm_plus_goaccess
# ---------------------------------------------------------------------------

def test_npm_plus_creates_proxy_hosts(monkeypatch):
    from src.apps.npm_plus_goaccess import NpmPlusGoaccessApp
    _set_selected(monkeypatch, ["npm plus (+goaccess)", "sonarr"])

    # npmplus auth/API now runs on a persistent requests.Session (cookie
    # token) - mock the session request method instead of rest_invoker.
    import requests
    calls = []

    class FakeResponse:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            for url, method, _ in calls:
                pass
            return [] if calls and calls[-1][1] == "GET" else {"status": "ok"}

    def fake_request(self, method, url, json=None, **kwargs):
        calls.append((url, method, json))
        return FakeResponse()

    # _get_token falls back to "cookie-session" when the jar is empty, so no
    # cookie mocking is needed.
    monkeypatch.setattr(requests.Session, "request", fake_request)

    app = NpmPlusGoaccessApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: {})

    assert len(results) == 1
    assert "sonarr.home.lan" in results[0]
    post_calls = [c for c in calls if c[1] == "POST" and "/nginx/proxy-hosts" in c[0]]
    assert len(post_calls) == 1
    payload = post_calls[0][2]
    assert payload["domain_names"] == ["sonarr.home.lan"]
    assert payload["forward_host"] == "sonarr"
    assert payload["forward_port"] == 8989

    # NPM admin creds should be persisted to .env for reuse.
    env_path = os.path.join(TEST_DEPLOY_DIR, ".env")
    with open(env_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "NPM_ADMIN_EMAIL=admin@example.com" in content
    # Password is now generated (npmplus has no default account)
    assert "NPM_ADMIN_PASSWORD=" in content and "changeme" not in content


def test_npm_plus_idempotent_skips_existing_domain(monkeypatch):
    from src.apps.npm_plus_goaccess import NpmPlusGoaccessApp
    import requests
    _set_selected(monkeypatch, ["npm plus (+goaccess)", "sonarr"])

    # run_stitching talks to npmplus through its own requests.Session (the
    # rest_invoker argument is unused), so mock the session boundary: no real
    # HTTP request and, via the unreachable auth path, no `docker exec`.
    class FakeResponse:
        status_code = 200
        def __init__(self, payload):
            self._payload = payload
        def raise_for_status(self):
            pass
        def json(self):
            return self._payload

    def fake_request(self, method, url, json=None, **kwargs):
        if "/tokens" in url:
            return FakeResponse({"expires": "never"})
        if method == "GET" and "/nginx/proxy-hosts" in url:
            return FakeResponse([{"domain_names": ["sonarr.home.lan"]}])
        if method == "POST" and "/nginx/proxy-hosts" in url:
            raise AssertionError("should not create a proxy host that already exists")
        return FakeResponse({"status": "ok"})

    monkeypatch.setattr(requests.Session, "request", fake_request)

    app = NpmPlusGoaccessApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: {})
    assert results == []


def test_npm_plus_auth_failure_records_failure(monkeypatch):
    import subprocess
    import requests
    from src.apps.npm_plus_goaccess import NpmPlusGoaccessApp
    from src.apps import stitch_helpers
    stitch_helpers.pop_failures()
    _set_selected(monkeypatch, ["npm plus (+goaccess)", "sonarr"])

    # Every API call fails, so the app falls back to `docker exec npmplus
    # password-reset.js`; fake that call (it fails too) instead of running docker.
    def failing_request(self, method, url, **kwargs):
        raise requests.ConnectionError("connection refused")

    docker_calls = []

    real_run = subprocess.run

    def fake_run(argv, *a, **k):
        if argv and argv[0] == "docker":
            docker_calls.append(list(argv))
            raise subprocess.CalledProcessError(1, argv)
        return real_run(argv, *a, **k)  # e.g. icacls on the .env file

    monkeypatch.setattr(requests.Session, "request", failing_request)
    monkeypatch.setattr(subprocess, "run", fake_run)

    app = NpmPlusGoaccessApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: {})
    assert results == []
    assert [c[:4] for c in docker_calls] == [["docker", "exec", "npmplus", "password-reset.js"]]
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    assert "npm plus" in failures[0]


# ---------------------------------------------------------------------------
# caddy
# ---------------------------------------------------------------------------

def test_caddy_generates_caddyfile(monkeypatch):
    from src.apps.caddy import CaddyApp
    _set_selected(monkeypatch, ["caddy", "sonarr", "radarr"])

    app = CaddyApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert len(results) == 1

    caddyfile_path = os.path.join(TEST_DEPLOY_DIR, "appdata", "caddy", "Caddyfile")
    with open(caddyfile_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "sonarr.home.lan" in content
    assert "reverse_proxy sonarr:8989" in content
    assert "radarr.home.lan" in content


def test_caddy_leaves_user_authored_file_untouched(monkeypatch):
    from src.apps.caddy import CaddyApp
    _set_selected(monkeypatch, ["caddy", "sonarr"])

    caddy_dir = os.path.join(TEST_DEPLOY_DIR, "appdata", "caddy")
    os.makedirs(caddy_dir, exist_ok=True)
    caddyfile_path = os.path.join(caddy_dir, "Caddyfile")
    with open(caddyfile_path, "w", encoding="utf-8") as f:
        f.write("# hand-written config\nexample.com {\n  respond \"hi\"\n}\n")

    app = CaddyApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert results == []

    with open(caddyfile_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "hand-written config" in content
    assert "sonarr.home.lan" not in content


def test_caddy_regenerates_previously_generated_file(monkeypatch):
    from src.apps.caddy import CaddyApp
    from src.apps.infra_helpers import CADDY_MARKER
    _set_selected(monkeypatch, ["caddy", "sonarr"])

    caddy_dir = os.path.join(TEST_DEPLOY_DIR, "appdata", "caddy")
    os.makedirs(caddy_dir, exist_ok=True)
    caddyfile_path = os.path.join(caddy_dir, "Caddyfile")
    with open(caddyfile_path, "w", encoding="utf-8") as f:
        f.write(f"{CADDY_MARKER}\n\nstale.home.lan {{\n  reverse_proxy stale:1\n}}\n")

    app = CaddyApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert len(results) == 1
    with open(caddyfile_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert "sonarr.home.lan" in content


# ---------------------------------------------------------------------------
# pihole
# ---------------------------------------------------------------------------

def test_pihole_skips_without_reverse_proxy(monkeypatch):
    from src.apps.pihole import PiholeApp
    _set_selected(monkeypatch, ["pihole", "sonarr"])
    app = PiholeApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert results == []
    custom_list = os.path.join(TEST_DEPLOY_DIR, "appdata", "pihole", "etc", "custom.list")
    assert not os.path.exists(custom_list)


def test_pihole_writes_dns_records_when_proxy_selected(monkeypatch):
    from src.apps import infra_helpers
    from src.apps.pihole import PiholeApp
    monkeypatch.setattr(infra_helpers, "get_host_lan_ip", lambda: "192.168.1.50")
    _set_selected(monkeypatch, ["pihole", "caddy", "sonarr"])

    app = PiholeApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert len(results) == 1

    custom_list = os.path.join(TEST_DEPLOY_DIR, "appdata", "pihole", "etc", "custom.list")
    with open(custom_list, "r", encoding="utf-8") as f:
        content = f.read()
    assert "192.168.1.50 sonarr.home.lan" in content

    # Re-running is idempotent: no new results, file content stable.
    results2 = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert results2 == []
    with open(custom_list, "r", encoding="utf-8") as f:
        content2 = f.read()
    assert content2 == content


def test_pihole_preserves_manual_entries(monkeypatch):
    from src.apps import infra_helpers
    from src.apps.pihole import PiholeApp
    monkeypatch.setattr(infra_helpers, "get_host_lan_ip", lambda: "192.168.1.50")
    _set_selected(monkeypatch, ["pihole", "caddy", "sonarr"])

    etc_dir = os.path.join(TEST_DEPLOY_DIR, "appdata", "pihole", "etc")
    os.makedirs(etc_dir, exist_ok=True)
    custom_list = os.path.join(etc_dir, "custom.list")
    with open(custom_list, "w", encoding="utf-8") as f:
        f.write("10.0.0.5 manual.example.com\n")

    app = PiholeApp()
    app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    with open(custom_list, "r", encoding="utf-8") as f:
        content = f.read()
    assert "manual.example.com" in content
    assert "sonarr.home.lan" in content


# ---------------------------------------------------------------------------
# adguardhome
# ---------------------------------------------------------------------------

def test_adguardhome_skips_without_reverse_proxy(monkeypatch):
    from src.apps.adguardhome import AdguardHomeApp
    _set_selected(monkeypatch, ["adguardhome", "sonarr"])
    app = AdguardHomeApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert results == []


def test_adguardhome_records_failure_when_config_missing(monkeypatch):
    from src.apps.adguardhome import AdguardHomeApp
    from src.apps import stitch_helpers
    stitch_helpers.pop_failures()
    _set_selected(monkeypatch, ["adguardhome", "caddy", "sonarr"])

    app = AdguardHomeApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert results == []
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    assert "AdGuardHome.yaml" in failures[0]


def test_adguardhome_adds_rewrites_when_config_present(monkeypatch):
    from src.apps import infra_helpers
    from src.apps.adguardhome import AdguardHomeApp
    monkeypatch.setattr(infra_helpers, "get_host_lan_ip", lambda: "192.168.1.50")
    _set_selected(monkeypatch, ["adguardhome", "caddy", "sonarr"])

    config_dir = os.path.join(TEST_DEPLOY_DIR, "appdata", "adguardhome", "confdir")
    os.makedirs(config_dir, exist_ok=True)
    config_path = os.path.join(config_dir, "AdGuardHome.yaml")
    with open(config_path, "w", encoding="utf-8") as f:
        f.write("http:\n  address: 0.0.0.0:80\ndns:\n  port: 53\n")

    app = AdguardHomeApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert len(results) == 1

    from ruamel.yaml import YAML
    yaml = YAML()
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.load(f)
    rewrites = config["dns"]["rewrites"]
    assert {"domain": "sonarr.home.lan", "answer": "192.168.1.50"} in [dict(r) for r in rewrites]

    # Idempotent re-run.
    results2 = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert results2 == []


# ---------------------------------------------------------------------------
# kopia
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_docker(monkeypatch):
    """Kopia stitching runs `docker exec`; keep it on the fake docker CLI
    (tests/gui/fake_docker.py) so real docker is never reached. `kopia
    repository status` fails (no repository yet), everything else succeeds."""
    from tests.gui.fake_docker import FakeDocker

    class _NoRepoYet(FakeDocker):
        def _answer(self, argv, cwd):
            if argv[-2:] == ["repository", "status"]:
                return 1, "", "repository is not connected\n"
            return super()._answer(argv, cwd)

    fake = _NoRepoYet().install(monkeypatch)
    yield fake
    assert not fake.unexpected


def test_kopia_generates_password_policy_and_script(monkeypatch, fake_docker):
    from src.apps.kopia import KopiaApp
    from src.apps import stitch_helpers
    stitch_helpers.pop_failures()
    _set_selected(monkeypatch, ["kopia"])

    app = KopiaApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)

    assert any("KOPIA_PASSWORD" in r for r in results)
    assert any("policy" in r.lower() for r in results)

    env_path = os.path.join(TEST_DEPLOY_DIR, ".env")
    with open(env_path, "r", encoding="utf-8") as f:
        env_content = f.read()
    assert "KOPIA_PASSWORD=" in env_content

    config_dir = os.path.join(TEST_DEPLOY_DIR, "appdata", "kopia", "config")
    policy_path = os.path.join(config_dir, "snapshot-policy.json")
    script_path = os.path.join(config_dir, "kopia-setup.sh")
    assert os.path.exists(policy_path)
    assert os.path.exists(script_path)

    with open(policy_path, "r", encoding="utf-8") as f:
        policy = json.load(f)
    assert policy["retention"]["keepDaily"] == 7
    assert "/source/appdata" in policy["sources"]
    assert "/source/env/.env" in policy["sources"]

    # the generated script is LF-only (it runs under sh in the container)
    with open(script_path, "rb") as f:
        assert b"\r" not in f.read()

    # `docker exec` of the script succeeded on the fake, so nothing is left to do by hand
    assert stitch_helpers.pop_failures() == []
    assert any(c.argv[-1] == "/app/config/kopia-setup.sh" for c in fake_docker.commands("exec"))


def test_kopia_reuses_existing_password(monkeypatch, fake_docker):
    from src.apps.kopia import KopiaApp
    from src.utils.state import set_env_var
    _set_selected(monkeypatch, ["kopia"])

    env_path = os.path.join(TEST_DEPLOY_DIR, ".env")
    set_env_var("KOPIA_PASSWORD", "already-set-password", file_path=env_path)
    monkeypatch.setenv("KOPIA_PASSWORD", "already-set-password")

    app = KopiaApp()
    results = app.run_stitching({}, TEST_DEPLOY_DIR, lambda *a, **k: None)
    assert not any("Generated KOPIA_PASSWORD" in r for r in results)

    with open(env_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert content.count("KOPIA_PASSWORD=") == 1
    assert "already-set-password" in content

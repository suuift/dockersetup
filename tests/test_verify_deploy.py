"""Tests for src/modules/verify_deploy.py (post-deploy smoke report).

Docker / socket probes (_container_running, _http_responds) are mocked; the
status matrix, port resolution, summary roll-up and metadata persistence are
exercised for real against a tmp deployment dir.
"""

import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.modules import verify_deploy as vd
from src.utils import state


@pytest.fixture(autouse=True)
def isolated_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    # run_verification -> export_port_overrides mutates os.environ; keep it clean.
    for k in list(os.environ):
        if k.endswith("_PORT"):
            monkeypatch.delenv(k, raising=False)
    return tmp_path


@pytest.fixture(autouse=True)
def no_docker_logs(monkeypatch):
    # FAIL rows read `docker logs`; every docker probe in this file is mocked.
    monkeypatch.setattr(vd, "_docker_logs_tail", lambda svc, lines=20, **kw: "")


def _probes(monkeypatch, running=True, http=True):
    monkeypatch.setattr(vd, "_container_running", lambda svc: running)
    monkeypatch.setattr(vd, "_http_responds", lambda port, timeout=2: http)


# ---------------------------------------------------------------------------
# _is_action_needed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("msg", [
    "kopia: repository initialization needs one manual step - run kopia repository create",
    "tautulli: no Plex token available, skipping injection",
    "qbittorrent: temporary password printed in docker logs",
    "seerr: settings API requires first sign-in",
    "prowlarr: failed to seed free indexer 1337x",
    "plex: PLEX_TOKEN not set - library auto-creation was skipped",
])
def test_is_action_needed_known_markers(msg):
    assert vd._is_action_needed(msg) is True


@pytest.mark.parametrize("msg", [
    "sonarr: connection refused",
    "radarr -> prowlarr: HTTP 500",
    "",
])
def test_is_action_needed_real_failures(msg):
    assert vd._is_action_needed(msg) is False


# ---------------------------------------------------------------------------
# _resolved_port precedence
# ---------------------------------------------------------------------------

def test_port_prefers_env_override(monkeypatch):
    monkeypatch.setenv("SONARR_PORT", "9999")
    md = {"resolved_ports": {"sonarr": 8888}}
    assert vd._resolved_port("sonarr", "8989", md) == 9999


def test_port_ignores_non_numeric_env_override(monkeypatch):
    monkeypatch.setenv("SONARR_PORT", "abc")
    md = {"resolved_ports": {"sonarr": "8888"}}
    assert vd._resolved_port("sonarr", "8989", md) == 8888


def test_port_falls_back_to_registry_port():
    assert vd._resolved_port("sonarr", "8989", {}) == 8989
    assert vd._resolved_port("sonarr", 8989, {"resolved_ports": None}) == 8989


@pytest.mark.parametrize("reg_port", [None, "0", "", "n/a"])
def test_port_none_when_nothing_usable(reg_port):
    assert vd._resolved_port("sonarr", reg_port, {}) is None


def test_port_bad_resolved_value_falls_through_to_registry():
    assert vd._resolved_port("sonarr", "8989", {"resolved_ports": {"sonarr": "x"}}) == 8989


def test_port_env_key_handles_special_app_keys(monkeypatch):
    monkeypatch.setenv("NPM_PLUS_PORT", "8181")
    assert vd._resolved_port("npm plus (+goaccess)", "81", {}) == 8181


# ---------------------------------------------------------------------------
# _container_running (docker inspect parsing)
# ---------------------------------------------------------------------------

def _fake_inspect(monkeypatch, returncode=0, stdout="true\n", raises=None):
    import subprocess
    monkeypatch.setattr(vd, "_container_name", lambda svc: "qbit")
    seen = {}

    def fake_run(args, **kw):
        seen["args"] = args
        if raises:
            raise raises
        return SimpleNamespace(returncode=returncode, stdout=stdout)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def test_container_running_true_uses_declared_container_name(monkeypatch):
    seen = _fake_inspect(monkeypatch, stdout="true\n")
    assert vd._container_running("qbittorrent") is True
    assert seen["args"][-1] == "qbit"


@pytest.mark.parametrize("kwargs", [
    {"stdout": "false\n"},
    {"returncode": 1, "stdout": "true"},
    {"raises": FileNotFoundError("docker")},
])
def test_container_running_false_cases(monkeypatch, kwargs):
    _fake_inspect(monkeypatch, **kwargs)
    assert vd._container_running("qbittorrent") is False


def test_http_responds_requires_port(monkeypatch):
    assert vd._http_responds(None) is False
    assert vd._http_responds(0) is False
    called = {}
    import src.modules.auto_configure as ac
    monkeypatch.setattr(ac, "test_port", lambda host, port, timeout=2: called.setdefault("a", (host, port)) and True)
    assert vd._http_responds(8989) is True
    assert called["a"] == ("127.0.0.1", 8989)


# ---------------------------------------------------------------------------
# verify_service status matrix
# ---------------------------------------------------------------------------

def test_status_ok_with_stitch_note(monkeypatch):
    _probes(monkeypatch)
    r = vd.verify_service("sonarr", "8989", {"auto_config_results": ["Sonarr linked to Prowlarr"]})
    assert r["status"] == vd.STATUS_OK
    assert r["reason"] == "Running (port 8989 responding), stitched"
    assert (r["port"], r["container_running"], r["http_ok"]) == (8989, True, True)


def test_status_ok_without_port(monkeypatch):
    _probes(monkeypatch)
    r = vd.verify_service("watchtower", "0", {})
    assert r["status"] == vd.STATUS_OK
    assert r["reason"] == "Running"
    assert r["port"] is None


def test_status_fail_when_container_down_skips_http_probe(monkeypatch):
    monkeypatch.setattr(vd, "_container_running", lambda svc: False)
    http = MagicMock(return_value=True)
    monkeypatch.setattr(vd, "_http_responds", http)
    r = vd.verify_service("sonarr", "8989", {})
    assert r["status"] == vd.STATUS_FAIL
    assert r["http_ok"] is False
    http.assert_not_called()


def test_status_warn_when_port_silent(monkeypatch):
    _probes(monkeypatch, running=True, http=False)
    r = vd.verify_service("sonarr", "8989", {})
    assert r["status"] == vd.STATUS_WARN
    assert "8989" in r["reason"]


def test_status_warn_on_real_stitch_failure(monkeypatch):
    _probes(monkeypatch)
    r = vd.verify_service("sonarr", "8989", {"auto_config_failures": ["sonarr: connection refused"]})
    assert r["status"] == vd.STATUS_WARN
    assert "stitching reported a failure" in r["reason"]


def test_action_needed_downgrades_a_down_container_to_info(monkeypatch):
    monkeypatch.setattr(vd, "_container_running", lambda svc: False)
    monkeypatch.setattr(vd, "_http_responds", lambda *a, **k: False)
    md = {"auto_config_failures": ["kopia: repository initialization needs one manual step"]}
    r = vd.verify_service("kopia", "51515", md)
    assert r["status"] == vd.STATUS_INFO


def test_action_needed_with_real_failure_still_warns(monkeypatch):
    _probes(monkeypatch)
    md = {"auto_config_failures": [
        "seerr: requires first sign-in",
        "seerr: unexpected HTTP 500",
    ]}
    r = vd.verify_service("seerr", "5055", md)
    assert r["status"] == vd.STATUS_WARN


def test_failure_attribution_uses_owner_prefix_only(monkeypatch):
    """Seerr's message mentioning Sonarr must not be counted against sonarr."""
    _probes(monkeypatch)
    md = {"auto_config_failures": ["seerr: could not reach Sonarr/Radarr"]}
    assert vd.verify_service("sonarr", "8989", md)["status"] == vd.STATUS_OK
    assert vd.verify_service("seerr", "5055", md)["status"] == vd.STATUS_WARN


def test_failure_attribution_arrow_form(monkeypatch):
    _probes(monkeypatch)
    md = {"auto_config_failures": ["radarr -> prowlarr: sync failed"]}
    assert vd.verify_service("radarr", "7878", md)["status"] == vd.STATUS_WARN
    assert vd.verify_service("prowlarr", "9696", md)["status"] == vd.STATUS_OK


def test_failure_attribution_is_an_exact_app_match_not_a_prefix(monkeypatch):
    """"qBittorrent-VPN: ..." starts with "qbittorrent" but belongs to qbittorrent-vpn."""
    _probes(monkeypatch)
    md = {"auto_config_failures": ["qBittorrent-VPN: could not log in"]}
    assert vd.verify_service("qbittorrent", "8081", md)["status"] == vd.STATUS_OK
    assert vd.verify_service("qbittorrent-vpn", "8081", md)["status"] == vd.STATUS_WARN
    md = {"auto_config_failures": ["Qbittorrent: could not log in"]}
    assert vd.verify_service("qbittorrent", "8081", md)["status"] == vd.STATUS_WARN
    assert vd.verify_service("qbittorrent-vpn", "8081", md)["status"] == vd.STATUS_OK


@pytest.mark.parametrize("svc,msg", [
    ("jellyfin", "Jellyfin library 'Movies': creation failed (boom)"),
    ("plex", "Plex library 'TV': creation failed (boom)"),
    ("npm plus (+goaccess)", "npm plus: failed to create proxy host a.b (boom)"),
    ("sonarr", "sonarr: live service rejected its API key even after refresh and restart"),
], ids=["jellyfin-library", "plex-library", "npm-plus", "key-form"])
def test_failure_attribution_keeps_the_real_message_forms(monkeypatch, svc, msg):
    _probes(monkeypatch)
    assert vd.verify_service(svc, "1234", {"auto_config_failures": [msg]})["status"] == vd.STATUS_WARN
    assert vd.verify_service("unrelated", "1234", {"auto_config_failures": [msg]})["status"] == vd.STATUS_OK


# ---------------------------------------------------------------------------
# run_verification
# ---------------------------------------------------------------------------

@pytest.fixture
def registry(monkeypatch):
    ports = {"sonarr": 8989, "radarr": 7878, "plex": 0}
    apps = {k: SimpleNamespace(port=p) for k, p in ports.items()}
    import src.apps.loader as loader
    monkeypatch.setattr(loader, "load_apps", lambda: apps)
    return apps


def _seed_metadata(extra=None):
    md = {"selected_services": ["sonarr", "radarr"]}
    md.update(extra or {})
    state.set_metadata(md)


def test_run_verification_all_pass_persists_report(monkeypatch, registry):
    _probes(monkeypatch)
    _seed_metadata()
    report = vd.run_verification(print_report=False)

    assert report["summary"] == "PASS"
    assert report["counts"] == {"ok": 2, "warn": 0, "fail": 0, "info": 0, "total": 2}
    assert [s["service"] for s in report["services"]] == ["sonarr", "radarr"]
    assert [s["port"] for s in report["services"]] == [8989, 7878]

    # stored on disk (not just in the cache) with the ownership marker preserved
    with open(state.get_metadata_path(), encoding="utf-8") as f:
        on_disk = json.load(f)
    assert on_disk["last_verification"]["summary"] == "PASS"
    assert on_disk["managed_by"] == state.MANAGED_BY_MARKER
    assert on_disk["selected_services"] == ["sonarr", "radarr"]


def test_run_verification_partial_when_a_port_is_silent(monkeypatch, registry):
    monkeypatch.setattr(vd, "_container_running", lambda svc: True)
    monkeypatch.setattr(vd, "_http_responds", lambda port, timeout=2: port != 7878)
    _seed_metadata()
    report = vd.run_verification(print_report=False)
    assert report["summary"] == "PARTIAL"
    assert report["counts"]["warn"] == 1 and report["counts"]["ok"] == 1


def test_run_verification_fail_beats_warn(monkeypatch, registry):
    monkeypatch.setattr(vd, "_container_running", lambda svc: svc != "radarr")
    monkeypatch.setattr(vd, "_http_responds", lambda port, timeout=2: False)
    _seed_metadata()
    report = vd.run_verification(print_report=False)
    # sonarr: running but silent -> WARN; radarr: down -> FAIL
    assert report["counts"]["warn"] == 1 and report["counts"]["fail"] == 1
    assert report["summary"] == "FAIL"


def test_run_verification_info_only_is_a_pass(monkeypatch, registry):
    _probes(monkeypatch)
    _seed_metadata({"selected_services": ["sonarr"],
                    "auto_config_failures": ["sonarr: no Plex token available"]})
    report = vd.run_verification(print_report=False)
    assert report["counts"]["info"] == 1
    assert report["summary"] == "PASS"


def test_run_verification_zero_services_is_never_a_pass(monkeypatch, registry):
    _probes(monkeypatch)
    _seed_metadata({"selected_services": []})
    report = vd.run_verification(print_report=False)
    assert report["summary"] == "FAIL"
    assert report["counts"]["total"] == 0


def test_run_verification_explicit_services_override_metadata(monkeypatch, registry):
    _probes(monkeypatch)
    _seed_metadata({"selected_services": ["sonarr", "radarr"]})
    report = vd.run_verification(selected_services=["plex"], print_report=False)
    assert [s["service"] for s in report["services"]] == ["plex"]
    assert report["services"][0]["port"] is None  # registry port 0 means "no web port"
    assert report["services"][0]["status"] == vd.STATUS_OK


def test_run_verification_reads_port_overrides_from_deploy_env(monkeypatch, registry, isolated_deploy):
    seen = []
    monkeypatch.setattr(vd, "_container_running", lambda svc: True)
    monkeypatch.setattr(vd, "_http_responds", lambda port, timeout=2: seen.append(port) or True)
    (isolated_deploy / ".env").write_text("SONARR_PORT=18989\nOTHER=1\n", encoding="utf-8")
    _seed_metadata({"selected_services": ["sonarr"]})
    try:
        report = vd.run_verification(print_report=False)
    finally:
        os.environ.pop("SONARR_PORT", None)
    assert report["services"][0]["port"] == 18989
    assert seen == [18989]


def test_run_verification_prints_table_and_summary(monkeypatch, registry, capsys):
    _probes(monkeypatch)
    _seed_metadata()
    vd.run_verification(print_report=True)
    out = capsys.readouterr().out
    assert "Deployment Verification" in out
    assert "sonarr" in out
    assert "Verification result" in out and "PASS" in out

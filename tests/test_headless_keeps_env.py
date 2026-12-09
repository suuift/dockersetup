"""QC fix 1: in headless mode (including --defaults) the default for every prompt
is the value already in the .env, then the built-in default. A re-run must not
reset TZ, PUID, PGID, HTTP_USERNAME, DATADRIVE or per-service settings. No docker, no prompts."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.modules import env_wizard
from tests.test_detect_defaults import FakePwd, _no_prompts


@pytest.fixture(autouse=True)
def headless(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.delenv("ANSWER_FILE_MODE", raising=False)
    monkeypatch.setattr(env_wizard, "platform", SimpleNamespace(system=lambda: "Linux"))
    monkeypatch.setattr(os, "getuid", lambda: 4242, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 4343, raising=False)
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({4242: 4343}))
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)


def _run(tmp_path, monkeypatch, env_lines, services, answer_env=None):
    from src.utils.state import clear_metadata_cache, get_metadata, set_metadata
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    clear_metadata_cache()
    md = get_metadata()
    md["selected_services"] = services
    set_metadata(md)
    if env_lines is not None:
        (tmp_path / ".env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    for k, v in (answer_env or {}).items():
        monkeypatch.setenv(k, v)
    p1, p2 = _no_prompts()
    with p1, p2, patch.object(env_wizard, "detect_timezone", return_value="Europe/Paris"):
        assert env_wizard.configure_environment() is True
    return env_wizard.read_env_file(str(tmp_path / ".env"))


def test_headless_rerun_keeps_existing_system_values(tmp_path, monkeypatch):
    values = _run(tmp_path, monkeypatch, [
        "TZ=Asia/Tokyo", "PUID=1234", "PGID=4321", "HTTP_USERNAME=boss",
        "DATADRIVE=/srv/custom-media", "HTTP_PASSWORD=keepme123"], ["sonarr"])
    assert values["TZ"] == "Asia/Tokyo"
    assert (values["PUID"], values["PGID"]) == ("1234", "4321")
    assert values["HTTP_USERNAME"] == "boss"
    assert values["DATADRIVE"] == "/srv/custom-media"
    assert values["HTTP_PASSWORD"] == "keepme123"


def test_headless_rerun_keeps_non_secret_service_settings(tmp_path, monkeypatch):
    values = _run(tmp_path, monkeypatch, ["VPN_SERVICE_PROVIDER=protonvpn", "SERVER_COUNTRIES=Switzerland"],
                  ["gluetun"])
    assert values["VPN_SERVICE_PROVIDER"] == "protonvpn"
    assert values["SERVER_COUNTRIES"] == "Switzerland"


def test_headless_first_run_still_uses_detected_defaults(tmp_path, monkeypatch):
    values = _run(tmp_path, monkeypatch, None, ["gluetun"])
    assert (values["TZ"], values["PUID"], values["PGID"], values["HTTP_USERNAME"]) == \
        ("Europe/Paris", "4242", "4343", "admin")
    assert values["VPN_SERVICE_PROVIDER"] == "mullvad"


def test_answer_file_values_win_over_the_existing_env(tmp_path, monkeypatch):
    values = _run(tmp_path, monkeypatch, ["TZ=Asia/Tokyo", "PUID=1234", "HTTP_USERNAME=boss"], ["sonarr"],
                  answer_env={"ANSWER_FILE_MODE": "true", "ANSWER_ENV_TZ": "Europe/Berlin",
                              "ANSWER_ENV_PUID": "99", "ANSWER_ENV_HTTP_USERNAME": "ops"})
    assert (values["TZ"], values["PUID"], values["HTTP_USERNAME"]) == ("Europe/Berlin", "99", "ops")


def test_headless_non_numeric_puid_pgid_in_env_fall_back_to_the_detected_ids(tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(env_wizard, "write_log", lambda msg, level="INFO": warnings.append((level, msg)))
    values = _run(tmp_path, monkeypatch, ["PUID=abc", "PGID=$(id)"], ["sonarr"])
    assert (values["PUID"], values["PGID"]) == ("4242", "4343")
    assert sum(1 for level, msg in warnings if level == "WARN" and ("PUID" in msg or "PGID" in msg)) == 2


def test_headless_numeric_puid_pgid_in_env_are_kept_without_a_warning(tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(env_wizard, "write_log", lambda msg, level="INFO": warnings.append((level, msg)))
    values = _run(tmp_path, monkeypatch, ["PUID=1234", "PGID=4321"], ["sonarr"])
    assert (values["PUID"], values["PGID"]) == ("1234", "4321")
    assert not [m for level, m in warnings if level == "WARN" and ("PUID" in m or "PGID" in m)]


def test_root_headless_non_numeric_puid_pgid_in_env_never_reach_the_env_file(tmp_path, monkeypatch):
    """QC r3: as root without sudo the .env values used to pass through unchecked."""
    monkeypatch.setattr(os, "getuid", lambda: 0, raising=False)
    warnings = []
    monkeypatch.setattr(env_wizard, "write_log", lambda msg, level="INFO": warnings.append((level, msg)))
    values = _run(tmp_path, monkeypatch, ["PUID=abc", "PGID=$(id)"], ["sonarr"])
    assert values["PUID"].isascii() and values["PUID"].isdigit()
    assert values["PGID"].isascii() and values["PGID"].isdigit()
    assert any(level == "WARN" and "PUID" in msg for level, msg in warnings)
    assert any(level == "WARN" and "PGID" in msg for level, msg in warnings)

"""Regression tests: resolved host-port remaps must land in .env under the
canonical port_env_key() name, including when the user declines overwrite."""
import os
import sys
import shutil
import pytest
from unittest.mock import patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_env_ports")

SPECIAL_KEYS = {
    "mariadb (+adminer)": "MARIADB_ADMINER_PORT",
    "mongodb (+mongo-express)": "MONGODB_MONGO_EXPRESS_PORT",
    "npm plus (+goaccess)": "NPM_PLUS_PORT",
    "postgresql (+cloudbeaver)": "POSTGRESQL_CLOUDBEAVER_PORT",
}


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    yield
    clear_metadata_cache()
    shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)


def _seed_metadata(resolved_ports):
    from src.utils.state import get_metadata, set_metadata
    metadata = get_metadata()
    metadata["selected_services"] = ["sonarr"]
    metadata["resolved_ports"] = resolved_ports
    set_metadata(metadata)


def _read_env():
    with open(os.path.join(TEST_DEPLOY_DIR, ".env"), "r", encoding="utf-8") as f:
        return dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)


def _run_wizard(overwrite):
    from src.modules import env_wizard
    with patch("src.modules.env_wizard.questionary") as mock_q, \
         patch("src.modules.env_wizard.safe_confirm", return_value=overwrite) as mock_confirm:
        mock_q.text.return_value.ask.return_value = ""
        mock_q.password.return_value.ask.return_value = ""
        mock_q.select.return_value.ask.return_value = ""
        assert env_wizard.configure_environment() is True
    return mock_confirm


def test_port_env_key_special_app_keys():
    from src.apps.stitch_helpers import port_env_key
    for app_key, expected in SPECIAL_KEYS.items():
        assert port_env_key(app_key) == expected


def test_resolved_ports_written_with_canonical_keys(monkeypatch):
    monkeypatch.setenv("DS_HEADLESS", "true")
    ports = {k: 20000 + i for i, k in enumerate(SPECIAL_KEYS)}
    ports["sonarr"] = 28989
    _seed_metadata(ports)

    _run_wizard(overwrite=True)

    env = _read_env()
    for i, (app_key, env_key) in enumerate(SPECIAL_KEYS.items()):
        assert env[env_key] == str(20000 + i)
    assert env["SONARR_PORT"] == "28989"
    # The old naive builder would have produced keys with spaces/parens.
    assert not any(" " in k or "(" in k for k in env)


def test_declined_overwrite_still_persists_port_remaps(monkeypatch):
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    env_path = os.path.join(TEST_DEPLOY_DIR, ".env")
    with open(env_path, "w", encoding="utf-8") as f:
        f.write("TZ=Europe/Paris\nHTTP_PASSWORD=keepme\nSONARR_PORT=8989\nUNRELATED=1\n")
    ports = {k: 21000 + i for i, k in enumerate(SPECIAL_KEYS)}
    ports["sonarr"] = 28989
    _seed_metadata(ports)

    mock_confirm = _run_wizard(overwrite=False)

    assert mock_confirm.called
    env = _read_env()
    # Remaps persisted, under canonical keys.
    assert env["SONARR_PORT"] == "28989"
    for i, env_key in enumerate(SPECIAL_KEYS.values()):
        assert env[env_key] == str(21000 + i)
    # Everything else untouched.
    assert env["TZ"] == "Europe/Paris"
    assert env["HTTP_PASSWORD"] == "keepme"
    assert env["UNRELATED"] == "1"


def test_declined_overwrite_without_remaps_leaves_env_unchanged(monkeypatch):
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    env_path = os.path.join(TEST_DEPLOY_DIR, ".env")
    original = "TZ=Europe/Paris\nSONARR_PORT=8989\n"
    with open(env_path, "w", encoding="utf-8") as f:
        f.write(original)
    _seed_metadata({})

    _run_wizard(overwrite=False)

    with open(env_path, "r", encoding="utf-8") as f:
        assert f.read() == original

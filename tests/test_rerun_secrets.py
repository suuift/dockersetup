"""A1 (fix/rerun-safety): re-running the env wizard over an existing .env keeps every secret.

No docker, no prompts: questionary and safe_confirm are patched.
"""
import os
import shutil
from unittest.mock import patch

import pytest

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_rerun_safety")
ENV_FILE = os.path.join(TEST_DEPLOY_DIR, ".env")

SECRET_KEYS = [
    "MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "DB_PASS", "MONGO_PASS",
    "KOPIA_PASSWORD", "CROWDSEC_API_KEY", "HTTP_PASSWORD",
]


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    saved = dict(os.environ)
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    yield
    clear_metadata_cache()
    shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)
    # apply_answer_file() writes os.environ directly; restore it.
    for k in list(os.environ):
        if k not in saved:
            del os.environ[k]
    os.environ.update(saved)


def _seed_services(services, resolved_ports=None):
    from src.utils.state import get_metadata, set_metadata
    metadata = get_metadata()
    metadata["selected_services"] = services
    metadata["resolved_ports"] = resolved_ports or {}
    set_metadata(metadata)


def _read_env():
    with open(ENV_FILE, "r", encoding="utf-8") as f:
        return dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)


def _write_env(**kv):
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        for k, v in kv.items():
            f.write(f"{k}={v}\n")


def _run_wizard(overwrite=True):
    from src.modules import env_wizard
    with patch("src.modules.env_wizard.questionary") as mock_q, \
         patch("src.modules.env_wizard.safe_confirm", return_value=overwrite):
        mock_q.text.return_value.ask.return_value = ""
        mock_q.password.return_value.ask.return_value = ""
        mock_q.select.return_value.ask.return_value = ""
        assert env_wizard.configure_environment() is True


# ---------------------------------------------------------------------------
# A1: re-run keeps secrets
# ---------------------------------------------------------------------------

EXISTING = {
    "MYSQL_ROOT_PASSWORD": "old-root", "MYSQL_PASSWORD": "old-dbpw", "DB_PASS": "old-dbpw",
    "MONGO_PASS": "old-mongo", "KOPIA_PASSWORD": "old-kopia",
    "CROWDSEC_API_KEY": "old-crowdsec", "HTTP_PASSWORD": "old-http",
}


def test_headless_rerun_keeps_every_existing_secret():
    """Reproducer: a headless re-run replaced all of these with new values."""
    _seed_services(["sonarr", "crowdsec"])
    _write_env(**EXISTING)

    _run_wizard()

    env = _read_env()
    for key, value in EXISTING.items():
        assert env[key] == value, key


def test_headless_rerun_fills_only_missing_secrets():
    _seed_services(["sonarr", "crowdsec"])
    partial = {k: v for k, v in EXISTING.items() if k not in ("MONGO_PASS", "KOPIA_PASSWORD")}
    _write_env(**partial)

    _run_wizard()

    env = _read_env()
    for key, value in partial.items():
        assert env[key] == value, key
    assert len(env["MONGO_PASS"]) == 24
    assert len(env["KOPIA_PASSWORD"]) == 24
    assert env["MONGO_PASS"] not in EXISTING.values()


def test_rerun_with_only_one_of_the_shared_db_keys_keeps_them_consistent():
    """MYSQL_PASSWORD and DB_PASS share one value; if only one survives, the
    other must take that value, not a fresh one."""
    _seed_services(["sonarr"])
    _write_env(MYSQL_PASSWORD="old-dbpw")

    _run_wizard()

    env = _read_env()
    assert env["MYSQL_PASSWORD"] == "old-dbpw"
    assert env["DB_PASS"] == "old-dbpw"


def test_overwrite_yes_in_interactive_mode_keeps_secrets(monkeypatch):
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    _seed_services(["sonarr", "crowdsec"])
    _write_env(**EXISTING)

    _run_wizard(overwrite=True)

    env = _read_env()
    for key, value in EXISTING.items():
        assert env[key] == value, key


def test_fresh_install_still_generates_secrets():
    _seed_services(["sonarr", "crowdsec"])
    assert not os.path.exists(ENV_FILE)

    _run_wizard()

    env = _read_env()
    for key in SECRET_KEYS:
        assert len(env[key]) == 24, key
    assert env["MYSQL_PASSWORD"] == env["DB_PASS"]


def test_rerun_keeps_per_service_secret_fields_instead_of_blanking_them():
    """Headless used each config field's default (blank for tokens/keys),
    wiping a key the user had already entered."""
    _seed_services(["notifiarr"])
    _write_env(NOTIFIARR_API_KEY="my-notifiarr-key")

    _run_wizard()

    assert _read_env()["NOTIFIARR_API_KEY"] == "my-notifiarr-key"


def test_answer_file_explicit_password_beats_existing_but_generate_keeps_it(tmp_path):
    from src.modules.answer_file import load_answer_file, apply_answer_file

    def apply(password):
        p = tmp_path / "a.yml"
        p.write_text(
            f"deploy_dir: {TEST_DEPLOY_DIR}\nselected_services:\n  - sonarr\n"
            f"env:\n  http_password: {password}\n", encoding="utf-8")
        os.environ.pop("ANSWER_ENV_HTTP_PASSWORD", None)
        apply_answer_file(load_answer_file(str(p)))
        _run_wizard()
        return _read_env()["HTTP_PASSWORD"]

    _write_env(**EXISTING)
    assert apply("generate") == "old-http"
    assert apply("explicit-new-pw") == "explicit-new-pw"

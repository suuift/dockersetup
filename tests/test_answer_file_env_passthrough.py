"""A3 (fix/rerun-safety): answer-file env.* keys beyond the six built-ins reach the .env.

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
# A3: answer-file env.* passthrough
# ---------------------------------------------------------------------------

def _apply_answer(tmp_path, env_yaml, services=("sonarr",)):
    from src.modules.answer_file import load_answer_file, apply_answer_file
    svc = "".join(f"  - {s}\n" for s in services)
    p = tmp_path / "answers.yml"
    p.write_text(f"deploy_dir: {TEST_DEPLOY_DIR}\nselected_services:\n{svc}env:\n{env_yaml}",
                 encoding="utf-8")
    apply_answer_file(load_answer_file(str(p)))


def test_answer_file_arbitrary_env_key_lands_in_env_file(tmp_path):
    """Reproducer: SONARR_API_KEY was accepted by the schema and dropped."""
    _apply_answer(tmp_path, "  SONARR_API_KEY: abc123\n  NOTIFIARR_API_KEY: nkey\n",
                  services=("sonarr", "notifiarr"))
    assert os.environ["ANSWER_ENV_SONARR_API_KEY"] == "abc123"

    _run_wizard()

    env = _read_env()
    assert env["SONARR_API_KEY"] == "abc123"
    assert env["NOTIFIARR_API_KEY"] == "nkey"


def test_answer_file_extra_env_key_resolves_generate_sentinel(tmp_path):
    _apply_answer(tmp_path, "  SOME_TOKEN: generate\n")
    value = os.environ["ANSWER_ENV_SOME_TOKEN"]
    assert value != "generate" and len(value) == 24


def test_answer_file_extra_env_key_overrides_existing_env_value(tmp_path):
    _write_env(SONARR_API_KEY="old")
    _apply_answer(tmp_path, "  SONARR_API_KEY: fromfile\n")
    _run_wizard()
    assert _read_env()["SONARR_API_KEY"] == "fromfile"


@pytest.mark.parametrize("bad", ["lowercase_key", "1STARTS_DIGIT", "HAS-DASH", "HAS SPACE", "A.B"])
def test_answer_file_rejects_invalid_env_key_names(tmp_path, bad):
    from src.modules.answer_file import load_answer_file
    p = tmp_path / "bad.yml"
    p.write_text(f"deploy_dir: {TEST_DEPLOY_DIR}\nselected_services:\n  - sonarr\n"
                 f"env:\n  \"{bad}\": x\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_answer_file(str(p))


def test_answer_file_builtin_keys_still_work_and_are_not_double_handled(tmp_path):
    _apply_answer(tmp_path, "  tz: Asia/Tokyo\n  http_username: someadmin\n")
    assert os.environ["ANSWER_ENV_TZ"] == "Asia/Tokyo"
    _run_wizard()
    env = _read_env()
    assert env["TZ"] == "Asia/Tokyo"
    assert env["HTTP_USERNAME"] == "someadmin"


def test_answer_file_extra_env_scalars_are_written_as_strings(tmp_path):
    _apply_answer(tmp_path, "  FEATURE_ON: true\n  SOME_PORT: 8080\n")
    _run_wizard()
    env = _read_env()
    assert env["FEATURE_ON"] == "true"
    assert env["SOME_PORT"] == "8080"


def test_answer_file_extra_generate_keeps_existing_value(tmp_path):
    _write_env(SONARR_API_KEY="existing-key")
    _apply_answer(tmp_path, "  SONARR_API_KEY: generate\n")
    _run_wizard()
    assert _read_env()["SONARR_API_KEY"] == "existing-key"


def test_extra_env_ignored_outside_answer_file_mode(monkeypatch):
    """A stray ANSWER_ENV_* variable must not reach the .env of a normal run."""
    monkeypatch.setenv("ANSWER_ENV_STRAY_KEY", "x")
    monkeypatch.delenv("ANSWER_FILE_MODE", raising=False)
    _seed_services(["sonarr"])
    _run_wizard()
    assert "STRAY_KEY" not in _read_env()

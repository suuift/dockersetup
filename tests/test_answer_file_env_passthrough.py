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
def test_answer_file_ignores_invalid_env_key_names_with_a_warning(tmp_path, bad):
    """Keys the pass-through does not accept were silently ignored before it
    existed: they must not fail validation now, only warn."""
    from src.modules.answer_file import load_answer_file
    p = tmp_path / "bad.yml"
    p.write_text(f"deploy_dir: {TEST_DEPLOY_DIR}\nselected_services:\n  - sonarr\n"
                 f"env:\n  \"{bad}\": x\n  GOOD_KEY: y\n", encoding="utf-8")
    with patch("src.modules.answer_file.write_log") as log:
        answer = load_answer_file(str(p))
    assert dict(answer.env.model_extra) == {"GOOD_KEY": "y"}
    assert any(bad in str(c.args[0]) and c.kwargs.get("level") == "WARN" for c in log.call_args_list)


def _load_yaml(tmp_path, env_yaml):
    from src.modules.answer_file import load_answer_file
    p = tmp_path / "a.yml"
    p.write_text(f"deploy_dir: {TEST_DEPLOY_DIR}\nselected_services:\n  - sonarr\nenv:\n{env_yaml}",
                 encoding="utf-8")
    return load_answer_file(str(p))


def test_answer_file_rejects_newline_value_that_would_inject_env_lines(tmp_path):
    """Reproducer: a block scalar smuggled MYSQL_ROOT_PASSWORD=evil into the .env."""
    with pytest.raises(ValueError, match="SONARR_API_KEY.*newline"):
        _load_yaml(tmp_path, "  SONARR_API_KEY: |\n    abc\n    MYSQL_ROOT_PASSWORD=evil\n")


def test_answer_file_rejects_quoted_multiline_value(tmp_path):
    with pytest.raises(ValueError, match="newline"):
        _load_yaml(tmp_path, "  B: \"x\\ny\"\n")


@pytest.mark.parametrize("raw", ["a\rb", "a\x00b", "a\nb"])
def test_answer_file_model_rejects_cr_nul_and_lf_in_values(raw):
    from src.modules.answer_file import AnswerFile
    with pytest.raises(ValueError, match="newline"):
        AnswerFile.model_validate({"deploy_dir": "x", "selected_services": ["sonarr"],
                                   "env": {"SOME_KEY": raw}})


@pytest.mark.parametrize("env_yaml", ["  SOME_KEY: [a, b]\n", "  SOME_KEY:\n    nested: x\n"])
def test_answer_file_rejects_non_scalar_values(tmp_path, env_yaml):
    with pytest.raises(ValueError, match="SOME_KEY.*single string"):
        _load_yaml(tmp_path, env_yaml)


def test_answer_file_extras_cannot_override_structural_keys(tmp_path):
    """Reproducer: DOCKERDIR/USERDIR/MYSQL_USER/CROWDSEC_ENABLED from the file
    replaced the values the installer derives."""
    _seed_services(["sonarr"])
    with patch("src.modules.answer_file.write_log") as log:
        _apply_answer(tmp_path, "  DOCKERDIR: /elsewhere\n  USERDIR: /elsewhere\n"
                                "  MYSQL_USER: evil\n  CROWDSEC_ENABLED: 'true'\n  KEEP_ME: yes\n")
    assert sum(1 for c in log.call_args_list if c.kwargs.get("level") == "WARN") >= 4
    assert "ANSWER_ENV_DOCKERDIR" not in os.environ
    _run_wizard()
    env = _read_env()
    assert env["DOCKERDIR"] == env["USERDIR"] != "/elsewhere"
    assert env["MYSQL_USER"] == "mediauser"
    assert env["CROWDSEC_ENABLED"] == "false"
    assert env["KEEP_ME"] == "yes"


def test_answer_env_extras_ignores_structural_keys_set_directly(monkeypatch):
    from src.modules.env_wizard import answer_env_extras
    monkeypatch.setenv("ANSWER_FILE_MODE", "true")
    monkeypatch.setenv("ANSWER_ENV_DOCKERDIR", "/elsewhere")
    monkeypatch.setenv("ANSWER_ENV_FINE_KEY", "ok")
    monkeypatch.setenv("ANSWER_ENV_MULTI_LINE", "a\nb")
    assert answer_env_extras() == {"FINE_KEY": "ok"}


@pytest.mark.parametrize("given", ["MYSQL_PASSWORD", "DB_PASS"])
def test_answer_file_db_password_sets_both_names(tmp_path, given):
    """Reproducer: only the named key changed; the other kept a generated value
    and the database and its clients disagreed."""
    _seed_services(["sonarr"])
    _apply_answer(tmp_path, f"  {given}: shared-secret\n")
    _run_wizard()
    env = _read_env()
    assert env["MYSQL_PASSWORD"] == "shared-secret"
    assert env["DB_PASS"] == "shared-secret"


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

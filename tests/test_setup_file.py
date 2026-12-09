"""Build-order step 1 of the apply design: every run ends by writing
<deploy>/dockersetup.yml, the answer-file schema holding the apps and the
non-secret choices. Secrets never appear in it. No docker, no prompts: the
phases that touch docker, the host or the network are replaced by recorders;
env_wizard, directories and compose generation run for real.
"""
import os
import shutil
import sys
from unittest.mock import MagicMock

import pytest

import dockersetup

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SANDBOX = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_setup_file")
SETUP = os.path.join(SANDBOX, "dockersetup.yml")


@pytest.fixture(autouse=True)
def sandbox(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", SANDBOX)
    monkeypatch.delenv("ANSWER_FILE_MODE", raising=False)
    saved = dict(os.environ)
    shutil.rmtree(SANDBOX, ignore_errors=True)
    os.makedirs(SANDBOX, exist_ok=True)
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    from src.utils import logger
    saved_logger = (logger._custom_log_path, logger._file_handler, list(logger._logger.handlers))
    yield
    for h in list(logger._logger.handlers):
        if h not in saved_logger[2]:
            logger._logger.removeHandler(h)
            h.close()
    logger._custom_log_path, logger._file_handler = saved_logger[0], saved_logger[1]
    clear_metadata_cache()
    shutil.rmtree(SANDBOX, ignore_errors=True)
    for k in list(os.environ):
        if k not in saved:
            del os.environ[k]
    os.environ.update(saved)


def _stub_host_phases(monkeypatch, fail_deploy=False):
    """Docker, the host and the network are recorders; the file-writing phases are real."""
    boom = AssertionError("a prompt was shown")
    for name in ("select", "text", "password", "checkbox", "confirm"):
        monkeypatch.setattr("questionary." + name, MagicMock(side_effect=boom))
    monkeypatch.setattr("src.utils.logger.safe_confirm", MagicMock(side_effect=boom))
    for module, attr, result in (("preflight", "run_system_preflight", True),
                                 ("deploy_preflight", "run_deploy_preflight", True),
                                 ("network", "setup_networks", True),
                                 ("auto_configure", "auto_stitch_services", True),
                                 ("verify_deploy", "run_verification", {"summary": "PASS"})):
        monkeypatch.setattr(f"src.modules.{module}.{attr}", lambda *a, _r=result, **k: _r)

    def deploy(*a, **k):
        if fail_deploy:
            raise RuntimeError("compose up failed")
        return True
    monkeypatch.setattr("src.modules.deploy_start.deploy_stacks", deploy)


def _answer(extra_env=""):
    from src.modules.answer_file import AnswerFile
    import io
    from ruamel.yaml import YAML
    text = f"""
deploy_dir: {SANDBOX}
selected_services: [sonarr, radarr, qbittorrent]
env:
  tz: Europe/Berlin
  puid: "1234"
  pgid: "5678"
  datadrive: {SANDBOX}/media
  http_username: boss
  http_password: hunter2-plaintext
  SONARR_API_KEY: sonarr-key-plaintext
{extra_env}flags:
  seed_opt_in: false
"""
    return AnswerFile.model_validate(dict(YAML().load(io.StringIO(text))))


def _run(answer):
    return dockersetup._run_answer(answer)


def test_an_unattended_run_writes_a_setup_file_that_reloads_and_holds_no_secret(monkeypatch):
    from src.modules.answer_file import load_answer_file
    _stub_host_phases(monkeypatch)
    assert _run(_answer()) == 0
    assert os.path.isfile(SETUP)
    loaded = load_answer_file(SETUP)
    assert loaded.version == 1
    assert loaded.selected_services == ["sonarr", "radarr", "qbittorrent"]
    assert loaded.env.tz == "Europe/Berlin"
    assert loaded.env.puid == "1234" and loaded.env.pgid == "5678"
    assert loaded.env.datadrive.endswith("/media")
    assert loaded.env.http_username == "boss"
    assert loaded.env.http_password == "generate"
    assert loaded.flags.seed_opt_in is False
    text = open(SETUP, encoding="utf-8").read()
    # every secret value of this run (the .env holds them) is absent from the file
    from src.modules.env_wizard import read_env_file, is_secret_name
    env = read_env_file(os.path.join(SANDBOX, ".env"))
    assert env["HTTP_PASSWORD"] == "hunter2-plaintext" and env["SONARR_API_KEY"] == "sonarr-key-plaintext"
    secrets = [v for k, v in env.items() if v and is_secret_name(k)]
    assert len(secrets) >= 4
    for value in secrets:
        assert value not in text, "a secret value leaked into the setup file"
    assert "SONARR_API_KEY" not in text and "DOCKERDIR" not in text


def test_the_written_file_is_a_valid_config_for_another_run(monkeypatch):
    """Round trip: re-running with the file keeps the secrets in .env and the same apps."""
    from src.modules.env_wizard import read_env_file
    from src.modules.answer_file import load_answer_file
    _stub_host_phases(monkeypatch)
    assert _run(_answer()) == 0
    before = read_env_file(os.path.join(SANDBOX, ".env"))
    assert _run(load_answer_file(SETUP)) == 0
    after = read_env_file(os.path.join(SANDBOX, ".env"))
    for key in ("HTTP_PASSWORD", "MYSQL_ROOT_PASSWORD", "SONARR_API_KEY"):
        assert after[key] == before[key]
    assert load_answer_file(SETUP).selected_services == ["sonarr", "radarr", "qbittorrent"]


def test_non_secret_extras_and_ports_are_carried(monkeypatch):
    from src.modules.answer_file import load_answer_file
    _stub_host_phases(monkeypatch)
    assert _run(_answer("  SONARR_PORT: \"18989\"\n")) == 0
    extras = load_answer_file(SETUP).env.model_extra
    assert extras.get("SONARR_PORT") == "18989"
    assert "SONARR_API_KEY" not in extras


def test_the_file_is_written_even_when_a_later_step_fails(monkeypatch):
    _stub_host_phases(monkeypatch, fail_deploy=True)
    assert _run(_answer()) == 1
    assert os.path.isfile(SETUP)


def test_write_setup_file_never_raises(monkeypatch):
    from src.modules import answer_file
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["sonarr"]})
    monkeypatch.setattr("src.utils.state._atomic_write_text", MagicMock(side_effect=OSError("disk full")))
    assert answer_file.write_setup_file(SANDBOX) is None
    assert not os.path.exists(SETUP)


def test_no_services_means_no_file():
    from src.modules.answer_file import write_setup_file
    assert write_setup_file(SANDBOX) is None
    assert not os.path.exists(SETUP)


def test_version_field_is_checked():
    import io
    from ruamel.yaml import YAML
    from pydantic import ValidationError
    from src.modules.answer_file import AnswerFile
    base = {"deploy_dir": SANDBOX, "selected_services": ["sonarr"]}
    assert AnswerFile.model_validate(base).version == 1  # absent = legacy answer file
    assert AnswerFile.model_validate({**base, "version": 1}).version == 1
    with pytest.raises(ValidationError, match="not supported"):
        AnswerFile.model_validate({**base, "version": 2})


def test_per_service_secret_fields_stay_out_and_other_fields_are_carried():
    from src.modules.answer_file import build_setup_file_text
    env = {"WIREGUARD_PRIVATE_KEY": "wg-plaintext", "OPENVPN_PASSWORD": "ovpn-plaintext",
           "OPENVPN_USER": "ovpn-user-plaintext", "VPN_USER": "vpn-user-plaintext",
           "VPN_SERVICE_PROVIDER": "mullvad", "SERVER_COUNTRIES": "Sweden", "TZ": "UTC",
           "HTTP_PASSWORD": "pw-plaintext", "MYSQL_ROOT_PASSWORD": "db-plaintext", "DOCKERDIR": SANDBOX}
    text = build_setup_file_text(SANDBOX, {"selected_services": ["gluetun"]}, env)
    assert "plaintext" not in text
    assert "VPN_SERVICE_PROVIDER: mullvad" in text and "SERVER_COUNTRIES: Sweden" in text
    assert "DOCKERDIR" not in text and "http_password: generate" in text


def test_the_setup_file_is_restricted_to_the_owner(monkeypatch):
    """The file is rewritten through restrict_file_permissions (chmod 600 / icacls), like .env."""
    from src.modules import answer_file
    from src.utils import state
    state.set_metadata({"selected_services": ["sonarr"]})
    restricted = []
    real = state.restrict_file_permissions
    monkeypatch.setattr(state, "restrict_file_permissions", lambda path: restricted.append(path) or real(path))
    assert answer_file.write_setup_file(SANDBOX) == answer_file.setup_file_path(SANDBOX)
    assert restricted == [answer_file.setup_file_path(SANDBOX)]
    if sys.platform != "win32":
        assert os.stat(SETUP).st_mode & 0o077 == 0

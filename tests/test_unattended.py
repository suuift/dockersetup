import os
import sys
import shutil
import pytest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.paths import resolve_path_slash

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox")


@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    yield
    if os.path.exists(TEST_DEPLOY_DIR):
        shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)
    for extra in [
        "AUTO_INSTALL", "ANSWER_FILE_MODE",
        "ANSWER_ENV_TZ", "ANSWER_ENV_PUID", "ANSWER_ENV_PGID",
        "ANSWER_ENV_DATADRIVE", "ANSWER_ENV_HTTP_USERNAME", "ANSWER_ENV_HTTP_PASSWORD",
    ]:
        os.environ.pop(extra, None)


def _write_config(tmp_path, content: str) -> str:
    p = tmp_path / "answers.yml"
    p.write_text(content, encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------------------
# Answer-file parsing / validation
# ---------------------------------------------------------------------------

def test_load_answer_file_valid(tmp_path):
    from src.modules.answer_file import load_answer_file

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
  - radarr
env:
  tz: UTC
  puid: "1000"
  pgid: "1000"
  datadrive: D:/Media
  http_username: admin
  http_password: generate
flags:
  seed_opt_in: true
  skip_sections: []
  auto_install: false
""")
    answer = load_answer_file(path)
    assert answer.deploy_dir == TEST_DEPLOY_DIR
    assert answer.selected_services == ["sonarr", "radarr"]
    assert answer.env.tz == "UTC"
    assert answer.env.http_password == "generate"
    assert answer.flags.seed_opt_in is True
    assert answer.flags.auto_install is False


def test_load_answer_file_missing_file():
    from src.modules.answer_file import load_answer_file
    with pytest.raises(ValueError, match="not found"):
        load_answer_file(os.path.join(TEST_DEPLOY_DIR, "does-not-exist.yml"))


def test_load_answer_file_unknown_key_raises(tmp_path):
    from src.modules.answer_file import load_answer_file

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
totally_unknown_key: 123
""")
    with pytest.raises(ValueError):
        load_answer_file(path)


def test_load_answer_file_requires_selected_services(tmp_path):
    from src.modules.answer_file import load_answer_file

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services: []
""")
    with pytest.raises(ValueError):
        load_answer_file(path)


def test_validate_selected_services_rejects_unknown_app_key(tmp_path):
    from src.modules.answer_file import load_answer_file, validate_selected_services

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
  - definitely_not_a_real_service
""")
    answer = load_answer_file(path)
    with pytest.raises(ValueError, match="Unknown service key"):
        validate_selected_services(answer)


def test_apply_answer_file_sets_metadata_and_env(tmp_path):
    from src.modules.answer_file import load_answer_file, apply_answer_file
    from src.utils.state import get_metadata, clear_metadata_cache

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
  - radarr
flags:
  auto_install: true
""")
    answer = load_answer_file(path)
    clear_metadata_cache()
    resolved = apply_answer_file(answer)

    assert resolve_path_slash(resolved) == resolve_path_slash(TEST_DEPLOY_DIR)
    assert os.environ["DEPLOY_DIR"] == resolve_path_slash(TEST_DEPLOY_DIR)
    assert os.environ["AUTO_INSTALL"] == "true"

    metadata = get_metadata()
    assert metadata["selected_services"] == ["sonarr", "radarr"]


def test_apply_answer_file_resolves_generate_sentinel_and_sets_overrides(tmp_path):
    from src.modules.answer_file import load_answer_file, apply_answer_file
    from src.utils.state import clear_metadata_cache

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
env:
  tz: America/Chicago
  puid: "1001"
  pgid: "1001"
  datadrive: D:/Media
  http_username: someadmin
  http_password: generate
""")
    answer = load_answer_file(path)
    clear_metadata_cache()
    apply_answer_file(answer)

    assert os.environ["ANSWER_ENV_TZ"] == "America/Chicago"
    assert os.environ["ANSWER_ENV_PUID"] == "1001"
    assert os.environ["ANSWER_ENV_PGID"] == "1001"
    assert os.environ["ANSWER_ENV_DATADRIVE"] == "D:/Media"
    assert os.environ["ANSWER_ENV_HTTP_USERNAME"] == "someadmin"
    # "generate" sentinel must be resolved to a concrete random secret, not
    # passed through literally (resolve_generated_value wired in).
    assert os.environ["ANSWER_ENV_HTTP_PASSWORD"] != "generate"
    assert len(os.environ["ANSWER_ENV_HTTP_PASSWORD"]) > 0


def test_apply_answer_file_env_values_land_in_generated_env_file(tmp_path):
    """End-to-end: answer-file env.tz / env.http_password must actually be
    applied by env_wizard.configure_environment() in headless mode, not
    silently dropped in favor of auto-detected/random defaults."""
    from src.modules.answer_file import load_answer_file, apply_answer_file
    from src.utils.state import clear_metadata_cache, get_metadata, set_metadata

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
env:
  tz: Asia/Tokyo
  puid: "1234"
  pgid: "1234"
  datadrive: {TEST_DEPLOY_DIR}
  http_username: configadmin
  http_password: SuperSecretFromConfig123!
""")
    answer = load_answer_file(path)
    clear_metadata_cache()
    apply_answer_file(answer)

    metadata = get_metadata()
    metadata["selected_services"] = ["sonarr"]
    set_metadata(metadata)

    from src.modules import env_wizard
    with patch("src.modules.env_wizard.questionary") as mock_q, \
         patch("src.modules.env_wizard.safe_confirm", return_value=True):
        mock_q.text.return_value.ask.return_value = ""
        mock_q.password.return_value.ask.return_value = ""
        mock_q.select.return_value.ask.return_value = ""
        assert env_wizard.configure_environment() is True

    env_file = os.path.join(TEST_DEPLOY_DIR, ".env")
    assert os.path.exists(env_file)
    content = open(env_file, "r", encoding="utf-8").read()
    assert "TZ=Asia/Tokyo" in content
    assert "PUID=1234" in content
    assert "PGID=1234" in content
    assert "HTTP_USERNAME=configadmin" in content
    assert "HTTP_PASSWORD=SuperSecretFromConfig123!" in content


# ---------------------------------------------------------------------------
# flags.seed_opt_in must reach the stitching phase (get_seed_opt_in)
# ---------------------------------------------------------------------------

def _apply_with_flags(tmp_path, flags_yaml: str):
    from src.modules.answer_file import load_answer_file, apply_answer_file
    from src.utils.state import clear_metadata_cache

    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
{flags_yaml}""")
    clear_metadata_cache()
    apply_answer_file(load_answer_file(path))


def test_answer_file_seed_opt_in_false_disables_seeding(tmp_path, monkeypatch):
    from src.apps import stitch_helpers

    monkeypatch.setenv("DS_SEED_OPT_IN", "true")  # registers cleanup of the var apply_answer_file sets
    monkeypatch.delenv("DS_SEED_OPT_IN")
    _apply_with_flags(tmp_path, "flags:\n  seed_opt_in: false\n")
    assert os.environ["DS_HEADLESS"] == "true"
    assert stitch_helpers.get_seed_opt_in() is False


def test_answer_file_seed_opt_in_true_enables_seeding(tmp_path, monkeypatch):
    from src.apps import stitch_helpers

    monkeypatch.setenv("DS_SEED_OPT_IN", "true")  # registers cleanup of the var apply_answer_file sets
    monkeypatch.delenv("DS_SEED_OPT_IN")
    _apply_with_flags(tmp_path, "flags:\n  seed_opt_in: true\n")
    assert stitch_helpers.get_seed_opt_in() is True


def test_answer_file_seed_opt_in_unset_still_seeds(tmp_path, monkeypatch):
    from src.apps import stitch_helpers

    monkeypatch.setenv("DS_SEED_OPT_IN", "true")  # registers cleanup of the var apply_answer_file sets
    monkeypatch.delenv("DS_SEED_OPT_IN")
    _apply_with_flags(tmp_path, "")
    assert stitch_helpers.get_seed_opt_in() is True
    stitch_helpers._seed_opt_in_cache = None
    _apply_with_flags(tmp_path, "flags:\n  auto_install: false\n")
    assert stitch_helpers.get_seed_opt_in() is True


def test_answer_file_unset_seed_opt_in_overwrites_stale_false_in_metadata(tmp_path, monkeypatch):
    from src.apps import stitch_helpers
    from src.utils.state import get_metadata, set_metadata, clear_metadata_cache

    monkeypatch.setenv("DS_SEED_OPT_IN", "true")  # registers cleanup of the var apply_answer_file may set
    monkeypatch.delenv("DS_SEED_OPT_IN")
    set_metadata({"seed_opt_in": False})  # left by an earlier run in this deploy dir
    _apply_with_flags(tmp_path, "")
    clear_metadata_cache()
    assert get_metadata()["seed_opt_in"] is True
    assert stitch_helpers.get_seed_opt_in() is True


def test_answer_file_explicit_seed_opt_in_is_written_to_metadata(tmp_path, monkeypatch):
    from src.utils.state import get_metadata, clear_metadata_cache

    monkeypatch.setenv("DS_SEED_OPT_IN", "true")
    monkeypatch.delenv("DS_SEED_OPT_IN")
    _apply_with_flags(tmp_path, "flags:\n  seed_opt_in: false\n")
    clear_metadata_cache()
    assert get_metadata()["seed_opt_in"] is False


# ---------------------------------------------------------------------------
# --generate-config round trip
# ---------------------------------------------------------------------------

def test_generate_sample_config_round_trip(tmp_path):
    from src.modules.answer_file import generate_sample_config, load_answer_file

    out_path = str(tmp_path / "generated.yml")
    metadata = {"selected_services": ["sonarr", "radarr"], "seed_opt_in": True}
    env_vars = {"TZ": "America/New_York", "PUID": "1000", "PGID": "1000", "DATADRIVE": "D:/Media", "HTTP_USERNAME": "admin"}

    written = generate_sample_config(out_path, metadata=metadata, env_vars=env_vars)
    assert os.path.exists(written)

    content = open(written, "r", encoding="utf-8").read()
    assert "sonarr" in content
    assert "radarr" in content
    assert "America/New_York" in content
    assert "WARNING" in content  # secrets disclosure notice

    # Patch deploy_dir into the generated file so it round-trips as a valid
    # AnswerFile (the sample template omits nothing required).
    content = content.replace(
        f"deploy_dir: {os.environ.get('DEPLOY_DIR') or ('C:/docker' if sys.platform == 'win32' else '/opt/docker')}",
        f"deploy_dir: {TEST_DEPLOY_DIR}"
    )
    with open(written, "w", encoding="utf-8") as f:
        f.write(content)

    answer = load_answer_file(written)
    assert answer.selected_services == ["sonarr", "radarr"]
    assert answer.flags.seed_opt_in is True


def test_generate_sample_config_defaults_seed_opt_in_to_true_without_metadata(tmp_path):
    """No recorded choice means a deploy would seed, so the sample says so."""
    from src.modules.answer_file import generate_sample_config

    out_path = str(tmp_path / "generated.yml")
    for metadata in (None, {}, {"selected_services": ["sonarr"]}):
        generate_sample_config(out_path, metadata=metadata)
        content = open(out_path, "r", encoding="utf-8").read()
        assert "  seed_opt_in: true" in content
        assert "  seed_opt_in: false" not in content


def test_generate_sample_config_keeps_an_explicit_false(tmp_path):
    from src.modules.answer_file import generate_sample_config

    out_path = str(tmp_path / "generated.yml")
    generate_sample_config(out_path, metadata={"seed_opt_in": False})
    assert "  seed_opt_in: false" in open(out_path, "r", encoding="utf-8").read()


def test_generate_sample_config_restricts_permissions_on_posix(tmp_path, monkeypatch):
    from src.modules.answer_file import generate_sample_config
    import platform

    if platform.system() == "Windows":
        pytest.skip("POSIX permission test")

    out_path = str(tmp_path / "generated.yml")
    generate_sample_config(out_path)
    mode = os.stat(out_path).st_mode & 0o777
    assert mode == 0o600


# ---------------------------------------------------------------------------
# verify_deploy
# ---------------------------------------------------------------------------

def test_verify_service_all_ok():
    from src.modules.verify_deploy import verify_service, STATUS_OK

    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=True):
        result = verify_service("sonarr", "8989", {"auto_config_results": ["sonarr: linked to prowlarr"]})

    assert result["status"] == STATUS_OK
    assert result["container_running"] is True
    assert result["port"] == 8989


def test_verify_service_container_not_running():
    from src.modules.verify_deploy import verify_service, STATUS_FAIL

    with patch("src.modules.verify_deploy._container_running", return_value=False), \
         patch("src.modules.verify_deploy._docker_logs_tail", return_value=""):
        result = verify_service("sonarr", "8989", {})

    assert result["status"] == STATUS_FAIL
    assert "not running" in result["reason"].lower()


def test_verify_service_http_not_responding_is_warn():
    from src.modules.verify_deploy import verify_service, STATUS_WARN

    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=False):
        result = verify_service("sonarr", "8989", {})

    assert result["status"] == STATUS_WARN


def test_verify_service_stitch_failure_is_warn():
    from src.modules.verify_deploy import verify_service, STATUS_WARN

    metadata = {"auto_config_failures": ["bazarr: failed to link to sonarr"]}
    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=True):
        result = verify_service("bazarr", "6767", metadata)

    assert result["status"] == STATUS_WARN


def test_verify_service_kopia_manual_step_is_info_not_fail():
    from src.modules.verify_deploy import verify_service, STATUS_INFO

    metadata = {
        "auto_config_failures": [
            "kopia: repository initialization needs one manual step - the kopia image has no "
            "unattended 'create repository' entrypoint hook. Run "
            "`docker exec -it kopia sh /app/config/kopia-setup.sh` once."
        ]
    }
    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=True):
        result = verify_service("kopia", "51515", metadata)

    assert result["status"] == STATUS_INFO


def test_run_verification_kopia_manual_step_does_not_cause_partial():
    from src.modules.verify_deploy import run_verification

    metadata_failures = [
        "kopia: repository initialization needs one manual step - the kopia image has no "
        "unattended 'create repository' entrypoint hook."
    ]
    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=True), \
         patch("src.modules.verify_deploy.get_metadata", return_value={"auto_config_failures": metadata_failures, "resolved_ports": {}}), \
         patch("src.modules.verify_deploy.set_metadata"):
        report = run_verification(selected_services=["kopia"], print_report=False)

    assert report["summary"] == "PASS"
    assert report["counts"]["info"] == 1


def test_run_verification_stores_metadata_and_returns_summary():
    from src.modules.verify_deploy import run_verification
    from src.utils.state import get_metadata, set_metadata, clear_metadata_cache

    clear_metadata_cache()
    set_metadata({"selected_services": ["sonarr"], "resolved_ports": {}})

    with patch("src.modules.verify_deploy._container_running", return_value=True), \
         patch("src.modules.verify_deploy._http_responds", return_value=True):
        report = run_verification(selected_services=["sonarr"], print_report=False)

    assert report["summary"] == "PASS"
    assert report["counts"]["total"] == 1

    stored = get_metadata()
    assert stored["last_verification"]["summary"] == "PASS"


def test_run_verification_fail_when_container_down():
    from src.modules.verify_deploy import run_verification

    with patch("src.modules.verify_deploy._container_running", return_value=False), \
         patch("src.modules.verify_deploy._docker_logs_tail", return_value=""):
        report = run_verification(selected_services=["sonarr"], print_report=False)

    assert report["summary"] == "FAIL"


def test_run_verification_empty_selection_is_fail():
    # Zero services means nothing was deployed - that must never read as PASS
    # (regression: run 1 of real-world validation "passed" with 0 services).
    from src.modules.verify_deploy import run_verification
    report = run_verification(selected_services=[], print_report=False)
    assert report["summary"] == "FAIL"
    assert report["counts"]["total"] == 0


# ---------------------------------------------------------------------------
# RunOnce resume registration (Windows resume-after-reboot)
# ---------------------------------------------------------------------------

def test_register_runonce_resume_writes_expected_value(monkeypatch):
    from src.modules import preflight

    mock_winreg = MagicMock()
    mock_key = MagicMock()
    mock_winreg.OpenKey.return_value = mock_key
    mock_winreg.HKEY_CURRENT_USER = "HKCU"
    mock_winreg.REG_SZ = 1

    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.dict(sys.modules, {"winreg": mock_winreg}):
        result = preflight.register_runonce_resume()

    assert result is True
    mock_winreg.OpenKey.assert_called_once()
    args, kwargs = mock_winreg.SetValueEx.call_args
    assert args[0] == mock_key
    assert args[1] == preflight.RUNONCE_VALUE_NAME
    assert sys.executable in args[4]


def test_register_runonce_resume_noop_on_non_windows():
    from src.modules import preflight
    with patch.object(preflight.platform, "system", return_value="Linux"):
        assert preflight.register_runonce_resume() is False


def test_clear_runonce_resume_swallows_missing_value():
    from src.modules import preflight

    mock_winreg = MagicMock()
    mock_key = MagicMock()
    mock_winreg.OpenKey.return_value = mock_key
    mock_winreg.HKEY_CURRENT_USER = "HKCU"
    mock_winreg.DeleteValue.side_effect = FileNotFoundError()

    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.dict(sys.modules, {"winreg": mock_winreg}):
        # Should not raise even though the value is already gone.
        preflight.clear_runonce_resume()

    mock_winreg.CloseKey.assert_called_once()


def test_ensure_wsl2_ready_headless_without_auto_install_raises_immediately():
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "true", "AUTO_INSTALL": "false"}), \
         patch.object(preflight, "_check_wsl2_status", return_value=False), \
         patch.object(preflight.platform, "system", return_value="Windows"):
        with pytest.raises(RuntimeError, match="WSL2"):
            preflight._ensure_wsl2_ready()


def test_ensure_wsl2_ready_headless_with_auto_install_registers_resume():
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "true", "AUTO_INSTALL": "true"}), \
         patch.object(preflight, "_check_wsl2_status", return_value=False), \
         patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "register_runonce_resume", return_value=True) as mock_register, \
         patch("src.modules.preflight.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        with pytest.raises(RuntimeError, match="reboot"):
            preflight._ensure_wsl2_ready()

    mock_register.assert_called_once()

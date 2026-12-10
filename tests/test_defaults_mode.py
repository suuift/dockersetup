"""D2 (feat/fewer-questions): `--defaults`, the recommended path with zero prompts,
and the existing-deployment menu defaulting to the upgrade. No docker, no prompts:
the pipeline modules are replaced by recorders and every prompt API raises.
"""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

import dockersetup
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker)

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SANDBOX = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_defaults")


@pytest.fixture(autouse=True)
def sandbox(monkeypatch):
    import shutil
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", SANDBOX)
    monkeypatch.delenv("ANSWER_FILE_MODE", raising=False)
    saved = dict(os.environ)
    os.makedirs(SANDBOX, exist_ok=True)
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    from src.utils import logger
    saved_logger = (logger._custom_log_path, logger._file_handler, list(logger._logger.handlers))
    yield
    # run_defaults() points the logger at the sandbox: put it back so later tests log where they expect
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


def test_recommended_preset_is_the_minimal_tier_and_every_key_exists():
    from src.apps.loader import load_apps
    from src.modules.answer_file import recommended_services
    from src.modules.tier_select import MINIMAL_KEYS
    assert set(recommended_services()) == set(MINIMAL_KEYS)
    assert set(MINIMAL_KEYS) <= set(load_apps())


def test_defaults_answer_sets_no_env_overrides_and_selects_the_preset():
    from src.modules.answer_file import build_defaults_answer, apply_answer_file, recommended_services
    from src.utils.state import get_metadata
    answer = build_defaults_answer(SANDBOX)
    assert answer.env.model_extra == {} and answer.env.tz is None and answer.env.http_password is None
    apply_answer_file(answer)
    assert sorted(get_metadata()["selected_services"]) == sorted(recommended_services())
    assert not [k for k in os.environ if k.startswith("ANSWER_ENV_")]


def test_defaults_answer_keeps_an_existing_selection():
    from src.modules.answer_file import build_defaults_answer
    assert build_defaults_answer(SANDBOX, existing_services=["sonarr"]).selected_services == ["sonarr"]


def _pipeline(monkeypatch, order):
    """Replace every pipeline step with a recorder; any prompt API raises."""
    boom = AssertionError("a prompt was shown")
    for name in ("select", "text", "password", "checkbox", "confirm"):
        monkeypatch.setattr("questionary." + name, MagicMock(side_effect=boom))
    monkeypatch.setattr("src.utils.logger.safe_confirm", MagicMock(side_effect=boom))

    def rec(module, attr, result=True):
        monkeypatch.setattr(f"src.modules.{module}.{attr}", lambda *a, **k: (order.append(attr), result)[1])

    rec("preflight", "run_system_preflight")
    rec("deploy_preflight", "run_deploy_preflight")
    rec("env_wizard", "configure_environment")
    rec("directories", "setup_directories")
    rec("network", "setup_networks")
    rec("compose_build", "build_compose_stacks")
    rec("deploy_start", "deploy_stacks")
    rec("auto_configure", "auto_stitch_services")
    rec("verify_deploy", "run_verification", {"summary": "PASS"})


def test_run_defaults_runs_the_whole_pipeline_with_the_preset_and_no_prompts(monkeypatch):
    from src.modules.answer_file import recommended_services
    from src.utils.state import get_metadata
    order = []
    _pipeline(monkeypatch, order)
    monkeypatch.setattr(dockersetup, "get_default_deployment_dir", lambda: SANDBOX)
    assert dockersetup.run_defaults(TEST_PROJECT_ROOT) == 0
    assert order == ["run_system_preflight", "run_deploy_preflight", "configure_environment",
                     "setup_directories", "setup_networks", "build_compose_stacks",
                     "deploy_stacks", "auto_stitch_services", "run_verification"]
    assert sorted(get_metadata()["selected_services"]) == sorted(recommended_services())


def test_the_run_start_is_stamped_before_the_first_step(monkeypatch):
    order = []
    _pipeline(monkeypatch, order)
    monkeypatch.setattr("src.modules.auto_configure.mark_run_start", lambda: order.append("mark_run_start"))
    monkeypatch.setattr(dockersetup, "get_default_deployment_dir", lambda: SANDBOX)
    assert dockersetup.run_defaults(TEST_PROJECT_ROOT) == 0
    assert order[:2] == ["mark_run_start", "run_system_preflight"]


def test_run_defaults_over_an_existing_deployment_upgrades_without_resetting_the_selection(monkeypatch):
    from src.utils.state import get_metadata, set_metadata
    md = get_metadata()
    md["selected_services"] = ["sonarr", "radarr"]
    set_metadata(md)
    order = []
    _pipeline(monkeypatch, order)
    monkeypatch.setattr(dockersetup, "get_default_deployment_dir", lambda: SANDBOX)
    assert dockersetup.run_defaults(TEST_PROJECT_ROOT) == 0
    assert sorted(get_metadata()["selected_services"]) == ["radarr", "sonarr"]


def test_run_defaults_exit_code_follows_the_verification_summary(monkeypatch):
    order = []
    _pipeline(monkeypatch, order)
    monkeypatch.setattr("src.modules.verify_deploy.run_verification", lambda *a, **k: {"summary": "FAIL"})
    monkeypatch.setattr(dockersetup, "get_default_deployment_dir", lambda: SANDBOX)
    assert dockersetup.run_defaults(TEST_PROJECT_ROOT) == 1


def test_main_routes_the_defaults_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--defaults"])
    # A dispatcher that ignored the flag would fall into the headless menu; make that a no-op.
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(dockersetup, "run_defaults", lambda root: calls.append(root) or 0)
    with pytest.raises(SystemExit) as exc:
        dockersetup.main()
    assert exc.value.code == 0 and len(calls) == 1


@pytest.mark.parametrize("raw,expected", [
    ("", "2"), ("   ", "2"), ("2", "2"), ("1", "1"), ("3", "3"), (" 1 ", "1"),
    ("4", "4"), ("q", "4"), ("Q", "4"), (None, "4"),
])
def test_existing_deployment_menu_defaults_to_upgrade(raw, expected):
    assert dockersetup.normalize_existing_deploy_choice(raw) == expected


def test_relaunch_command_keeps_the_defaults_flag(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults"])
    command = preflight._build_relaunch_command().split()
    # The resume marker (unattended bootstrap) comes last; --defaults must survive the relaunch.
    assert "--defaults" in command
    assert command[-1] == "--resumed"


def test_resume_argv_keeps_defaults_and_config(monkeypatch, tmp_path):
    from src.modules import preflight
    answer = tmp_path / "a.yaml"
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults", "--config", str(answer)])
    argv = preflight._resume_argv()
    assert "--defaults" in argv
    assert argv[argv.index("--config") + 1] == os.path.abspath(str(answer))
    assert argv[-1] == "--resumed"


def test_main_menu_enter_on_an_existing_deployment_runs_the_update(monkeypatch, docker):
    """Drive main(): option 1, then a bare Enter at the existing-deployment menu.
    The Update path shows its plan, asks once, sets SKIP_SELECTION and starts the pipeline."""
    from src.utils.state import get_metadata, set_metadata
    md = get_metadata()
    md["selected_services"] = ["sonarr"]
    set_metadata(md)

    monkeypatch.delenv("DS_HEADLESS", raising=False)
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli"])
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: SANDBOX)
    answers = iter(["1", "", "q"])
    monkeypatch.setattr(dockersetup.questionary, "text",
                        lambda *a, **k: MagicMock(ask=lambda: next(answers)))
    asked = []
    monkeypatch.setattr(dockersetup, "safe_confirm", lambda message, default=True: asked.append(message) or True)
    seen = []

    def stop_here():
        seen.append(os.environ.get("SKIP_SELECTION"))
        raise RuntimeError("stop after the first pipeline step")

    monkeypatch.setattr("src.modules.preflight.run_system_preflight", lambda *a, **k: True)
    monkeypatch.setattr("src.modules.deploy_preflight.run_deploy_preflight", stop_here)  # after the plan
    dockersetup.main()
    assert seen == ["true"]
    assert len(asked) == 1 and "plan" in asked[0].lower()

"""Build-order step 13: `--defaults` over a deployment uses <deploy>/dockersetup.yml.

The file wins over the saved selection and the recommended preset; a deployment without one keeps
its saved services (until a run writes the file); a fresh folder gets the preset. Always through the
removals gate. `_run_answer` is a recorder: no docker, no prompts.
"""
import sys

import pytest

import dockersetup
from src.modules.answer_file import build_setup_file_text, recommended_services
from src.modules.env_wizard import read_env_file
from tests.test_plan import deploy  # noqa: F401  (fixture: sonarr + radarr, a setup file, .env)


@pytest.fixture
def applied(monkeypatch, deploy):  # noqa: F811
    calls = []
    monkeypatch.setattr(dockersetup, "_run_answer", lambda answer, **k: calls.append((answer, k)) or 0)
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: str(deploy))
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults"])
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    return calls


def _write_setup_file(deploy, services, **env):
    values = read_env_file(str(deploy / ".env"))
    values.update(env)
    text = build_setup_file_text(str(deploy), {"selected_services": list(services), "seed_opt_in": True}, values)
    (deploy / "dockersetup.yml").write_text(text, encoding="utf-8")


def test_defaults_applies_the_setup_file_not_the_preset(deploy, applied):
    _write_setup_file(deploy, ["sonarr", "radarr", "bazarr"], TZ="Asia/Tokyo")
    assert dockersetup.run_defaults(".") == 0
    answer, kwargs = applied[0]
    assert answer.selected_services == ["sonarr", "radarr", "bazarr"]
    assert set(answer.selected_services) != set(recommended_services())
    assert answer.env.tz == "Asia/Tokyo" and kwargs["keep_saved_choices"] is True


def test_defaults_runs_for_the_folder_it_was_started_for_not_the_one_in_the_file(deploy, applied):
    text = (deploy / "dockersetup.yml").read_text(encoding="utf-8").replace(
        str(deploy).replace("\\", "/"), "Z:/moved/away")
    (deploy / "dockersetup.yml").write_text(text, encoding="utf-8")
    assert dockersetup.run_defaults(".") == 0
    assert applied[0][0].deploy_dir == str(deploy)


def test_defaults_removals_from_the_file_need_yes(deploy, applied, monkeypatch, capsys):
    _write_setup_file(deploy, ["sonarr"])  # radarr taken out by hand
    assert dockersetup.run_defaults(".") == 1
    assert applied == []
    assert "radarr" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults", "--yes"])
    assert dockersetup.run_defaults(".") == 0
    assert applied[0][0].selected_services == ["sonarr"]


def test_defaults_prints_the_plan_before_applying(deploy, applied, capsys):
    _write_setup_file(deploy, ["sonarr", "radarr", "bazarr"])
    assert dockersetup.run_defaults(".") == 0
    out = capsys.readouterr().out
    assert "The plan:" in out and "add bazarr" in out


def test_defaults_with_an_invalid_setup_file_does_not_apply(deploy, applied, capsys):
    (deploy / "dockersetup.yml").write_text("deploy_dir: x\nselected_services: [not-an-app]\n", encoding="utf-8")
    assert dockersetup.run_defaults(".") == 1
    assert applied == []


def test_defaults_without_a_setup_file_keeps_the_saved_services(deploy, applied):
    (deploy / "dockersetup.yml").unlink()
    assert dockersetup.run_defaults(".") == 0
    answer, kwargs = applied[0]
    assert answer.selected_services == ["sonarr", "radarr"] and kwargs["keep_saved_choices"] is True


def test_defaults_on_a_fresh_folder_gets_the_recommended_preset(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(dockersetup, "_run_answer", lambda answer, **k: calls.append((answer, k)) or 0)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    monkeypatch.setenv("DEPLOY_DIR", str(fresh))
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: str(fresh))
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults"])
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    assert dockersetup.run_defaults(".") == 0
    answer, kwargs = calls[0]
    assert sorted(answer.selected_services) == sorted(recommended_services()) and kwargs["keep_saved_choices"] is False

"""Build-order step 13: menu [1] over an existing deployment goes through the plan.

Change setup opens the wizard on <deploy>/dockersetup.yml, Update apps takes the file as it is;
both print the plan, ask once, and only then save the selection and the settings the plan showed.
A decline leaves everything as it was. No docker (scripted fake), no real prompts.
"""
import json
import sys

import pytest

import dockersetup
from src.modules.answer_file import build_setup_file_text
from src.modules.env_wizard import read_env_file
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker)
from tests.test_menu_confirm import _Ans, _main, menu  # noqa: F401  (fixtures and driver)
from tests.test_plan import deploy  # noqa: F401  (fixture: sonarr + radarr, a setup file, .env)


@pytest.fixture(autouse=True)
def _fresh_cache():
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    yield
    clear_metadata_cache()


def _write_setup_file(deploy, services, tz=None):
    env = read_env_file(str(deploy / ".env"))
    if tz:
        env["TZ"] = tz
    text = build_setup_file_text(str(deploy), {"selected_services": list(services), "seed_opt_in": True}, env)
    (deploy / "dockersetup.yml").write_text(text, encoding="utf-8")


def _saved():
    from src.utils.state import clear_metadata_cache, get_metadata
    clear_metadata_cache()
    return get_metadata()["selected_services"]


class Asker:
    def __init__(self, answer=True):
        self.asked, self.lines, self.answer = [], [], answer

    def confirm(self, message, default=True):
        self.asked.append((message, default))
        return self.answer

    def review(self, mode, deploy):
        return dockersetup.review_existing_deployment(mode, str(deploy), confirm=self.confirm, out=self.lines.append)


def test_update_with_nothing_to_change_asks_once_and_changes_nothing(deploy, docker):
    ask = Asker()
    assert ask.review("update", deploy) == []
    assert len(ask.asked) == 1 and "Nothing to change" in ask.asked[0][0]
    assert "Nothing to change." in "\n".join(ask.lines)
    assert _saved() == ["sonarr", "radarr"]


def test_update_removal_defaults_to_no_and_a_decline_changes_nothing(deploy, docker):
    _write_setup_file(deploy, ["sonarr"], tz="Asia/Tokyo")  # radarr taken out by hand, TZ edited
    env_before = (deploy / ".env").read_bytes()
    ask = Asker(answer=False)
    assert ask.review("update", deploy) is None
    message, default = ask.asked[0]
    assert "Apply this plan" in message and default is False
    shown = "\n".join(ask.lines)
    assert "remove radarr" in shown and "change TZ from Europe/Berlin to Asia/Tokyo" in shown
    assert _saved() == ["sonarr", "radarr"] and (deploy / ".env").read_bytes() == env_before


def test_update_confirmed_saves_the_file_selection_and_its_settings(deploy, docker):
    _write_setup_file(deploy, ["sonarr", "bazarr"], tz="Asia/Tokyo")
    ask = Asker(answer=True)
    assert ask.review("update", deploy) == []
    assert sorted(_saved()) == ["bazarr", "sonarr"]  # the file wins over the saved selection
    env = read_env_file(str(deploy / ".env"))
    assert env["TZ"] == "Asia/Tokyo"
    assert env["HTTP_PASSWORD"] == "pw-secret"  # secrets stay where they were


def test_a_database_an_app_needs_is_not_a_removal(deploy, docker):
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import POSTGRES_KEY
    needs_db = next(k for k, a in load_apps().items() if a.required_database_type == "postgres")
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = [needs_db, POSTGRES_KEY]
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    _write_setup_file(deploy, [needs_db])
    ask = Asker()
    ask.review("update", deploy)
    assert all("remove" not in line for line in ask.lines)
    assert ask.asked[0][1] is True  # no removal: the default is yes


def test_change_setup_opens_the_wizard_on_the_setup_file_and_plans_its_result(deploy, docker, monkeypatch):
    seen = {}

    def wizard(preselected=None):
        seen["preselected"] = list(preselected)
        return ["sonarr", "bazarr"]

    monkeypatch.setattr("src.modules.tier_select.select_services", wizard)
    ask = Asker(answer=True)
    assert ask.review("change", deploy) == []
    assert seen["preselected"] == ["sonarr", "radarr"]
    shown = "\n".join(ask.lines)
    assert "add bazarr" in shown and "remove radarr" in shown
    assert sorted(_saved()) == ["bazarr", "sonarr"]


def test_change_setup_decline_restores_the_selection_the_wizard_wrote(deploy, docker):
    import questionary
    from unittest.mock import patch
    ask = Asker(answer=False)
    with patch.object(questionary, "select", lambda *a, **k: _Ans("1")):  # Minimal: drops sonarr's neighbours
        assert ask.review("change", deploy) is None
    assert _saved() == ["sonarr", "radarr"]  # select_services had saved the Minimal tier; the decline undid it


def test_a_broken_setup_file_falls_back_to_the_saved_selection_and_says_so(deploy, docker):
    (deploy / "dockersetup.yml").write_text("selected_services: [nope-not-an-app]\ndeploy_dir: x\n", encoding="utf-8")
    ask = Asker()
    ask.review("update", deploy)
    assert "could not be used" in "\n".join(ask.lines)
    assert ask.asked and "remove" not in "\n".join(ask.lines)


def test_the_wizard_opens_on_the_saved_selection_and_can_take_an_app_out(monkeypatch):
    """select_services(preselected=...): the tier defaults to Advanced, the checklist shows the saved
    state and replaces its category, and add-ons already offered are not offered again."""
    import questionary
    from src.apps.loader import get_apps_list
    from src.modules import tier_select
    apps = {a.key: a for a in get_apps_list()}
    group = (apps["sonarr"].stack_group or "utilities").upper()
    members = {k for k, a in apps.items() if (a.stack_group or "utilities").upper() == group}
    assert {"sonarr", "radarr"} <= members
    shown = {}

    def select(message, choices, default=None):
        shown["default"] = default
        return _Ans("2")

    def checkbox(message, choices):
        if "categories" in message:
            return _Ans([group])
        shown["checked"] = {c.value for c in choices if c.checked}
        return _Ans(["sonarr"])  # radarr unchecked

    monkeypatch.setattr(questionary, "select", select)
    monkeypatch.setattr(questionary, "checkbox", checkbox)
    monkeypatch.setattr(tier_select, "safe_confirm", lambda *a, **k: False)
    monkeypatch.setenv("SKIP_SELECTION", "false")
    chosen = tier_select.select_services(preselected=["sonarr", "radarr"])
    assert shown["default"] == "2" and shown["checked"] == {"sonarr", "radarr"}
    assert "sonarr" in chosen and "radarr" not in chosen
    assert "bazarr" not in chosen  # the minimal set is not mixed back in


def test_the_menu_labels_and_update_applies_the_file_over_the_saved_selection(menu, monkeypatch, docker, capsys):  # noqa: F811
    """Option 2 over an existing deployment is Update apps: the setup file (sonarr + radarr) wins over
    the saved selection (which also holds jellyfin), the plan asks once, and the run goes on."""
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    import questionary
    texts = iter(["1", "2", "q"])
    monkeypatch.setattr(questionary, "text", lambda *a, **k: _Ans(next(texts)))
    menu["answer"] = True
    _main()
    out = capsys.readouterr().out
    assert "Change setup" in out and "Update apps" in out and "Add / Remove Services" not in out
    assert len(menu["asked"]) == 1 and "Apply this plan" in menu["asked"][0]
    assert menu["preflight"] == 1
    assert _saved() == ["sonarr", "radarr"]


def test_an_unknown_menu_answer_cancels_instead_of_running(menu, monkeypatch, docker):  # noqa: F811
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    import questionary
    texts = iter(["1", "9", "q"])
    monkeypatch.setattr(questionary, "text", lambda *a, **k: _Ans(next(texts)))
    _main()
    assert menu["asked"] == [] and menu["preflight"] == 0

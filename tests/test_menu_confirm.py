"""The interactive menu (option 1 over an existing deployment) shows the plan and asks before it removes apps.
Drives main() --cli with scripted prompts; select_services() really rewrites the cached
metadata in place, which is what hid the dropped apps from the first version of the check.
No docker: the deploy preflight is a recorder that stops the run before anything is written.
"""
import json
import sys

import pytest

import dockersetup
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker)
from tests.test_plan import deploy  # noqa: F401  (fixture)


class _Ans:
    def __init__(self, value):
        self.value = value

    def ask(self):
        return self.value


@pytest.fixture
def menu(deploy, monkeypatch):  # noqa: F811
    from src.utils.state import clear_metadata_cache
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = ["sonarr", "radarr", "jellyfin"]  # jellyfin is not in the Minimal tier
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    clear_metadata_cache()
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli"])
    import questionary
    texts = iter(["1", "1", "q"])  # menu: install; existing deployment: Change setup; menu: quit
    monkeypatch.setattr(questionary, "text", lambda *a, **k: _Ans(next(texts)))
    monkeypatch.setattr(questionary, "select", lambda *a, **k: _Ans("1"))  # tier: Minimal
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: str(deploy))
    state = {"asked": [], "preflight": 0, "answer": False}
    monkeypatch.setattr(dockersetup, "safe_confirm",
                        lambda message, default=True: state["asked"].append(message) or state["answer"])

    def preflight(*a, **k):
        state["preflight"] += 1
        return False  # stop before any file is written
    monkeypatch.setattr("src.modules.deploy_preflight.run_deploy_preflight", preflight)
    monkeypatch.setattr("src.modules.preflight.run_system_preflight", lambda *a, **k: True)
    state["deploy"] = deploy
    return state


def _main():
    try:
        dockersetup.main()
    except SystemExit:
        pass


def _saved(deploy):
    from src.utils.state import clear_metadata_cache, get_metadata
    clear_metadata_cache()
    return get_metadata()["selected_services"]


def test_menu_asks_before_dropping_an_app_and_declining_changes_nothing(menu, monkeypatch, docker):
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    _main()
    assert len(menu["asked"]) == 1 and "Apply this plan" in menu["asked"][0]
    assert menu["preflight"] == 0  # nothing went on after the decline
    assert _saved(menu["deploy"]) == ["sonarr", "radarr", "jellyfin"]


def test_menu_goes_on_after_a_yes(menu, monkeypatch, docker):
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    menu["answer"] = True
    _main()
    assert len(menu["asked"]) == 1 and menu["preflight"] == 1
    assert "jellyfin" not in _saved(menu["deploy"])


def test_headless_menu_never_prompts(menu, monkeypatch, docker):
    """DS_HEADLESS keeps today's behaviour: no prompt, the run goes on (safe_confirm would answer no)."""
    monkeypatch.setenv("DS_HEADLESS", "true")
    from src.utils.state import get_metadata, set_metadata

    def drop(*a, **k):
        set_metadata({**get_metadata(), "selected_services": ["sonarr", "radarr"]})
        return ["sonarr", "radarr"]
    monkeypatch.setattr("src.modules.tier_select.select_services", drop)
    _main()
    assert menu["asked"] == [] and menu["preflight"] == 1


def test_a_full_reset_is_not_a_removal(menu, monkeypatch, docker):  # noqa: F811
    """After a Full Reset the old selection is gone: the fresh one must not be asked about."""
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    import questionary
    texts = iter(["1", "3", "q"])
    monkeypatch.setattr(questionary, "text", lambda *a, **k: _Ans(next(texts)))
    menu["answer"] = True  # the reset confirmation itself
    _main()
    # one prompt: the reset confirmation; none about a plan
    assert [m for m in menu["asked"] if "Apply this plan" in m] == []

"""Build-order step 7 of the apply design: confirm before applying. `--config` over an
existing deployment applies additions and changes without a prompt, but refuses to remove
apps unless `--yes` is given. The interactive menu lists the dropped apps and asks first;
declining restores the previous selection. No docker, no prompts: `_run_answer` is a recorder.
"""
import json
import sys

import pytest

import dockersetup
from tests.test_plan import _answer, deploy  # noqa: F401  (deploy: fixture)


@pytest.fixture(autouse=True)
def _fresh_metadata_cache():
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    yield
    clear_metadata_cache()


def _text(lines):
    return chr(10).join(lines)


def _lines():
    out = []
    return out, out.append


def _config(deploy, services, env=""):
    path = deploy / "wanted.yml"
    path.write_text(f"deploy_dir: {deploy.as_posix()}\nselected_services: [{', '.join(services)}]\n{env}",
                    encoding="utf-8")
    return str(path)


@pytest.fixture
def applied(monkeypatch):
    """Records the answers `--config` goes on to apply."""
    calls = []
    monkeypatch.setattr(dockersetup, "_run_answer", lambda answer, **k: calls.append(answer) or 0)
    return calls


def test_removals_without_yes_are_refused_and_named(deploy):
    out, sink = _lines()
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr",)), assume_yes=False, out=sink) is False
    text = "\n".join(out)
    assert "radarr" in text and "--yes" in text and "data folder" in text


def test_removals_with_yes_are_allowed(deploy):
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr",)), assume_yes=True) is True


def test_additions_and_changes_need_no_yes(deploy):
    out, sink = _lines()
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr", "radarr", "bazarr"), tz="Asia/Tokyo"),
                                        assume_yes=False, out=sink) is True
    assert out == []


GENERATED = "x-common-keys-apps: &common-keys-apps\n  restart: unless-stopped\nservices:\n  plex:\n    image: x\n"


def _stack(deploy, name):
    folder = deploy / "stacks" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "docker-compose.yml").write_text(GENERATED, encoding="utf-8")


def test_a_first_deployment_needs_no_yes(deploy, tmp_path):
    empty = tmp_path / "fresh"
    empty.mkdir()
    assert dockersetup.removals_allowed(_answer(empty, ("sonarr",)), assume_yes=False) is True


@pytest.mark.parametrize("damage", ["corrupt", "missing", "empty_selection"])
def test_stacks_on_disk_that_would_be_retired_need_yes_even_without_readable_metadata(deploy, damage):
    """The gate reads the stack folders, not .metadata.json: a lost or corrupt file hides nothing."""
    _stack(deploy, "media-server")  # an earlier run deployed it; a sonarr-only run retires it
    md = deploy / ".metadata.json"
    if damage == "corrupt":
        md.write_text("{not json", encoding="utf-8")
    elif damage == "missing":
        md.unlink()
    else:
        md.write_text(json.dumps({"selected_services": []}), encoding="utf-8")
    out, sink = _lines()
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr",)), assume_yes=False, out=sink) is False
    shown = "\n".join(out)
    assert "media-server" in shown and "--yes" in shown
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr",)), assume_yes=True) is True


def test_an_unreadable_state_without_stacks_on_disk_needs_no_yes(deploy):
    (deploy / ".metadata.json").write_text("{not json", encoding="utf-8")
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr",)), assume_yes=False) is True


def test_a_stack_that_keeps_an_app_is_not_retired(deploy):
    _stack(deploy, "media-pvr")
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr", "radarr")), assume_yes=False) is True


def test_the_gate_fails_closed_when_the_plan_cannot_be_made(deploy, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("plan broke")
    monkeypatch.setattr("src.modules.plan.make_plan", boom)
    out, sink = _lines()
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr", "radarr")), assume_yes=False, out=sink) is False
    assert "plan broke" in _text(out) and "apps that would be removed" in _text(out)
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr",)), assume_yes=True) is True


def test_the_gate_fails_closed_when_the_stack_check_fails(deploy, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("stack check broke")
    monkeypatch.setattr(dockersetup, "_stacks_a_run_would_retire", boom)
    out, sink = _lines()
    # nothing would be removed, so only the failed check can refuse this run
    assert dockersetup.removals_allowed(_answer(deploy, ("sonarr", "radarr")), assume_yes=False, out=sink) is False
    assert "stack check broke" in _text(out) and "stacks that would be stopped" in _text(out)


def test_a_database_an_app_needs_keeps_its_stack_from_being_retired(deploy):
    """nextcloud lives in 'maintenance' and needs PostgreSQL ('core'); the answer does not list
    the database, but the run adds it, so the generated 'core' stack on disk is not retired."""
    from src.utils.dependency_resolver import POSTGRES_KEY
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = ["nextcloud", POSTGRES_KEY]
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    _stack(deploy, "maintenance")
    _stack(deploy, "core")
    assert dockersetup.removals_allowed(_answer(deploy, ("nextcloud",)), assume_yes=False) is True


def test_defaults_without_saved_services_refuses_to_retire_stacks_without_yes(deploy, monkeypatch, applied):
    _stack(deploy, "games")  # not part of the recommended preset
    (deploy / ".metadata.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: str(deploy))
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults"])
    assert dockersetup.run_defaults(".") == 1
    assert applied == []
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults", "--yes"])
    assert dockersetup.run_defaults(".") == 0
    assert len(applied) == 1


def test_defaults_over_a_healthy_deployment_needs_no_yes(deploy, monkeypatch, applied):
    _stack(deploy, "media-pvr")
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: str(deploy))
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--defaults"])
    assert dockersetup.run_defaults(".") == 0
    assert len(applied) == 1


def test_a_required_database_is_not_a_removal(deploy):
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import POSTGRES_KEY
    needs_db = next(k for k, a in load_apps().items() if a.required_database_type == "postgres")
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = [needs_db, POSTGRES_KEY]
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    assert dockersetup.removals_allowed(_answer(deploy, (needs_db,)), assume_yes=False) is True


def test_config_with_removals_does_not_apply_without_yes(deploy, monkeypatch, applied, capsys):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "x"])
    assert dockersetup.run_unattended(_config(deploy, ["sonarr"]), ".") == 1
    assert applied == []
    assert "radarr" in capsys.readouterr().out


def test_config_with_removals_applies_with_yes(deploy, monkeypatch, applied):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "x", "--yes"])
    assert dockersetup.run_unattended(_config(deploy, ["sonarr"]), ".") == 0
    assert [a.selected_services for a in applied] == [["sonarr"]]


def test_config_without_removals_applies_without_yes(deploy, monkeypatch, applied):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "x"])
    assert dockersetup.run_unattended(_config(deploy, ["sonarr", "radarr", "bazarr"]), ".") == 0
    assert len(applied) == 1


# --- the interactive menu ----------------------------------------------------------------------

def _select(deploy, services):
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = list(services)
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()


def _asked():
    asked = []
    return asked, lambda message: asked.append(message) or True


def test_menu_asks_nothing_when_no_app_was_dropped(deploy):
    _select(deploy, ["sonarr", "radarr", "bazarr"])
    asked, yes = _asked()
    assert dockersetup.confirm_removed_services(["sonarr", "radarr"], confirm=yes, out=lambda l: None) is True
    assert asked == []


def test_menu_lists_the_dropped_apps_and_goes_on_when_confirmed(deploy):
    _select(deploy, ["sonarr"])
    asked, yes = _asked()
    out, sink = _lines()
    assert dockersetup.confirm_removed_services(["sonarr", "radarr"], confirm=yes, out=sink) is True
    assert len(asked) == 1 and "radarr" in "\n".join(out)
    from src.utils.state import get_metadata
    assert get_metadata()["selected_services"] == ["sonarr"]


def test_menu_decline_restores_the_previous_selection(deploy):
    _select(deploy, ["sonarr"])
    assert dockersetup.confirm_removed_services(["sonarr", "radarr"], confirm=lambda m: False,
                                                out=lambda l: None) is False
    from src.utils.state import get_metadata
    assert get_metadata()["selected_services"] == ["sonarr", "radarr"]
    on_disk = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    assert on_disk["selected_services"] == ["sonarr", "radarr"] and on_disk["managed_by"] == "dockersetup"


def test_menu_does_not_count_a_database_an_app_needs(deploy):
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import POSTGRES_KEY
    needs_db = next(k for k, a in load_apps().items() if a.required_database_type == "postgres")
    _select(deploy, [needs_db])
    asked, yes = _asked()
    assert dockersetup.confirm_removed_services([needs_db, POSTGRES_KEY], confirm=yes, out=lambda l: None) is True
    assert asked == []

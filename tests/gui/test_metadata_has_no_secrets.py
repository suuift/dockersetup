"""The GUI keeps passwords out of .metadata.json: secrets live in .env only.

save_current_selections used to write the whole form (HTTP_PASSWORD, database
passwords, API keys) into metadata["env_vars"], a second plaintext copy of
every secret. Now metadata gets the non-secret values; the secrets go to .env
through the deploy step. Drives the real methods on the ScenarioController
(fake Docker, real files under tmp_path).
"""

import json
import os
import types
from types import SimpleNamespace

from src.modules.env_wizard import is_secret_name
from src.utils import state
from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import Entry, completed_steps, deploy, read_env

SECRET_VALUES = {
    "HTTP_PASSWORD": "typed-http-pw", "MYSQL_ROOT_PASSWORD": "old-root", "MYSQL_PASSWORD": "old-dbpw",
    "DB_PASS": "old-dbpw2", "MONGO_PASS": "old-mongo", "KOPIA_PASSWORD": "old-kopia",
    "NOTIFIARR_API_KEY": "nkey-123",
}


def _env(deploy_dir):
    return dict(line.split("=", 1) for line in read_env(deploy_dir).splitlines() if "=" in line)


def _metadata_file(deploy_dir):
    return (deploy_dir / ".metadata.json").read_text(encoding="utf-8")


def test_deploy_writes_secrets_to_env_and_none_to_metadata(tk_root, make_controller, isolated_deploy):
    ctl = make_controller({"HTTP_PASSWORD": Entry("typed-http-pw"), "NOTIFIARR_API_KEY": Entry("nkey-123"),
                           "TZ": Entry("Europe/Paris"), "SERVER_NAME": Entry("srv")})
    deploy(tk_root, ctl)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    env = _env(isolated_deploy)
    assert env["HTTP_PASSWORD"] == "typed-http-pw" and env["NOTIFIARR_API_KEY"] == "nkey-123"
    for key in ("MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "DB_PASS", "MONGO_PASS", "KOPIA_PASSWORD"):
        assert len(env[key]) >= 16, key  # generated, and still reach .env

    stored = json.loads(_metadata_file(isolated_deploy))["env_vars"]
    assert stored["TZ"] == "Europe/Paris" and stored["SERVER_NAME"] == "srv"
    assert not [k for k in stored if is_secret_name(k)], stored
    raw = _metadata_file(isolated_deploy)
    for value in ("typed-http-pw", "nkey-123", env["MYSQL_ROOT_PASSWORD"], env["KOPIA_PASSWORD"]):
        assert value not in raw


def test_next_save_strips_secrets_from_existing_metadata(tk_root, make_controller, isolated_deploy):
    state.set_metadata({"env_vars": {**SECRET_VALUES, "TZ": "UTC"}})
    assert "old-root" in _metadata_file(isolated_deploy)
    ctl = make_controller({"HTTP_PASSWORD": Entry("typed-http-pw")})
    deploy(tk_root, ctl)

    stored = json.loads(_metadata_file(isolated_deploy))["env_vars"]
    assert stored["DOCKERDIR"]  # the non-secret values are saved
    assert not [k for k in stored if is_secret_name(k)], stored
    # the old metadata secrets were not lost: they reach .env (as before)
    env = _env(isolated_deploy)
    assert env["MYSQL_ROOT_PASSWORD"] == "old-root" and env["MONGO_PASS"] == "old-mongo"


def test_env_secrets_still_win_over_legacy_metadata(tk_root, make_controller, isolated_deploy):
    state.set_metadata({"env_vars": {"MYSQL_ROOT_PASSWORD": "stale", "MONGO_PASS": "stale"}})
    (isolated_deploy / ".env").write_text("MYSQL_ROOT_PASSWORD=from-env\nMONGO_PASS=env-mongo\n", encoding="utf-8")
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    deploy(tk_root, ctl)
    env = _env(isolated_deploy)
    assert env["MYSQL_ROOT_PASSWORD"] == "from-env" and env["MONGO_PASS"] == "env-mongo"
    assert "from-env" not in _metadata_file(isolated_deploy)


def test_fast_upgrade_keeps_secrets_in_env_and_out_of_metadata(tk_root, make_controller, isolated_deploy):
    import src.gui as gui
    env_in = {"TZ": "Europe/Berlin", "HTTP_USERNAME": "boss", **SECRET_VALUES}
    (isolated_deploy / ".env").write_text("".join(f"{k}={v}\n" for k, v in env_in.items()), encoding="utf-8")
    state.set_metadata({"selected_services": ["sonarr"], "env_vars": dict(env_in)})
    ctl = make_controller({}, real_navigation=True)
    for name in ("run_fast_upgrade", "show_deploy_frame", "update_deploy_summary"):
        setattr(ctl, name, types.MethodType(getattr(gui.DockerSetupGUI, name), ctl))
    ctl.run_fast_upgrade(str(isolated_deploy))
    run_loop_until(tk_root, lambda: not ctl.deployment_active, timeout=10.0)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    env = _env(isolated_deploy)
    for key, value in env_in.items():
        assert env[key] == value, key
    stored = json.loads(_metadata_file(isolated_deploy))["env_vars"]
    assert stored["TZ"] == "Europe/Berlin" and stored["HTTP_USERNAME"] == "boss"
    assert not [k for k in stored if is_secret_name(k)], stored


def test_fast_upgrade_with_a_lost_env_recovers_secrets_from_legacy_metadata(tk_root, make_controller, isolated_deploy):
    import src.gui as gui
    state.set_metadata({"selected_services": ["sonarr"], "env_vars": dict(SECRET_VALUES)})
    ctl = make_controller({}, real_navigation=True)
    for name in ("run_fast_upgrade", "show_deploy_frame", "update_deploy_summary"):
        setattr(ctl, name, types.MethodType(getattr(gui.DockerSetupGUI, name), ctl))
    ctl.run_fast_upgrade(str(isolated_deploy))
    run_loop_until(tk_root, lambda: not ctl.deployment_active, timeout=10.0)
    env = _env(isolated_deploy)
    assert env["MYSQL_ROOT_PASSWORD"] == "old-root" and env["HTTP_PASSWORD"] == "typed-http-pw"
    assert "old-root" not in _metadata_file(isolated_deploy)


def _stub_save(tmp_path, stub=None, entries=None):
    from src.gui import DockerSetupGUI
    if stub is None:
        stub = SimpleNamespace(
            chk_vars={}, selected_services=set(),
            env_frame=SimpleNamespace(env_entries=dict(entries or {})),
            welcome_frame=SimpleNamespace(entry_deploy_path=SimpleNamespace(get=lambda: str(tmp_path))),
        )
    DockerSetupGUI.save_current_selections(stub)
    return stub


def test_generated_secrets_stay_stable_across_saves_before_the_deploy(isolated_deploy):
    """Back to the Env page and on again must not regenerate the database passwords."""
    stub = _stub_save(isolated_deploy)
    first = dict(stub.secret_env_vars)
    assert len(first["MYSQL_ROOT_PASSWORD"]) >= 16
    _stub_save(isolated_deploy, stub=stub)
    assert stub.secret_env_vars["MYSQL_ROOT_PASSWORD"] == first["MYSQL_ROOT_PASSWORD"]
    assert stub.secret_env_vars["KOPIA_PASSWORD"] == first["KOPIA_PASSWORD"]
    assert not [k for k in state.get_metadata()["env_vars"] if is_secret_name(k)]


def test_env_form_is_prefilled_with_the_secrets_of_this_session(isolated_deploy, monkeypatch, tk_root):
    """The Env page reads secrets back from the controller, not from metadata."""
    from src.gui import env_frame as ef
    from tests.gui.helpers import FakeController
    monkeypatch.setattr(ef, "load_apps", lambda: {})
    ctrl = FakeController(tk_root, [], [])
    ctrl.secret_env_vars = {"HTTP_PASSWORD": "typed-earlier-pw"}
    ctrl.secret_env_dir = os.path.normcase(os.path.abspath(str(isolated_deploy)))
    frame = ef.EnvFrame(tk_root, ctrl)
    try:
        frame.build_dynamic_env_fields()
        assert frame.env_entries["HTTP_PASSWORD"].get() == "typed-earlier-pw"
    finally:
        frame.destroy()


def test_secrets_of_one_deploy_folder_never_reach_another(tmp_path, monkeypatch):
    """Deploy A, then pick folder B (old metadata, no .env): B keeps its own secrets."""
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    monkeypatch.setenv("DEPLOY_DIR", str(b))
    state.set_metadata({"selected_services": ["sonarr"], "env_vars": {"MYSQL_ROOT_PASSWORD": "b-root"}})
    monkeypatch.setenv("DEPLOY_DIR", str(a))
    stub = _stub_save(a, entries={"MYSQL_ROOT_PASSWORD": Entry("a-root"), "HTTP_PASSWORD": Entry("a-http")})
    assert stub.secret_env_vars["MYSQL_ROOT_PASSWORD"] == "a-root"

    stub.welcome_frame = SimpleNamespace(entry_deploy_path=SimpleNamespace(get=lambda: str(b)))
    from src.gui import DockerSetupGUI
    DockerSetupGUI.save_current_selections(stub, keep_existing=True)

    assert stub.secret_env_vars["MYSQL_ROOT_PASSWORD"] == "b-root"
    assert "a-http" not in stub.secret_env_vars.values()


def test_env_form_ignores_the_secrets_held_for_another_folder(isolated_deploy, monkeypatch, tk_root, tmp_path):
    from src.gui import env_frame as ef
    from tests.gui.helpers import FakeController
    monkeypatch.setattr(ef, "load_apps", lambda: {})
    ctrl = FakeController(tk_root, [], [])
    ctrl.secret_env_vars = {"HTTP_PASSWORD": "folder-a-pw"}
    ctrl.secret_env_dir = os.path.normcase(os.path.abspath(str(tmp_path / "other-folder")))
    frame = ef.EnvFrame(tk_root, ctrl)
    try:
        frame.build_dynamic_env_fields()
        assert frame.env_entries["HTTP_PASSWORD"].get() != "folder-a-pw"
    finally:
        frame.destroy()

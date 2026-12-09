"""Fast Upgrade (welcome page, existing deployment) must keep the deployment's
.env and service selection unchanged.

run_fast_upgrade -> show_deploy_frame -> save_current_selections used to run
with an empty checkbox set (the Services page was never built) and no form
entries, so it saved selected_services=[] and replaced the whole .env with only
the secrets, dropping TZ, PUID, DATADRIVE and every other non-secret key.
Drives the real methods on the ScenarioController (fake Docker, real files).
"""

import types

from src.utils import state
from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import completed_steps, read_env

ENV = {
    "TZ": "Europe/Berlin", "PUID": "1001", "PGID": "1002", "DATADRIVE": "D:/media",
    "DOMAIN": "home.example", "HTTP_USERNAME": "boss", "HTTP_PASSWORD": "old-http",
    "MYSQL_ROOT_PASSWORD": "old-root", "MYSQL_USER": "dbuser", "MYSQL_PASSWORD": "old-dbpw",
    "DB_PASS": "old-dbpw2", "MONGO_PASS": "old-mongo", "KOPIA_PASSWORD": "old-kopia",
    "CROWDSEC_API_KEY": "old-crowd", "SONARR_PORT": "8990",
}
SELECTED = ["sonarr", "radarr", "plex", "crowdsec"]


def _env(deploy_dir):
    return dict(line.split("=", 1) for line in read_env(deploy_dir).splitlines() if "=" in line)


def _fast_upgrade(tk_root, ctl, deploy_dir):
    import src.gui as gui
    for name in ("run_fast_upgrade", "show_deploy_frame", "update_deploy_summary"):
        setattr(ctl, name, types.MethodType(getattr(gui.DockerSetupGUI, name), ctl))
    ctl.run_fast_upgrade(str(deploy_dir))
    run_loop_until(tk_root, lambda: not ctl.deployment_active, timeout=10.0)


def test_fast_upgrade_keeps_env_and_selection(tk_root, make_controller, isolated_deploy):
    (isolated_deploy / ".env").write_text("".join(f"{k}={v}\n" for k, v in ENV.items()), encoding="utf-8")
    state.set_metadata({"selected_services": list(SELECTED), "env_vars": dict(ENV), "seed_opt_in": False})
    # the Services/Env pages were never opened: no checkboxes, no form entries
    ctl = make_controller({}, real_navigation=True)
    assert ctl.chk_vars == {}

    _fast_upgrade(tk_root, ctl, isolated_deploy)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    env = _env(isolated_deploy)
    for key, value in ENV.items():
        assert env.get(key) == value, key
    meta = state.get_metadata()
    assert sorted(meta["selected_services"]) == sorted(SELECTED)
    assert meta["seed_opt_in"] is False


def test_fast_upgrade_without_saved_selection_aborts_with_a_message(tk_root, make_controller, isolated_deploy, guarded_tk):
    (isolated_deploy / ".env").write_text("".join(f"{k}={v}\n" for k, v in ENV.items()), encoding="utf-8")
    state.set_metadata({"selected_services": [], "env_vars": dict(ENV)})
    ctl = make_controller({}, real_navigation=True)

    _fast_upgrade(tk_root, ctl, isolated_deploy)

    assert ctl.phases_run == [], "a Fast Upgrade with nothing selected must not deploy"
    errors = [m for m in guarded_tk.messages if m[0] == "showerror"]
    assert len(errors) == 1 and "Fast Upgrade" in errors[0][1] and "Modify Selections" in errors[0][2]
    assert state.get_metadata()["selected_services"] == []
    assert _env(isolated_deploy) == ENV  # .env untouched

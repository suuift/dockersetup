"""Update (welcome page, existing deployment; it replaced Fast Upgrade) must keep the
deployment's .env and service selection unchanged.

The Services and Env pages are never opened in this flow, so saving with an empty
checkbox set and no form entries used to save selected_services=[] and replace the
whole .env with only the secrets, dropping TZ, PUID, DATADRIVE and every other
non-secret key. Drives the real methods on the ScenarioController (fake Docker,
real files): run_update -> Review Plan -> Apply.
"""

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


def _update(tk_root, ctl, deploy_dir):
    ctl.run_update(str(deploy_dir))
    run_loop_until(tk_root, lambda: ctl.plan_frame.plan is not None, timeout=10.0)
    ctl.plan_frame.btn_apply.invoke()
    run_loop_until(tk_root, lambda: not ctl.deployment_active and ctl.phases_run, timeout=10.0)


def test_update_keeps_env_and_selection(tk_root, make_controller, isolated_deploy):
    (isolated_deploy / ".env").write_text("".join(f"{k}={v}\n" for k, v in ENV.items()), encoding="utf-8")
    state.set_metadata({"selected_services": list(SELECTED), "env_vars": dict(ENV), "seed_opt_in": False})
    # the Services/Env pages were never opened: no checkboxes, no form entries
    ctl = make_controller({}, real_navigation=True)
    assert ctl.chk_vars == {}

    _update(tk_root, ctl, isolated_deploy)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    env = _env(isolated_deploy)
    for key, value in ENV.items():
        assert env.get(key) == value, key
    meta = state.get_metadata()
    assert sorted(meta["selected_services"]) == sorted(SELECTED)
    assert meta["seed_opt_in"] is False


def test_update_without_saved_selection_cannot_be_applied(tk_root, make_controller, isolated_deploy):
    """The old Fast Upgrade refused with a message; Update shows the error on Review Plan and
    keeps Apply disabled, so an empty selection is never written over the deployment."""
    (isolated_deploy / ".env").write_text("".join(f"{k}={v}\n" for k, v in ENV.items()), encoding="utf-8")
    state.set_metadata({"selected_services": [], "env_vars": dict(ENV)})
    ctl = make_controller({}, real_navigation=True)

    ctl.run_update(str(isolated_deploy))
    run_loop_until(tk_root, lambda: ctl.plan_frame.lbl_status.cget("text") == "The plan could not be made.", timeout=10.0)
    assert "select at least one app" in "\n".join(ctl.plan_frame.plan_lines())
    assert ctl.plan_frame.btn_apply.cget("state") == "disabled"
    ctl.apply_reviewed_plan()

    assert ctl.phases_run == [], "an Update with nothing selected must not deploy"
    assert state.get_metadata()["selected_services"] == []
    assert _env(isolated_deploy) == ENV  # .env untouched

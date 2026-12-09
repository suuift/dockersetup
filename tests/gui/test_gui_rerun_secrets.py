"""A4 (fix/rerun-safety): a GUI re-run must not rotate or drop secrets that
already live in the deployment's .env.

Drives the real deploy worker through the ScenarioController (fake Docker,
main-thread guard, real filesystem under tmp_path). The .env is written with
replace=True, so every secret the form does not carry would otherwise vanish.
"""

from src.utils import state
from tests.gui.test_manual_checklist import Entry, completed_steps, deploy, read_env

FIXED_SECRETS = {
    "MYSQL_ROOT_PASSWORD": "old-root", "MYSQL_PASSWORD": "old-dbpw", "DB_PASS": "old-dbpw2",
    "MONGO_PASS": "old-mongo", "KOPIA_PASSWORD": "old-kopia", "HTTP_PASSWORD": "old-http",
}


def _write_env(deploy_dir, **kv):
    (deploy_dir / ".env").write_text("".join(f"{k}={v}\n" for k, v in kv.items()), encoding="utf-8")


def _env(deploy_dir):
    return dict(line.split("=", 1) for line in read_env(deploy_dir).splitlines() if "=" in line)


def test_lost_metadata_keeps_every_env_secret(tk_root, make_controller, isolated_deploy):
    """Reproducer (a): metadata gone, .env present. The GUI generated all new
    secrets and replace=True wrote them over the live ones."""
    _write_env(isolated_deploy, **FIXED_SECRETS)
    assert not state.get_metadata().get("env_vars")
    ctl = make_controller({"HTTP_PASSWORD": Entry("")})
    deploy(tk_root, ctl)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    env = _env(isolated_deploy)
    for key, value in FIXED_SECRETS.items():
        assert env[key] == value, key


def test_hand_edited_env_beats_stale_metadata(tk_root, make_controller, isolated_deploy):
    """Reproducer (b): the user edited .env after the deploy; metadata still
    holds the old values and was written back over the edit."""
    state.set_metadata({"env_vars": {"MYSQL_ROOT_PASSWORD": "stale-root", "MONGO_PASS": "stale-mongo",
                                     "KOPIA_PASSWORD": "stale-kopia"}})
    _write_env(isolated_deploy, **FIXED_SECRETS)
    ctl = make_controller({"HTTP_PASSWORD": Entry("")})
    deploy(tk_root, ctl)
    env = _env(isolated_deploy)
    assert env["MYSQL_ROOT_PASSWORD"] == "old-root"
    assert env["MONGO_PASS"] == "old-mongo"
    assert env["KOPIA_PASSWORD"] == "old-kopia"


def test_secret_form_field_the_user_blanked_is_cleared(tk_root, make_controller, isolated_deploy):
    """The form is prefilled from .env, so a blank secret field is a deliberate
    clear: it must not be refilled from the old value. Secrets the form did not
    show are still carried (next test)."""
    _write_env(isolated_deploy, NOTIFIARR_API_KEY="nkey", SERVER_NAME="old-name", MONGO_PASS="old-mongo")
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw"), "NOTIFIARR_API_KEY": Entry(""),
                           "SERVER_NAME": Entry("")})
    deploy(tk_root, ctl)
    env = _env(isolated_deploy)
    assert env["NOTIFIARR_API_KEY"] == ""
    assert env["SERVER_NAME"] == ""
    assert env["MONGO_PASS"] == "old-mongo"  # not on the form: kept


def test_blank_http_password_still_keeps_the_existing_one(tk_root, make_controller, isolated_deploy):
    _write_env(isolated_deploy, HTTP_PASSWORD="old-http")
    ctl = make_controller({"HTTP_PASSWORD": Entry("")})
    deploy(tk_root, ctl)
    assert _env(isolated_deploy)["HTTP_PASSWORD"] == "old-http"


def test_value_typed_in_the_form_wins_over_env(tk_root, make_controller, isolated_deploy):
    _write_env(isolated_deploy, **FIXED_SECRETS)
    ctl = make_controller({"HTTP_PASSWORD": Entry("typed-pw"), "KOPIA_PASSWORD": Entry("typed-kopia")})
    deploy(tk_root, ctl)
    env = _env(isolated_deploy)
    assert env["HTTP_PASSWORD"] == "typed-pw"
    assert env["KOPIA_PASSWORD"] == "typed-kopia"
    assert env["MONGO_PASS"] == "old-mongo"


def test_secrets_written_by_stitching_survive_the_replace(tk_root, make_controller, isolated_deploy):
    """NPM_ADMIN_PASSWORD, JELLYFIN_KEY and *_API_KEY exist only in .env;
    dropping them left the apps with a password the stack no longer knew."""
    _write_env(isolated_deploy, NPM_ADMIN_PASSWORD="npm-pw", JELLYFIN_KEY="jf", SONARR_API_KEY="sk",
               STALE_SETTING="old")
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    deploy(tk_root, ctl)
    env = _env(isolated_deploy)
    assert env["NPM_ADMIN_PASSWORD"] == "npm-pw"
    assert env["JELLYFIN_KEY"] == "jf"
    assert env["SONARR_API_KEY"] == "sk"
    assert env["STALE_SETTING"] == "old"  # hand-set keys the form does not carry survive too


def test_fresh_deploy_still_generates_secrets(tk_root, make_controller, isolated_deploy):
    ctl = make_controller({"HTTP_PASSWORD": Entry("")})
    deploy(tk_root, ctl)
    env = _env(isolated_deploy)
    for key in FIXED_SECRETS:
        assert len(env[key]) >= 16, key

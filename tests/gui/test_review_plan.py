"""Build-order step 12 of the apply design: the GUI "Change setup" and "Update" flows and the
Review Plan page.

Scenario tests on the real DockerSetupGUI methods (ScenarioController: real Tk widgets, fake
Docker, real files in a tmp folder, pipeline phases stubbed). They check that

* the plan is worked out in a background thread and shown before anything is applied,
* removals need the confirm box (the apply button AND the controller refuse without it),
* the review reads the deployment as it is: Change setup saves nothing until Apply,
* Apply saves the reviewed selection/settings and runs the pipeline,
* the welcome dialog offers Change setup and Update and keeps the classic options.
"""

import json
import threading
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from src.modules import auto_configure
from src.modules.answer_file import build_setup_file_text
from src.modules.env_wizard import read_env_file
from src.utils import state
from tests.gui.helpers import walk
from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import completed_steps, read_env
from tests.test_link_probe import CLIENT_LINK, KEYS, FakeApps
from tests.test_plan import ENV_FILE

SELECTED = ["sonarr", "radarr"]


@pytest.fixture
def deployed(isolated_deploy):
    """A deployment of sonarr + radarr with its .env and the setup file a run wrote."""
    from src.apps.loader import get_templates_fingerprint
    metadata = {"selected_services": list(SELECTED), "template_hash": get_templates_fingerprint(),
                "seed_opt_in": True, "managed_by": "dockersetup"}
    (isolated_deploy / ".metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    (isolated_deploy / ".env").write_text(ENV_FILE, encoding="utf-8")
    write_setup_file_text(isolated_deploy, SELECTED)
    state.clear_metadata_cache()
    return isolated_deploy


def write_setup_file_text(deploy_dir, services, tz=None):
    env = read_env_file(str(deploy_dir / ".env"))
    if tz:
        env["TZ"] = tz
    text = build_setup_file_text(str(deploy_dir), {"selected_services": list(services), "seed_opt_in": True}, env)
    (deploy_dir / "dockersetup.yml").write_text(text, encoding="utf-8")


def plan_ready(ctl):
    return ctl.plan_frame.plan is not None or ctl.plan_frame.lbl_status.cget("text") == "The plan could not be made."


def open_review(tk_root, ctl):
    """Update, then run the Tk loop until the background plan has arrived."""
    ctl.run_update(str(ctl.welcome_frame.entry_deploy_path.get()))
    run_loop_until(tk_root, lambda: plan_ready(ctl), timeout=10.0)


def mutating(fake):
    return [c.argv for c in fake.calls if c.argv[:2] not in (["docker", "ps"], ["docker", "info"], ["docker", "version"])]


# ---------------------------------------------------------------------------
# Update: straight to Review Plan
# ---------------------------------------------------------------------------

def test_update_shows_the_plan_and_changes_nothing_until_apply(tk_root, make_controller, deployed, fake_docker):
    ctl = make_controller({}, real_navigation=True)
    before = (deployed / ".metadata.json").read_bytes(), (deployed / ".env").read_bytes()
    open_review(tk_root, ctl)

    assert ctl.page_shown(ctl.plan_frame) and not ctl.page_shown(ctl.deploy_frame)
    assert ctl.plan_frame.lbl_status.cget("text").startswith("Nothing to change")
    assert ctl.plan_frame.plan_lines() == ["Nothing to change."]
    assert ctl.plan_frame.btn_apply.cget("state") == "normal" and ctl.plan_frame.btn_apply.cget("text") == "Run Anyway"
    assert not ctl.plan_frame.chk_confirm_removals.winfo_manager()  # no removals: no confirm box
    assert ((deployed / ".metadata.json").read_bytes(), (deployed / ".env").read_bytes()) == before
    assert ctl.phases_run == [] and mutating(fake_docker) == []


def test_update_apply_runs_the_pipeline(tk_root, make_controller, deployed):
    ctl = make_controller({}, real_navigation=True)
    open_review(tk_root, ctl)
    ctl.plan_frame.btn_apply.invoke()
    run_loop_until(tk_root, lambda: not ctl.deployment_active and ctl.phases_run, timeout=10.0)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert "build_compose_stacks" in ctl.phases_run and "deploy_stacks" in ctl.phases_run
    assert sorted(state.get_metadata()["selected_services"]) == sorted(SELECTED)
    assert ctl.page_shown(ctl.deploy_frame) or ctl.page_shown(ctl.summary_view_frame)


def test_update_with_a_removal_needs_the_confirm_box(tk_root, make_controller, deployed, fake_docker):
    write_setup_file_text(deployed, ["sonarr"])  # radarr taken out of the file by hand
    ctl = make_controller({}, real_navigation=True)
    open_review(tk_root, ctl)
    frame = ctl.plan_frame

    lines = frame.plan_lines()
    assert "Will remove:" in lines and any("remove radarr" in l and "data folder is kept" in l for l in lines)
    assert frame.chk_confirm_removals.winfo_manager() == "grid"
    assert frame.btn_apply.cget("state") == "disabled"

    # neither the disabled button nor a direct call may deploy without the confirmation
    frame.btn_apply.invoke()
    ctl.apply_reviewed_plan()
    assert ctl.phases_run == [] and not ctl.deployment_active
    assert sorted(state.get_metadata()["selected_services"]) == sorted(SELECTED)

    frame.chk_confirm_removals.select()
    frame._refresh_apply_state()
    assert frame.btn_apply.cget("state") == "normal"
    frame.btn_apply.invoke()
    run_loop_until(tk_root, lambda: not ctl.deployment_active and ctl.phases_run, timeout=10.0)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert state.get_metadata()["selected_services"] == ["sonarr"]
    assert not [argv for argv in mutating(fake_docker) if "down" in argv and "-v" in argv]  # data volumes kept


def test_update_applies_what_the_setup_file_says_to_the_env(tk_root, make_controller, deployed):
    write_setup_file_text(deployed, SELECTED, tz="Asia/Tokyo")
    ctl = make_controller({}, real_navigation=True)
    open_review(tk_root, ctl)
    assert any("change TZ from Europe/Berlin to Asia/Tokyo" in l for l in ctl.plan_frame.plan_lines())
    assert "Will change:" in ctl.plan_frame.plan_lines()
    ctl.plan_frame.btn_apply.invoke()
    run_loop_until(tk_root, lambda: not ctl.deployment_active and ctl.phases_run, timeout=10.0)

    env = read_env_file(str(deployed / ".env"))
    assert env["TZ"] == "Asia/Tokyo"
    assert env["HTTP_PASSWORD"] == "pw-secret" and env["MYSQL_ROOT_PASSWORD"] == "db-secret"  # secrets kept


def test_update_lists_containers_that_are_not_running(tk_root, make_controller, deployed, fake_docker):
    stack = deployed / "stacks" / "media-pvr"
    stack.mkdir(parents=True)
    (stack / "docker-compose.yml").write_text(
        "services:\n  sonarr:\n    image: x\n  radarr:\n    image: x\n", encoding="utf-8")
    fake_docker.containers = [("media-pvr", "sonarr", "running", "sonarr"), ("media-pvr", "radarr", "exited", "radarr")]
    ctl = make_controller({}, real_navigation=True)
    open_review(tk_root, ctl)
    lines = ctl.plan_frame.plan_lines()
    assert "Will start:" in lines and any(l.startswith("  - start radarr") for l in lines)
    assert ctl.plan_frame.btn_apply.cget("text") == "Apply and Deploy"


def test_update_shows_broken_links_from_the_probe(tk_root, make_controller, deployed, monkeypatch):
    meta = json.loads((deployed / ".metadata.json").read_text(encoding="utf-8"))
    meta["links_created"] = [CLIENT_LINK]
    (deployed / ".metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    config = deployed / "appdata" / "sonarr" / "config"
    config.mkdir(parents=True)
    (config / "config.xml").write_text(f"<Config><ApiKey>{KEYS['sonarr']}</ApiKey></Config>", encoding="utf-8")
    apps = FakeApps()
    apps.failing_tests.add("/api/v3/downloadclient/test")
    monkeypatch.setattr(auto_configure, "invoke_robust_rest_method", apps)
    monkeypatch.setattr(auto_configure, "test_port", lambda host, port, timeout=2: True)
    state.clear_metadata_cache()
    ctl = make_controller({}, real_navigation=True)
    open_review(tk_root, ctl)

    lines = ctl.plan_frame.plan_lines()
    assert "Links to look at:" in lines and any(CLIENT_LINK in l and "its test fails" in l for l in lines)
    assert apps.methods() <= {("GET", False), ("POST", True)}  # only reads and /test
    assert ctl.plan_frame.btn_apply.cget("state") == "normal"  # a link problem does not block applying


def test_the_plan_is_worked_out_off_the_ui_thread(tk_root, make_controller, deployed, monkeypatch):
    import src.modules.plan as plan_mod
    release, started, seen = threading.Event(), threading.Event(), []
    real = plan_mod.review_plan

    def slow(desired, deploy_dir):
        seen.append(threading.current_thread())
        started.set()
        assert release.wait(10), "the test never released the worker"
        return real(desired, deploy_dir)

    monkeypatch.setattr(plan_mod, "review_plan", slow)
    ctl = make_controller({}, real_navigation=True)
    ctl.run_update(str(deployed))
    frame = ctl.plan_frame
    # the UI thread got back while the plan is still being made
    assert started.wait(5)
    assert frame.lbl_status.cget("text").startswith("Reading the deployment")
    assert frame.btn_apply.cget("state") == "disabled" and frame.plan is None
    ctl.apply_reviewed_plan()
    assert ctl.phases_run == []  # nothing runs on a plan that is not shown yet

    release.set()
    run_loop_until(tk_root, lambda: plan_ready(ctl), timeout=10.0)
    assert seen and seen[0] is not threading.main_thread()
    assert frame.plan_lines() == ["Nothing to change."]


def test_an_unreadable_deployment_shows_an_error_and_cannot_be_applied(tk_root, make_controller, deployed):
    (deployed / ".metadata.json").write_text("{not json", encoding="utf-8")
    state.clear_metadata_cache()
    ctl = make_controller({}, real_navigation=True)
    open_review(tk_root, ctl)
    frame = ctl.plan_frame
    assert frame.lbl_status.cget("text") == "The plan could not be made."
    assert ".metadata.json could not be read" in "\n".join(frame.plan_lines())
    assert frame.btn_apply.cget("state") == "disabled"
    ctl.apply_reviewed_plan()
    assert ctl.phases_run == []


def test_back_from_the_plan_goes_to_welcome_for_update_and_credentials_for_change(tk_root, make_controller, deployed):
    ctl = make_controller({}, real_navigation=True)
    ctl.plan_mode = "update"
    ctl.plan_back()
    ctl.plan_mode = "change"
    ctl.plan_back()
    assert ctl.nav == ["show_welcome_frame", "show_env_frame"]


# ---------------------------------------------------------------------------
# Change setup: pages prefilled, then Review Plan before Deploy
# ---------------------------------------------------------------------------

def entries(**values):
    return {k: SimpleNamespace(get=lambda v=v: v) for k, v in values.items()}


def test_change_setup_goes_to_the_plan_not_to_deploy_and_saves_nothing_until_apply(
        tk_root, make_controller, deployed):
    ctl = make_controller(entries(TZ="Europe/Berlin", PUID="1000", PGID="1000", DATADRIVE="D:/Media",
                                  HTTP_USERNAME="admin", HTTP_PASSWORD="pw-secret"),
                          selected=["sonarr", "bazarr"], real_navigation=True)  # radarr off, bazarr on
    ctl.plan_mode = "change"
    on_disk = (deployed / ".metadata.json").read_bytes(), (deployed / ".env").read_bytes()

    ctl.show_deploy_frame(from_next=True)  # what the Credentials page's Next button does
    run_loop_until(tk_root, lambda: plan_ready(ctl), timeout=10.0)

    assert ctl.page_shown(ctl.plan_frame) and not ctl.page_shown(ctl.deploy_frame)
    lines = ctl.plan_frame.plan_lines()
    assert "Will add:" in lines and "  - add bazarr" in lines
    assert "Will remove:" in lines and any("remove radarr" in l for l in lines)
    assert ctl.plan_frame.btn_apply.cget("state") == "disabled"  # removal not confirmed yet
    # the review read the deployment as it was: nothing was saved
    assert ((deployed / ".metadata.json").read_bytes(), (deployed / ".env").read_bytes()) == on_disk
    assert sorted(state.get_metadata()["selected_services"]) == sorted(SELECTED)

    ctl.plan_frame.chk_confirm_removals.select()
    ctl.plan_frame._refresh_apply_state()
    ctl.plan_frame.btn_apply.invoke()
    run_loop_until(tk_root, lambda: not ctl.deployment_active and ctl.phases_run, timeout=10.0)

    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert sorted(state.get_metadata()["selected_services"]) == ["bazarr", "sonarr"]
    assert read_env_file(str(deployed / ".env"))["HTTP_PASSWORD"] == "pw-secret"


def test_change_setup_blocks_the_sidebar_shortcut_to_deploy(tk_root, make_controller, deployed):
    """Clicking "4. Deploy" in the sidebar during Change setup must not skip the review."""
    ctl = make_controller(entries(TZ="Europe/Berlin"), selected=["sonarr"], real_navigation=True)
    ctl.plan_mode = "change"
    ctl.show_deploy_frame()
    run_loop_until(tk_root, lambda: plan_ready(ctl), timeout=10.0)
    assert ctl.page_shown(ctl.plan_frame) and not ctl.page_shown(ctl.deploy_frame)
    assert ctl.phases_run == []


def test_a_classic_fast_upgrade_still_goes_straight_to_deploy(tk_root, make_controller, deployed):
    import types
    import src.gui as gui
    ctl = make_controller({}, real_navigation=True)
    ctl.plan_mode = "update"  # left over from an earlier choice in this session
    for name in ("run_fast_upgrade",):
        setattr(ctl, name, types.MethodType(getattr(gui.DockerSetupGUI, name), ctl))
    ctl.run_fast_upgrade(str(deployed))
    run_loop_until(tk_root, lambda: not ctl.deployment_active and ctl.phases_run, timeout=10.0)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert not ctl.page_shown(ctl.plan_frame)


def test_run_change_setup_prefills_services_and_settings_from_the_setup_file(tk_root, deployed):
    import types
    from src.gui import DockerSetupGUI
    from src.gui.services_frame import MINIMAL_KEYS  # noqa: F401  (the Advanced switch is decided from it)

    write_setup_file_text(deployed, ["sonarr", "plex"], tz="Asia/Tokyo")  # edited by hand
    calls = []
    stub = SimpleNamespace(
        chk_vars={k: tk.BooleanVar(master=tk_root, value=(k in SELECTED)) for k in ("sonarr", "radarr", "plex", "bazarr")},
        var_advanced_mode=tk.BooleanVar(master=tk_root, value=False), selected_services=set(),
        plan_mode=None, setup_file_env={},
        build_services_checkboxes=lambda: calls.append("build"),
        show_services_frame=lambda **kw: calls.append(("show", kw)))
    DockerSetupGUI.run_change_setup(stub, str(deployed))

    assert {k: v.get() for k, v in stub.chk_vars.items()} == {"sonarr": True, "radarr": False, "plex": True, "bazarr": False}
    assert stub.plan_mode == "change"
    assert stub.setup_file_env["TZ"] == "Asia/Tokyo"
    assert "HTTP_PASSWORD" not in stub.setup_file_env  # secrets never come from the file
    assert calls == ["build", ("show", {"from_next": True})]


def test_the_credentials_page_is_prefilled_from_the_setup_file_and_leads_to_review(tk_root, monkeypatch):
    from tests.gui import test_env_frame as tef
    state.set_metadata({"env_vars": {"TZ": "Europe/Berlin"}})
    ctrl = tef.FakeController(tk_root, [], ())
    ctrl.setup_file_env = {"TZ": "Asia/Tokyo"}
    ctrl.plan_mode = "change"
    monkeypatch.setattr(tef.ef, "load_apps", lambda: tef.fake_catalog())
    frame = tef.ef.EnvFrame(tk_root, ctrl)
    try:
        frame.build_dynamic_env_fields()
        assert frame.env_entries["TZ"].get() == "Asia/Tokyo"
        assert frame.btn_next.cget("text") == "Next: Review Plan"
        ctrl.plan_mode = None
        ctrl.setup_file_env = {}
        frame.build_dynamic_env_fields()
        assert frame.env_entries["TZ"].get() == "Europe/Berlin"
        assert frame.btn_next.cget("text") == "Next: Deploy Stack"
    finally:
        frame.destroy()


# ---------------------------------------------------------------------------
# The "Existing Deployment Found" dialog
# ---------------------------------------------------------------------------

def test_existing_deployment_dialog_offers_change_setup_update_and_the_classic_options(
        tk_root, guarded_tk, monkeypatch, deployed):
    from src.gui import welcome_frame as wf

    monkeypatch.setattr(wf, "set_log_path", lambda *a, **k: None)

    class Ctl(ctk.CTkFrame):
        def __init__(self, root):
            super().__init__(root)
            self.plan_mode, self.setup_file_env = "update", {"X": "1"}  # stale from an earlier run
            for name in ("center_over_parent", "run_change_setup", "run_update", "run_fast_upgrade",
                         "run_full_reset", "build_services_checkboxes", "show_services_frame",
                         "browse_deployment_directory"):
                setattr(self, name, MagicMock())

    ctl = Ctl(tk_root)
    welcome = wf.WelcomeFrame(tk_root, ctl)
    try:
        def open_dialog():
            welcome.validate_directory_and_proceed()
            dialogs = [w for w in ctl.winfo_children() if isinstance(w, ctk.CTkToplevel)]
            assert len(dialogs) == 1
            return dialogs[0], {b.cget("text"): b for b in walk(dialogs[0]) if isinstance(b, ctk.CTkButton)}

        dialog, buttons = open_dialog()
        assert ctl.plan_mode is None and ctl.setup_file_env == {}  # a new pick starts clean
        texts = list(buttons)
        assert [t for t in texts if t.startswith("Change setup")] and [t for t in texts if t.startswith("Update")]
        # the classic options stay reachable until step 13 folds them in
        assert len([t for t in texts if t.startswith("Modify Selections")]) == 1
        assert [t for t in texts if t.startswith("Fast Upgrade")] and [t for t in texts if t.startswith("Full Reset")]

        buttons[next(t for t in texts if t.startswith("Change setup"))].invoke()
        ctl.run_change_setup.assert_called_once_with(str(deployed))
        ctl.run_update.assert_not_called()

        dialog, buttons = open_dialog()
        buttons[next(t for t in buttons if t.startswith("Update"))].invoke()
        ctl.run_update.assert_called_once_with(str(deployed))

        dialog, buttons = open_dialog()
        buttons[next(t for t in buttons if t.startswith("Fast Upgrade"))].invoke()
        ctl.run_fast_upgrade.assert_called_once_with(str(deployed))
        dialog, buttons = open_dialog()
        buttons[next(t for t in buttons if t.startswith("Modify"))].invoke()
        ctl.show_services_frame.assert_called_once_with(from_next=True)
        dialog, buttons = open_dialog()
        buttons[next(t for t in buttons if t.startswith("Full Reset"))].invoke()
        ctl.run_full_reset.assert_called_once_with(str(deployed))
    finally:
        welcome.destroy()


# ---------------------------------------------------------------------------
# Layout: the page fills the content column and is the only page on screen
# ---------------------------------------------------------------------------

def test_the_plan_page_fills_the_content_column_and_no_other_page_stays_mapped(
        tk_root, make_controller, deployed):
    """The real show_plan_frame in a content column of a known size (one grid cell, weight 1, like
    the app's main_container): the plan page takes the whole cell, the page that was on screen is
    taken out of the grid, and the long plan text wraps inside the page instead of being clipped."""
    ctl = make_controller({}, real_navigation=True)
    ctl.configure(width=900, height=600)
    ctl.grid_propagate(False)
    ctl.grid(row=0, column=0, sticky="nsew")
    ctl.grid_rowconfigure(0, weight=1)
    ctl.grid_columnconfigure(0, weight=1)
    write_setup_file_text(deployed, ["sonarr"])  # a removal: the longest plan line plus the confirm box
    assert ctl.page_shown(ctl.deploy_frame)  # the page that has to go away
    open_review(tk_root, ctl)
    tk_root.update()
    frame = ctl.plan_frame

    assert set(frame.grid_info()["sticky"]) == set("nsew")
    assert not ctl.page_shown(ctl.deploy_frame) and ctl.deploy_frame.winfo_manager() == ""
    assert not ctl.deploy_frame.winfo_ismapped()
    assert (frame.winfo_width(), frame.winfo_height()) == (ctl.winfo_width(), ctl.winfo_height())
    assert frame.winfo_width() >= 850  # the cell's width, not a content-sized sliver
    assert frame.plan_text.winfo_width() > 600 and frame.plan_text.winfo_height() > 150
    assert frame.plan_text.cget("wrap") == "word"  # long lines wrap (and the box scrolls) instead of clipping
    for widget in (frame.btn_apply, frame.btn_back, frame.chk_confirm_removals):
        assert widget.winfo_ismapped() or widget.winfo_manager() == "grid"
        assert widget.winfo_x() + widget.winfo_width() <= frame.winfo_width()
        assert widget.winfo_y() + widget.winfo_height() <= frame.winfo_height()

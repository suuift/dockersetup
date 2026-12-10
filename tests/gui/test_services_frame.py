"""Headless tests for src/gui/services_frame.py: selection model, search
filter, and the Next-button pipeline (database auto-select, exclusivity
warning, port-collision notice).

The frame is built for real on a withdrawn Tk root. Only modal message boxes
and the socket-probing port resolver are mocked.
"""

from unittest.mock import MagicMock

import pytest

from src.gui import services_frame as sf
from src.modules.tier_select import MINIMAL_KEYS
from src.utils import state
import customtkinter as ctk

from tests.gui.helpers import FakeController, make_app, set_text, walk


def registry():
    return [
        make_app("sonarr", "Sonarr", 8989, stack_group="arr", description="TV manager"),
        make_app("plex", "Plex", 32400, stack_group="media", description="Media server",
                 recommendations=["tautulli", " ", "ghost"]),
        make_app("tautulli", "Tautulli", 8181, stack_group="media", description="Plex stats"),
        # Real registry keys of the databases the dependency resolver auto-selects.
        make_app("postgresql (+cloudbeaver)", "PostgreSQL (CloudBeaver)", 8978, stack_group="database"),
        make_app("mariadb (+adminer)", "MariaDB (Adminer)", 8080, stack_group="database"),
        make_app("immich", "Immich", 2283, stack_group="photos", required_database_type="postgres",
                 description="Photo library"),
        make_app("bookstack", "BookStack", 6875, stack_group="docs", required_database_type="mysql"),
        make_app("caddy", "Caddy", 80, stack_group="proxy", exclusivity_group="reverse_proxy"),
        make_app("traefik", "Traefik", 8082, stack_group="proxy", exclusivity_group="reverse_proxy"),
        make_app("dozzle", "Dozzle", 8888, stack_group="none"),
        make_app("misc", "Misc", 0, stack_group=""),
    ]


FAKE_MINIMAL = {"sonarr", "plex", "tautulli"}


def saved(*extra):
    """Persist an advanced-mode selection (minimal keys plus `extra`)."""
    state.set_metadata({"selected_services": sorted(FAKE_MINIMAL) + list(extra)})


@pytest.fixture
def make_frame(tk_root):
    created = []

    def _make(selected=(), advanced=False, build=True):
        ctrl = FakeController(tk_root, registry(), selected, advanced)
        frame = sf.ServicesFrame(tk_root, ctrl)
        created.append(frame)
        if build:
            frame.build_services_checkboxes()
        return frame, ctrl

    yield _make
    for f in created:
        f.destroy()


def checked(ctrl):
    return {k for k, v in ctrl.chk_vars.items() if v.get()}


@pytest.fixture
def dialogs(monkeypatch):
    """Mock modal dialogs and the socket-probing port resolver."""
    import tkinter.messagebox as mb
    import src.utils.port_resolver as pr
    d = MagicMock()
    d.showinfo = MagicMock()
    d.askyesno = MagicMock(return_value=True)
    d.ports = MagicMock(return_value=[])
    monkeypatch.setattr(mb, "showinfo", d.showinfo)
    monkeypatch.setattr(mb, "askyesno", d.askyesno)
    monkeypatch.setattr(pr, "resolve_port_conflicts", d.ports)
    return d


def test_fake_minimal_set_matches_real_minimal_keys():
    assert FAKE_MINIMAL <= MINIMAL_KEYS


# ---------------------------------------------------------------------------
# tooltip text
# ---------------------------------------------------------------------------

def test_tooltip_text_full(make_frame):
    frame, _ = make_frame(build=False)
    entry = make_app("caddy", "Caddy", 80, description="Reverse proxy", stack_group="proxy",
                     exclusivity_group="reverse_proxy", recommendations=["crowdsec", "  "])
    assert frame.build_tooltip_text(entry).split("\n") == [
        "Reverse proxy",
        "Port: 80",
        "Category: PROXY",
        "Exclusivity group: reverse_proxy",
        "Recommends: crowdsec",
    ]


def test_tooltip_text_falls_back_to_category_then_name(make_frame):
    frame, _ = make_frame(build=False)
    assert frame.build_tooltip_text(make_app("a", "Alpha", category="Tools")) == "Category: Tools"
    assert frame.build_tooltip_text(make_app("a", "Alpha")) == "Alpha"


def test_tooltip_hides_zero_port_and_blank_recommendations(make_frame):
    frame, _ = make_frame(build=False)
    text = frame.build_tooltip_text(make_app("a", "Alpha", port=0, description="d", recommendations=[" "]))
    assert text == "d"


# ---------------------------------------------------------------------------
# build_services_checkboxes: initial selection and mode
# ---------------------------------------------------------------------------

def test_fresh_build_selects_only_minimal_keys_present_in_registry(make_frame):
    frame, ctrl = make_frame()
    assert set(ctrl.chk_vars) == {a.key for a in ctrl.registry}
    assert checked(ctrl) == FAKE_MINIMAL
    assert ctrl.selected_services == FAKE_MINIMAL
    assert ctrl.var_advanced_mode.get() is False
    assert frame.minimal_frame_layout.winfo_manager() == "grid"
    # minimal mode shows the fixed checkbox list: every minimal app, all disabled
    minimal_boxes = [c for c in walk(frame.minimal_scroll) if isinstance(c, ctk.CTkCheckBox)]
    assert sorted(c.cget("text") for c in minimal_boxes) == [
        "Plex (port 32400)", "Sonarr (port 8989)", "Tautulli (port 8181)"]
    assert all(c.cget("state") == "disabled" for c in minimal_boxes)


def test_saved_non_minimal_selection_switches_to_advanced(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    assert ctrl.var_advanced_mode.get() is True
    assert checked(ctrl) == FAKE_MINIMAL | {"immich"}
    assert ctrl.selected_services == FAKE_MINIMAL | {"immich"}
    assert frame.advanced_frame_layout.winfo_manager() == "grid"
    assert frame.minimal_frame_layout.winfo_manager() == ""


def test_saved_minimal_only_selection_stays_minimal(make_frame):
    state.set_metadata({"selected_services": ["sonarr"]})
    frame, ctrl = make_frame()
    assert ctrl.var_advanced_mode.get() is False
    # minimal mode force-enables every minimal key regardless of what was saved
    assert checked(ctrl) == FAKE_MINIMAL


def test_saved_advanced_selection_is_restored_exactly(make_frame):
    state.set_metadata({"selected_services": ["sonarr", "immich"]})
    _, ctrl = make_frame()
    assert checked(ctrl) == {"sonarr", "immich"}


def test_advanced_switch_can_be_turned_off_when_metadata_has_advanced_selection(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    ctrl.var_advanced_mode.set(False)
    frame.on_advanced_switch_toggle()
    assert ctrl.var_advanced_mode.get() is False
    assert frame.minimal_frame_layout.winfo_manager() == "grid"


def test_rebuild_after_switching_off_keeps_minimal_mode(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    ctrl.var_advanced_mode.set(False)
    frame.on_advanced_switch_toggle()
    frame.build_services_checkboxes()  # e.g. navigating back to the services page
    assert ctrl.var_advanced_mode.get() is False


def test_advanced_categories_group_by_stack_group(make_frame):
    saved("immich")
    frame, _ = make_frame()
    c = frame.cat_to_services
    assert c["ARR"] == ["sonarr"]
    assert c["PROXY"] == ["caddy", "traefik"]
    assert c["UTILITIES"] == ["dozzle"]      # stack_group "none" -> UTILITIES
    assert c["GENERAL"] == ["misc"]          # empty stack_group -> GENERAL
    assert set(frame.chk_frames) == {a.key for a in registry()}


# ---------------------------------------------------------------------------
# selection handling
# ---------------------------------------------------------------------------

def test_toggle_category_selects_all_then_none(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    keys = ["caddy", "traefik"]
    frame.toggle_category(keys)
    assert {"caddy", "traefik"} <= checked(ctrl)
    frame.toggle_category(keys)
    assert not ({"caddy", "traefik"} & checked(ctrl))
    assert ctrl.selected_services == checked(ctrl)


def test_toggle_category_partial_selection_selects_all(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    ctrl.chk_vars["caddy"].set(True)
    frame.toggle_category(["caddy", "traefik"])
    assert {"caddy", "traefik"} <= checked(ctrl)


def test_toggle_category_ignores_unknown_keys(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    frame.toggle_category(["caddy", "does-not-exist"])
    assert "does-not-exist" not in ctrl.chk_vars
    assert "caddy" in checked(ctrl)


def test_checkbox_toggle_adds_and_removes_summary_cards(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    base = FAKE_MINIMAL | {"immich"}
    assert set(frame.selected_cards) == base

    ctrl.chk_vars["caddy"].set(True)
    frame.on_checkbox_toggle()
    assert set(frame.selected_cards) == base | {"caddy"}
    assert ctrl.selected_services == base | {"caddy"}

    kept = frame.selected_cards["immich"]
    ctrl.chk_vars["caddy"].set(False)
    frame.on_checkbox_toggle()
    assert set(frame.selected_cards) == base
    assert frame.selected_cards["immich"] is kept  # surviving cards are not rebuilt


def test_checkbox_toggle_without_change_is_a_noop(make_frame):
    saved("immich")
    frame, ctrl = make_frame()
    cards = dict(frame.selected_cards)
    frame.on_checkbox_toggle()
    assert frame.selected_cards == cards


def test_uncheck_service(make_frame):
    saved("immich", "caddy")
    frame, ctrl = make_frame()
    frame.uncheck_service("caddy")
    assert "caddy" not in checked(ctrl)
    assert "caddy" not in ctrl.selected_services
    assert "caddy" not in frame.selected_cards
    frame.uncheck_service("not-a-service")  # must not raise


def test_switching_back_to_minimal_resets_selection_and_search(make_frame):
    frame, ctrl = make_frame()
    ctrl.var_advanced_mode.set(True)
    frame.on_advanced_switch_toggle()
    ctrl.chk_vars["immich"].set(True)
    ctrl.chk_vars["caddy"].set(True)
    frame.on_checkbox_toggle()
    set_text(frame.search_entry, "cad")
    ctrl.var_advanced_mode.set(False)
    frame.on_advanced_switch_toggle()
    assert checked(ctrl) == FAKE_MINIMAL
    assert frame.search_entry.get() == ""
    assert frame.minimal_frame_layout.winfo_manager() == "grid"
    assert frame.advanced_frame_layout.winfo_manager() == ""


def test_switching_to_advanced_keeps_current_selection(make_frame):
    frame, ctrl = make_frame()
    ctrl.var_advanced_mode.set(True)
    frame.on_advanced_switch_toggle()
    assert checked(ctrl) == FAKE_MINIMAL
    assert frame.advanced_frame_layout.winfo_manager() == "grid"


# ---------------------------------------------------------------------------
# search filter
# ---------------------------------------------------------------------------

def visible_services(frame):
    return {k for k, f in frame.chk_frames.items() if f.winfo_manager() == "grid"}


def visible_headers(frame):
    return {k for k, f in frame.cat_headers.items() if f.winfo_manager() == "grid"}


def test_filter_by_key_name_and_description(make_frame):
    saved("immich")
    frame, _ = make_frame()
    all_keys = {a.key for a in registry()}
    assert visible_services(frame) == all_keys

    set_text(frame.search_entry, "SONAR")
    frame.filter_services_checklist()
    assert visible_services(frame) == {"sonarr"}
    assert visible_headers(frame) == {"ARR"}

    set_text(frame.search_entry, "photo")  # description match only
    frame.filter_services_checklist()
    assert visible_services(frame) == {"immich"}

    set_text(frame.search_entry, "(cloudbeaver)")  # display-name match only
    frame.filter_services_checklist()
    assert visible_services(frame) == {"postgresql (+cloudbeaver)"}

    set_text(frame.search_entry, "zzz-nothing")
    frame.filter_services_checklist()
    assert visible_services(frame) == set()
    assert visible_headers(frame) == set()

    set_text(frame.search_entry, "  ")
    frame.filter_services_checklist()
    assert visible_services(frame) == all_keys


def test_filter_is_noop_before_advanced_layout_exists(make_frame):
    frame, _ = make_frame(build=False)
    frame.filter_services_checklist()  # cat_to_services empty -> early return, no error


def test_filter_in_minimal_mode_hides_non_matching_checkboxes(make_frame):
    frame, _ = make_frame()
    set_text(frame.search_entry, "sonarr")
    frame.filter_services_checklist()
    shown = {c.cget("text") for c in walk(frame.minimal_scroll)
             if isinstance(c, ctk.CTkCheckBox) and c.winfo_manager() == "pack"}
    assert shown == {"Sonarr (port 8989)"}


# ---------------------------------------------------------------------------
# Next button pipeline
# ---------------------------------------------------------------------------

def test_next_with_clean_selection_goes_straight_to_env(make_frame, dialogs):
    frame, ctrl = make_frame()
    frame.check_recommendations_and_proceed()
    ctrl.show_env_frame.assert_called_once_with(from_next=True)
    dialogs.showinfo.assert_not_called()
    dialogs.askyesno.assert_not_called()


def test_next_auto_selects_postgres_for_dependent_app(make_frame, dialogs):
    saved("immich")
    frame, ctrl = make_frame()
    assert "postgresql (+cloudbeaver)" not in checked(ctrl)

    frame.check_recommendations_and_proceed()

    assert "postgresql (+cloudbeaver)" in checked(ctrl)
    assert "postgresql (+cloudbeaver)" in ctrl.selected_services
    title, message = dialogs.showinfo.call_args_list[0].args
    assert title == "Database Auto-Selected"
    assert "PostgreSQL (CloudBeaver)" in message and "Immich" in message
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


def test_next_auto_selects_mariadb_for_mysql_app(make_frame, dialogs):
    saved("bookstack")
    frame, ctrl = make_frame()
    frame.check_recommendations_and_proceed()
    assert "mariadb (+adminer)" in checked(ctrl)
    assert "BookStack" in dialogs.showinfo.call_args_list[0].args[1]


def test_next_does_not_reselect_database_already_chosen(make_frame, dialogs):
    saved("immich", "postgresql (+cloudbeaver)")
    frame, ctrl = make_frame()
    frame.check_recommendations_and_proceed()
    dialogs.showinfo.assert_not_called()
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


def test_next_exclusivity_conflict_declined_stays_on_page(make_frame, dialogs):
    saved("caddy", "traefik")
    frame, ctrl = make_frame()
    dialogs.askyesno.return_value = False

    frame.check_recommendations_and_proceed()

    title, message = dialogs.askyesno.call_args.args
    assert title == "Exclusivity Warning"
    assert "reverse_proxy" in message and "Caddy" in message and "Traefik" in message
    ctrl.show_env_frame.assert_not_called()
    dialogs.ports.assert_not_called()  # declined before the port check ran


def test_next_exclusivity_conflict_accepted_continues(make_frame, dialogs):
    saved("caddy", "traefik")
    frame, ctrl = make_frame()
    dialogs.askyesno.return_value = True
    frame.check_recommendations_and_proceed()
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


def test_next_single_member_of_exclusivity_group_is_fine(make_frame, dialogs):
    saved("caddy")
    frame, ctrl = make_frame()
    frame.check_recommendations_and_proceed()
    dialogs.askyesno.assert_not_called()
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


def test_next_resolves_ports_for_selected_apps_against_deploy_env(make_frame, dialogs, isolated_deploy):
    saved("caddy", "immich")
    frame, ctrl = make_frame()
    dialogs.ports.return_value = ["Caddy moved from 80 to 8081"]

    frame.check_recommendations_and_proceed()

    selected_apps, env_path = dialogs.ports.call_args.args
    assert {a.key for a in selected_apps} == FAKE_MINIMAL | {"caddy", "immich", "postgresql (+cloudbeaver)"}
    assert str(env_path).replace("\\", "/").endswith(str(isolated_deploy).replace("\\", "/") + "/.env")
    title, message = dialogs.showinfo.call_args_list[-1].args
    assert title == "Port Collisions Resolved"
    assert "Caddy moved from 80 to 8081" in message
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


def test_next_minimal_mode_never_prompts_for_recommendations(make_frame, dialogs):
    frame, ctrl = make_frame()
    frame.check_recommendations_and_proceed()
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


def test_next_advanced_skips_recommendations_already_selected_or_unknown(make_frame, dialogs):
    # plex recommends: tautulli (selected), blank, ghost (not in registry) -> nothing to offer
    saved("immich")
    frame, ctrl = make_frame()
    frame.check_recommendations_and_proceed()
    ctrl.show_env_frame.assert_called_once_with(from_next=True)


# ---------------------------------------------------------------------------
# Real catalog consistency for the dependency pipeline
# ---------------------------------------------------------------------------

def test_real_catalog_auto_selected_databases_exist_in_registry():
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import resolve_database_dependencies
    apps = load_apps()
    needing_db = [k for k, a in apps.items() if a.required_database_type]
    assert needing_db, "catalog should contain DB-dependent apps"
    for key in needing_db:
        updated, _ = resolve_database_dependencies([key], apps)
        added = set(updated) - {key}
        assert added <= set(apps), f"{key} -> auto-selects unknown service(s) {added - set(apps)}"


def test_resolver_adds_real_registry_key_for_mysql_dependency():
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import resolve_database_dependencies
    apps = load_apps()
    fake = make_app("needs_mysql", "Needs MySQL", 9999, required_database_type="mysql")
    updated, notes = resolve_database_dependencies(["needs_mysql"], {**apps, "needs_mysql": fake})
    assert "mariadb (+adminer)" in updated
    assert "mariadb (+adminer)" in apps
    assert len(notes) == 1


# ---------------------------------------------------------------------------
# Welcome "Change setup" flow: builds the services frame twice
# ---------------------------------------------------------------------------

def test_welcome_change_setup_restores_saved_advanced_selection_with_switch_on(
        tk_root, guarded_tk, monkeypatch, isolated_deploy):
    """Existing deployment -> "Change setup": DockerSetupGUI.run_change_setup calls
    build_services_checkboxes() and then show_services_frame(), which builds again.
    The saved {sonarr, immich} selection must survive both builds with the Advanced
    switch on."""
    from src.gui import welcome_frame as wf

    monkeypatch.setattr(wf, "set_log_path", lambda *a, **k: None)  # no log files from this test
    state.set_metadata({"selected_services": ["sonarr", "immich"]})
    assert (isolated_deploy / ".metadata.json").exists()

    class ModifyController(ctk.CTkFrame):
        """Real Tk widget (the dialog needs a master) wiring the welcome frame to a real ServicesFrame."""

        def __init__(self, root):
            super().__init__(root)
            fake = FakeController(root, registry())
            self.var_advanced_mode = fake.var_advanced_mode
            self.chk_vars = fake.chk_vars
            self.registry = fake.registry
            self.selected_services = fake.selected_services
            self.center_over_parent = fake.center_over_parent
            self.show_welcome_frame = fake.show_welcome_frame
            self.show_env_frame = fake.show_env_frame
            self.build_calls = 0
            self.shown = []
            self.services_frame = sf.ServicesFrame(root, self)
            self.plan_mode, self.setup_file_env = None, {}

        def run_change_setup(self, d_dir):
            from src.gui import DockerSetupGUI
            DockerSetupGUI.run_change_setup(self, d_dir)

        def build_services_checkboxes(self):
            self.build_calls += 1
            self.services_frame.build_services_checkboxes()

        def show_services_frame(self, from_next=False):
            # like DockerSetupGUI.show_services_frame: always builds again
            self.shown.append(from_next)
            self.build_services_checkboxes()

        def browse_deployment_directory(self):
            pass

    ctrl = ModifyController(tk_root)
    welcome = wf.WelcomeFrame(tk_root, ctrl)
    try:
        welcome.validate_directory_and_proceed()
        assert ctrl.shown == [], "existing deployment must ask first, not navigate"

        dialogs_open = [w for w in ctrl.winfo_children() if isinstance(w, ctk.CTkToplevel)]
        assert len(dialogs_open) == 1
        change = [b for b in walk(dialogs_open[0]) if isinstance(b, ctk.CTkButton)
                  and b.cget("text").startswith("Change setup")]
        assert len(change) == 1
        change[0].invoke()

        assert ctrl.build_calls == 2  # the double build this test is about
        assert ctrl.shown == [True]
        assert ctrl.var_advanced_mode.get() is True
        assert {k for k, v in ctrl.chk_vars.items() if v.get()} == {"sonarr", "immich"}
        assert ctrl.services_frame.advanced_frame_layout.winfo_manager() == "grid"
        assert ctrl.services_frame.minimal_frame_layout.winfo_manager() == ""
    finally:
        welcome.destroy()
        ctrl.services_frame.destroy()
        ctrl.destroy()

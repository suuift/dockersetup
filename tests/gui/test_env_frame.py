"""Headless tests for src/gui/env_frame.py (field construction, inline
validation, Next-button gating) and for how the controller assembles the
collected entries into .env values (DockerSetupGUI.save_current_selections).

Frames are built for real on a withdrawn Tk root. Only modal file dialogs,
host drive/mount detection and (for fixture control) the app registry are
substituted.
"""

import copy
import os
import platform
import sys
import tkinter as tk
from types import SimpleNamespace

import customtkinter as ctk
import pytest
from pydantic import BaseModel, Field

from src.gui import env_frame as ef
from src.utils import state
from tests.gui.helpers import FakeController, fire, make_app, set_text, walk


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

class FakeConfig(BaseModel):
    ENABLE_FEATURE: bool = Field(True, description="Turn the feature on")
    API_TOKEN: str = Field("", description="API token")
    SERVER_NAME: str = Field("srv", description="Server name", json_schema_extra={"help_url": "https://example.test/help"})
    CUSTOM_FLAG: str = Field("", description="Flagged secret", json_schema_extra={"is_secret": True})


class GluetunConfig(BaseModel):
    ROUTED_SERVICES: str = Field("", description="Routed services")


def fake_catalog():
    return {
        "fakeapp": make_app("fakeapp", "Fake App", config_model=FakeConfig, stack_group="media"),
        "gluetun": make_app("gluetun", "Gluetun", config_model=GluetunConfig, stack_group="vpn"),
        "sonarr": make_app("sonarr", "Sonarr", stack_group="arr"),
        "radarr": make_app("radarr", "Radarr", stack_group="arr"),
        "watchtower": make_app("watchtower", "Watchtower", stack_group="maintenance"),
        "traefik": make_app("traefik", "Traefik", stack_group="core"),
        "filebrowser": make_app("filebrowser", "FileBrowser", stack_group="files"),
    }


@pytest.fixture(autouse=True)
def fixed_environment(monkeypatch):
    monkeypatch.setattr(ef, "detect_timezone", lambda: "Europe/Paris")
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)
    # Hermetic: the real uid/gid of whoever runs the suite must not leak in.
    monkeypatch.setattr(ef, "detect_puid_pgid", lambda *a, **k: ("1000", "1000"), raising=False)


@pytest.fixture
def make_frame(tk_root, monkeypatch):
    created = []

    def _make(selected=(), catalog=None, saved_env=None):
        monkeypatch.setattr(ef, "load_apps", lambda: catalog if catalog is not None else fake_catalog())
        if saved_env is not None:
            state.set_metadata({"env_vars": saved_env})
        ctrl = FakeController(tk_root, [], selected)
        frame = ef.EnvFrame(tk_root, ctrl)
        created.append(frame)
        frame.build_dynamic_env_fields()
        return frame, ctrl

    yield _make
    for f in created:
        f.destroy()


def find_button(frame, text):
    for w in walk(frame.env_scroll):
        if isinstance(w, ctk.CTkButton) and w.cget("text") == text:
            return w
    raise AssertionError(f"no button {text!r}")


def find_entry(frame, placeholder):
    for w in walk(frame.env_scroll):
        if isinstance(w, ctk.CTkEntry) and getattr(w, "_placeholder_text", None) == placeholder:
            return w
    raise AssertionError(f"no entry with placeholder {placeholder!r}")


def confirm_entry(frame):
    return find_entry(frame, "Re-enter password to confirm")


def next_state(frame):
    return frame.btn_next.cget("state")


def type_into(entry, text):
    set_text(entry, text)
    fire(entry, "<KeyRelease>")


# ---------------------------------------------------------------------------
# standard fields and defaults
# ---------------------------------------------------------------------------

def test_default_fields_and_values(make_frame):
    frame, _ = make_frame()
    e = frame.env_entries
    assert list(e)[:2] == ["TZ", "PUID"] and set(e) == {"TZ", "PUID", "PGID", "HTTP_USERNAME", "HTTP_PASSWORD", "DATADRIVE"}
    assert e["TZ"].get() == "Europe/Paris"
    assert (e["PUID"].get(), e["PGID"].get()) == ("1000", "1000")
    assert e["HTTP_USERNAME"].get() == "admin"
    assert len(e["HTTP_PASSWORD"].get()) >= 16  # pre-generated when nothing is saved
    expected_media = "D:/Media" if platform.system() == "Windows" else None
    if expected_media:
        assert e["DATADRIVE"].get() == expected_media
    assert e["HTTP_PASSWORD"].cget("show") == "*"


def test_puid_pgid_default_to_the_detected_ids(make_frame, monkeypatch):
    monkeypatch.setattr(ef, "detect_puid_pgid", lambda *a, **k: ("4242", "4343"))
    frame, _ = make_frame()
    assert (frame.env_entries["PUID"].get(), frame.env_entries["PGID"].get()) == ("4242", "4343")


def test_gui_puid_pgid_follow_the_real_uid_gid_on_linux(make_frame, monkeypatch):
    """No stubbing of the helper: the form must read os.getuid()/os.getgid()."""
    from src.modules import env_wizard
    monkeypatch.setattr(ef, "detect_puid_pgid", env_wizard.detect_puid_pgid)  # the real helper
    monkeypatch.setattr(env_wizard, "platform", SimpleNamespace(system=lambda: "Linux"))
    monkeypatch.setattr(os, "getuid", lambda: 4242, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 999, raising=False)  # effective group under `sg docker`
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwuid=lambda uid: SimpleNamespace(pw_gid=4343)))
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)
    frame, _ = make_frame()
    assert (frame.env_entries["PUID"].get(), frame.env_entries["PGID"].get()) == ("4242", "4343")


def test_prefilled_password_matches_its_confirmation_and_next_is_enabled(make_frame):
    frame, _ = make_frame()
    assert frame.env_entries["HTTP_PASSWORD"].get() == confirm_entry(frame).get() != ""
    assert frame.field_validity["HTTP_PASSWORD_CONFIRM"] is True
    assert next_state(frame) == "normal"


def test_saved_password_is_kept_not_regenerated(make_frame):
    frame, _ = make_frame(saved_env={"HTTP_PASSWORD": "keep-me-123"})
    assert frame.env_entries["HTTP_PASSWORD"].get() == "keep-me-123"
    assert confirm_entry(frame).get() == "keep-me-123"


def test_sudo_ids_become_the_puid_pgid_defaults(make_frame, monkeypatch):
    from src.modules import env_wizard
    monkeypatch.setattr(ef, "detect_puid_pgid", env_wizard.detect_puid_pgid)  # the real helper
    monkeypatch.setenv("SUDO_UID", "1234")
    monkeypatch.setenv("SUDO_GID", "5678")
    frame, _ = make_frame()
    assert (frame.env_entries["PUID"].get(), frame.env_entries["PGID"].get()) == ("1234", "5678")


def test_saved_values_override_defaults(make_frame):
    frame, _ = make_frame(saved_env={
        "TZ": "Asia/Tokyo", "PUID": "99", "PGID": "100", "HTTP_USERNAME": "boss",
        "HTTP_PASSWORD": "pw", "DATADRIVE": "/srv/media"})
    e = frame.env_entries
    assert (e["TZ"].get(), e["PUID"].get(), e["PGID"].get(), e["HTTP_USERNAME"].get()) == ("Asia/Tokyo", "99", "100", "boss")
    assert e["HTTP_PASSWORD"].get() == "pw" and confirm_entry(frame).get() == "pw"
    assert e["DATADRIVE"].get() == "/srv/media"


def test_initial_form_is_valid_and_next_enabled(make_frame):
    frame, _ = make_frame()
    assert set(frame.field_validity) == {"PUID", "PGID", "HTTP_PASSWORD_CONFIRM", "DATADRIVE"}
    assert all(frame.field_validity.values())
    assert next_state(frame) == "normal"


def test_rebuild_resets_previous_fields(make_frame):
    frame, _ = make_frame(selected={"fakeapp"})
    assert "API_TOKEN" in frame.env_entries
    frame.controller.selected_services = set()
    frame.build_dynamic_env_fields()
    assert "API_TOKEN" not in frame.env_entries
    assert set(frame.field_validity) == {"PUID", "PGID", "HTTP_PASSWORD_CONFIRM", "DATADRIVE"}


# ---------------------------------------------------------------------------
# inline validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["PUID", "PGID"])
@pytest.mark.parametrize("bad", ["abc", "", "-5", "10.5", " "])
def test_bad_numeric_id_disables_next_and_shows_error(make_frame, key, bad):
    frame, _ = make_frame()
    type_into(frame.env_entries[key], bad)
    assert frame.field_validity[key] is False
    assert next_state(frame) == "disabled"
    label = frame.error_labels[key]
    assert label.cget("text") == "Must be a whole number (e.g. 1000)."
    assert label.winfo_manager() == "grid"


def test_fixing_numeric_id_reenables_next_and_clears_error(make_frame):
    frame, _ = make_frame()
    entry = frame.env_entries["PUID"]
    type_into(entry, "x")
    type_into(entry, " 1001 ")
    assert frame.field_validity["PUID"] is True
    assert next_state(frame) == "normal"
    assert frame.error_labels["PUID"].winfo_manager() == ""


def test_two_invalid_fields_need_both_fixed(make_frame):
    frame, _ = make_frame()
    type_into(frame.env_entries["PUID"], "x")
    type_into(frame.env_entries["PGID"], "y")
    type_into(frame.env_entries["PUID"], "1")
    assert next_state(frame) == "disabled"
    type_into(frame.env_entries["PGID"], "2")
    assert next_state(frame) == "normal"


def test_password_mismatch_blocks_next(make_frame):
    frame, _ = make_frame()
    type_into(frame.env_entries["HTTP_PASSWORD"], "hunter2")
    assert frame.field_validity["HTTP_PASSWORD_CONFIRM"] is False
    assert next_state(frame) == "disabled"
    assert frame.error_labels["HTTP_PASSWORD_CONFIRM"].cget("text") == "Passwords do not match."

    type_into(confirm_entry(frame), "hunter2")
    assert frame.field_validity["HTTP_PASSWORD_CONFIRM"] is True
    assert next_state(frame) == "normal"


def test_blank_password_with_blank_confirm_is_valid(make_frame):
    frame, _ = make_frame()
    type_into(frame.env_entries["HTTP_PASSWORD"], "")
    type_into(confirm_entry(frame), "")
    assert frame.field_validity["HTTP_PASSWORD_CONFIRM"] is True


def test_random_button_fills_both_fields_with_a_strong_matching_password(make_frame):
    frame, _ = make_frame()
    type_into(frame.env_entries["HTTP_PASSWORD"], "mismatch")  # start invalid
    find_button(frame, "Random").invoke()
    pw = frame.env_entries["HTTP_PASSWORD"].get()
    assert len(pw) >= 16
    assert confirm_entry(frame).get() == pw
    assert frame.field_validity["HTTP_PASSWORD_CONFIRM"] is True
    assert next_state(frame) == "normal"
    find_button(frame, "Random").invoke()
    assert frame.env_entries["HTTP_PASSWORD"].get() != pw


def test_show_hide_toggles_both_password_fields(make_frame):
    frame, _ = make_frame()
    pw, cf = frame.env_entries["HTTP_PASSWORD"], confirm_entry(frame)
    find_button(frame, "Show").invoke()
    assert pw.cget("show") == "" and cf.cget("show") == ""
    find_button(frame, "Hide").invoke()
    assert pw.cget("show") == "*" and cf.cget("show") == "*"


@pytest.mark.parametrize("value,ok", [
    ("D:/Media", True), ("/mnt/media", True), ("\\\\nas\\share", True), ("media/tv", True),
    ("media", False), ("", False), ("   ", False),
])
def test_datadrive_validation(make_frame, value, ok):
    frame, _ = make_frame()
    type_into(frame.env_entries["DATADRIVE"], value)
    assert frame.field_validity["DATADRIVE"] is ok
    assert next_state(frame) == ("normal" if ok else "disabled")
    assert (frame.error_labels["DATADRIVE"].winfo_manager() == "grid") is (not ok)


def test_browse_fills_datadrive_with_normalised_path(make_frame, monkeypatch):
    frame, _ = make_frame()
    type_into(frame.env_entries["DATADRIVE"], "bad")  # currently invalid
    monkeypatch.setattr(ef.filedialog, "askdirectory", lambda **kw: "E:/Library/Movies")
    find_button(frame, "Browse...").invoke()
    assert frame.env_entries["DATADRIVE"].get() == os.path.normpath("E:/Library/Movies")
    assert frame.field_validity["DATADRIVE"] is True
    assert next_state(frame) == "normal"


def test_browse_cancel_keeps_current_value(make_frame, monkeypatch):
    frame, _ = make_frame()
    type_into(frame.env_entries["DATADRIVE"], "/keep/me")
    monkeypatch.setattr(ef.filedialog, "askdirectory", lambda **kw: "")
    find_button(frame, "Browse...").invoke()
    assert frame.env_entries["DATADRIVE"].get() == "/keep/me"


# ---------------------------------------------------------------------------
# Enter-key navigation
# ---------------------------------------------------------------------------

def test_enter_in_last_field_submits_when_valid(make_frame):
    frame, ctrl = make_frame()
    last = list(frame.env_entries.values())[-1]
    fire(last, "<Return>")
    ctrl.show_deploy_frame.assert_called_once_with(from_next=True)


def test_enter_in_last_field_does_not_submit_when_invalid(make_frame):
    frame, ctrl = make_frame()
    type_into(frame.env_entries["PUID"], "nope")
    fire(list(frame.env_entries.values())[-1], "<Return>")
    ctrl.show_deploy_frame.assert_not_called()


def test_enter_in_earlier_field_does_not_submit(make_frame):
    frame, ctrl = make_frame()
    fire(frame.env_entries["PUID"], "<Return>")
    ctrl.show_deploy_frame.assert_not_called()


# ---------------------------------------------------------------------------
# per-app config fields
# ---------------------------------------------------------------------------

def test_no_app_fields_without_selected_apps_having_config(make_frame):
    frame, _ = make_frame(selected={"sonarr"})
    assert set(frame.env_entries) == {"TZ", "PUID", "PGID", "HTTP_USERNAME", "HTTP_PASSWORD", "DATADRIVE"}


def test_config_model_fields_use_the_right_widgets(make_frame):
    frame, _ = make_frame(selected={"fakeapp"})
    e = frame.env_entries
    assert isinstance(e["ENABLE_FEATURE"], tk.BooleanVar) and e["ENABLE_FEATURE"].get() is True
    assert e["API_TOKEN"].cget("show") == "*"        # "token" in the name
    assert e["CUSTOM_FLAG"].cget("show") == "*"      # explicit is_secret flag
    assert e["SERVER_NAME"].cget("show") == "" and e["SERVER_NAME"].get() == "srv"


def test_saved_values_prefill_config_fields(make_frame):
    frame, _ = make_frame(selected={"fakeapp"}, saved_env={
        "ENABLE_FEATURE": "false", "API_TOKEN": "abc", "SERVER_NAME": "box"})
    e = frame.env_entries
    assert e["ENABLE_FEATURE"].get() is False
    assert e["API_TOKEN"].get() == "abc" and e["SERVER_NAME"].get() == "box"


def test_secret_field_eye_button_toggles_masking(make_frame):
    frame, _ = make_frame(selected={"fakeapp"})
    token = frame.env_entries["API_TOKEN"]
    eyes = [w for w in walk(frame.env_scroll) if isinstance(w, ctk.CTkButton) and w.cget("text") == "\U0001F441"]
    assert len(eyes) == 2  # API_TOKEN and CUSTOM_FLAG
    eyes[0].invoke()
    assert token.cget("show") == ""
    eyes[0].invoke()
    assert token.cget("show") == "*"


def test_apps_without_a_config_model_get_no_section(make_frame):
    frame, _ = make_frame(selected={"fakeapp", "sonarr"})
    titles = [w.cget("text") for w in walk(frame.env_scroll)
              if isinstance(w, ctk.CTkLabel) and w.cget("text").endswith("Settings")]
    assert titles == ["Fake App Settings"]


def test_gluetun_routed_services_lists_only_routeable_selected_apps(make_frame):
    frame, _ = make_frame(
        selected={"gluetun", "sonarr", "radarr", "watchtower", "traefik", "unknown-app"},
        saved_env={"ROUTED_SERVICES": "sonarr, watchtower"},
    )
    routed = frame.env_entries["ROUTED_SERVICES"]
    # gluetun itself, core/maintenance groups and unregistered keys are not offered
    assert sorted(routed.cv) == ["radarr", "sonarr"]
    # a saved value that is no longer routeable (watchtower) is dropped
    assert routed.get() == "sonarr"
    routed.cv["radarr"].set("radarr")
    assert set(routed.get().split(",")) == {"sonarr", "radarr"}
    routed.cv["sonarr"].set("")
    assert routed.get() == "radarr"


def test_every_real_catalog_config_model_builds(tk_root, monkeypatch):
    """Smoke over the real registry: selecting every configurable app must
    produce one entry per config field without raising."""
    from src.apps.loader import load_apps
    apps = load_apps()
    configurable = {k: a for k, a in apps.items() if a.config_model}
    assert configurable
    ctrl = FakeController(tk_root, [], set(configurable))
    frame = ef.EnvFrame(tk_root, ctrl)
    try:
        frame.build_dynamic_env_fields()
        for app in configurable.values():
            for field in app.config_model.model_fields:
                assert field in frame.env_entries, f"{app.key}.{field} missing"
        # secrets are masked in the real catalog too
        assert frame.env_entries["TS_AUTHKEY"].cget("show") == "*"
        assert frame.env_entries["CF_API_TOKEN"].cget("show") == "*"
    finally:
        frame.destroy()


# ---------------------------------------------------------------------------
# EXTRA_MOUNTS (FileBrowser / CloudCmd)
# ---------------------------------------------------------------------------

def test_extra_mounts_absent_without_file_apps(make_frame):
    frame, _ = make_frame(selected={"sonarr"})
    assert "EXTRA_MOUNTS" not in frame.env_entries


def test_extra_mounts_windows_drives(make_frame, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(ef, "detect_available_windows_drives", lambda: ["D", "E"])
    frame, _ = make_frame(selected={"filebrowser"}, saved_env={"EXTRA_MOUNTS": "E:/"})
    mounts = frame.env_entries["EXTRA_MOUNTS"]
    assert list(frame.extra_mount_vars) == ["D:/", "E:/"]
    assert mounts.get() == "E:/"
    frame.extra_mount_vars["D:/"].set(True)
    assert mounts.get() == "D:/,E:/"
    frame.extra_mount_vars["E:/"].set(False)
    assert mounts.get() == "D:/"


def test_extra_mounts_linux_mount_points(make_frame, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(ef, "detect_linux_mount_points", lambda: ["/mnt/disk1", "/media/usb"])
    frame, _ = make_frame(selected={"filebrowser"}, saved_env={"EXTRA_MOUNTS": " /media/usb , /gone"})
    mounts = frame.env_entries["EXTRA_MOUNTS"]
    assert list(frame.extra_mount_vars) == ["/mnt/disk1", "/media/usb"]
    assert mounts.get() == "/media/usb"  # saved mount that no longer exists is dropped


def test_extra_mounts_none_detected_yields_empty_value(make_frame, monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(ef, "detect_linux_mount_points", lambda: [])
    frame, _ = make_frame(selected={"cloudcmd", "filebrowser"})
    assert frame.env_entries["EXTRA_MOUNTS"].get() == ""


# ---------------------------------------------------------------------------
# .env assembly: DockerSetupGUI.save_current_selections
# (called unbound on a stub: it only touches a handful of controller attributes)
# ---------------------------------------------------------------------------

@pytest.fixture
def saver(tk_root, tmp_path, monkeypatch):
    from src.gui import DockerSetupGUI

    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))  # restored by monkeypatch after the call mutates it
    created = []

    def _save(env_entries, selected=(), chk=None, deploy_path=None):
        chk_vars = {k: tk.BooleanVar(master=tk_root, value=v) for k, v in (chk or {}).items()}
        for k in selected:
            chk_vars.setdefault(k, tk.BooleanVar(master=tk_root, value=True))
        stub = SimpleNamespace(
            chk_vars=chk_vars,
            selected_services=set(),
            env_frame=SimpleNamespace(env_entries=env_entries),
            welcome_frame=SimpleNamespace(entry_deploy_path=SimpleNamespace(get=lambda: deploy_path or f"  {tmp_path}  ")),
        )
        DockerSetupGUI.save_current_selections(stub)
        created.append(stub)
        # deep copy: get_metadata() returns the live cache, which the next save mutates in place.
        # all_env = what the deploy step writes to .env: metadata's non-secret env_vars plus the
        # secrets the controller holds in memory (metadata itself no longer stores any).
        md = copy.deepcopy(state.get_metadata())
        md["all_env"] = {**md.get("env_vars", {}), **getattr(stub, "secret_env_vars", {})}
        return stub, md

    return _save


def test_save_selected_services_come_from_checked_vars(saver):
    stub, md = saver({}, chk={"sonarr": True, "radarr": False, "plex": True})
    assert stub.selected_services == {"sonarr", "plex"}
    assert sorted(md["selected_services"]) == ["plex", "sonarr"]


def test_save_strips_values_and_serialises_bools(saver, tk_root):
    entries = {
        "PUID": SimpleNamespace(get=lambda: " 1000 "),
        "ENABLE_FEATURE": tk.BooleanVar(master=tk_root, value=True),
        "OTHER_FLAG": tk.BooleanVar(master=tk_root, value=False),
        "HTTP_PASSWORD": SimpleNamespace(get=lambda: "pw"),
    }
    _, md = saver(entries)
    env = md["all_env"]
    assert env["PUID"] == "1000"
    assert env["ENABLE_FEATURE"] == "true" and env["OTHER_FLAG"] == "false"
    assert env["HTTP_PASSWORD"] == "pw"


def test_save_skips_destroyed_widgets_and_failing_getters(saver, tk_root):
    dead = ctk.CTkEntry(tk_root)
    dead.destroy()

    def boom():
        raise RuntimeError("widget gone")

    entries = {"DEAD": dead, "BROKEN": SimpleNamespace(get=boom), "TZ": SimpleNamespace(get=lambda: "UTC")}
    _, md = saver(entries)
    assert "DEAD" not in md["all_env"] and "BROKEN" not in md["all_env"]
    assert md["all_env"]["TZ"] == "UTC"


def test_save_generates_password_when_blank(saver):
    _, md = saver({"HTTP_PASSWORD": SimpleNamespace(get=lambda: "  ")})
    assert len(md["all_env"]["HTTP_PASSWORD"]) >= 16
    _, md2 = saver({})
    assert md2["all_env"]["HTTP_PASSWORD"] != md["all_env"]["HTTP_PASSWORD"]


def test_save_sets_deploy_dirs_and_process_env(saver, tmp_path):
    (tmp_path / "deploy").mkdir()
    _, md = saver({}, deploy_path=f"  {tmp_path}/deploy  ")
    assert md["all_env"]["DOCKERDIR"] == f"{tmp_path}/deploy"
    assert md["all_env"]["USERDIR"] == f"{tmp_path}/deploy"
    assert os.environ["DEPLOY_DIR"] == f"{tmp_path}/deploy"


def test_save_fills_database_secrets_with_defaults(saver):
    _, md = saver({})
    env = md["all_env"]
    assert env["MYSQL_USER"] == "mediauser"
    for key in ["MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "DB_PASS", "MONGO_PASS", "KOPIA_PASSWORD"]:
        assert len(env[key]) >= 16, key
    assert len({env[k] for k in ["MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "DB_PASS", "MONGO_PASS", "KOPIA_PASSWORD"]}) == 5
    assert env["CROWDSEC_API_KEY"] == ""
    assert env["CROWDSEC_ENABLED"] == "false"


def test_save_crowdsec_selected_generates_api_key_and_flag(saver):
    _, md = saver({}, selected=["crowdsec"])
    assert md["all_env"]["CROWDSEC_ENABLED"] == "true"
    assert len(md["all_env"]["CROWDSEC_API_KEY"]) >= 16


def test_save_preserves_previously_stored_secrets_and_form_overrides(saver):
    state.set_metadata({"env_vars": {"MYSQL_ROOT_PASSWORD": "keep-root", "MYSQL_USER": "olduser",
                                     "KOPIA_PASSWORD": "keep-kopia"}})
    entries = {"KOPIA_PASSWORD": SimpleNamespace(get=lambda: "typed-kopia")}
    _, md = saver(entries)
    env = md["all_env"]
    assert env["MYSQL_ROOT_PASSWORD"] == "keep-root"   # reused, not regenerated
    assert env["MYSQL_USER"] == "olduser"
    assert env["KOPIA_PASSWORD"] == "typed-kopia"      # value typed in the form wins


def test_save_roundtrips_with_a_real_env_frame(saver, make_frame):
    """Entries produced by the real EnvFrame feed straight into the assembler."""
    frame, _ = make_frame(selected={"fakeapp"})
    type_into(frame.env_entries["PUID"], "1500")
    type_into(frame.env_entries["API_TOKEN"], " tok ")
    frame.env_entries["ENABLE_FEATURE"].set(False)
    find_button(frame, "Random").invoke()
    pw = frame.env_entries["HTTP_PASSWORD"].get()

    _, md = saver(frame.env_entries, chk={"fakeapp": True})
    env = md["all_env"]
    assert env["PUID"] == "1500" and env["PGID"] == "1000"
    assert env["API_TOKEN"] == "tok"
    assert env["ENABLE_FEATURE"] == "false"
    assert env["HTTP_PASSWORD"] == pw
    assert env["TZ"] == "Europe/Paris"


# ---------------------------------------------------------------------------
# A4: secrets already in the deployment's .env win over stale metadata
# ---------------------------------------------------------------------------

def test_form_prefills_secrets_from_env_over_stale_metadata(make_frame, tmp_path):
    """The user hand-edited .env after the deploy: the form must show the
    edited values, or saving the page writes the stale ones back."""
    (tmp_path / ".env").write_text("HTTP_PASSWORD=hand-edited\nAPI_TOKEN=tok-from-env\nTZ=Asia/Tokyo\n",
                                   encoding="utf-8")
    frame, _ = make_frame(selected={"fakeapp"},
                          saved_env={"HTTP_PASSWORD": "stale", "API_TOKEN": "stale-tok", "TZ": "UTC"})
    assert frame.env_entries["HTTP_PASSWORD"].get() == "hand-edited"
    assert frame.env_entries["API_TOKEN"].get() == "tok-from-env"
    assert frame.env_entries["TZ"].get() == "UTC"  # only secrets are taken from .env


def test_save_reuses_env_secrets_when_metadata_is_lost(saver, tmp_path):
    (tmp_path / ".env").write_text("MYSQL_ROOT_PASSWORD=r\nMONGO_PASS=m\nHTTP_PASSWORD=h\n", encoding="utf-8")
    _, md = saver({"HTTP_PASSWORD": SimpleNamespace(get=lambda: "")})
    env = md["all_env"]
    assert (env["MYSQL_ROOT_PASSWORD"], env["MONGO_PASS"], env["HTTP_PASSWORD"]) == ("r", "m", "h")
    assert len(env["KOPIA_PASSWORD"]) >= 16  # missing from .env: generated


def test_save_env_secret_beats_stale_metadata_and_typed_value_beats_env(saver, tmp_path):
    (tmp_path / ".env").write_text("MYSQL_ROOT_PASSWORD=from-env\nKOPIA_PASSWORD=env-kopia\n", encoding="utf-8")
    state.set_metadata({"env_vars": {"MYSQL_ROOT_PASSWORD": "stale", "KOPIA_PASSWORD": "stale"}})
    _, md = saver({"KOPIA_PASSWORD": SimpleNamespace(get=lambda: "typed")})
    assert md["all_env"]["MYSQL_ROOT_PASSWORD"] == "from-env"
    assert md["all_env"]["KOPIA_PASSWORD"] == "typed"


def test_form_prefills_quoted_secret_without_its_quotes(make_frame, tmp_path):
    """The GUI writes ` #` passwords quoted; the form must show the password,
    not the quoted spelling, or every deploy adds a quote layer."""
    (tmp_path / ".env").write_text('HTTP_PASSWORD="pw #1"\n', encoding="utf-8")
    frame, _ = make_frame(selected={"fakeapp"}, saved_env={})
    assert frame.env_entries["HTTP_PASSWORD"].get() == "pw #1"

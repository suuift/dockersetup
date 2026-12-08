"""Headless-GUI fixtures: one withdrawn Tk root per session and an isolated
deployment dir. Tests skip cleanly if Tk is unavailable (e.g. a display-less
CI box). No window is ever shown."""

import pytest


@pytest.fixture(scope="session")
def tk_root():
    try:
        import customtkinter as ctk
        root = ctk.CTk()
    except Exception as e:  # TclError / ImportError: no display or no ctk
        pytest.skip(f"Tk unavailable: {e}")
    # Never visible: withdrawn, plus off-screen and fully transparent as a
    # fallback should anything deiconify it.
    root.withdraw()
    try:
        root.geometry("+-32000+-32000")
        root.attributes("-alpha", 0.0)
    except Exception:
        pass
    yield root
    try:
        root.destroy()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def no_native_dialogs(monkeypatch):
    """Message boxes and file dialogs must never open (they block and show on
    the real screen). Tests that care patch them again on top of this."""
    from tkinter import filedialog, messagebox
    for name in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: "ok")
    for name in ("askyesno", "askokcancel", "askretrycancel"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: False)
    monkeypatch.setattr(messagebox, "askquestion", lambda *a, **k: "no")
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **k: None)
    for name in ("askdirectory", "askopenfilename", "asksaveasfilename"):
        monkeypatch.setattr(filedialog, name, lambda *a, **k: "")


@pytest.fixture(autouse=True)
def isolated_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    return tmp_path


# ---------------------------------------------------------------------------
# Scenario fixtures (tests/gui/test_manual_checklist.py): fake Docker, the
# main-thread guard and a controller carrying the real deploy / reset code.
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_docker(monkeypatch):
    """Scripted Docker CLI (healthy by default). Real docker is never called;
    any non-docker subprocess other than icacls raises UnexpectedSubprocess."""
    from tests.gui.fake_docker import FakeDocker

    fake = FakeDocker().install(monkeypatch)
    yield fake
    assert not fake.unexpected, f"unexpected subprocess calls: {fake.unexpected}"


@pytest.fixture
def guarded_tk(tk_root, monkeypatch):
    """Installs the main-thread guard on the shared Tk root, keeps dialogs and
    message boxes from ever appearing (message boxes are recorded in
    `guard.messages`), and fails the test at teardown if any Tk call was made
    off the main thread."""
    import customtkinter as ctk
    from tests.gui.main_thread_guard import MainThreadGuard

    class QuietToplevel(ctk.CTkToplevel):
        """A CTkToplevel that is created and destroyed but never shown."""

        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.withdraw()
            try:
                self.geometry("+-32000+-32000")
                self.attributes("-alpha", 0.0)
            except Exception:
                pass

        def deiconify(self):
            pass

        def grab_set(self):
            pass

    monkeypatch.setattr(ctk, "CTkToplevel", QuietToplevel)
    guard = MainThreadGuard().install(monkeypatch, tk_root)
    yield guard
    guard.assert_clean()


@pytest.fixture
def make_controller(tk_root, guarded_tk, fake_docker, monkeypatch, isolated_deploy):
    """Factory for a ScenarioController wired to the logger, with the Docker-
    touching pipeline phases replaced by recorders (`ctl.phases_run`).

    Real: write_env_file, state, ACLs, the worker thread and the reset code.
    Stubbed (src.gui names): preflight, directories, networks, compose build,
    container start and stitching. Pass real_preflight=True to keep the real
    run_system_preflight (host admin/WSL checks are neutralised; it then talks
    to the fake docker). Pass real_navigation=True to run the real page
    switching (summary / logs) on stub pages, see ScenarioController."""
    from src.utils import logger
    from src.modules import preflight
    import src.gui as gui
    from tests.gui.helpers import ScenarioController

    created = []

    def _make(env_entries=None, selected=(), real_preflight=False, real_navigation=False):
        phases = []
        stubs = ["setup_directories", "setup_networks", "configure_hw_transcoding", "build_compose_stacks",
                 "deploy_stacks", "auto_stitch_services"]
        if not real_preflight:
            stubs.append("run_system_preflight")
        for name in stubs:
            monkeypatch.setattr(gui, name, lambda *a, _n=name, **k: phases.append(_n) or True)
        if real_preflight:
            monkeypatch.setattr(preflight, "is_admin", lambda: True)
            monkeypatch.setattr(preflight, "_ensure_wsl2_ready", lambda: None)
        # worker side effects on process env, restored by monkeypatch
        for var, val in (("DS_HEADLESS", "true"), ("DEBUG_LOGGING", "false"), ("AUTO_INSTALL", "")):
            monkeypatch.setenv(var, val)
        monkeypatch.delenv("TEST_MODE", raising=False)
        ctl = ScenarioController(tk_root, isolated_deploy, env_entries, selected, real_navigation)
        ctl.phases_run = phases
        monkeypatch.setattr(logger, "_gui_log_callback", None)
        logger.set_gui_log_callback(ctl.log_message)
        created.append(ctl)
        return ctl

    yield _make
    from src.utils import logger as _lg
    for h in list(_lg._logger.handlers):
        _lg._logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    _lg._file_handler = None
    for ctl in created:
        try:
            ctl.destroy()
        except Exception:
            pass

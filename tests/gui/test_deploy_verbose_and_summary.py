"""QC gap tests: the Verbose checkbox reaching the deploy worker, and the
Summary page's "Auto Auth" (start_plex_link) / "Save & Sync Tokens"
(reload_hp) flows, which hop between a worker thread and the Tk main thread.

Both run with the main-thread guard: a Tk call (CTkButton.configure, a
messagebox, variable access) made from the worker thread fails the test.
No real network or docker: plex_oauth and docker are faked.
"""

import os
import time
import types

import customtkinter as ctk
import pytest

from tests.gui.helpers import walk
from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import Entry, deploy

# ---------------------------------------------------------------------------
# Verbose checkbox -> deploy worker
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("verbose, expected", [(True, "true"), (False, "false")])
def test_verbose_checkbox_is_honoured_by_the_deploy_worker(
        tk_root, make_controller, guarded_tk, monkeypatch, verbose, expected):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    # start from the opposite value so the worker must be the one to set it
    monkeypatch.setenv("DEBUG_LOGGING", "false" if verbose else "true")
    ctl.verbose_logging_var.set(verbose)  # what ticking the Verbose checkbox does
    deploy(tk_root, ctl)
    assert os.environ["DEBUG_LOGGING"] == expected
    assert ctl.deploy_frame.btn_start_deploy.cget("state") == "normal"
    guarded_tk.assert_clean()


# ---------------------------------------------------------------------------
# Summary page: API-token tab
# ---------------------------------------------------------------------------


class SummaryStub(ctk.CTkFrame):
    """A real Tk widget carrying the unmodified SummaryFrame.build_widgets_tab."""

    def __init__(self, root):
        from src.gui.summary_frame import SummaryFrame
        super().__init__(root)
        self.build_widgets_tab = types.MethodType(SummaryFrame.build_widgets_tab, self)


@pytest.fixture
def widgets_tab(tk_root, guarded_tk, fake_docker):
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["plex"]})
    stub = SummaryStub(tk_root)
    tab = ctk.CTkFrame(stub)
    stub.build_widgets_tab(tab)
    yield tab
    stub.destroy()


def _button(tab, text):
    return next(w for w in walk(tab) if isinstance(w, ctk.CTkButton) and w.cget("text") == text)


def _plex_entry(tab):
    return _button(tab, "Auto Auth").master.winfo_children()[0]


def _fake_plex(monkeypatch, token):
    from src.utils import plex_oauth

    def fake(is_gui=False, progress_callback=None):
        progress_callback("Waiting for the browser")  # from the worker thread
        time.sleep(0.05)
        return token
    monkeypatch.setattr(plex_oauth, "request_plex_token", fake)


def test_plex_auto_auth_updates_button_and_entry_on_the_main_thread(
        tk_root, widgets_tab, guarded_tk, monkeypatch):
    _fake_plex(monkeypatch, "plex-token-123")
    btn = _button(widgets_tab, "Auto Auth")
    entry = _plex_entry(widgets_tab)
    btn.invoke()
    assert btn.cget("text") == "Linking..." and btn.cget("state") == "disabled"
    run_loop_until(tk_root, lambda: btn.cget("text") == "Linked!", timeout=5)
    assert entry.get() == "plex-token-123"
    assert btn.cget("state") == "normal"
    guarded_tk.assert_clean()


def test_plex_auto_auth_failure_restores_the_button(tk_root, widgets_tab, guarded_tk, monkeypatch):
    _fake_plex(monkeypatch, None)
    btn = _button(widgets_tab, "Auto Auth")
    btn.invoke()
    run_loop_until(tk_root, lambda: btn.cget("state") == "normal", timeout=5)
    assert btn.cget("text") == "Auto Auth"
    assert _plex_entry(widgets_tab).get() == ""
    guarded_tk.assert_clean()


def _save_tokens(tk_root, tab, isolated_deploy, with_stack=True):
    if with_stack:
        (isolated_deploy / "stacks" / "maintenance").mkdir(parents=True)
    _plex_entry(tab).insert(0, "tok-abc")
    _button(tab, "Save & Sync Tokens").invoke()


def test_reload_failure_warns_on_the_main_thread(
        tk_root, widgets_tab, guarded_tk, fake_docker, isolated_deploy):
    fake_docker.compose_up_fails("maintenance")
    _save_tokens(tk_root, widgets_tab, isolated_deploy)
    run_loop_until(tk_root, lambda: any(k == "showwarning" for k, _, _ in guarded_tk.messages), timeout=5)
    kind, title, message = next(m for m in guarded_tk.messages if m[0] == "showwarning")
    assert title == "Dashboard Reload Failed"
    assert "fake compose up failure for maintenance" in message
    assert [m[0] for m in guarded_tk.messages] == ["showinfo", "showwarning"]  # "Keys Saved" first
    assert "PLEX_TOKEN" in (isolated_deploy / ".env").read_text(encoding="utf-8")
    guarded_tk.assert_clean()


def test_reload_success_shows_no_warning(tk_root, widgets_tab, guarded_tk, fake_docker, isolated_deploy):
    _save_tokens(tk_root, widgets_tab, isolated_deploy)
    run_loop_until(tk_root, lambda: bool(fake_docker.commands("compose", "up")), timeout=5)
    assert [m[0] for m in guarded_tk.messages] == ["showinfo"]
    assert fake_docker.commands("compose", "up")[0].stack == "maintenance"
    guarded_tk.assert_clean()

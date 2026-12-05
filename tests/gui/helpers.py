"""Shared helpers for the headless GUI tests (no pytest fixtures here)."""

import queue
import re
import tkinter as tk
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import customtkinter as ctk

from src.apps.base_app import BaseApp


def make_app(key, name=None, port=0, **attrs):
    """Build a real BaseApp subclass instance (what controller.registry holds)."""
    cls = type(f"FakeApp_{key}", (BaseApp,), dict(key=key, name=name or key, port=port, **attrs))
    return cls()


class FakeController:
    """The slice of DockerSetupGUI that the frames touch."""

    def __init__(self, root, registry, selected=(), advanced=False):
        self.var_advanced_mode = tk.BooleanVar(master=root, value=advanced)
        self.chk_vars = {}
        self.registry = list(registry)
        self.selected_services = set(selected)
        self.show_env_frame = MagicMock()
        self.show_deploy_frame = MagicMock()
        self.show_welcome_frame = MagicMock()
        self.show_services_frame = MagicMock()
        self.center_over_parent = MagicMock()


def fire(widget, sequence="<KeyRelease>"):
    """Run the callbacks bound to `sequence` on `widget` without needing a
    mapped window.

    `event_generate` silently drops key events for unmapped/unfocused windows,
    so instead pull the Tcl command names out of the binding script and call
    them directly with a synthetic (all-zero) event substitution list.
    """
    target = getattr(widget, "_entry", widget)  # CTkEntry binds on its inner tk.Entry
    script = target.bind(sequence)
    # %# %b %f %h %k %s %t %w %x %y %A %E %K %N %W %T %X %Y %D
    args = ["0"] * 10 + ["a", "0", "a", "97", str(target), "3", "0", "0", "0"]
    for name in re.findall(r"\[(\S+) %#", script or ""):
        target.tk.call(name, *args)


def set_text(entry, text):
    """Replace an entry's content (what the user typing would leave behind)."""
    entry.delete(0, tk.END)
    entry.insert(0, text)


def walk(widget):
    """Yield every descendant widget, depth first."""
    for child in widget.winfo_children():
        yield child
        yield from walk(child)


# ---------------------------------------------------------------------------
# Scenario harness: the real DockerSetupGUI worker/reset code on a light stub
# ---------------------------------------------------------------------------


class ScenarioController(ctk.CTkFrame):
    """A real Tk widget (so `after`, `CTkToplevel(self)` and Tk variables
    work) that carries the *unmodified* DockerSetupGUI methods used by the
    deploy and Full Reset flows, bound to itself, plus a real DeployFrame.

    Navigation methods (show_welcome_frame, ...) are recorded in `.nav`
    instead of building the whole app. Log lines (`log_message` and the
    logger's GUI callback) are collected in `.logs`.
    """

    # Real DockerSetupGUI methods bound onto this controller.
    _REAL = (
        "trigger_deployment_pipeline", "deployment_worker", "request_deployment_cancel",
        "_set_step_status", "_set_progress", "_mark_remaining_cancelled",
        "_mark_running_steps_failed", "show_deployment_failure_dialog",
        "run_full_reset", "center_over_parent", "save_current_selections",
        "log_message",
    )

    def __init__(self, root, deploy_path, env_entries=None, selected=()):
        from src.gui import DockerSetupGUI
        from src.gui.deploy_frame import DeployFrame

        super().__init__(root)
        self.log_queue = queue.Queue()
        self.nav = []
        self.verbose_logging_var = tk.BooleanVar(master=self, value=False)
        self.deployment_active = False
        self.deployment_cancel_requested = False
        self.selected_services = set(selected)
        self.chk_vars = {k: tk.BooleanVar(master=self, value=True) for k in selected}
        self.registry = []
        self.env_frame = SimpleNamespace(env_entries=dict(env_entries or {}))
        self.welcome_frame = SimpleNamespace(
            entry_deploy_path=SimpleNamespace(get=lambda: str(deploy_path)))
        for name in self._REAL:
            setattr(self, name, types.MethodType(getattr(DockerSetupGUI, name), self))
        for name in ("show_welcome_frame", "show_post_deploy_summary", "show_logs_frame",
                     "update_navigation_buttons", "show_env_frame"):
            setattr(self, name, self._recorder(name))
        self.deploy_frame = DeployFrame(self, self)

    def _recorder(self, name):
        def rec(*a, **k):
            self.nav.append(name)
        return rec

    @property
    def logs(self):
        """All log lines so far (drains the queue; call on the main thread)."""
        self._logs = getattr(self, "_logs", [])
        while True:
            try:
                self._logs.append(self.log_queue.get_nowait())
            except queue.Empty:
                return self._logs

    def step_text(self, key):
        return self.deploy_frame.step_indicators[key].cget("text")

    def step_color(self, key):
        return self.deploy_frame.step_indicators[key].cget("text_color")

    def open_dialogs(self):
        return [w for w in self.winfo_children()
                if isinstance(w, ctk.CTkToplevel) and w.winfo_exists()]

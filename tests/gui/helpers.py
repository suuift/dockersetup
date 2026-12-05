"""Shared helpers for the headless GUI tests (no pytest fixtures here)."""

import re
import tkinter as tk
from unittest.mock import MagicMock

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

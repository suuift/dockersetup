"""Records Tk calls made off the main thread (the old "main thread is not in
main loop" bug class) and drives a Tk loop while a background worker runs.

Tk is only safe to touch from the thread that owns the interpreter. The one
sanctioned cross-thread entry point in this code base is `widget.after(...)`
(the worker queues UI work on the main loop), so `after`/command registration
are allowed; everything else is recorded:

* `tk.call` / `tk.eval` / variable access, through a proxy swapped in for the
  root's `tk` attribute (widgets created afterwards inherit it);
* `configure` / `cget` on tkinter and customtkinter widgets (CTk widgets keep
  `cget("text")` in Python state, so the Tcl layer alone would miss it);
* `tkinter.messagebox` dialogs.

A real `mainloop()` (not an `update()` pump) drives the loop: with `update()`
Tk raises "main thread is not in main loop" for every legitimate off-thread
`after()` call, so the worker could never finish.
"""

import functools
import threading
import time
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

_ALLOWED_TCL_COMMANDS = {"after"}
_ALLOWED_TK_METHODS = {"createcommand", "deletecommand"}
_TK_GUARDED_METHODS = (
    "call", "eval", "evalfile", "getvar", "setvar", "globalgetvar", "globalsetvar",
    "unsetvar", "globalunsetvar", "exprstring", "exprlong", "exprdouble", "exprboolean",
)
_MESSAGEBOX_FUNCS = ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel",
                     "askyesnocancel", "askretrycancel", "askquestion")


class Violation:
    def __init__(self, what, thread):
        self.what, self.thread = what, thread

    def __repr__(self):
        return f"{self.what} on thread {self.thread!r}"


def on_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


class _TkProxy:
    """Stands in for a root's `tkapp`; delegates everything, recording
    off-thread calls that are not allow-listed."""

    def __init__(self, real, guard):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_guard", guard)

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if name in _TK_GUARDED_METHODS and callable(attr):
            guard = self._guard

            @functools.wraps(attr)
            def checked(*args, **kwargs):
                if not on_main_thread():
                    first = str(args[0]) if args else ""
                    if not (name == "call" and first in _ALLOWED_TCL_COMMANDS):
                        guard.record(f"tk.{name}({', '.join(map(str, args[:3]))}...)")
                return attr(*args, **kwargs)
            return checked
        return attr

    def __setattr__(self, name, value):
        setattr(self._real, name, value)


class MainThreadGuard:
    def __init__(self):
        self.violations = []
        self.messages = []  # (kind, title, message) for every messagebox call

    def record(self, what):
        self.violations.append(Violation(what, threading.current_thread().name))

    def assert_clean(self):
        assert not self.violations, f"Tk touched off the main thread: {self.violations}"

    # -- install -------------------------------------------------------------
    def install(self, monkeypatch, root, messagebox_answers=None):
        """Patch widgets/messageboxes via `monkeypatch` and proxy `root.tk`.

        messagebox_answers: {func_name: return_value}; ask* default to True.
        """
        answers = messagebox_answers or {}
        guard = self

        def wrap_method(cls, name):
            orig = cls.__dict__[name]

            @functools.wraps(orig)
            def checked(self_, *args, **kwargs):
                if not on_main_thread():
                    guard.record(f"{cls.__name__}.{name}({', '.join(map(repr, args[:2]))})")
                return orig(self_, *args, **kwargs)
            monkeypatch.setattr(cls, name, checked)

        seen = set()

        def walk(cls):
            if cls in seen:
                return
            seen.add(cls)
            for name in ("configure", "cget", "config"):
                if name in cls.__dict__ and callable(cls.__dict__[name]):
                    wrap_method(cls, name)
            for sub in cls.__subclasses__():
                walk(sub)

        for base in (tk.Misc, ctk.CTkBaseClass, ctk.CTk, ctk.CTkToplevel, ctk.CTkFont):
            walk(base)

        for fname in _MESSAGEBOX_FUNCS:
            def make(fname=fname):
                def fake(title=None, message=None, *a, **k):
                    if not on_main_thread():
                        guard.record(f"messagebox.{fname}({title!r})")
                    guard.messages.append((fname, title, message))
                    if fname in answers:
                        return answers[fname]
                    return True if fname.startswith("ask") else "ok"
                return fake
            monkeypatch.setattr(messagebox, fname, make())

        monkeypatch.setattr(root, "tk", _TkProxy(root.tk, self))
        return self


def run_loop_until(root, done, timeout=10.0, settle=0.15):
    """Run `root.mainloop()` until `done()` is true, then let queued `after`
    callbacks drain for `settle` seconds. Fails (instead of hanging) after
    `timeout` seconds.

    `done` is polled on the main thread, so it may inspect widgets freely.
    """
    deadline = time.monotonic() + timeout
    state = {"timed_out": False, "settle_until": None}

    def poll():
        now = time.monotonic()
        if state["settle_until"] is None:
            if done():
                state["settle_until"] = now + settle
            elif now > deadline:
                state["timed_out"] = True
                root.quit()
                return
        elif now >= state["settle_until"]:
            root.quit()
            return
        root.after(10, poll)

    root.after(10, poll)
    root.mainloop()
    assert not state["timed_out"], f"timed out after {timeout}s waiting for the worker (hang?)"

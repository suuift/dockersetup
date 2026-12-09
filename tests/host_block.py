"""Keep tests away from the owner's desktop and network.

A test must never reach real elevation (the UAC prompt), the network
self-update, a real console prompt (input(), questionary) or the real GUI
window. `HostGuard.install()` replaces each of those entry points with one that
records a hit and raises `HostActionBlocked`. The exception derives from
BaseException on purpose: the code under test has many `except Exception`
handlers that would otherwise swallow the block and carry on (for example
`relaunch_elevated` turns any error into "elevation declined"). The session
also fails at teardown if there were any hits.

Tests that exercise these paths replace them first (patch `ctypes.windll`,
`preflight.relaunch_elevated`, `dockersetup.invoke_self_update`,
`builtins.input`, `questionary.*`), which overrides the guard for that test.
"""

import builtins
import ctypes
import platform
import sys

BLOCK_MESSAGE = "host action blocked in tests"


class HostActionBlocked(BaseException):
    """A test tried to elevate, self-update, prompt on the console or open the GUI."""


class _GuardedShell32:
    """shell32 with every ShellExecute* entry point (the UAC "runas" path) refused."""

    def __init__(self, real, guard):
        self._real, self._guard = real, guard

    def __getattr__(self, name):
        if name.startswith("ShellExecute"):
            self._guard.block(f"ctypes.windll.shell32.{name} (UAC / shell launch)")
        return getattr(self._real, name)


class _GuardedWindll:
    def __init__(self, real, guard):
        self._real, self._guard = real, guard

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        return _GuardedShell32(attr, self._guard) if name == "shell32" else attr


class HostGuard:
    def __init__(self):
        self.hits = []
        self._undo = []

    def block(self, what: str):
        self.hits.append(what)
        raise HostActionBlocked(f"{BLOCK_MESSAGE}: {what}")

    def _set(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def _blocker(self, what):
        def blocked(*a, **k):
            self.block(what)
        return blocked

    def install(self):
        # 1. UAC: the only real way to prompt is ShellExecute*; guard it at ctypes.windll.
        if hasattr(ctypes, "windll"):
            self._set(ctypes, "windll", _GuardedWindll(ctypes.windll, self))

        from src.modules import preflight
        real_relaunch, real_ensure = preflight.relaunch_elevated, preflight.ensure_elevated

        def guarded_relaunch(*a, **k):
            # A test that supplies its own windll stand-in may run the real function.
            if isinstance(ctypes.windll, _GuardedWindll) and platform.system() == "Windows":
                self.block("preflight.relaunch_elevated (UAC prompt)")
            return real_relaunch(*a, **k)

        def guarded_ensure(*a, **k):
            if (platform.system() == "Windows" and preflight.relaunch_elevated is guarded_relaunch
                    and preflight.ELEVATED_FLAG not in sys.argv and not preflight.is_admin()):
                self.block("preflight.ensure_elevated (would start the UAC prompt)")
            return real_ensure(*a, **k)

        self._set(preflight, "relaunch_elevated", guarded_relaunch)
        self._set(preflight, "ensure_elevated", guarded_ensure)

        # 2. Network self-update (git fetch / release download).
        import dockersetup
        from src.utils import updater
        for module in (updater, dockersetup):
            self._set(module, "invoke_self_update", self._blocker("invoke_self_update (network self-update)"))

        # 3. Console input.
        self._set(builtins, "input", self._blocker("input() (console prompt)"))
        import questionary
        for name in ("ask", "unsafe_ask", "ask_async", "unsafe_ask_async"):
            self._set(questionary.Question, name, self._blocker(f"questionary prompt ({name})"))
        # The prompt constructors too: they open the console session before ask() is reached.
        for name in ("text", "password", "select", "rawselect", "checkbox", "confirm", "path",
                     "autocomplete", "press_any_key"):
            if hasattr(questionary, name):
                self._set(questionary, name, self._blocker(f"questionary.{name}"))

        # 4. The real GUI window (a test drives the controller on a withdrawn root instead).
        try:
            import src.gui as gui
            self._set(gui.DockerSetupGUI, "__init__", self._blocker("DockerSetupGUI() (real window)"))
        except Exception:  # no Tk / customtkinter: nothing to guard
            pass
        return self

    def uninstall(self):
        for obj, name, value in reversed(self._undo):
            setattr(obj, name, value)
        self._undo.clear()

    def expect_hits(self, n):
        """For tests that block on purpose: asserts exactly n hits inside the block,
        then forgets them so the session-end check still passes."""
        import contextlib

        @contextlib.contextmanager
        def _cm():
            before = len(self.hits)
            yield
            fresh = self.hits[before:]
            del self.hits[before:]
            assert len(fresh) == n, f"expected {n} guard hits, got {fresh}"

        return _cm()

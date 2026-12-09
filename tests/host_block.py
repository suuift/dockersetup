"""Keep tests away from the owner's desktop and network.

A test must never reach real elevation (the UAC prompt) or any other way to
launch something on the desktop, the network self-update, a real console prompt
(input(), questionary), the real GUI window or the real network.
`HostGuard.install()` replaces each of those entry points with one that records
a hit and raises `HostActionBlocked`. The exception derives from BaseException
on purpose: the code under test has many `except Exception` handlers that would
otherwise swallow the block and carry on (for example `relaunch_elevated` turns
any error into "elevation declined"). The session also fails at teardown if
there were any hits.

What is guarded:
* UAC and shell launches: `ctypes.windll.shell32.ShellExecute*`, any
  `ctypes.CDLL/WinDLL/oledll/LoadLibrary` handle on shell32 asked for a
  ShellExecute* function, `preflight.relaunch_elevated` / `ensure_elevated`,
  `os.startfile`, and a subprocess that runs powershell / pwsh / runas with
  `-Verb RunAs` or `runas`.
* The network self-update (`invoke_self_update`) and any non-loopback socket
  connect (127.0.0.1, ::1 and localhost stay allowed for local test servers).
* Console input: `input()` and every questionary prompt.
* The real window: `DockerSetupGUI()` and pywebview's `create_window` / `start`.

Tests that exercise these paths replace them first (patch `ctypes.windll`,
`preflight.relaunch_elevated`, `dockersetup.invoke_self_update`,
`builtins.input`, `questionary.*`, `socket.socket.connect`), which overrides the
guard for that test.
"""

import builtins
import ctypes
import ipaddress
import os
import platform
import re
import socket
import subprocess
import sys

BLOCK_MESSAGE = "host action blocked in tests"
LOOPBACK_NAMES = ("localhost", "127.0.0.1", "::1", "")


class HostActionBlocked(BaseException):
    """A test tried to elevate, self-update, prompt on the console, open the GUI or reach the network."""


def is_loopback_address(address) -> bool:
    """True for a socket address that stays on this machine (a unix path counts)."""
    if not isinstance(address, tuple) or not address:
        return True
    host = address[0]
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    host = str(host).strip("[]").lower()
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False  # any other host name would be resolved on the real network


def is_elevation_command(args) -> bool:
    """A subprocess command line that asks Windows for elevation: runas.exe, or
    powershell / pwsh with 'runas' (Start-Process -Verb RunAs, cmd /c runas ...)."""
    if isinstance(args, (str, bytes, os.PathLike)):
        text = os.fsdecode(args)
        match = re.match(r"""\s*(?:"([^"]+)"|'([^']+)'|(\S+))""", text)
        program = next((g for g in match.groups() if g), "") if match else ""
    else:
        try:
            parts = [os.fsdecode(a) for a in args]
        except TypeError:
            return False
        text, program = " ".join(parts), (parts[0] if parts else "")
    lowered = text.lower().replace("\\", "/")
    first = program.lower().replace("\\", "/").split("/")[-1]
    shell = first in ("powershell", "powershell.exe", "pwsh", "pwsh.exe", "cmd", "cmd.exe")
    return first in ("runas", "runas.exe") or (shell and "runas" in lowered)


class _GuardedShell32:
    """shell32 with every ShellExecute* entry point (the UAC "runas" path) refused.
    The refusing functions are real attributes, created once, so patching one of
    them (or any other shell32 function) with `patch.object` sticks."""

    def __init__(self, real, guard):
        self._real, self._guard = real, guard

    def __getattr__(self, name):
        if name.startswith("ShellExecute"):
            guard = self._guard

            def blocked(*a, **k):
                guard.block(f"ctypes.windll.shell32.{name} (UAC / shell launch)")

            setattr(self, name, blocked)  # cached: later access finds it before __getattr__
            return blocked
        return getattr(self._real, name)


class _GuardedWindll:
    def __init__(self, real, guard):
        self._real, self._guard = real, guard
        self._shell32 = None

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if name == "shell32":
            if self._shell32 is None:
                self._shell32 = _GuardedShell32(attr, self._guard)
            return self._shell32
        return attr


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
        self._install_uac()
        self._install_self_update()
        self._install_console()
        self._install_gui()
        self._install_launchers()
        self._install_network()
        return self

    # -- UAC ---------------------------------------------------------------------------
    def _install_uac(self):
        # ShellExecute* is the real way to prompt; guard it at ctypes.windll.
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

        # Any other handle on shell32 (ctypes.WinDLL("shell32"), oledll, LoadLibrary, CDLL):
        # asking it for a ShellExecute* function is refused.
        guard = self
        real_getattr = ctypes.CDLL.__getattr__
        real_getitem = ctypes.CDLL.__getitem__

        def is_shell32(dll) -> bool:
            name = os.path.basename(str(getattr(dll, "_name", "") or "")).lower()
            return name in ("shell32", "shell32.dll")

        def guarded_getattr(dll, name):
            if name.startswith("ShellExecute") and is_shell32(dll):
                guard.block(f"ctypes handle on shell32 .{name} (UAC / shell launch)")
            return real_getattr(dll, name)

        def guarded_getitem(dll, name_or_ordinal):
            if isinstance(name_or_ordinal, str) and name_or_ordinal.startswith("ShellExecute") and is_shell32(dll):
                guard.block(f"ctypes handle on shell32 [{name_or_ordinal}] (UAC / shell launch)")
            return real_getitem(dll, name_or_ordinal)

        self._set(ctypes.CDLL, "__getattr__", guarded_getattr)
        self._set(ctypes.CDLL, "__getitem__", guarded_getitem)

    # -- self-update ---------------------------------------------------------------------
    def _install_self_update(self):
        import dockersetup
        from src.utils import updater
        for module in (updater, dockersetup):
            self._set(module, "invoke_self_update", self._blocker("invoke_self_update (network self-update)"))

    # -- console -------------------------------------------------------------------------
    def _install_console(self):
        self._set(builtins, "input", self._blocker("input() (console prompt)"))
        import questionary
        for name in ("ask", "unsafe_ask", "ask_async", "unsafe_ask_async"):
            self._set(questionary.Question, name, self._blocker(f"questionary prompt ({name})"))
        # The prompt constructors too: they open the console session before ask() is reached.
        for name in ("text", "password", "select", "rawselect", "checkbox", "confirm", "path",
                     "autocomplete", "press_any_key"):
            if hasattr(questionary, name):
                self._set(questionary, name, self._blocker(f"questionary.{name}"))

    # -- windows -------------------------------------------------------------------------
    def _install_gui(self):
        # The real GUI window (a test drives the controller on a withdrawn root instead).
        try:
            import src.gui as gui
            self._set(gui.DockerSetupGUI, "__init__", self._blocker("DockerSetupGUI() (real window)"))
        except Exception:  # no Tk / customtkinter: nothing to guard
            pass

    # -- other ways to start something on the desktop ---------------------------------------
    def _install_launchers(self):
        if hasattr(os, "startfile"):
            self._set(os, "startfile", self._blocker("os.startfile (opens a file or URL on the desktop)"))

        guard, orig = self, subprocess.Popen._execute_child

        def guarded_execute_child(popen_self, args, *a, **k):
            if is_elevation_command(args):
                guard.block(f"subprocess runas / -Verb RunAs: {args!r}")
            return orig(popen_self, args, *a, **k)

        self._set(subprocess.Popen, "_execute_child", guarded_execute_child)

        # pywebview windows (only when the package is installed).
        import importlib.util
        if "webview" in sys.modules or importlib.util.find_spec("webview") is not None:
            import webview
            for name in ("create_window", "start"):
                if hasattr(webview, name):
                    self._set(webview, name, self._blocker(f"webview.{name} (real window)"))

    # -- network ---------------------------------------------------------------------------
    def _install_network(self):
        guard = self
        for name in ("connect", "connect_ex"):
            orig = getattr(socket.socket, name)

            def guarded(sock, address, *a, _orig=orig, _name=name, **k):
                if not is_loopback_address(address):
                    guard.block(f"socket.{_name} to {address!r} (non-loopback network access)")
                return _orig(sock, address, *a, **k)

            self._set(socket.socket, name, guarded)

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

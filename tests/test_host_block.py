"""The host-action guard (tests/host_block.py): a test that reaches real elevation,
the network self-update, a console prompt or the real GUI window fails at once
with HostActionBlocked, and it cannot be swallowed by an `except Exception`.
Nothing here starts a real prompt: every call is refused before it does anything.
"""
import ctypes
import sys
from unittest.mock import patch

import pytest

from tests.host_block import HostActionBlocked, BLOCK_MESSAGE


def test_input_is_blocked(host_guard):
    with host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked, match=BLOCK_MESSAGE):
            input("Press Enter")


def test_questionary_prompts_are_blocked(host_guard):
    import questionary
    with host_guard.expect_hits(3):
        with pytest.raises(HostActionBlocked):
            questionary.text("x").ask()
        with pytest.raises(HostActionBlocked):
            questionary.confirm("y").unsafe_ask()
        with pytest.raises(HostActionBlocked):
            questionary.Question(None).ask()  # a prompt built by other means


def test_the_self_update_is_blocked(host_guard):
    import dockersetup
    from src.utils import updater
    with host_guard.expect_hits(2):
        with pytest.raises(HostActionBlocked):
            dockersetup.invoke_self_update(".", is_gui=False)
        with pytest.raises(HostActionBlocked):
            updater.invoke_self_update(".")


def test_the_real_gui_window_is_blocked(host_guard):
    from src.gui import DockerSetupGUI
    with host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked):
            DockerSetupGUI()


@pytest.mark.skipif(sys.platform != "win32", reason="the UAC path only exists on Windows")
def test_uac_elevation_is_blocked_and_not_swallowed(host_guard):
    """relaunch_elevated turns any Exception into 'declined'; the block must get through that."""
    from src.modules import preflight
    with host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked, match="UAC"):
            preflight.relaunch_elevated()
    with patch.object(preflight, "is_admin", return_value=False), host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked, match="ensure_elevated"):
            preflight.ensure_elevated()


@pytest.mark.skipif(sys.platform != "win32", reason="windll only exists on Windows")
def test_shell_execute_on_windll_is_blocked_when_called(host_guard):
    with host_guard.expect_hits(2):
        with pytest.raises(HostActionBlocked):
            ctypes.windll.shell32.ShellExecuteExW(None)
        with pytest.raises(HostActionBlocked):
            ctypes.windll.shell32.ShellExecuteW(None, "runas", "x", None, None, 1)
    assert ctypes.windll.shell32.IsUserAnAdmin is not None  # other shell32 calls still work


@pytest.mark.skipif(sys.platform != "win32", reason="windll only exists on Windows")
def test_patching_a_shell32_function_sticks(host_guard):
    """The wrapper is cached: patch.object on ctypes.windll.shell32.<name> must hold for the
    next access, and the guard must be back after the patch ends."""
    assert ctypes.windll.shell32 is ctypes.windll.shell32
    with patch.object(ctypes.windll.shell32, "IsUserAnAdmin", return_value=123):
        assert ctypes.windll.shell32.IsUserAnAdmin() == 123
    assert ctypes.windll.shell32.IsUserAnAdmin() in (0, 1)
    with patch.object(ctypes.windll.shell32, "ShellExecuteExW", return_value=1) as stand_in:
        assert ctypes.windll.shell32.ShellExecuteExW(None) == 1
    stand_in.assert_called_once()
    with host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked):
            ctypes.windll.shell32.ShellExecuteExW(None)


def swallow_everything(call):
    """The shape of relaunch_elevated: any Exception becomes 'declined'."""
    try:
        return call()
    except Exception:
        return "swallowed"


def test_the_block_escapes_an_except_exception(host_guard):
    with host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked):
            swallow_everything(lambda: input("x"))
    assert not issubclass(HostActionBlocked, Exception)
    assert swallow_everything(lambda: 1 / 0) == "swallowed"  # an ordinary error is swallowed, as before


@pytest.mark.parametrize("command", [
    ["powershell", "-Command", "Start-Process cmd -Verb RunAs"],
    ["C:/Program Files/PowerShell/7/pwsh.exe", "-c", "start x -verb runas"],
    ["runas", "/user:Administrator", "cmd"],
    'powershell -NoProfile -Command "Start-Process x -Verb RunAs"',
    '"C:/Program Files/PowerShell/7/pwsh.exe" -c "Start-Process x -Verb RunAs"',
])
def test_elevation_commands_are_recognised(command):
    from tests.host_block import is_elevation_command
    assert is_elevation_command(command)


@pytest.mark.parametrize("command", [
    ["powershell", "-Command", "Get-Date"], ["python", "-c", "print('runas')"],
    "docker compose up -d", ["cmd", "/c", "echo hello"], [],
])
def test_ordinary_commands_are_not_elevation(command):
    from tests.host_block import is_elevation_command
    assert not is_elevation_command(command)


def test_a_subprocess_that_asks_for_elevation_is_blocked_before_it_starts(host_guard):
    import subprocess
    with host_guard.expect_hits(3):
        with pytest.raises(HostActionBlocked, match="RunAs"):
            subprocess.run(["powershell", "-Command", "Start-Process cmd -Verb RunAs"])
        with pytest.raises(HostActionBlocked):
            subprocess.Popen("pwsh -c \"start-process a -verb runas\"", shell=True)
        with pytest.raises(HostActionBlocked):
            subprocess.check_output(["runas", "/user:Administrator", "cmd"])


@pytest.mark.skipif(sys.platform != "win32", reason="os.startfile only exists on Windows")
def test_os_startfile_is_blocked(host_guard):
    import os
    with host_guard.expect_hits(1):
        with pytest.raises(HostActionBlocked, match="startfile"):
            os.startfile("https://example.invalid/")


def test_webview_windows_are_blocked(monkeypatch):
    """pywebview may not be installed: a stand-in module proves the guard patches it."""
    import types
    from tests.host_block import HostGuard
    fake = types.ModuleType("webview")
    fake.create_window = lambda *a, **k: "real window"
    fake.start = lambda *a, **k: "real loop"
    monkeypatch.setitem(sys.modules, "webview", fake)
    guard = HostGuard()
    guard._install_launchers()
    try:
        with pytest.raises(HostActionBlocked, match="create_window"):
            fake.create_window("t", "http://x")
        with pytest.raises(HostActionBlocked, match="start"):
            fake.start()
        assert len(guard.hits) == 2
    finally:
        guard.uninstall()
    assert fake.create_window() == "real window"  # restored


@pytest.mark.skipif(sys.platform != "win32", reason="shell32 handles only exist on Windows")
def test_other_ctypes_handles_on_shell32_are_blocked(host_guard):
    with host_guard.expect_hits(4):
        with pytest.raises(HostActionBlocked):
            ctypes.WinDLL("shell32").ShellExecuteW
        with pytest.raises(HostActionBlocked):
            ctypes.WinDLL("shell32.dll")["ShellExecuteExW"]
        with pytest.raises(HostActionBlocked):
            ctypes.oledll.shell32.ShellExecuteExW
        with pytest.raises(HostActionBlocked):
            ctypes.cdll.LoadLibrary("shell32").ShellExecuteA
    assert ctypes.WinDLL("kernel32").GetTickCount is not None  # other libraries are untouched


@pytest.mark.parametrize("address,loopback", [
    (("127.0.0.1", 80), True), (("::1", 80, 0, 0), True), (("localhost", 80), True), (("", 80), True),
    (("127.5.5.5", 1), True), ("/tmp/unix.sock", True),
    (("93.184.216.34", 80), False), (("example.com", 443), False), (("192.168.1.10", 22), False),
    (("2606:4700::1111", 443), False),
])
def test_loopback_addresses(address, loopback):
    from tests.host_block import is_loopback_address
    assert is_loopback_address(address) is loopback


def test_non_loopback_connections_are_blocked_and_local_ones_still_work(host_guard):
    import socket
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        client = socket.socket()
        client.settimeout(5)
        client.connect(server.getsockname())  # a local test server keeps working
        client.close()
        with host_guard.expect_hits(2):
            outside = socket.socket()
            with pytest.raises(HostActionBlocked, match="non-loopback"):
                outside.connect(("93.184.216.34", 80))
            with pytest.raises(HostActionBlocked, match="non-loopback"):
                outside.connect_ex(("example.invalid", 80))
            outside.close()
    finally:
        server.close()


def test_a_test_that_supplies_its_own_stand_in_is_not_blocked(host_guard, monkeypatch):
    import dockersetup
    monkeypatch.setattr(dockersetup, "invoke_self_update", lambda *a, **k: False)
    assert dockersetup.invoke_self_update(".") is False
    monkeypatch.setattr("builtins.input", lambda *a: "ok")
    assert input() == "ok"
    assert host_guard.hits == []

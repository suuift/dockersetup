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
def test_shell_execute_on_windll_is_blocked_even_when_called_directly(host_guard):
    with host_guard.expect_hits(2):
        with pytest.raises(HostActionBlocked):
            ctypes.windll.shell32.ShellExecuteExW
        with pytest.raises(HostActionBlocked):
            ctypes.windll.shell32.ShellExecuteW
    assert ctypes.windll.shell32.IsUserAnAdmin is not None  # other shell32 calls still work


def test_a_test_that_supplies_its_own_stand_in_is_not_blocked(host_guard, monkeypatch):
    import dockersetup
    monkeypatch.setattr(dockersetup, "invoke_self_update", lambda *a, **k: False)
    assert dockersetup.invoke_self_update(".") is False
    monkeypatch.setattr("builtins.input", lambda *a: "ok")
    assert input() == "ok"
    assert host_guard.hits == []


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

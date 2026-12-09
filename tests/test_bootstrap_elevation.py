"""G3: Windows self-elevation through the UAC prompt (ShellExecuteExW "runas", then wait
for the elevated copy and exit with its exit code). ShellExecuteExW, WaitForSingleObject,
GetExitCodeProcess, ctypes.windll and the entry point are mocked; nothing here may touch
the real machine."""
import ctypes
import os
import sys
import pytest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SEE_MASK_NOCLOSEPROCESS = 0x40  # shellapi.h / Microsoft Learn: SHELLEXECUTEINFOW
INFINITE = 0xFFFFFFFF
FAKE_HANDLE = 0x1234


# --- G3: Windows UAC self-elevation ----------------------------------------------

class FakeWindll:
    """windll stand-in: ShellExecuteExW fills hProcess like the real call would, the
    kernel32 calls are recorded. `started=False` is what a declined UAC prompt does."""

    def __init__(self, started=True, process=FAKE_HANDLE, exit_code=0):
        self.info = None
        self.calls = []
        self.shell32 = MagicMock()
        self.kernel32 = MagicMock()

        def shell_execute_ex(ref):
            self.info = ref._obj  # the SHELLEXECUTEINFOW passed by reference
            if not started:
                return 0
            self.info.hProcess = process
            return 1

        def wait(handle, ms):
            self.calls.append(("wait", handle, ms))
            return 0

        def get_exit_code(handle, ref):
            self.calls.append(("exit_code", handle))
            ref._obj.value = exit_code
            return 1

        self.shell32.ShellExecuteExW.side_effect = shell_execute_ex
        self.kernel32.WaitForSingleObject.side_effect = wait
        self.kernel32.GetExitCodeProcess.side_effect = get_exit_code
        self.kernel32.CloseHandle.side_effect = lambda h: self.calls.append(("close", h)) or 1


def _relaunch(windll, system="Windows"):
    from src.modules import preflight
    with patch.object(preflight.platform, "system", return_value=system), \
         patch.object(preflight.ctypes, "windll", windll, create=True):
        return preflight.relaunch_elevated()


def test_g3_relaunch_elevated_runs_runas_with_the_same_args_and_waits(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "C:/my answers.yml"])
    windll = FakeWindll(exit_code=3)

    assert _relaunch(windll) == 3  # the elevated copy's exit code

    info = windll.info
    assert info.cbSize == ctypes.sizeof(info)
    assert info.fMask & SEE_MASK_NOCLOSEPROCESS  # without it hProcess stays NULL (Microsoft Learn)
    assert info.lpVerb == "runas"
    assert info.lpFile == sys.executable
    assert '"C:/my answers.yml"' in info.lpParameters and "--config" in info.lpParameters
    assert info.lpParameters.endswith(preflight.ELEVATED_FLAG)
    assert info.lpDirectory == os.getcwd()  # relative paths in the args still resolve
    assert windll.calls == [("wait", FAKE_HANDLE, INFINITE), ("exit_code", FAKE_HANDLE), ("close", FAKE_HANDLE)]


def test_g3_declined_uac_is_not_a_relaunch_and_does_not_wait():
    windll = FakeWindll(started=False)
    assert _relaunch(windll) is None
    assert windll.calls == []


def test_g3_no_process_handle_counts_as_started_without_waiting():
    # Microsoft Learn: hProcess can be NULL even though the call succeeded.
    windll = FakeWindll(process=None)
    assert _relaunch(windll) == 0
    assert windll.calls == []


def test_g3_relaunch_is_windows_only():
    windll = FakeWindll()
    assert _relaunch(windll, system="Linux") is None
    windll.shell32.ShellExecuteExW.assert_not_called()


def test_g3_ctypes_failure_is_not_a_relaunch():
    windll = FakeWindll()
    windll.shell32.ShellExecuteExW.side_effect = OSError("no shell32")
    assert _relaunch(windll) is None


@pytest.fixture
def restore_headless(monkeypatch):
    """ensure_elevated sets DS_HEADLESS before it exits; make monkeypatch undo that."""
    monkeypatch.setenv("DS_HEADLESS", "false")


def test_g3_not_admin_relaunches_and_exits_with_the_elevated_exit_code(monkeypatch, restore_headless):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py"])
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=False), \
         patch.object(preflight, "relaunch_elevated", return_value=7) as relaunch:
        with pytest.raises(SystemExit) as exit_info:
            preflight.ensure_elevated()
    assert exit_info.value.code == 7
    relaunch.assert_called_once()
    assert os.environ["DS_HEADLESS"] == "true"  # no "Press Enter" prompt from this window


def test_g3_an_ntstatus_exit_code_is_passed_on_as_a_signed_int(monkeypatch, restore_headless):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py"])
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=False), \
         patch.object(preflight, "relaunch_elevated", return_value=0xC0000005):
        with pytest.raises(SystemExit) as exit_info:
            preflight.ensure_elevated()
    assert exit_info.value.code == 0xC0000005 - 0x100000000


def test_g3_declined_prompt_returns_so_preflight_raises_its_error(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py"])
    with patch.dict(os.environ, {"TEST_MODE": "false"}), \
         patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=False), \
         patch.object(preflight, "relaunch_elevated", return_value=None):
        preflight.ensure_elevated()  # returns
        with pytest.raises(PermissionError, match="Administrative privileges required"):
            preflight.run_system_preflight()


def test_g3_already_admin_or_already_elevated_never_prompts(monkeypatch):
    from src.modules import preflight
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "relaunch_elevated") as relaunch:
        with patch.object(preflight, "is_admin", return_value=True):
            preflight.ensure_elevated()
        monkeypatch.setattr(sys, "argv", ["dockersetup.py", preflight.ELEVATED_FLAG])
        with patch.object(preflight, "is_admin", return_value=False):
            preflight.ensure_elevated()  # the elevated copy: no prompt loop
    relaunch.assert_not_called()


def test_g3_ensure_elevated_is_a_noop_on_linux():
    from src.modules import preflight
    with patch.object(preflight.platform, "system", return_value="Linux"), \
         patch.object(preflight, "relaunch_elevated") as relaunch:
        preflight.ensure_elevated()
    relaunch.assert_not_called()


def _run_main(monkeypatch, argv, test_mode):
    import dockersetup
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setenv("TEST_MODE", test_mode)
    monkeypatch.setattr(dockersetup, "run_unattended", lambda *a, **k: 0)
    monkeypatch.setattr(dockersetup, "run_generate_config", lambda *a, **k: 0)
    with patch("src.modules.preflight.ensure_elevated") as elevate:
        with pytest.raises(SystemExit):
            dockersetup.main()
    return elevate


def test_g3_main_asks_for_elevation_before_an_unattended_run(monkeypatch):
    elevate = _run_main(monkeypatch, ["dockersetup.py", "--config", "a.yml"], "false")
    elevate.assert_called_once()


def test_g3_main_skips_elevation_in_test_mode_and_for_generate_config(monkeypatch):
    assert not _run_main(monkeypatch, ["dockersetup.py", "--config", "a.yml"], "true").called
    assert not _run_main(monkeypatch, ["dockersetup.py", "--generate-config", "x.yml"], "false").called


# --- the non-elevated parent after a successful relaunch --------------------------

@pytest.mark.parametrize("argv", [["dockersetup.py", "--config", "C:/x/answers.yml"], ["dockersetup.py", "--cli"]])
def test_g3_parent_exits_with_the_childs_code_without_prompting_or_running_the_setup(monkeypatch, argv):
    """Parent of a successful UAC relaunch: no "Press Enter" prompt (so no EOFError when
    there is no stdin) and none of the setup work runs in this process."""
    import dockersetup
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.delenv("TEST_MODE", raising=False)  # the real entry point prompts on exit
    monkeypatch.setenv("DS_HEADLESS", "false")
    monkeypatch.delenv("DS_HEADLESS")  # (monkeypatch now restores it afterwards)
    ran = []
    monkeypatch.setattr(dockersetup, "run_unattended", lambda *a, **k: ran.append("unattended") or 0)
    monkeypatch.setattr(dockersetup, "invoke_self_update", lambda *a, **k: ran.append("update") or False)
    asked = []
    monkeypatch.setattr("builtins.input", lambda *a: asked.append(a) or (_ for _ in ()).throw(EOFError()))
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=False), \
         patch.object(preflight, "relaunch_elevated", return_value=5):
        with pytest.raises(SystemExit) as exit_info:
            dockersetup.main()
    assert exit_info.value.code == 5
    assert asked == [] and ran == []

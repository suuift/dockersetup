"""G3: Windows self-elevation through the UAC prompt (ShellExecuteW "runas").
ShellExecuteW, ctypes.windll and the entry point are mocked; nothing here may
touch the real machine."""
import os
import sys
import pytest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# --- G3: Windows UAC self-elevation ----------------------------------------------

def _windll(result):
    windll = MagicMock()
    windll.shell32.ShellExecuteW.return_value = result
    return windll


def test_g3_relaunch_elevated_calls_runas_with_the_same_args(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "C:/my answers.yml"])
    windll = _windll(42)
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight.ctypes, "windll", windll, create=True):
        assert preflight.relaunch_elevated() is True
    args = windll.shell32.ShellExecuteW.call_args[0]
    assert args[1] == "runas"
    assert args[2] == sys.executable
    assert '"C:/my answers.yml"' in args[3] and "--config" in args[3]
    assert args[3].endswith(preflight.ELEVATED_FLAG)
    assert args[4] == os.getcwd()  # relative paths in the args still resolve


@pytest.mark.parametrize("code", [0, 5, 32])
def test_g3_declined_uac_is_not_a_relaunch(code):
    from src.modules import preflight
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight.ctypes, "windll", _windll(code), create=True):
        assert preflight.relaunch_elevated() is False


def test_g3_relaunch_is_windows_only():
    from src.modules import preflight
    windll = _windll(42)
    with patch.object(preflight.platform, "system", return_value="Linux"), \
         patch.object(preflight.ctypes, "windll", windll, create=True):
        assert preflight.relaunch_elevated() is False
    windll.shell32.ShellExecuteW.assert_not_called()


def test_g3_not_admin_relaunches_and_ends_this_process(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py"])
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=False), \
         patch.object(preflight, "relaunch_elevated", return_value=True) as relaunch:
        with pytest.raises(SystemExit) as exit_info:
            preflight.ensure_elevated()
    assert exit_info.value.code == 0
    relaunch.assert_called_once()


def test_g3_declined_prompt_returns_so_preflight_raises_its_error(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py"])
    with patch.dict(os.environ, {"TEST_MODE": "false"}), \
         patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=False), \
         patch.object(preflight, "relaunch_elevated", return_value=False):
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

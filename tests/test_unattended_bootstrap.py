"""Unattended bootstrap: auto_install default (G1), resume after a reboot (G2),
Windows UAC self-elevation (G3) and continuing on Linux after `usermod -aG docker`
(G4). Everything system-facing (registry, ShellExecuteW, systemctl, sg, subprocess)
is mocked; nothing here may touch the real machine."""
import os
import sys
import pytest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_unattended import _write_config, TEST_DEPLOY_DIR


def _load(tmp_path, flags_yaml=""):
    from src.modules.answer_file import load_answer_file
    path = _write_config(tmp_path, f"""
deploy_dir: {TEST_DEPLOY_DIR}
selected_services:
  - sonarr
{flags_yaml}""")
    return load_answer_file(path)


def _apply(tmp_path, flags_yaml=""):
    from src.modules.answer_file import apply_answer_file
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    apply_answer_file(_load(tmp_path, flags_yaml))


# --- G1: auto_install defaults to true in answer-file mode ---------------------

def test_g1_auto_install_unset_defaults_to_true(tmp_path, monkeypatch):
    from src.modules import preflight
    monkeypatch.setenv("AUTO_INSTALL", "false")
    _apply(tmp_path)
    assert os.environ["AUTO_INSTALL"] == "true"
    assert preflight._should_auto_install() is True


def test_g1_flags_block_without_auto_install_defaults_to_true(tmp_path):
    _apply(tmp_path, "flags:\n  seed_opt_in: false\n")
    assert os.environ["AUTO_INSTALL"] == "true"


def test_g1_explicit_false_still_wins(tmp_path):
    from src.modules import preflight
    _apply(tmp_path, "flags:\n  auto_install: false\n")
    assert os.environ["AUTO_INSTALL"] == "false"
    assert preflight._should_auto_install() is False


def test_g1_explicit_true_still_true(tmp_path):
    _apply(tmp_path, "flags:\n  auto_install: true\n")
    assert os.environ["AUTO_INSTALL"] == "true"


def test_g1_unset_is_not_materialised_as_false_in_the_model(tmp_path):
    assert _load(tmp_path).flags.auto_install is None
    assert _load(tmp_path, "flags:\n  auto_install: false\n").flags.auto_install is False


def test_g1_generated_sample_config_does_not_opt_out(tmp_path):
    from src.modules.answer_file import generate_sample_config, load_answer_file
    out = generate_sample_config(str(tmp_path / "s.yml"), metadata={}, env_vars={})
    assert load_answer_file(out).flags.auto_install is not False


def test_g1_interactive_mode_is_unchanged(monkeypatch):
    from src.modules import preflight
    monkeypatch.delenv("AUTO_INSTALL", raising=False)
    assert preflight._should_auto_install() is False


# --- G2: resume after a required reboot -----------------------------------------

def test_g2_relaunch_command_uses_absolute_config_and_resumed_marker(tmp_path, monkeypatch):
    from src.modules import preflight
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "answers.yml"])
    cmd = preflight._build_relaunch_command()
    assert os.path.abspath("answers.yml") in cmd  # RunOnce/systemd do not start in this directory
    assert cmd.endswith(preflight.RESUMED_FLAG)


def test_g2_runonce_value_carries_resumed_marker(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml"])
    mock_winreg = MagicMock()
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.dict(sys.modules, {"winreg": mock_winreg}):
        assert preflight.register_runonce_resume() is True
    assert preflight.RESUMED_FLAG in mock_winreg.SetValueEx.call_args[0][4]


def test_g2_resumed_run_never_registers_another_resume(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml", "--resumed"])
    mock_winreg = MagicMock()
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.dict(sys.modules, {"winreg": mock_winreg}):
        assert preflight.register_resume() is False
    mock_winreg.SetValueEx.assert_not_called()


def test_g2_wsl2_reboot_in_a_resumed_run_does_not_loop():
    from src.modules import preflight
    with patch.dict(os.environ, {"DS_HEADLESS": "true", "AUTO_INSTALL": "true"}), \
         patch.object(sys, "argv", ["dockersetup.py", "--config", "a.yml", "--resumed"]), \
         patch.object(preflight, "_check_wsl2_status", return_value=False), \
         patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "register_runonce_resume", return_value=True) as mock_register, \
         patch("src.modules.preflight.subprocess.run", return_value=MagicMock(returncode=0)):
        with pytest.raises(RuntimeError, match="reboot"):
            preflight._ensure_wsl2_ready()
    mock_register.assert_not_called()


def test_g2_systemd_quote_escapes_specifiers_and_quotes():
    from src.modules import preflight
    assert preflight._systemd_quote('a "b" 100% $HOME') == '"a \\"b\\" 100%% $$HOME"'


@pytest.fixture
def linux_unit(tmp_path, monkeypatch):
    """A fake systemd scope under tmp_path and a recorder in place of subprocess.run."""
    from src.modules import preflight
    unit = tmp_path / "systemd" / preflight.LINUX_RESUME_UNIT
    monkeypatch.setattr(preflight, "_linux_resume_scope",
                        lambda: (str(unit), ["systemctl", "--user"], "default.target"))
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    calls = []
    monkeypatch.setattr(preflight.subprocess, "run",
                        lambda cmd, **kw: calls.append(list(cmd)) or MagicMock(returncode=0))
    return unit, calls


def test_g2_linux_registers_a_oneshot_unit_that_removes_itself(linux_unit, tmp_path, monkeypatch):
    from src.modules import preflight
    unit, calls = linux_unit
    cfg = tmp_path / "answers.yml"
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", str(cfg)])

    assert preflight.register_linux_resume() is True

    text = unit.read_text(encoding="utf-8")
    assert "Type=exec" in text and "Type=oneshot" not in text
    assert preflight._systemd_quote(os.path.abspath(str(cfg))) in text and preflight.RESUMED_FLAG in text
    assert f"ExecStopPost=-/bin/rm -f {preflight._systemd_quote(str(unit))}" in text
    assert "ExecStopPost=-/usr/bin/env systemctl --user disable dockersetup-resume.service" in text
    assert "WantedBy=default.target" in text
    assert ["systemctl", "--user", "daemon-reload"] in calls
    assert ["systemctl", "--user", "enable", preflight.LINUX_RESUME_UNIT] in calls


def test_g2_linux_needs_an_answer_file_to_resume(linux_unit, monkeypatch):
    from src.modules import preflight
    unit, calls = linux_unit
    monkeypatch.setattr(sys, "argv", ["dockersetup.py"])
    assert preflight.register_linux_resume() is False
    assert not unit.exists() and calls == []


def test_g2_linux_resume_is_not_registered_on_windows(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml"])
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight.subprocess, "run") as run:
        assert preflight.register_linux_resume() is False
    run.assert_not_called()


def test_g2_linux_clear_removes_the_unit_and_is_a_noop_without_one(linux_unit, monkeypatch):
    from src.modules import preflight
    unit, calls = linux_unit
    preflight.clear_linux_resume()
    assert calls == []  # nothing registered: systemctl is never called
    unit.parent.mkdir(parents=True)
    unit.write_text("[Unit]\n", encoding="utf-8")
    preflight.clear_linux_resume()
    assert not unit.exists()
    assert ["systemctl", "--user", "disable", preflight.LINUX_RESUME_UNIT] in calls


def test_g2_docker_not_on_path_after_unattended_install_registers_resume(monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml"])
    with patch.dict(os.environ, {"TEST_MODE": "false", "DS_HEADLESS": "true", "AUTO_INSTALL": "true"}), \
         patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=True), \
         patch.object(preflight, "_ensure_wsl2_ready", return_value=None), \
         patch.object(preflight.shutil, "which", return_value=None), \
         patch.object(preflight, "_offer_docker_install_windows", return_value=True), \
         patch.object(preflight, "register_resume", return_value=True) as register:
        with pytest.raises(FileNotFoundError, match="not yet available"):
            preflight.run_system_preflight()
    register.assert_called_once()


def test_g2_interactive_run_does_not_register_resume_after_docker_install():
    from src.modules import preflight
    with patch.dict(os.environ, {"TEST_MODE": "false", "DS_HEADLESS": "false", "AUTO_INSTALL": ""}), \
         patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.object(preflight, "is_admin", return_value=True), \
         patch.object(preflight, "_ensure_wsl2_ready", return_value=None), \
         patch.object(preflight.shutil, "which", return_value=None), \
         patch.object(preflight, "_offer_docker_install_windows", return_value=True), \
         patch.object(preflight, "register_resume") as register:
        with pytest.raises(FileNotFoundError):
            preflight.run_system_preflight()
    register.assert_not_called()

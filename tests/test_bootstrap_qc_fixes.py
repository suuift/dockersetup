"""QC fixes for the unattended-bootstrap branch (resume units, UAC relaunch, sg re-run).
Everything system-facing (registry, ShellExecuteExW, systemctl, sg, subprocess) is
mocked; nothing here may touch the real machine."""
import os
import sys
import pytest
from unittest.mock import MagicMock, patch

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# --- 1: WorkingDirectory= is a plain path, not a quoted word ----------------------
# systemd (config_parse_working_directory) takes the rest of the line as the path and
# expands only unit specifiers, so quotes would become part of the directory name.

def _unit_text(cwd, monkeypatch):
    from src.modules import preflight
    monkeypatch.setattr(preflight.os, "getcwd", lambda: cwd)
    return preflight._linux_resume_unit_text(
        ["/usr/bin/python3", "/opt/ds/dockersetup.py", "--config", "/a b/answers.yml", "--resumed"],
        "/etc/systemd/system/dockersetup-resume.service", ["systemctl"], "multi-user.target")


def test_qc1_working_directory_is_unquoted_and_escapes_only_percent(monkeypatch):
    text = _unit_text("/srv/my stack/100%/it's", monkeypatch)
    assert "WorkingDirectory=/srv/my stack/100%%/it's\n" in text.splitlines(keepends=True)


def test_qc1_only_exec_lines_carry_quotes(monkeypatch):
    text = _unit_text('/srv/my stack/"q"', monkeypatch)
    for line in text.splitlines():
        if line.startswith("Exec"):
            continue
        key = line.split("=", 1)[0]
        if key == "WorkingDirectory":
            assert line == 'WorkingDirectory=/srv/my stack/"q"'  # a quote in the path is just a character
        else:
            assert '"' not in line, line


# --- 6: the stop message names the real knob (auto_install defaults to true) -------

def test_qc6_wsl2_stop_message_says_to_remove_auto_install_false():
    from src.modules import preflight
    with patch.dict(os.environ, {"DS_HEADLESS": "true", "AUTO_INSTALL": "false"}), \
         patch.object(preflight, "_check_wsl2_status", return_value=False), \
         patch.object(preflight.platform, "system", return_value="Windows"):
        with pytest.raises(RuntimeError) as err:
            preflight._ensure_wsl2_ready()
    msg = str(err.value)
    assert "auto_install: false" in msg and "remove" in msg.lower()
    assert "auto_install: true" not in msg  # true is already the default; telling people to set it misleads


# --- 5: a RunOnce command is limited to 260 characters ------------------------------

@pytest.mark.parametrize("length,registered", [(260, True), (261, False)])
def test_qc5_runonce_command_over_260_chars_is_not_registered(monkeypatch, length, registered):
    from src.modules import preflight
    monkeypatch.setattr(preflight, "_build_relaunch_command", lambda: "x" * length)
    mock_winreg = MagicMock()
    with patch.object(preflight.platform, "system", return_value="Windows"), \
         patch.dict(sys.modules, {"winreg": mock_winreg}), \
         patch.object(preflight, "write_log") as log:
        assert preflight.register_runonce_resume() is registered
    assert mock_winreg.SetValueEx.called is registered
    if not registered:
        warned = " ".join(str(c.args[0]) for c in log.call_args_list if c.kwargs.get("level") == "WARN")
        assert "260" in warned and "by hand" in warned
        assert "x" * length in warned  # the command to run by hand is shown


# --- 3: the root system unit must not hold back boot -------------------------------
# multi-user.target is ordered After= every unit it Wants= (systemd.target); a
# Type=oneshot unit counts as started only when its process exits, so a long setup run
# would hold the target (boot) back. Type=exec counts as started right after execve
# (systemd.service, Type=).

@pytest.mark.parametrize("wanted_by", ["multi-user.target", "default.target"])
def test_qc3_unit_does_not_wait_for_the_setup_run_to_finish(wanted_by):
    from src.modules import preflight
    text = preflight._linux_resume_unit_text(["/usr/bin/python3", "/opt/ds.py", "--resumed"],
                                             "/etc/systemd/system/x.service", ["systemctl"], wanted_by)
    types = [line for line in text.splitlines() if line.startswith("Type=")]
    assert types == ["Type=exec"]
    assert f"WantedBy={wanted_by}" in text
    assert "ExecStopPost=-/bin/rm -f" in text  # still removes itself once the run ends


# --- 4: a per-user unit runs at the next login, and the output says so --------------

def _register(monkeypatch, tmp_path, systemctl, wanted_by):
    from src.modules import preflight
    unit = tmp_path / "systemd" / preflight.LINUX_RESUME_UNIT
    monkeypatch.setattr(preflight, "_linux_resume_scope", lambda: (str(unit), systemctl, wanted_by))
    monkeypatch.setattr(preflight.platform, "system", lambda: "Linux")
    monkeypatch.setattr(preflight.subprocess, "run", lambda cmd, **kw: MagicMock(returncode=0))
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--config", "a.yml"])
    with patch.object(preflight, "write_log") as log:
        assert preflight.register_linux_resume() is True
    return " ".join(str(c.args[0]) for c in log.call_args_list)


def test_qc4_user_unit_output_says_it_runs_at_the_next_login(monkeypatch, tmp_path):
    said = _register(monkeypatch, tmp_path, ["systemctl", "--user"], "default.target")
    assert "next login" in said
    assert "not at boot" in said


def test_qc4_system_unit_output_says_it_runs_at_the_next_boot(monkeypatch, tmp_path):
    said = _register(monkeypatch, tmp_path, ["systemctl"], "multi-user.target")
    assert "next boot" in said
    assert "login" not in said


# --- 7: the sg re-run is the only run that prompts; exit codes map like a shell -----

def _sg_setup(monkeypatch, returncode):
    from src.modules import preflight
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(preflight, "_DOCKER_GROUP_ADDED", True)
    monkeypatch.delenv(preflight.SG_REEXEC_ENV, raising=False)
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli"])
    monkeypatch.setenv("DS_HEADLESS", "false")  # the function sets it to true; monkeypatch undoes that
    monkeypatch.setattr(preflight.shutil, "which", lambda n: "/usr/bin/sg" if n == "sg" else None)
    monkeypatch.setattr(preflight.subprocess, "run", MagicMock(return_value=MagicMock(returncode=returncode)))
    return preflight


@pytest.mark.parametrize("returncode,expected", [(0, 0), (3, 3), (-2, 130), (-9, 137), (-15, 143)])
def test_qc7_negative_child_status_becomes_128_plus_signal(monkeypatch, returncode, expected):
    preflight = _sg_setup(monkeypatch, returncode)
    with pytest.raises(SystemExit) as exit_info:
        preflight._continue_with_docker_group()
    assert exit_info.value.code == expected


def test_qc7_parent_does_not_ask_for_a_second_enter_after_the_rerun(monkeypatch, tmp_path):
    """Interactive `--cli` run: the sg child already showed "Press Enter to close this
    window", so the parent must exit with the child's status without prompting again."""
    import dockersetup
    preflight = _sg_setup(monkeypatch, 4)
    monkeypatch.delenv("TEST_MODE", raising=False)   # the real entry point prompts on exit
    monkeypatch.delenv("DS_HEADLESS")  # interactive run (_sg_setup set it so the test restores it)
    monkeypatch.setattr(dockersetup, "invoke_self_update", lambda *a, **k: False)
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(dockersetup, "get_metadata", lambda: {})
    monkeypatch.setattr(dockersetup, "set_log_path", lambda *a, **k: None)
    monkeypatch.setattr(dockersetup, "write_log", lambda *a, **k: None)  # clear=True would reset the shared logger state
    monkeypatch.setattr(dockersetup.questionary, "text", lambda *a, **k: MagicMock(ask=lambda: "1"))
    monkeypatch.setattr(preflight, "run_system_preflight", preflight._continue_with_docker_group)
    asked = []
    monkeypatch.setattr("builtins.input", lambda *a: asked.append(a) or "")
    with patch.object(preflight, "ensure_elevated"):
        with pytest.raises(SystemExit) as exit_info:
            dockersetup.main()
    assert exit_info.value.code == 4
    assert asked == []

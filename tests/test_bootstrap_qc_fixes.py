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

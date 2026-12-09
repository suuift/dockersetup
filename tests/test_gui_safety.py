"""Tests for the pure helpers behind the GUI safety fixes (terminal launch
argv building, .env line formatting, full-reset teardown reporting)."""
import os
import shlex
import subprocess
import sys

import pytest

from src.gui import format_env_line, wipe_deployment, write_env_file
from src.gui.summary_frame import applescript_quote, build_terminal_launch


# --- build_terminal_launch -------------------------------------------------

EVIL = "/tmp/x'; touch /tmp/pwned; echo '\"$(id)"


def test_windows_launch_uses_cwd_not_shell_string():
    argv, kwargs = build_terminal_launch("win32", r"C:\a & calc\media-server")
    assert argv[:2] == ["cmd.exe", "/k"]
    assert argv[2:] == ["docker", "compose", "run", "--rm", "plextraktsync"]
    assert kwargs["cwd"] == r"C:\a & calc\media-server"
    assert "creationflags" in kwargs
    assert all(r"calc" not in a for a in argv)


def test_darwin_launch_quotes_for_sh_and_applescript():
    argv, kwargs = build_terminal_launch("darwin", EVIL)
    assert argv[:2] == ["osascript", "-e"] and len(argv) == 3 and kwargs == {}
    script = argv[2]
    assert script.startswith('tell application "Terminal" to do script "')
    # Undo AppleScript escaping, then the result must parse as a safe shell command
    inner = script[len('tell application "Terminal" to do script "'):-1]
    unescaped = inner.replace('\\"', '"').replace("\\\\", "\\")
    tokens = shlex.split(unescaped)
    assert tokens[:2] == ["cd", EVIL]
    assert tokens[2:] == ["&&", "docker", "compose", "run", "--rm", "plextraktsync"]


def test_applescript_quote():
    assert applescript_quote('a"b' + chr(92) + 'c') == 'a' + chr(92) + '"b' + chr(92) * 2 + 'c'


def test_linux_launch_variants():
    only = lambda name: (lambda t: "/usr/bin/" + t if t == name else None)
    argv, _ = build_terminal_launch("linux", "/srv/x", which=only("gnome-terminal"))
    assert argv == ["gnome-terminal", "--working-directory", "/srv/x", "--",
                    "docker", "compose", "run", "--rm", "plextraktsync"]
    argv, _ = build_terminal_launch("linux", EVIL, which=only("xterm"))
    assert argv[:4] == ["xterm", "-e", "sh", "-c"]
    assert shlex.split(argv[4])[:2] == ["cd", EVIL]
    assert build_terminal_launch("linux", "/srv/x", which=lambda t: None) is None


# --- format_env_line --------------------------------------------------------

def test_env_line_plain_values_unchanged():
    assert format_env_line("PUID", "1000") == "PUID=1000\n"
    assert format_env_line("PASS", 'ab"c') == 'PASS=ab"c\n'
    # $ would be expanded by compose, so it is written single-quoted (literal)
    assert format_env_line("PASS", 'ab"c$d') == "PASS='ab\"c$d'\n"
    assert format_env_line("EMPTY", None) == "EMPTY=\n"


@pytest.mark.parametrize("bad", ["a\nB=evil", "a\rb", "a\x00b"])
def test_env_line_rejects_newlines(bad):
    with pytest.raises(ValueError):
        format_env_line("KEY", bad)


@pytest.mark.parametrize("bad_key", ["A=B", "A B", "", "1ABC", "A\nB"])
def test_env_line_rejects_bad_keys(bad_key):
    with pytest.raises(ValueError):
        format_env_line(bad_key, "x")


def test_env_line_quotes_ambiguous_values():
    assert format_env_line("K", ' pad ') == 'K=" pad "\n'
    assert format_env_line("K", '"q"') == 'K="\\"q\\""\n'
    assert format_env_line("K", "a #b") == 'K="a #b"\n'


def test_write_env_file_keeps_other_keys_and_matches_format_env_line(tmp_path):
    env = tmp_path / "sub" / ".env"
    env.parent.mkdir()
    env.write_text("STALE=1\n# c\n", encoding="utf-8")
    vars_ = {"PUID": "1000", "PAD": " p ", "Q": '"q"', "C": "a #b", "E": None}
    write_env_file(str(env), vars_)
    # STALE=1 is not a form value, so it is kept (after the form's keys).
    expected = "".join(format_env_line(k, v) for k, v in vars_.items()) + "STALE=1" + chr(10)
    assert env.read_text(encoding="utf-8") == expected
    assert not [p for p in env.parent.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize("k,v", [("A", "x\nB=evil"), ("A=B", "x")])
def test_write_env_file_rejects_bad_input_without_touching_file(tmp_path, k, v):
    env = tmp_path / ".env"
    env.write_text("KEEP=1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        write_env_file(str(env), {"OK": "1", k: v})
    assert env.read_text(encoding="utf-8") == "KEEP=1\n"


# --- wipe_deployment --------------------------------------------------------

def _make_deploy(tmp_path):
    stack = tmp_path / "stacks" / "media"
    stack.mkdir(parents=True)
    (stack / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "appdata").mkdir()
    (tmp_path / ".env").write_text("A=1\n")
    (tmp_path / ".metadata.json").write_text("{}")
    return tmp_path


def test_wipe_success(tmp_path, monkeypatch):
    d = _make_deploy(tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a[0]) or subprocess.CompletedProcess(a[0], 0))
    assert wipe_deployment(str(d)) == []
    assert calls and calls[0][:3] == ["docker", "compose", "down"]
    assert not (d / "stacks").exists() and not (d / "appdata").exists()
    assert not (d / ".env").exists() and (d / ".env.bak").exists()


def test_wipe_reports_compose_down_failure_and_keeps_files(tmp_path, monkeypatch):
    d = _make_deploy(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 1))
    failures = wipe_deployment(str(d))
    assert len(failures) == 1 and "media" in failures[0]
    assert (d / "stacks").exists() and (d / "appdata").exists() and (d / ".env").exists()


def test_wipe_reports_compose_exception(tmp_path, monkeypatch):
    d = _make_deploy(tmp_path)
    def boom(*a, **k):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(subprocess, "run", boom)
    assert wipe_deployment(str(d))


def test_wipe_reports_rmtree_failure(tmp_path, monkeypatch):
    d = _make_deploy(tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 0))
    import shutil
    import src.gui as gui
    real_rmtree = shutil.rmtree
    def fake_rmtree(path, **kw):
        if path.endswith("appdata"):
            raise PermissionError("locked")
        real_rmtree(path)
    monkeypatch.setattr(gui.shutil, "rmtree", fake_rmtree)
    failures = wipe_deployment(str(d))
    assert len(failures) == 1 and "appdata" in failures[0]

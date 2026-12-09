"""The manual GUI checklist, as unattended tests (one test per item).

Each test drives the *real* deploy worker / Full Reset code of DockerSetupGUI
on a light controller (tests/gui/helpers.py: ScenarioController) with:

* a fake Docker CLI at the subprocess boundary (tests/gui/fake_docker.py),
* the worker running in a real background thread while a real Tk mainloop is
  pumped (tests/gui/main_thread_guard.py), failing on any Tk call made off the
  main thread,
* the real filesystem under tmp_path (DEPLOY_DIR) and real `icacls`.

Checklist (Windows-only assertions skip elsewhere):
 1  credential `ab #cd`                -> .env has KEY="ab #cd"
 2  credential `"quoted"`              -> .env has KEY="\\"quoted\\""
 3  DOCKERDIR and USERDIR              -> the deploy dir
 4  .env ACL                           -> only current user + Administrators
 5  no stale keys; newline value       -> replace=True; deploy fails, .env untouched
 6  Full Reset, Docker healthy         -> success dialog, stacks/appdata gone, .bak files
 7  Deploy, Docker daemon down         -> steps Failed (red), [ERROR] Setup failed, no hang,
                                          no off-thread Tk call
 8  Full Reset, `compose down` fails   -> "Reset Incomplete" dialog naming the stack
 9  ... and stacks/, appdata/, .env, .metadata.json are all kept
"""

import os
import re
import subprocess
import sys
import threading

import pytest

from tests.gui.main_thread_guard import run_loop_until

class Entry:
    """Minimal stand-in for a credentials-page entry widget."""

    def __init__(self, value):
        self.value = value

    def winfo_exists(self):
        return True

    def get(self):
        return self.value


def deploy(tk_root, ctl, timeout=10.0, keep_pending_after=False):
    """Click-equivalent of 'Deploy Stack Now': capture selections, start the
    pipeline (real worker thread) and run Tk until the worker is done.

    The 500 ms hop to the summary page is dropped unless keep_pending_after
    (tests of that hop let it fire)."""
    ctl.save_current_selections()
    ctl.trigger_deployment_pipeline()
    run_loop_until(tk_root, lambda: not ctl.deployment_active, timeout=timeout)
    if not keep_pending_after:
        _cancel_pending_after(tk_root, ctl)


def _cancel_pending_after(root, ctl):
    """Drop timers the controller still has queued (the 500 ms hop to the
    summary page), so none fires after the controller is destroyed."""
    names = set(getattr(ctl, "_tclCommands", None) or ())
    for ident in root.tk.splitlist(root.tk.call("after", "info")):
        script = str(root.tk.call("after", "info", ident)[0])
        if any(name in script for name in names):
            root.after_cancel(ident)


def read_env(deploy_dir):
    with open(os.path.join(str(deploy_dir), ".env"), encoding="utf-8") as f:
        return f.read()


def env_lines(deploy_dir):
    return read_env(deploy_dir).splitlines()


def completed_steps(ctl):
    return [k for k in ctl.deploy_frame.step_indicators if "Completed" in ctl.step_text(k)]


# ---------------------------------------------------------------------------
# Items 1-5: credentials end up in .env correctly
# ---------------------------------------------------------------------------

def test_item1_credential_with_space_and_hash_is_quoted(tk_root, make_controller, isolated_deploy):
    ctl = make_controller({"HTTP_PASSWORD": Entry("ab #cd")})
    deploy(tk_root, ctl)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert 'HTTP_PASSWORD="ab #cd"' in env_lines(isolated_deploy)


def test_item2_credential_with_double_quotes_is_escaped(tk_root, make_controller, isolated_deploy):
    ctl = make_controller({"HTTP_PASSWORD": Entry('"quoted"')})
    deploy(tk_root, ctl)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert 'HTTP_PASSWORD="\\"quoted\\""' in env_lines(isolated_deploy)


def test_item3_dockerdir_and_userdir_are_the_deploy_dir(tk_root, make_controller, isolated_deploy):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    deploy(tk_root, ctl)
    lines = env_lines(isolated_deploy)
    assert f"DOCKERDIR={isolated_deploy}" in lines
    assert f"USERDIR={isolated_deploy}" in lines


@pytest.mark.skipif(sys.platform != "win32", reason="icacls is Windows-only")
def test_item4_env_acl_is_current_user_and_administrators_only(tk_root, make_controller, isolated_deploy):
    import getpass
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    deploy(tk_root, ctl)
    env_path = os.path.join(str(isolated_deploy), ".env")
    out = subprocess.run(["icacls", env_path], capture_output=True, text=True, check=True).stdout
    # "<path> DOMAIN\\name:(F)" first, then one indented "DOMAIN\\name:(F)" per ACE.
    body = out.replace(env_path, "", 1)
    principals = {m.group(1).lower() for m in re.finditer(r"^\s*(\S+?):\(", body, re.M)}
    me = getpass.getuser().lower()
    assert principals, out
    assert all(p.endswith("\\" + me) or p == me or p.endswith("\\administrators") for p in principals), out
    assert any(p.endswith("\\administrators") for p in principals), out
    assert any(p.endswith("\\" + me) or p == me for p in principals), out
    assert "(I)" not in out, f"inherited ACEs present: {out}"


def test_item5_deploy_keeps_hand_set_keys_and_form_values_win(tk_root, make_controller, isolated_deploy):
    (isolated_deploy / ".env").write_text("STALE_SETTING=old\nHTTP_PASSWORD=old\n", encoding="utf-8")
    ctl = make_controller({"HTTP_PASSWORD": Entry("fresh")})
    deploy(tk_root, ctl)
    text = read_env(isolated_deploy)
    # Keys the form does not set (hand-set settings such as WATCHTOWER_MONITOR_ONLY) survive.
    assert "STALE_SETTING=old" in text.splitlines()
    assert "HTTP_PASSWORD=fresh" in text.splitlines() and "HTTP_PASSWORD=old" not in text


def test_item5_newline_value_fails_deploy_and_leaves_env_untouched(
        tk_root, make_controller, isolated_deploy, guarded_tk):
    original = "KEEP=1\n"
    (isolated_deploy / ".env").write_text(original, encoding="utf-8")
    ctl = make_controller({"HTTP_PASSWORD": Entry("line1\nline2")})
    deploy(tk_root, ctl)
    assert read_env(isolated_deploy) == original
    assert "Failed" in ctl.step_text("Dirs") and ctl.step_color("Dirs") == "red"
    assert any("[ERROR] Setup failed" in line and "newline" in line for line in ctl.logs), ctl.logs
    assert ctl.phases_run == ["run_system_preflight"]  # nothing after the .env write ran
    assert not ctl.deployment_active
    assert len(ctl.open_dialogs()) == 1  # the "Deployment Failed" dialog
    guarded_tk.assert_clean()


# ---------------------------------------------------------------------------
# Item 6, 8, 9: Full Reset
# ---------------------------------------------------------------------------

def make_deployment(root, stacks=("foo",)):
    for name in stacks:
        stack = root / "stacks" / name
        stack.mkdir(parents=True)
        (stack / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (root / "appdata").mkdir()
    (root / "appdata" / "keep.txt").write_text("data", encoding="utf-8")
    (root / ".env").write_text("A=1\n", encoding="utf-8")
    (root / ".metadata.json").write_text('{"managed_by": "dockersetup"}', encoding="utf-8")
    return root


def full_reset(tk_root, ctl, guard, d_dir, timeout=10.0):
    ctl.run_full_reset(str(d_dir))
    run_loop_until(
        tk_root, lambda: any(k in ("showinfo", "showerror") for k, _, _ in guard.messages[1:]),
        timeout=timeout)


def test_item6_full_reset_healthy_wipes_and_backs_up(
        tk_root, make_controller, guarded_tk, fake_docker, isolated_deploy):
    d = make_deployment(isolated_deploy, stacks=("foo", "bar"))
    ctl = make_controller()
    full_reset(tk_root, ctl, guarded_tk, d)

    kinds = [(k, t) for k, t, _ in guarded_tk.messages]
    assert kinds == [("askyesno", "Permanent Wipe Warning"), ("showinfo", "Reset Complete")]
    assert not (d / "stacks").exists() and not (d / "appdata").exists()
    assert not (d / ".env").exists() and not (d / ".metadata.json").exists()
    assert (d / ".env.bak").read_text(encoding="utf-8") == "A=1\n"
    assert (d / ".metadata.json.bak").exists()
    assert sorted(c.stack for c in fake_docker.commands("compose", "down")) == ["bar", "foo"]
    assert ctl.open_dialogs() == []  # progress dialog closed
    assert ctl.nav == ["show_welcome_frame"]
    guarded_tk.assert_clean()


def test_item8_full_reset_failed_compose_down_shows_reset_incomplete_naming_stack(
        tk_root, make_controller, guarded_tk, fake_docker, isolated_deploy):
    d = make_deployment(isolated_deploy, stacks=("foo", "bar"))
    fake_docker.compose_down_fails("foo")
    ctl = make_controller()
    full_reset(tk_root, ctl, guarded_tk, d)

    kind, title, message = guarded_tk.messages[-1]
    assert (kind, title) == ("showerror", "Reset Incomplete")
    assert "foo" in message and "bar" not in message
    assert not any(t == "Reset Complete" for _, t, _ in guarded_tk.messages)
    assert any("[ERROR] Reset incomplete" in line for line in ctl.logs), ctl.logs
    assert ctl.open_dialogs() == []
    assert ctl.nav == []  # no jump to the welcome page after a failed reset
    guarded_tk.assert_clean()


def test_item9_full_reset_failed_compose_down_keeps_everything(
        tk_root, make_controller, guarded_tk, fake_docker, isolated_deploy):
    d = make_deployment(isolated_deploy, stacks=("foo",))
    fake_docker.compose_down_fails("foo")
    ctl = make_controller()
    full_reset(tk_root, ctl, guarded_tk, d)

    assert (d / "stacks" / "foo" / "docker-compose.yml").exists()
    assert (d / "appdata" / "keep.txt").read_text(encoding="utf-8") == "data"
    assert (d / ".env").read_text(encoding="utf-8") == "A=1\n"
    assert (d / ".metadata.json").exists()
    assert not (d / ".env.bak").exists() and not (d / ".metadata.json.bak").exists()
    guarded_tk.assert_clean()


# ---------------------------------------------------------------------------
# Item 7: Docker daemon down
# ---------------------------------------------------------------------------

def test_item7_deploy_with_daemon_down_marks_steps_failed_without_off_thread_tk(
        tk_root, make_controller, guarded_tk, fake_docker, isolated_deploy):
    # The click-time `docker info` probe still passes once; the worker's own
    # preflight (real code, fake docker) is what finds the daemon offline.
    fake_docker.daemon_down(info_ok_first=1)
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, real_preflight=True)
    deploy(tk_root, ctl)

    assert "Failed" in ctl.step_text("Preflight") and ctl.step_color("Preflight") == "red"
    for key in ("Dirs", "Network", "Compose", "Containers", "Stitch"):
        assert "Failed" not in ctl.step_text(key), key
        assert "Ready" in ctl.step_text(key), key
    assert any("[ERROR] Setup failed" in line and "daemon is offline" in line for line in ctl.logs), ctl.logs
    assert ctl.phases_run == []
    assert not ctl.deployment_active
    assert ctl.deploy_frame.btn_start_deploy.cget("state") == "normal"
    assert ctl.deploy_frame.btn_start_deploy.cget("text") == "Deploy Stack Now"
    assert len(ctl.open_dialogs()) == 1  # "Deployment Failed"
    assert not fake_docker.commands("compose", "up")
    assert not (isolated_deploy / ".env").exists()
    guarded_tk.assert_clean()


def test_item7_click_time_probe_refuses_when_daemon_already_down(
        tk_root, make_controller, guarded_tk, fake_docker):
    fake_docker.daemon_down()
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    ctl.save_current_selections()
    ctl.trigger_deployment_pipeline()
    assert [(k, t) for k, t, _ in guarded_tk.messages] == [("showerror", "Docker Daemon Offline")]
    assert not ctl.deployment_active and ctl.phases_run == []


# ---------------------------------------------------------------------------
# Harness self-checks: the guard and the fake docker really catch what they claim
# ---------------------------------------------------------------------------

def _in_thread(root, fn):
    """Run fn on a background thread while the main thread pumps Tk (off-thread
    Tk calls would otherwise stall for a second waiting for a mainloop)."""
    errors = []

    def run():
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - reported to the test
            errors.append(e)
    t = threading.Thread(target=run)
    t.start()
    run_loop_until(root, lambda: not t.is_alive(), timeout=5, settle=0.02)
    return errors


def test_guard_flags_widget_configure_and_cget_off_thread(tk_root, make_controller, guarded_tk):
    ctl = make_controller()
    label = ctl.deploy_frame.step_indicators["Preflight"]
    _in_thread(tk_root, lambda: label.cget("text"))
    _in_thread(tk_root, lambda: label.configure(text="x"))
    flagged = " ".join(v.what for v in guarded_tk.violations)
    assert "cget" in flagged and "configure" in flagged
    guarded_tk.violations.clear()


def test_guard_flags_messagebox_and_variable_access_off_thread_but_allows_after(
        tk_root, make_controller, guarded_tk):
    from tkinter import messagebox
    ctl = make_controller()
    hits = []
    _in_thread(tk_root, lambda: ctl.after(0, lambda: hits.append("ok")))  # allowed: the sanctioned hop
    assert guarded_tk.violations == []
    _in_thread(tk_root, lambda: messagebox.showinfo("t", "m"))
    _in_thread(tk_root, lambda: ctl.verbose_logging_var.get())
    flagged = " ".join(v.what for v in guarded_tk.violations)
    assert "messagebox.showinfo" in flagged and "globalgetvar" in flagged
    guarded_tk.violations.clear()


def test_fake_docker_refuses_real_processes_and_records_docker_calls(fake_docker):
    with pytest.raises(Exception, match="refused"):
        subprocess.run(["notepad.exe"])
    fake_docker.unexpected.clear()
    assert subprocess.run(["docker", "info"], capture_output=True).returncode == 0
    fake_docker.daemon_down()
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.run(["docker", "info"], check=True)
    assert [c.argv[1] for c in fake_docker.calls] == ["info", "info"]


def test_real_docker_is_blocked_for_every_test():
    import shutil
    shim = shutil.which("docker")
    assert shim and "docker-shim" in shim.replace("\\", "/"), shim
    assert os.environ["DOCKER_HOST"] == "tcp://127.0.0.1:1"
    proc = subprocess.run([shim, "info"], capture_output=True, text=True)
    assert proc.returncode == 97 and "real docker blocked" in proc.stderr

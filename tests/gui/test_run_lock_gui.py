"""The GUI deploy takes <deploy>/.dockersetup.lock like a command-line run (build-order step 13):
a live lock refuses the second run with a message, and the worker frees its own lock when it ends.
"""
import json
import os

from src.utils import state
from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import completed_steps


def test_a_deploy_over_a_live_lock_is_refused_with_a_message(tk_root, make_controller, isolated_deploy, guarded_tk):
    live = os.getppid()  # a live process that is not this one (the fake docker blocks spawning one)
    lock = isolated_deploy / ".dockersetup.lock"
    lock.write_text(json.dumps({"pid": live, "started": "2026-12-09T10:00:00"}), encoding="utf-8")
    state.set_metadata({"selected_services": ["sonarr"]})
    ctl = make_controller({}, real_navigation=True)
    ctl.trigger_deployment_pipeline()
    assert not ctl.deployment_active and ctl.phases_run == []
    errors = [m for m in guarded_tk.messages if m[0] == "showerror"]
    assert len(errors) == 1 and str(live) in errors[0][2]
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == live  # the other run keeps it


def test_a_deploy_holds_the_lock_while_it_runs_and_frees_it_after(tk_root, make_controller, isolated_deploy):
    state.set_metadata({"selected_services": ["sonarr"]})
    ctl = make_controller({}, real_navigation=True)
    lock = isolated_deploy / ".dockersetup.lock"
    ctl.trigger_deployment_pipeline()
    assert ctl.deployment_active
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == os.getpid()
    run_loop_until(tk_root, lambda: not ctl.deployment_active, timeout=10.0)
    assert len(completed_steps(ctl)) == 6, ctl.logs
    assert not lock.exists()


def test_a_failure_before_the_worker_starts_does_not_leave_the_lock_behind(
        tk_root, make_controller, isolated_deploy, monkeypatch):
    import pytest
    from src.utils.run_lock import acquire_run_lock, release_run_lock

    def boom(_value):
        raise RuntimeError("seed opt-in broke")

    monkeypatch.setattr("src.apps.stitch_helpers.set_seed_opt_in", boom)
    state.set_metadata({"selected_services": ["sonarr"]})
    ctl = make_controller({}, real_navigation=True)
    with pytest.raises(RuntimeError, match="seed opt-in broke"):
        ctl.trigger_deployment_pipeline()
    assert not ctl.deployment_active
    assert not (isolated_deploy / ".dockersetup.lock").exists()
    acquire_run_lock(str(isolated_deploy))  # the next deploy is not locked out
    release_run_lock(str(isolated_deploy))

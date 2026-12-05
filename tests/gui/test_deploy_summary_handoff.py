"""The hop from a finished deploy to the Summary page (DockerSetupGUI's
deployment_worker -> 500 ms timer -> show_post_deploy_summary).

The real worker, the real page-switching methods and the real 500 ms timer run
on a ScenarioController with real_navigation=True (tests/gui/helpers.py): the
deploy page is on screen, the summary and logs pages are stub frames. Nothing
is shown on the desktop and no Docker is touched.
"""

import time

from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import Entry, deploy


# The worker queues the hop 500 ms after the last step; anything past this has fired.
TIMER_PLUS_MARGIN = 1.0


def wait_for_summary_timer(tk_root):
    """Run Tk past the point where the 500 ms summary timer would have fired."""
    until = time.monotonic() + TIMER_PLUS_MARGIN
    run_loop_until(tk_root, lambda: time.monotonic() >= until, timeout=10.0, settle=0.0)


def summary_shown(ctl):
    return (ctl.page_shown(ctl.summary_view_frame) and not ctl.page_shown(ctl.deploy_frame)
            and ctl.current_page == 5 and "load_tabs_data" in ctl.nav)


def deploy_page_still_shown(ctl):
    return (ctl.page_shown(ctl.deploy_frame) and not ctl.page_shown(ctl.summary_view_frame)
            and "load_tabs_data" not in ctl.nav)


def test_successful_deploy_opens_the_summary_page(tk_root, make_controller, guarded_tk):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, real_navigation=True)
    deploy(tk_root, ctl, keep_pending_after=True)
    assert deploy_page_still_shown(ctl)  # the hop is a timer, not part of the worker
    run_loop_until(tk_root, lambda: ctl.current_page == 5, timeout=5.0)
    # from_next=True is what raises max_completed_step: without it the summary
    # method sets current_page and returns with the deploy page still on screen.
    assert ctl.max_completed_step == 5
    assert summary_shown(ctl)
    guarded_tk.assert_clean()


def test_user_who_switched_to_view_logs_is_not_pulled_to_the_summary(tk_root, make_controller, guarded_tk):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, real_navigation=True)
    deploy(tk_root, ctl, keep_pending_after=True)
    ctl.show_logs_frame()  # the user clicks "View Logs" before the timer fires
    wait_for_summary_timer(tk_root)
    assert ctl.page_shown(ctl.logs_view_frame)
    assert ctl.current_page == 4
    assert not ctl.page_shown(ctl.summary_view_frame) and "load_tabs_data" not in ctl.nav
    # ... but the deploy did finish, so the summary stays reachable from the sidebar
    assert ctl.max_completed_step == 5
    assert ctl.btn_summary.cget("state") == "normal"
    ctl.btn_summary.invoke()
    assert summary_shown(ctl) and not ctl.page_shown(ctl.logs_view_frame)
    assert ctl.max_completed_step == 5
    guarded_tk.assert_clean()


def test_user_who_went_back_after_the_deploy_keeps_their_reset_progress(tk_root, make_controller, guarded_tk):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, real_navigation=True)
    deploy(tk_root, ctl, keep_pending_after=True)
    # Before the timer fires the user goes Back to the credentials page and confirms the
    # "Confirm Progress Reset" prompt (the guard's messagebox stub answers yes).
    assert ctl.confirm_page_change(3)
    ctl.current_page = 3
    ctl.hide_all_frames()  # another page is on screen instead of the Deploy page
    assert ctl.max_completed_step == 3
    wait_for_summary_timer(tk_root)
    assert [m[0] for m in guarded_tk.messages] == ["askyesno"]
    # the timer must not undo the reset: progress stays at 3 and the summary stays locked
    assert ctl.max_completed_step == 3
    assert ctl.btn_summary.cget("state") == "disabled"
    assert not ctl.page_shown(ctl.summary_view_frame) and "load_tabs_data" not in ctl.nav
    guarded_tk.assert_clean()


def test_cancel_during_stitch_does_not_open_the_summary(tk_root, make_controller, guarded_tk, monkeypatch):
    import src.gui as gui
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, real_navigation=True)

    def stitch_then_cancel(*a, **k):
        # What request_deployment_cancel does to the flag (its button update is UI-thread only).
        ctl.deployment_cancel_requested = True
        return True
    monkeypatch.setattr(gui, "auto_stitch_services", stitch_then_cancel)

    deploy(tk_root, ctl, keep_pending_after=True)
    wait_for_summary_timer(tk_root)
    assert [m[1] for m in guarded_tk.messages] == ["Deployment Cancelled"]
    assert deploy_page_still_shown(ctl)
    assert ctl.current_page == 4 and ctl.max_completed_step == 4
    guarded_tk.assert_clean()


def test_failed_deploy_does_not_open_the_summary(tk_root, make_controller, guarded_tk, monkeypatch):
    import src.gui as gui
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, real_navigation=True)

    def boom(*a, **k):
        raise RuntimeError("network exploded")
    monkeypatch.setattr(gui, "setup_networks", boom)

    deploy(tk_root, ctl, keep_pending_after=True)
    wait_for_summary_timer(tk_root)
    assert deploy_page_still_shown(ctl)
    assert ctl.current_page == 4 and ctl.max_completed_step == 4
    guarded_tk.assert_clean()

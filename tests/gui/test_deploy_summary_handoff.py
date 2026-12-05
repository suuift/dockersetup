"""The hop from a finished deploy to the Summary page (DockerSetupGUI's
deployment_worker -> 500 ms timer -> show_post_deploy_summary).

The real worker, the real page-switching methods and the real 500 ms timer run
on a ScenarioController with real_navigation=True (tests/gui/helpers.py): the
deploy page is on screen, the summary and logs pages are stub frames. Nothing
is shown on the desktop and no Docker is touched.
"""

from tests.gui.main_thread_guard import run_loop_until
from tests.gui.test_manual_checklist import Entry, deploy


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

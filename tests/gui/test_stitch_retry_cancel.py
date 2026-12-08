"""GUI: the stitching retry wait can be cancelled and is announced in the log.

The real deployment worker runs on a worker thread (main-thread guard on); the
real auto_stitch_services runs with a fake plugin that fails on the first pass,
and the injected sleep stands in for the user pressing Cancel during the wait.
"""

import src.gui as gui
from src.apps import stitch_helpers
from src.modules import auto_configure
from src.utils.logger import is_verbose_log_line
from tests.gui.test_manual_checklist import Entry, deploy


class FlakyApp:
    key = name = "sonarr"
    is_configurable = False
    port = "0"

    def __init__(self):
        self.calls = 0

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        self.calls += 1
        if self.calls == 1:
            stitch_helpers.record_failure("sonarr: link to prowlarr failed")
        return []


def _install(monkeypatch, ctl, sleep):
    app = FlakyApp()
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: {app.key: app})
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    real = auto_configure.auto_stitch_services

    def stitch(**kwargs):
        # what DockerSetupGUI passes plus the test's clock: 30 s delay, fake sleep
        return real(retry_delay=30, sleep=sleep, **kwargs)

    monkeypatch.setattr(gui, "auto_stitch_services", stitch)
    return app


def test_deploy_worker_passes_its_cancel_flag_to_stitching(tk_root, make_controller, guarded_tk, monkeypatch):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, selected=("sonarr",))
    seen = []

    def stitch(**kwargs):
        cancel = kwargs["should_cancel"]
        seen.append(cancel())
        ctl.deployment_cancel_requested = True
        seen.append(cancel())
        return True

    monkeypatch.setattr(gui, "auto_stitch_services", stitch)

    deploy(tk_root, ctl)

    assert seen == [False, True]


def test_cancel_during_the_retry_wait_ends_it_and_skips_the_retry(tk_root, make_controller, guarded_tk, monkeypatch):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, selected=("sonarr",))
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        ctl.deployment_cancel_requested = True  # Cancel pressed during the wait

    app = _install(monkeypatch, ctl, sleep)

    deploy(tk_root, ctl)

    assert sleeps == [1]  # not 30 one-second sleeps
    assert app.calls == 1  # the retry was skipped
    assert [m[1] for m in guarded_tk.messages] == ["Deployment Cancelled"]
    guarded_tk.assert_clean()


def test_retry_wait_is_announced_at_normal_verbosity(tk_root, make_controller, guarded_tk, monkeypatch):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, selected=("sonarr",))
    app = _install(monkeypatch, ctl, lambda seconds: None)

    deploy(tk_root, ctl)

    notice = [m for m in list(ctl.log_queue.queue) if "Retrying stitching" in m]
    assert app.calls == 2
    assert len(notice) == 1 and "30 s" in notice[0] and "Cancel" in notice[0]
    assert "[DEBUG]" not in notice[0] and "[TRACE]" not in notice[0] and not is_verbose_log_line(notice[0])
    guarded_tk.assert_clean()

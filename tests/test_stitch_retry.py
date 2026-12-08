"""Second stitching pass in auto_configure.auto_stitch_services.

Apps that recorded failures on the first pass are re-run once after a delay;
failures that succeed on the retry are cleared, persistent ones are reported
once (not once per pass). The delay is injectable so nothing sleeps here.
"""

from types import SimpleNamespace

import pytest

from src.apps import stitch_helpers
from src.modules import auto_configure
from src.utils.state import set_metadata, get_metadata


class FakeApp:
    """Stitching plugin stand-in: each call to run_stitching consumes one
    scripted outcome ("ok", "record" (record_failure) or "raise")."""

    is_configurable = False
    port = "0"

    def __init__(self, key, outcomes):
        self.key = key
        self.name = key
        self.outcomes = list(outcomes)
        self.calls = 0

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        self.calls += 1
        outcome = self.outcomes[min(self.calls, len(self.outcomes)) - 1]
        if outcome == "record":
            stitch_helpers.record_failure(f"{self.key}: link to prowlarr failed")
        elif outcome == "raise":
            raise RuntimeError("boom")
        return [f"{self.key}: configured (call {self.calls})"]


@pytest.fixture
def stitch_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")

    def install(*apps):
        monkeypatch.setattr("src.apps.loader.load_apps", lambda: {a.key: a for a in apps})
        set_metadata({"selected_services": [a.key for a in apps]})

    return SimpleNamespace(install=install)


def _run(**kwargs):
    sleeps = []
    assert auto_configure.auto_stitch_services(retry_delay=kwargs.pop("retry_delay", 7), sleep=sleeps.append, **kwargs) is True
    return sleeps, get_metadata()["auto_config_failures"]


def test_failure_then_success_on_retry_leaves_no_failure(stitch_env):
    flaky = FakeApp("sonarr", ["record", "ok"])
    stitch_env.install(flaky)

    sleeps, failures = _run()

    assert flaky.calls == 2
    assert sleeps == [7]
    assert failures == []


def test_persistent_failure_is_recorded_once_not_duplicated(stitch_env):
    stuck = FakeApp("sonarr", ["record", "record"])
    stitch_env.install(stuck)

    _, failures = _run()

    assert stuck.calls == 2
    assert failures == ["sonarr: link to prowlarr failed"]


def test_exception_on_first_pass_that_recovers_is_cleared(stitch_env):
    flaky = FakeApp("radarr", ["raise", "ok"])
    stitch_env.install(flaky)

    _, failures = _run()

    assert flaky.calls == 2
    assert failures == []


def test_persistent_exception_is_recorded_once(stitch_env):
    stuck = FakeApp("radarr", ["raise", "raise"])
    stitch_env.install(stuck)

    _, failures = _run()

    assert failures == ["radarr: boom"]


def test_only_apps_with_failures_are_retried(stitch_env):
    good = FakeApp("prowlarr", ["ok"])
    bad = FakeApp("sonarr", ["record", "ok"])
    stitch_env.install(good, bad)

    _run()

    assert good.calls == 1
    assert bad.calls == 2


def test_no_failures_means_no_retry_and_no_delay(stitch_env):
    good = FakeApp("sonarr", ["ok"])
    stitch_env.install(good)

    sleeps, failures = _run()

    assert good.calls == 1
    assert sleeps == []
    assert failures == []


def test_retry_runs_at_most_once(stitch_env):
    stuck = FakeApp("sonarr", ["record"])
    stitch_env.install(stuck)

    _run()

    assert stuck.calls == 2


def test_expected_manual_step_is_not_retried(stitch_env):
    class Kopia(FakeApp):
        def run_stitching(self, keys, deploy_dir, rest_invoker):
            self.calls += 1
            stitch_helpers.record_failure("kopia: repository initialization needs one manual step - run it")
            return []

    kopia = Kopia("kopia", [])
    stitch_env.install(kopia)

    sleeps, failures = _run()

    assert kopia.calls == 1
    assert sleeps == []
    assert failures == ["kopia: repository initialization needs one manual step - run it"]


def test_retry_results_are_added_to_the_report(stitch_env):
    flaky = FakeApp("sonarr", ["record", "ok"])
    stitch_env.install(flaky)

    _run()

    results = get_metadata()["auto_config_results"]
    assert "sonarr: configured (call 2)" in results


def test_test_mode_default_does_not_sleep(stitch_env, monkeypatch):
    flaky = FakeApp("sonarr", ["record", "ok"])
    stitch_env.install(flaky)
    slept = []
    monkeypatch.setattr(auto_configure.time, "sleep", slept.append)

    assert auto_configure.auto_stitch_services() is True

    assert flaky.calls == 2
    assert slept == []


# --- the 30 s wait: visible at normal verbosity, interruptible by Cancel ----


def _run_cancellable(should_cancel, delay=5):
    sleeps = []
    assert auto_configure.auto_stitch_services(
        retry_delay=delay, sleep=sleeps.append, should_cancel=should_cancel) is True
    return sleeps, get_metadata()["auto_config_failures"]


def test_retry_notice_is_a_plain_info_line_visible_at_normal_verbosity(stitch_env, tmp_path):
    from src.utils.logger import is_verbose_log_line
    stitch_env.install(FakeApp("sonarr", ["record", "ok"]))

    _run()

    lines = [ln for ln in (tmp_path / "_logs" / "setup.log").read_text(encoding="utf-8").splitlines()
             if "Retrying stitching" in ln]
    assert len(lines) == 1
    assert "in 7 s" in lines[0] and "sonarr" in lines[0]
    assert not is_verbose_log_line(lines[0])  # not a ">>" step / DEBUG line the GUI hides


def test_wait_is_sliced_into_seconds_when_cancellable(stitch_env):
    flaky = FakeApp("sonarr", ["record", "ok"])
    stitch_env.install(flaky)

    sleeps, failures = _run_cancellable(lambda: False, delay=3)

    assert sleeps == [1, 1, 1]
    assert flaky.calls == 2 and failures == []


def test_cancel_during_the_wait_skips_the_retry(stitch_env):
    stuck = FakeApp("sonarr", ["record", "ok"])
    stitch_env.install(stuck)
    polls = []

    def should_cancel():
        polls.append(1)
        return len(polls) > 2  # pressed during the third second

    sleeps, failures = _run_cancellable(should_cancel, delay=30)

    assert sleeps == [1, 1]  # interrupted long before 30 s
    assert stuck.calls == 1  # no retry
    assert failures == ["sonarr: link to prowlarr failed"]  # first-pass failure is still reported once


def test_cancel_between_retried_apps_stops_the_remaining_retries(stitch_env):
    a = FakeApp("sonarr", ["record", "ok"])
    b = FakeApp("radarr", ["record", "ok"])
    stitch_env.install(a, b)

    _, failures = _run_cancellable(lambda: a.calls >= 2, delay=0)

    assert a.calls == 2 and b.calls == 1
    assert failures == ["radarr: link to prowlarr failed"]


def test_cancel_flag_is_ignored_when_nothing_needs_a_retry(stitch_env):
    good = FakeApp("sonarr", ["ok"])
    stitch_env.install(good)

    sleeps, failures = _run_cancellable(lambda: True)

    assert sleeps == [] and good.calls == 1 and failures == []


# --- success lines are not repeated by the second pass ----------------------


class SameLinesApp(FakeApp):
    """Reports the same success lines on every call (as a re-run of an
    idempotent plugin does for the parts that were already done)."""

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        super().run_stitching(keys, deploy_dir, rest_invoker)
        return [f"Configured {self.key} with external authentication", f"Linked {self.key} to prowlarr"]


def test_success_lines_are_not_duplicated_by_the_retry(stitch_env):
    stitch_env.install(SameLinesApp("sonarr", ["record", "ok"]))

    _run()

    results = get_metadata()["auto_config_results"]
    assert results == ["Configured sonarr with external authentication", "Linked sonarr to prowlarr"]


def test_new_success_lines_from_the_retry_are_still_added_once(stitch_env):
    class Partial(FakeApp):
        def run_stitching(self, keys, deploy_dir, rest_invoker):
            super().run_stitching(keys, deploy_dir, rest_invoker)
            if self.calls == 1:
                return ["Configured sonarr with external authentication"]
            return ["Configured sonarr with external authentication", "Linked sonarr to prowlarr"]

    stitch_env.install(Partial("sonarr", ["record", "ok"]))

    _run()

    assert get_metadata()["auto_config_results"] == [
        "Configured sonarr with external authentication", "Linked sonarr to prowlarr"]

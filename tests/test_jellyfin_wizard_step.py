"""Jellyfin wizard step of auto_stitch_services: waits for a real ready
response, honours the wait result, retries, and joins the second pass."""

import pytest
import requests

from src.modules import auto_configure
from src.utils.state import set_metadata, get_metadata


class _Resp:
    def __init__(self, status=200, payload=None, bad_json=False):
        self.status_code = status
        self._payload = payload
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


def test_ready_requires_200_with_json_server_info(monkeypatch):
    answers = iter([_Resp(503, {}), _Resp(200, bad_json=True), _Resp(200, {"Version": "10.11"})])
    monkeypatch.setattr(requests, "get", lambda url, **kw: next(answers))
    sleeps = []

    assert auto_configure.wait_for_jellyfin_ready(8096, 120, sleep=sleeps.append) is True
    assert sleeps == [5, 5]


class _FakeTime:
    """Wall clock that only moves when the code sleeps or a request 'takes time'."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_never_ready_returns_false_without_real_sleeping(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, **kw: _Resp(200, bad_json=True))
    t = _FakeTime()

    assert auto_configure.wait_for_jellyfin_ready(8096, 20, sleep=t.sleep, clock=t.clock) is False
    assert t.now == 20 and t.sleeps == [5, 5, 5, 5]


def test_wait_is_bounded_by_the_total_including_request_time(monkeypatch):
    t = _FakeTime()
    timeouts = []

    def slow_get(url, timeout=None, **kw):
        timeouts.append(timeout)
        t.now += timeout  # the request hangs until its timeout
        raise requests.ConnectionError("timed out")

    monkeypatch.setattr(requests, "get", slow_get)

    assert auto_configure.wait_for_jellyfin_ready(8096, 120, sleep=t.sleep, clock=t.clock) is False
    assert t.now <= 120
    assert max(timeouts) <= 5


def test_wait_stops_when_cancel_is_pressed(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, **kw: _Resp(503, {}))
    t = _FakeTime()

    assert auto_configure.wait_for_jellyfin_ready(8096, 120, sleep=t.sleep, clock=t.clock,
                                                  should_cancel=lambda: t.now >= 2) is False
    assert t.now < 5  # ended within a one-second slice of the press, not after the 120 s


@pytest.fixture
def wizard_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    monkeypatch.setenv("JELLYFIN_KEY", "x")
    monkeypatch.delenv("JELLYFIN_KEY")  # restored to "absent" at teardown, whatever the code sets
    ran = []

    class Plugin:
        is_configurable = False
        port = "0"

        def __init__(self, key):
            self.key = self.name = key

        def run_stitching(self, keys, deploy_dir, rest_invoker):
            ran.append(self.key)
            return []

    monkeypatch.setattr("src.apps.loader.load_apps",
                        lambda: {"seerr": Plugin("seerr"), "jellyfin": Plugin("jellyfin")})
    set_metadata({"selected_services": ["seerr", "jellyfin"]})

    class Env:
        pass

    e = Env()
    e.ran = ran
    e.env_path = str(tmp_path / ".env")
    e.attempts = []
    return e


def _run():
    return auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None)


def test_wizard_is_skipped_and_reported_when_jellyfin_never_gets_ready(wizard_env, monkeypatch):
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: False)
    monkeypatch.setattr(auto_configure, "auto_link_jellyfin",
                        lambda *a: wizard_env.attempts.append(1) or (True, "unexpected"))

    assert _run() is True

    assert wizard_env.attempts == [], "the wizard was run although Jellyfin never became ready"
    failures = get_metadata()["auto_config_failures"]
    assert len(failures) == 1 and failures[0].startswith("Jellyfin:") and "ready" in failures[0]


def test_wizard_is_retried_within_the_step(wizard_env, monkeypatch):
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)
    outcomes = iter([(False, "Jellyfin: setup wizard not complete or auth failed (503)"),
                     (False, "Jellyfin: setup wizard not complete or auth failed (503)"),
                     (True, "Jellyfin: API key created and saved automatically")])

    def fake_link(deploy_dir, env_path):
        wizard_env.attempts.append(1)
        return next(outcomes)

    monkeypatch.setattr(auto_configure, "auto_link_jellyfin", fake_link)

    assert _run() is True

    assert len(wizard_env.attempts) == 3
    meta = get_metadata()
    assert meta["auto_config_failures"] == []
    assert "Jellyfin: API key created and saved automatically" in meta["auto_config_results"]


def test_wizard_failure_is_retried_in_the_second_pass_with_its_dependents(wizard_env, monkeypatch):
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)
    calls = {"n": 0}

    def fake_link(deploy_dir, env_path):
        calls["n"] += 1
        if calls["n"] <= auto_configure.JELLYFIN_WIZARD_ATTEMPTS:  # all of pass one fails
            return False, "Jellyfin: setup wizard not complete or auth failed (503)"
        return True, "Jellyfin: API key created and saved automatically"

    monkeypatch.setattr(auto_configure, "auto_link_jellyfin", fake_link)

    assert _run() is True

    meta = get_metadata()
    assert meta["auto_config_failures"] == []
    assert "Jellyfin: API key created and saved automatically" in meta["auto_config_results"]
    # jellyfin/seerr skip quietly without the key, so they run again after it
    assert wizard_env.ran.count("jellyfin") == 2 and wizard_env.ran.count("seerr") == 2


def test_persistent_wizard_failure_is_reported_once(wizard_env, monkeypatch):
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)
    monkeypatch.setattr(auto_configure, "auto_link_jellyfin",
                        lambda *a: (False, "Jellyfin: setup wizard not complete or auth failed (503)"))

    assert _run() is True

    assert get_metadata()["auto_config_failures"] == ["Jellyfin: setup wizard not complete or auth failed (503)"]


def test_gui_cancel_reaches_the_jellyfin_wait_and_no_wizard_runs(wizard_env, monkeypatch):
    seen = {}

    def fake_wait(port, timeout, sleep=None, should_cancel=None, **kw):
        seen["cancel"] = should_cancel
        return False

    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", fake_wait)
    monkeypatch.setattr(auto_configure, "auto_link_jellyfin",
                        lambda *a: wizard_env.attempts.append(1) or (True, "unexpected"))
    cancel = lambda: True  # noqa: E731

    auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None, should_cancel=cancel)

    assert seen["cancel"] is cancel
    assert wizard_env.attempts == []
    failures = get_metadata()["auto_config_failures"]
    assert len(failures) == 1 and "cancelled" in failures[0]

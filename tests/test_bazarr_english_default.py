"""Bazarr gets an English language profile that is the default for new series
and movies. Bazarr's settings endpoint takes FORM data and replaces the
enabled languages and the whole profile list, so the fake below applies the
same semantics (checked against the Bazarr source) and the tests assert on
the resulting state, not on call counts alone."""

import json

import pytest

from src.apps.bazarr import BazarrApp
from src.apps.stitch_helpers import pop_failures


class FakeBazarr:
    def __init__(self, enabled=(), profiles=(), general=None, fail_on=None, sections=None):
        codes = ["en", "es", "fr", "de"]
        self.languages = {c: (c in enabled) for c in codes}
        self.profiles = list(profiles)
        self.general = dict(general or {})
        self.sections = {"sonarr": {"ip": "127.0.0.1", "port": 8989, "base_url": "/", "ssl": False, "apikey": ""},
                         "radarr": {"ip": "127.0.0.1", "port": 7878, "base_url": "/", "ssl": False, "apikey": ""}}
        for name, values in (sections or {}).items():
            self.sections[name].update(values)
        self.fail_on = fail_on
        self.posts = []

    def __call__(self, url, method="GET", json_payload=None, headers=None,
                 max_retries=3, form_payload=None):
        path = url.split("/api/", 1)[1]
        assert headers == {"X-Api-Key": "bkey"}
        if method == "GET":
            if self.fail_on == "GET":
                raise RuntimeError("HTTP 500")
            if path == "system/languages":
                return [{"code2": c, "name": c, "enabled": e} for c, e in self.languages.items()]
            if path == "system/languages/profiles":
                return json.loads(json.dumps(self.profiles))
            if path == "system/settings":
                return {"general": dict(self.general),
                        "sonarr": dict(self.sections["sonarr"]), "radarr": dict(self.sections["radarr"])}
            raise AssertionError(f"unexpected GET {path}")
        assert path == "system/settings" and json_payload is None, "settings take form data"
        if self.fail_on == "POST":
            raise RuntimeError("HTTP 406")
        form = list(form_payload)
        if self.fail_on == "POST_LINK" and any(
                k.startswith(("settings-sonarr-", "settings-radarr-")) for k, _ in form):
            raise RuntimeError("HTTP 406")
        self.posts.append(form)
        enabled = [v for k, v in form if k == "languages-enabled"]
        if enabled:
            self.languages = {c: (c in enabled) for c in self.languages}
        for k, v in form:
            if k == "languages-profiles":
                self.profiles = json.loads(v)
            elif k.startswith("settings-general-"):
                key = k[len("settings-general-"):]
                self.general[key] = (v == "true") if v in ("true", "false") else int(v)
            elif k.startswith(("settings-sonarr-", "settings-radarr-")):
                _, section, key = k.split("-", 2)  # Bazarr: settings-<section>-<key>
                self.sections[section][key] = (
                    (v == "true") if v in ("true", "false") else int(v) if v.isdigit() else v)
        return {"status": "ok", "content": ""}


def _run(server):
    return BazarrApp().run_stitching({"bazarr": "bkey"}, "/deploy", server)


def _run_linked(server, **extra):
    keys = {"bazarr": "bkey", "sonarr": "skey", "radarr": "rkey"}
    keys.update(extra)
    return BazarrApp().run_stitching(keys, "/deploy", server)


def _run_sonarr(server):
    return BazarrApp().run_stitching({"bazarr": "bkey", "sonarr": "skey"}, "/deploy", server)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("BAZARR_PORT", raising=False)
    pop_failures()


def test_fresh_bazarr_gets_an_english_profile_as_default_for_series_and_movies():
    server = FakeBazarr()
    results = _run(server)

    assert [p["name"] for p in server.profiles] == ["English"]
    profile = server.profiles[0]
    assert profile["profileId"] == 1
    assert [i["language"] for i in profile["items"]] == ["en"]
    assert server.languages["en"] is True
    assert server.general == {
        "serie_default_enabled": True, "serie_default_profile": 1,
        "movie_default_enabled": True, "movie_default_profile": 1,
    }
    assert len(server.posts) == 1
    assert any("Created the English subtitle profile" in r for r in results)
    assert pop_failures() == []


def test_second_run_changes_nothing():
    server = FakeBazarr()
    _run(server)
    state = (dict(server.languages), json.dumps(server.profiles), dict(server.general))

    results = _run(server)

    assert len(server.posts) == 1, "the second run must not post again"
    assert (dict(server.languages), json.dumps(server.profiles), dict(server.general)) == state
    assert results == []


def test_existing_profiles_and_languages_survive():
    spanish = {"profileId": 3, "name": "Spanish", "cutoff": None,
               "items": [{"id": 1, "language": "es", "audio_exclude": "False",
                          "audio_only_include": "False", "hi": "False", "forced": "False"}],
               "mustContain": ["x"], "mustNotContain": [], "originalFormat": None, "tag": None}
    server = FakeBazarr(enabled=("es", "fr"), profiles=[spanish])

    _run(server)

    assert [p["name"] for p in server.profiles] == ["Spanish", "English"]
    assert server.profiles[0] == spanish
    assert server.profiles[1]["profileId"] == 4
    assert {c for c, e in server.languages.items() if e} == {"en", "es", "fr"}
    assert server.general["serie_default_profile"] == 4


def test_a_default_the_user_already_chose_is_kept():
    server = FakeBazarr(general={"serie_default_enabled": True, "serie_default_profile": 7})

    _run(server)

    assert server.general["serie_default_profile"] == 7
    assert server.general["movie_default_profile"] == 1


def test_an_existing_english_profile_is_reused_not_duplicated():
    english = {"profileId": 5, "name": "english", "cutoff": None, "items": [],
               "mustContain": [], "mustNotContain": [], "originalFormat": False, "tag": None}
    server = FakeBazarr(enabled=("en",), profiles=[english])

    _run(server)

    assert [p["profileId"] for p in server.profiles] == [5]
    assert all(k != "languages-profiles" for k, _ in server.posts[0])
    assert server.general["serie_default_profile"] == 5


def test_a_failed_read_or_save_is_recorded_not_raised():
    for stage in ("GET", "POST"):
        server = FakeBazarr(fail_on=stage)
        assert _run(server) == []
        failures = pop_failures()
        assert len(failures) == 1 and failures[0].startswith("Bazarr:"), stage


def test_a_default_the_user_turned_off_is_not_re_enabled():
    """Profile still configured but the switch is off: the user turned it off."""
    server = FakeBazarr(general={"serie_default_enabled": False, "serie_default_profile": 7})

    _run(server)

    assert server.general["serie_default_enabled"] is False
    assert server.general["serie_default_profile"] == 7
    assert server.general["movie_default_enabled"] is True


def test_sonarr_and_radarr_are_linked_through_the_real_settings_keys():
    server = FakeBazarr()

    results = _run_linked(server)

    assert server.general["use_sonarr"] is True and server.general["use_radarr"] is True
    assert server.sections["sonarr"] == {"ip": "sonarr", "port": 8989, "base_url": "/", "ssl": False, "apikey": "skey"}
    assert server.sections["radarr"] == {"ip": "radarr", "port": 7878, "base_url": "/", "ssl": False, "apikey": "rkey"}
    assert "Connected Sonarr to Bazarr" in results and "Connected Radarr to Bazarr" in results
    assert pop_failures() == []


def test_linking_is_checked_before_written():
    server = FakeBazarr()
    _run_linked(server)
    posts = len(server.posts)

    results = _run_linked(server)

    assert len(server.posts) == posts, "a second run must not post again"
    assert results == []

    server.sections["sonarr"]["apikey"] = "old"
    results = _run_linked(server)
    assert server.sections["sonarr"]["apikey"] == "skey"
    assert results == ["Connected Sonarr to Bazarr"]


def test_a_failed_link_is_recorded_and_not_reported_as_connected():
    server = FakeBazarr(fail_on="POST_LINK")

    results = _run_linked(server)

    assert not any(r.startswith("Connected") for r in results)
    failures = pop_failures()
    assert len(failures) == 2 and all(f.startswith("Bazarr:") for f in failures)
    assert any("Sonarr" in f for f in failures) and any("Radarr" in f for f in failures)


def test_rest_helper_sends_form_data(monkeypatch):
    from src.modules import auto_configure

    seen = {}

    class Resp:
        text = ""

        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError

    class Session:
        def request(self, **kw):
            seen.update(kw)
            return Resp()

    monkeypatch.setattr(auto_configure.requests, "Session", Session)
    form = [("languages-enabled", "en"), ("languages-enabled", "es")]

    auto_configure.invoke_robust_rest_method("http://localhost:6767/api/system/settings",
                                             method="POST", form_payload=form)

    assert seen["data"] == form and seen["json"] is None


def test_a_link_with_matching_values_is_still_written_when_the_app_is_switched_off():
    """Section values that match are not enough: Bazarr ignores the section
    while use_<app> is false, so the switch itself must be turned on."""
    server = FakeBazarr(sections={"sonarr": {"ip": "sonarr", "port": 8989, "apikey": "skey"}})
    assert "use_sonarr" not in server.general

    results = _run_sonarr(server)

    assert server.general["use_sonarr"] is True
    assert "Connected Sonarr to Bazarr" in results

    server.general["use_sonarr"] = False  # explicitly off, same section values
    results = _run_sonarr(server)
    assert server.general["use_sonarr"] is True
    assert "Connected Sonarr to Bazarr" in results


def test_a_failed_settings_read_while_linking_is_recorded():
    server = FakeBazarr()
    reads = {"n": 0}

    def flaky(url, method="GET", **kwargs):
        if method == "GET" and url.endswith("/system/settings"):
            reads["n"] += 1
            if reads["n"] > 1:  # the first read is the English-profile step's
                raise RuntimeError("HTTP 500")
        return server(url, method=method, **kwargs)

    results = _run_sonarr(flaky)

    assert not any(r.startswith("Connected") for r in results)
    assert "use_sonarr" not in server.general
    failures = pop_failures()
    assert any("could not read its settings to link Sonarr" in f for f in failures), failures


def test_a_sonarr_the_user_set_up_themselves_is_left_alone(monkeypatch):
    """use_sonarr is on and points at another host: that is the user's own
    setup, so nothing is written for Sonarr (Radarr, unconfigured, still is)
    and it is logged at INFO, not recorded as a failure."""
    own = {"ip": "192.168.1.5", "port": 8990, "base_url": "/sonarr", "ssl": True, "apikey": "mine"}
    server = FakeBazarr(general={"use_sonarr": True}, sections={"sonarr": dict(own)})
    logs = []
    monkeypatch.setattr("src.utils.logger.write_log", lambda msg, level="INFO", **kw: logs.append((level, msg)))

    results = _run_linked(server)

    assert server.sections["sonarr"] == own
    assert server.general["use_sonarr"] is True
    assert not any(k.startswith("settings-sonarr-") or k == "settings-general-use_sonarr"
                   for post in server.posts for k, _ in post)
    assert [r for r in results if r.startswith("Connected")] == ["Connected Radarr to Bazarr"]
    assert server.sections["radarr"]["apikey"] == "rkey"
    assert any(level == "INFO" and "Sonarr" in msg and "192.168.1.5" in msg for level, msg in logs), logs
    assert pop_failures() == []


def test_our_own_container_link_is_still_corrected_and_an_unconfigured_one_is_written():
    # points at our container but with a stale key and port: fixed
    ours = {"ip": "Sonarr", "port": 1234, "apikey": "old"}
    server = FakeBazarr(general={"use_sonarr": True}, sections={"sonarr": ours})
    results = _run_sonarr(server)
    assert server.sections["sonarr"]["apikey"] == "skey" and server.sections["sonarr"]["port"] == 8989
    assert "Connected Sonarr to Bazarr" in results

    # not switched on: Bazarr's stock 127.0.0.1 entry is not a user setup
    server = FakeBazarr(general={"use_sonarr": False}, sections={"sonarr": {"ip": "192.168.1.5", "apikey": "mine"}})
    results = _run_sonarr(server)
    assert server.sections["sonarr"]["ip"] == "sonarr" and server.general["use_sonarr"] is True
    assert "Connected Sonarr to Bazarr" in results

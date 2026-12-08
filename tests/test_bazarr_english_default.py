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
    def __init__(self, enabled=(), profiles=(), general=None, fail_on=None):
        codes = ["en", "es", "fr", "de"]
        self.languages = {c: (c in enabled) for c in codes}
        self.profiles = list(profiles)
        self.general = dict(general or {})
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
                return {"general": dict(self.general)}
            raise AssertionError(f"unexpected GET {path}")
        assert path == "system/settings" and json_payload is None, "settings take form data"
        if self.fail_on == "POST":
            raise RuntimeError("HTTP 406")
        form = list(form_payload)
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
        return {"status": "ok", "content": ""}


def _run(server):
    return BazarrApp().run_stitching({"bazarr": "bkey"}, "/deploy", server)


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

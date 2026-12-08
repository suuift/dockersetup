"""Seerr first sign-in (REVIEW item 8).

Seerr's /settings/* endpoints (including /settings/initialize, which makes the
browser skip the setup wizard) need an ADMIN session or X-Api-Key, so they must
be called after the Jellyfin/Plex sign-in. The Jellyfin admin only exists once
we have completed Jellyfin's startup wizard, so that has to run before Seerr's
stitching. Checked against seerr-team/seerr (server/routes/index.ts, auth.ts,
settings/index.ts, seerr-api.yml) and the Jellyfin 12.4 OpenAPI /Startup/* spec.
"""

import pytest
import requests

from src.apps.seerr import SeerrApp
from src.apps.stitch_helpers import pop_failures
from src.modules import auto_configure
from src.utils.state import set_metadata, get_metadata


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Server Error")

    def json(self):
        return self._payload


@pytest.fixture
def seerr_env(monkeypatch):
    for var in ("PLEX_TOKEN", "JELLYFIN_USERNAME", "JELLYFIN_PASSWORD", "HTTP_USERNAME", "HTTP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    session_calls = []
    state = {"hostname_configured": False}

    def post(self, url, **kw):
        body = dict(kw.get("json") or {})
        session_calls.append(("POST", url, body))
        if url.endswith("/auth/jellyfin"):
            if state["hostname_configured"] and "hostname" in body:
                return FakeResponse(500, {"error": "Jellyfin hostname already configured"})
            return FakeResponse(200, {"id": 1})
        if url.endswith("/settings/jellyfin"):
            return FakeResponse(403, {})  # real Seerr: needs an admin session
        return FakeResponse(200, {})

    def get(self, url, **kw):
        session_calls.append(("GET", url, None))
        return FakeResponse(200, {"apiKey": "seerr-key"})

    monkeypatch.setattr(requests.Session, "post", post)
    monkeypatch.setattr(requests.Session, "get", get)

    invoker_calls = []
    # What Seerr's POST /settings/<server>/library/sync answers with.
    state["libraries"] = [{"id": "lib1", "name": "Movies", "enabled": False},
                          {"id": "lib2", "name": "TV", "enabled": False}]

    def invoker(url, method="GET", json_payload=None, headers=None):
        invoker_calls.append((url, method, json_payload, headers))
        if "/status" in url:
            return {"version": "3.0"}
        if url.endswith("/library/sync") and method == "POST":
            if state["libraries"] is None:
                raise requests.HTTPError("404 Not Found")  # SyncErrorNoLibraries
            return state["libraries"]
        return {"ok": True}

    class Env:
        pass

    e = Env()
    e.session_calls = session_calls
    e.invoker_calls = invoker_calls
    e.invoker = invoker
    e.state = state
    pop_failures()
    return e


def _initialize_calls(env):
    return [c for c in env.invoker_calls if c[0].endswith("/settings/initialize") and c[1] == "POST"]


def test_initialize_is_called_with_the_api_key_after_sign_in(seerr_env, monkeypatch):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    calls = _initialize_calls(seerr_env)
    assert calls, "Seerr /settings/initialize was never called"
    # Unauthenticated, Seerr answers 403 and the setup wizard stays visible.
    assert all(c[3] == {"X-Api-Key": "seerr-key"} for c in calls)


def _index(env, predicate):
    return next(i for i, c in enumerate(env.invoker_calls) if predicate(c))


def test_jellyfin_libraries_are_synced_and_enabled_before_initialize(seerr_env, monkeypatch):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    calls = seerr_env.invoker_calls
    api = "http://localhost:5055/api/v1/settings/"
    sync = _index(seerr_env, lambda c: c[0] == api + "jellyfin/library/sync" and c[1] == "POST")
    puts = [(i, c) for i, c in enumerate(calls) if c[1] == "PUT"]
    init = _index(seerr_env, lambda c: c[0].endswith("/settings/initialize"))
    assert [c[0] for _, c in puts] == [api + "jellyfin/library/lib1", api + "jellyfin/library/lib2"]
    assert all(c[2] == {"enabled": True} and c[3] == {"X-Api-Key": "seerr-key"} for _, c in puts)
    assert sync < puts[0][0] < puts[1][0] < init


def test_already_enabled_libraries_are_left_alone(seerr_env, monkeypatch):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    seerr_env.state["libraries"] = [{"id": "lib1", "name": "Movies", "enabled": True}]
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    assert not [c for c in seerr_env.invoker_calls if c[1] == "PUT"]
    assert _initialize_calls(seerr_env)


@pytest.mark.parametrize("libraries", [None, []])
def test_no_enableable_library_skips_initialize_with_one_action_needed(seerr_env, monkeypatch, libraries):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    seerr_env.state["libraries"] = libraries
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    assert _initialize_calls(seerr_env) == []
    failures = pop_failures()
    assert len(failures) == 1
    from src.modules.verify_deploy import _is_action_needed
    assert _is_action_needed(failures[0]) and "Jellyfin" in failures[0] and "http://localhost:5055" in failures[0]


def _seerr_reports_initialized(monkeypatch, initialized):
    previous = requests.Session.get

    def get(self, url, **kw):
        if url.endswith("/settings/public"):
            return FakeResponse(200, {"initialized": initialized})
        return previous(self, url, **kw)

    monkeypatch.setattr(requests.Session, "get", get)


@pytest.mark.parametrize("libraries", [
    [{"id": "lib1", "name": "Movies", "enabled": False}],  # user disabled it on purpose
    None,  # sync answers 404 (no libraries): not a first-run problem here
])
def test_initialized_seerr_never_has_its_libraries_touched(seerr_env, monkeypatch, libraries):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    seerr_env.state["libraries"] = libraries
    _seerr_reports_initialized(monkeypatch, True)
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    results = SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    urls = [c[0] for c in seerr_env.invoker_calls]
    assert not [u for u in urls if "/library" in u or u.endswith("/settings/initialize")]
    assert not [c for c in seerr_env.invoker_calls if c[1] == "PUT"]
    assert pop_failures() == []  # no misleading "finish the setup wizard" entry
    assert "Linked Seerr to Jellyfin media server" in results


def test_uninitialized_seerr_still_gets_libraries_enabled(seerr_env, monkeypatch):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    _seerr_reports_initialized(monkeypatch, False)
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    assert len([c for c in seerr_env.invoker_calls if c[1] == "PUT"]) == 2
    assert _initialize_calls(seerr_env)


def test_plex_token_signs_in_syncs_libraries_and_initializes(seerr_env, monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", " ptok ")
    set_metadata({"selected_services": ["plex", "seerr"]})

    results = SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    assert "Linked Seerr to Plex media server" in results
    sign_in = [c for c in seerr_env.session_calls if c[1].endswith("/auth/plex")]
    assert sign_in and sign_in[0][2] == {"authToken": "ptok"}
    api = "http://localhost:5055/api/v1/settings/"
    sync = _index(seerr_env, lambda c: c[0] == api + "plex/library/sync" and c[1] == "POST")
    puts = [c for c in seerr_env.invoker_calls if c[1] == "PUT"]
    assert [c[0] for c in puts] == [api + "plex/library/lib1", api + "plex/library/lib2"]
    init = _index(seerr_env, lambda c: c[0].endswith("/settings/initialize"))
    assert sync < init
    assert pop_failures() == []


def test_plex_without_enableable_library_does_not_initialize(seerr_env, monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", "ptok")
    seerr_env.state["libraries"] = []
    set_metadata({"selected_services": ["plex", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    assert _initialize_calls(seerr_env) == []
    failures = pop_failures()
    assert len(failures) == 1 and "Plex" in failures[0]


def test_rerun_with_jellyfin_already_configured_still_signs_in(seerr_env, monkeypatch):
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    seerr_env.state["hostname_configured"] = True
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    results = SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    assert "Linked Seerr to Jellyfin media server" in results
    logins = [c for c in seerr_env.session_calls if c[1].endswith("/auth/jellyfin")]
    assert len(logins) == 2 and "hostname" in logins[0][2] and "hostname" not in logins[1][2]
    assert pop_failures() == []


def test_no_credentials_gives_one_action_needed_entry_with_exact_steps(seerr_env):
    set_metadata({"selected_services": ["jellyfin", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    failures = pop_failures()
    assert len(failures) == 1
    msg = failures[0]
    from src.modules.verify_deploy import _is_action_needed
    assert _is_action_needed(msg)
    assert "http://localhost:5055" in msg and "Jellyfin" in msg and "jellyfin" in msg and "8096" in msg


def test_plex_without_token_names_plex_steps(seerr_env):
    set_metadata({"selected_services": ["plex", "seerr"]})

    SeerrApp().run_stitching({}, "/deploy", seerr_env.invoker)

    failures = pop_failures()
    assert len(failures) == 1 and "PLEX_TOKEN" in failures[0] and "http://localhost:5055" in failures[0]


# --- ordering inside auto_stitch_services ---

class _SeerrProbe:
    key = "seerr"
    name = "seerr"
    port = "0"
    is_configurable = False

    def __init__(self, order):
        self.order = order

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        import os
        self.order.append(("seerr", os.getenv("JELLYFIN_KEY")))
        return []


class _JellyfinProbe(_SeerrProbe):
    key = "jellyfin"
    name = "jellyfin"

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        import os
        self.order.append(("jellyfin-libraries", os.getenv("JELLYFIN_KEY")))
        return []


def test_jellyfin_wizard_runs_before_seerr_stitching(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    # The code under test writes JELLYFIN_KEY into os.environ itself; setenv then
    # delenv makes monkeypatch remove it again at teardown.
    monkeypatch.setenv("JELLYFIN_KEY", "x")
    monkeypatch.delenv("JELLYFIN_KEY")
    order = []
    monkeypatch.setattr("src.apps.loader.load_apps",
                        lambda: {"seerr": _SeerrProbe(order), "jellyfin": _JellyfinProbe(order)})
    set_metadata({"selected_services": ["seerr", "jellyfin"]})

    def fake_link(deploy_dir, env_path):
        order.append(("jellyfin-wizard", None))
        auto_configure.set_env_var("JELLYFIN_KEY", "jf-key", file_path=env_path)
        return True, "Jellyfin: API key created and saved automatically"

    monkeypatch.setattr(auto_configure, "auto_link_jellyfin", fake_link)
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)

    assert auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None) is True

    names = [o[0] for o in order]
    assert names[0] == "jellyfin-wizard"
    assert set(names[1:]) == {"seerr", "jellyfin-libraries"}
    # Jellyfin's own library step needs the key the wizard just created.
    assert ("jellyfin-libraries", "jf-key") in order
    assert "Jellyfin: API key created and saved automatically" in get_metadata()["auto_config_results"]


def test_seerr_stitches_after_the_media_server_creates_libraries(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    order = []
    monkeypatch.setattr("src.apps.loader.load_apps",
                        lambda: {"seerr": _SeerrProbe(order), "jellyfin": _JellyfinProbe(order)})
    set_metadata({"selected_services": ["seerr", "jellyfin"]})
    monkeypatch.setattr(auto_configure, "wait_for_service", lambda *a, **k: True)

    assert auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None) is True

    assert [o[0] for o in order] == ["jellyfin-libraries", "seerr"]

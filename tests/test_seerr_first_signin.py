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

    def invoker(url, method="GET", json_payload=None, headers=None):
        invoker_calls.append((url, method, json_payload, headers))
        if "/status" in url:
            return {"version": "3.0"}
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
    monkeypatch.delenv("JELLYFIN_KEY", raising=False)
    order = []
    monkeypatch.setattr("src.apps.loader.load_apps",
                        lambda: {"seerr": _SeerrProbe(order), "jellyfin": _JellyfinProbe(order)})
    set_metadata({"selected_services": ["seerr", "jellyfin"]})

    def fake_link(deploy_dir, env_path):
        order.append(("jellyfin-wizard", None))
        auto_configure.set_env_var("JELLYFIN_KEY", "jf-key", file_path=env_path)
        return True, "Jellyfin: API key created and saved automatically"

    monkeypatch.setattr(auto_configure, "auto_link_jellyfin", fake_link)
    monkeypatch.setattr(auto_configure, "wait_for_service", lambda *a, **k: True)

    assert auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None) is True

    names = [o[0] for o in order]
    assert names[0] == "jellyfin-wizard"
    assert set(names[1:]) == {"seerr", "jellyfin-libraries"}
    # Jellyfin's own library step needs the key the wizard just created.
    assert ("jellyfin-libraries", "jf-key") in order
    assert "Jellyfin: API key created and saved automatically" in get_metadata()["auto_config_results"]

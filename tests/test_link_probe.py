"""Build-order step 10 of the apply design: the link probe in the snapshot.

`snapshot(links=True)` looks at the links setup created (metadata `links_created`) inside the
apps: GETs of the app lists and POSTs to the apps' own `/test` endpoints, nothing else. `--plan`
shows broken and missing links. An app that is down or slow never takes the plan down. A fake
REST invoker and a fake port check stand in for the apps; docker is the scripted fake.
"""
import json
import os

import pytest
import requests

from src.modules import auto_configure
from src.modules.current_state import (LINK_BROKEN, LINK_MISSING, LINK_OK, LINK_UNREACHABLE, _read_only,
                                       snapshot)
from src.modules.plan import BROKEN_LINK, MISSING_LINK, format_plan, make_plan
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker, records every call)
from tests.test_plan import _answer, _run, _tree, deploy  # noqa: F401  (deploy: fixture)

CLIENT_LINK = "qBittorrent->sonarr"
PROWLARR_LINK = "Prowlarr->radarr"
KEYS = {"sonarr": "sonarr-key-111111", "radarr": "radarr-key-222222", "prowlarr": "prowlarr-key-3333"}


class FakeApps:
    """The REST boundary of the *arr apps. Records every call; `lists` holds what each list
    endpoint returns, `failing_tests` the /test endpoints that answer with an error."""

    def __init__(self):
        self.calls = []
        self.lists = {
            "/api/v3/downloadclient": [{"id": 1, "name": "qBittorrent", "fields": []}],
            "/api/v1/applications": [{"id": 2, "name": "RADARR", "fields": []}],
        }
        self.failing_tests = set()
        self.list_error = None
        self.test_error = None

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kwargs):
        path = url.split("?")[0].split("localhost:")[1].split("/", 1)[1]
        path = "/" + path
        self.calls.append((method, path, json_payload))
        if path.endswith("/test"):
            if self.test_error:
                raise self.test_error
            if path in self.failing_tests:
                raise RuntimeError(f"HTTP 400 for {url}")
            return {}
        if method != "GET":
            raise AssertionError(f"the probe may only GET and POST /test, got {method} {path}")
        if self.list_error:
            raise self.list_error
        return list(self.lists[path])

    def methods(self):
        return {(m, p.endswith("/test")) for m, p, _ in self.calls}


@pytest.fixture
def linked(deploy, monkeypatch):  # noqa: F811
    """The deploy folder of test_plan with two recorded links, app keys on disk, every port open."""
    meta_path = deploy / ".metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["links_created"] = [CLIENT_LINK, PROWLARR_LINK]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    for app, key in KEYS.items():
        config = deploy / "appdata" / app / "config"
        config.mkdir(parents=True)
        (config / "config.xml").write_text(f"<Config><ApiKey>{key}</ApiKey></Config>", encoding="utf-8")
    monkeypatch.setattr(auto_configure, "test_port", lambda host, port, timeout=2: True)
    return deploy


@pytest.fixture
def apps(monkeypatch):
    fake = FakeApps()
    monkeypatch.setattr(auto_configure, "invoke_robust_rest_method", fake)
    return fake


def _by_link(state):
    return {s.link: s for s in state.links}


def test_without_the_flag_nothing_is_probed(linked, apps):
    state = snapshot(str(linked))
    assert state.links is None and state.links_created == [CLIENT_LINK, PROWLARR_LINK]
    assert apps.calls == []


def test_working_links_are_ok_and_only_reads_were_made(linked, apps):
    state = snapshot(str(linked), links=True)
    found = _by_link(state)
    assert found[CLIENT_LINK].status == LINK_OK and found[PROWLARR_LINK].status == LINK_OK
    # Only GETs, plus POSTs to /test: never a PUT, a DELETE, or a POST anywhere else.
    assert apps.methods() == {("GET", False), ("POST", True)}
    posted = [(p, body) for m, p, body in apps.calls if m == "POST"]
    assert posted == [("/api/v3/downloadclient/test", {"id": 1, "name": "qBittorrent", "fields": []}),
                      ("/api/v1/applications/test", {"id": 2, "name": "RADARR", "fields": []})]


def test_the_probe_cannot_write_even_if_asked(apps):
    call = _read_only(apps)
    for method, url in [("PUT", "http://localhost:8989/api/v3/config/host"),
                        ("DELETE", "http://localhost:8989/api/v3/downloadclient/1"),
                        ("POST", "http://localhost:8989/api/v3/downloadclient"),
                        ("post", "http://localhost:8989/api/v3/downloadclient?apikey=k")]:
        with pytest.raises(RuntimeError, match="only reads"):
            call(url, method=method, json_payload={})
    assert apps.calls == []
    call("http://localhost:8989/api/v3/downloadclient/test?apikey=k", method="POST", json_payload={})
    assert len(apps.calls) == 1


def test_a_failing_test_is_a_broken_link(linked, apps):
    apps.failing_tests.add("/api/v3/downloadclient/test")
    found = _by_link(snapshot(str(linked), links=True))
    assert found[CLIENT_LINK].status == LINK_BROKEN and "its test fails" in found[CLIENT_LINK].detail
    assert found[PROWLARR_LINK].status == LINK_OK
    assert KEYS["sonarr"] not in found[CLIENT_LINK].detail


def test_a_deleted_link_is_missing(linked, apps):
    apps.lists["/api/v3/downloadclient"] = []
    found = _by_link(snapshot(str(linked), links=True))
    assert found[CLIENT_LINK].status == LINK_MISSING
    assert found[PROWLARR_LINK].status == LINK_OK
    assert not any(m == "POST" and p == "/api/v3/downloadclient/test" for m, p, _ in apps.calls)


def test_a_link_we_did_not_create_is_not_looked_at(linked, apps):
    apps.lists["/api/v3/downloadclient"] = [{"id": 9, "name": "My own client", "fields": []}]
    found = _by_link(snapshot(str(linked), links=True))
    assert found[CLIENT_LINK].status == LINK_MISSING  # ours is gone; theirs is never tested
    assert not [c for c in apps.calls if c[0] == "POST" and c[1].startswith("/api/v3/")]


def test_an_app_that_is_down_is_unreachable_and_nothing_is_sent(linked, apps, monkeypatch):
    monkeypatch.setattr(auto_configure, "test_port", lambda host, port, timeout=2: False)
    state = snapshot(str(linked), links=True)
    assert {s.status for s in state.links} == {LINK_UNREACHABLE}
    assert apps.calls == []


@pytest.mark.parametrize("error", [requests.ConnectionError("refused"), requests.Timeout("slow"),
                                   RuntimeError("HTTP 500"), ValueError("not json")])
def test_a_failing_app_never_crashes_the_snapshot_or_the_plan(linked, apps, docker, error):
    apps.list_error = error
    state = snapshot(str(linked), links=True)
    assert {s.status for s in state.links} == {LINK_UNREACHABLE}
    plan = make_plan(_answer(linked), state)
    assert plan.changes == [] and not plan.has_changes
    assert any("Could not check the link qBittorrent->sonarr" in p for p in plan.problems)


def test_a_timeout_of_the_test_call_is_unreachable_not_broken(linked, apps):
    apps.test_error = requests.Timeout("slow")
    assert {s.status for s in snapshot(str(linked), links=True).links} == {LINK_UNREACHABLE}


def test_an_app_without_a_key_on_disk_is_unreachable(linked, apps):
    os.remove(linked / "appdata" / "sonarr" / "config" / "config.xml")
    found = _by_link(snapshot(str(linked), links=True))
    assert found[CLIENT_LINK].status == LINK_UNREACHABLE and "no API key" in found[CLIENT_LINK].detail
    assert found[PROWLARR_LINK].status == LINK_OK


def test_an_error_text_never_carries_the_api_key(linked, apps):
    apps.list_error = RuntimeError(f"500 Server Error for url: http://localhost:8989/x?apikey={KEYS['sonarr']}")
    state = snapshot(str(linked), links=True)
    assert all(KEYS["sonarr"] not in s.detail for s in state.links)
    assert all(KEYS["sonarr"] not in p for p in make_plan(_answer(linked), state).problems)


def test_a_link_to_an_app_that_is_no_longer_selected_is_skipped(linked, apps):
    state = snapshot(str(linked), links=True)
    state.selected_services.remove("radarr")
    from src.modules.current_state import probe_links
    assert [s.link for s in probe_links(state, apps, lambda host, port, timeout=2: True)] == [CLIENT_LINK]


def test_the_port_comes_from_the_deployments_env(linked, apps):
    with open(linked / ".env", "a", encoding="utf-8") as f:
        f.write("SONARR_PORT=18989\n")
    seen = []
    state = snapshot(str(linked))
    from src.modules.current_state import probe_links
    probe_links(state, apps, lambda host, port, timeout=2: seen.append(port) or True)
    assert seen[0] == 18989 and seen[1] == 9696


def test_the_plan_lists_broken_and_missing_links(linked, apps, docker):
    apps.failing_tests.add("/api/v3/downloadclient/test")
    apps.lists["/api/v1/applications"] = []
    plan = make_plan(_answer(linked), snapshot(str(linked), links=True))
    assert sorted((c.kind, c.target) for c in plan.changes) == [(BROKEN_LINK, CLIENT_LINK),
                                                                (MISSING_LINK, PROWLARR_LINK)]
    shown = "\n".join(format_plan(plan))
    assert "Links to look at:" in shown and "qBittorrent->sonarr is set up but its test fails" in shown
    assert "Prowlarr->radarr was removed in the app" in shown and "--relink" in shown
    assert not any(c.destructive for c in plan.changes)


def test_plan_command_shows_them_reads_only_and_changes_nothing(linked, apps, monkeypatch, docker, capsys):
    apps.failing_tests.add("/api/v3/downloadclient/test")
    before = _tree(linked)
    code = _run(monkeypatch, "--plan")
    out = capsys.readouterr().out
    assert "qBittorrent->sonarr is set up but its test fails" in out
    assert code == 0  # reported, but nothing for a run to apply
    assert apps.methods() <= {("GET", False), ("POST", True)} and ("POST", True) in apps.methods()
    assert _tree(linked) == before
    assert [c.argv[1] for c in docker.calls] == ["ps"]


def test_plan_command_with_the_apps_down_still_plans(linked, monkeypatch, docker, capsys):
    def down(*a, **k):
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(auto_configure, "invoke_robust_rest_method", down)
    assert _run(monkeypatch, "--plan") == 0
    assert "Could not check the link" in capsys.readouterr().out


def test_plan_fast_does_not_probe(linked, apps, monkeypatch, docker, capsys):
    assert _run(monkeypatch, "--plan", "--fast") == 0
    assert apps.calls == [] and docker.calls == []
    assert "Nothing to change." in capsys.readouterr().out


def test_a_broken_link_does_not_hide_a_real_change(linked, apps, monkeypatch, docker, capsys):
    apps.failing_tests.add("/api/v3/downloadclient/test")
    text = (linked / "dockersetup.yml").read_text(encoding="utf-8")
    (linked / "dockersetup.yml").write_text(text.replace("- radarr", "- bazarr"), encoding="utf-8")
    assert _run(monkeypatch, "--plan") == 2

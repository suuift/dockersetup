"""Check-before-create must not skip the connectivity test.

On the second stitching pass (or any re-run) the download client / Prowlarr
application already exists, so the create is skipped. The /test call still has
to run, otherwise a persistent failure is cleared by the retry.
"""

import pytest

from src.apps import stitch_helpers
from src.apps.prowlarr import ProwlarrApp
from src.modules import auto_configure
from src.utils.state import get_metadata, set_metadata


class FakeArr:
    """Stand-in for the REST boundary: records POSTs, keeps created objects,
    and fails every /test call while `test_ok` is False."""

    def __init__(self, test_ok=False):
        self.items = []
        self.posts = 0
        self.tests = []
        self.test_ok = test_ok

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        if url.split("?")[0].endswith("/test"):
            self.tests.append(json_payload)
            if not self.test_ok:
                raise RuntimeError("test failed: cannot reach target")
            return {}
        if method == "GET":
            return list(self.items)
        self.posts += 1
        obj = dict(json_payload, id=len(self.items) + 1)
        self.items.append(obj)
        return obj


class DownloadClientApp:
    is_configurable = False
    port = "0"
    key = name = "qbittorrent"

    def __init__(self, server):
        self.server = server

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        results = []
        stitch_helpers.link_download_client_to_pvrs(
            "qBittorrent", "qbit", 8081, [], "QBittorrent", "QBittorrentSettings",
            {"sonarr": "k"}, self.server, results, pvr_apps=["sonarr"])
        return results


class ProwlarrLinkApp:
    """Runs the real Prowlarr plugin; only the seed opt-in is switched off."""
    is_configurable = False
    port = "0"
    key = name = "prowlarr"

    def __init__(self, server):
        self.server = server
        self.inner = ProwlarrApp()

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        return self.inner.run_stitching({"prowlarr": "pk", "sonarr": "sk"}, deploy_dir, self.server)


@pytest.fixture
def stitch_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)

    def install(app, extra_selected=()):
        monkeypatch.setattr("src.apps.loader.load_apps", lambda: {app.key: app})
        set_metadata({"selected_services": [app.key, *extra_selected]})

    return install


def test_persistent_download_client_test_failure_survives_retry(stitch_env):
    server = FakeArr()
    stitch_env(DownloadClientApp(server))

    auto_configure.auto_stitch_services(retry_delay=0)

    assert server.posts == 1  # created once, no duplicate on the retry
    assert len(server.tests) == 2  # tested after create and again on the retry
    failures = get_metadata()["auto_config_failures"]
    assert len(failures) == 1 and "connectivity test failed" in failures[0]


def test_existing_download_client_is_tested_with_the_servers_own_object(stitch_env):
    server = FakeArr(test_ok=True)
    server.items.append({"id": 7, "name": "qBittorrent", "fields": []})
    stitch_env(DownloadClientApp(server))

    auto_configure.auto_stitch_services(retry_delay=0)

    assert server.posts == 0
    assert server.tests == [{"id": 7, "name": "qBittorrent", "fields": []}]
    assert get_metadata()["auto_config_failures"] == []


def test_persistent_prowlarr_application_test_failure_survives_retry(stitch_env):
    server = FakeArr()
    stitch_env(ProwlarrLinkApp(server), extra_selected=("sonarr",))

    auto_configure.auto_stitch_services(retry_delay=0)

    assert server.posts == 1
    failures = get_metadata()["auto_config_failures"]
    assert len(failures) == 1 and failures[0].startswith("Prowlarr -> sonarr: post-link connectivity test failed")


def test_slow_start_recovers_when_the_existing_link_tests_ok_on_retry(stitch_env):
    server = FakeArr()
    app = DownloadClientApp(server)
    stitch_env(app)
    original = app.run_stitching
    calls = []

    def run(keys, deploy_dir, rest_invoker):
        calls.append(1)
        server.test_ok = len(calls) > 1  # target comes up before the retry
        return original(keys, deploy_dir, rest_invoker)

    app.run_stitching = run

    auto_configure.auto_stitch_services(retry_delay=0)

    assert server.posts == 1
    assert get_metadata()["auto_config_failures"] == []

"""Re-runs must not overwrite what the user chose inside the *arr apps.

stitch_arr_auth sets external login and enables renaming once, on first
setup. A later run leaves a user's own login mode and renaming choice alone.
"""

import pytest

from src.apps import stitch_helpers
from src.utils.state import get_metadata, set_metadata


class FakeArrConfig:
    """Stand-in for an *arr app's config/host and config/naming endpoints."""

    def __init__(self, auth="none", renaming=False):
        self.host = {"authenticationMethod": auth, "port": 8989}
        self.naming = {"renameEpisodes": renaming, "other": 1}
        self.puts = []

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        target = self.host if url.endswith("/config/host") else self.naming
        if method == "GET":
            return dict(target)
        self.puts.append((url.rsplit("/", 1)[-1], dict(json_payload)))
        target.clear()
        target.update(json_payload)
        return dict(target)


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    set_metadata({"selected_services": ["sonarr"]})
    return tmp_path


def run(server, results=None):
    stitch_helpers.stitch_arr_auth(
        "Sonarr", "http://sonarr/api/v3", {}, server, [] if results is None else results,
        rename_field="renameEpisodes")


def test_first_setup_sets_external_login_and_renaming(deploy):
    server = FakeArrConfig(auth="none", renaming=False)
    run(server)
    assert server.host["authenticationMethod"] == "external"
    assert server.naming["renameEpisodes"] is True
    assert server.naming["other"] == 1


@pytest.mark.parametrize("mode", ["forms", "basic"])
def test_users_own_login_mode_survives_a_rerun(deploy, mode):
    server = FakeArrConfig(auth=mode, renaming=True)
    run(server)
    assert server.host["authenticationMethod"] == mode
    assert [p for p in server.puts if p[0] == "host"] == []


def test_user_switching_login_mode_after_our_setup_is_kept(deploy):
    server = FakeArrConfig(auth="none")
    run(server)  # first setup: external
    server.host["authenticationMethod"] = "forms"  # the user changes it in the app
    run(server)
    assert server.host["authenticationMethod"] == "forms"


def test_user_turning_renaming_off_after_our_setup_is_kept(deploy):
    server = FakeArrConfig()
    run(server)
    server.naming["renameEpisodes"] = False  # the user turns it off in the app
    run(server)
    assert server.naming["renameEpisodes"] is False


def test_rerun_with_unchanged_settings_writes_nothing(deploy):
    server = FakeArrConfig()
    run(server)
    server.puts.clear()
    run(server)
    assert server.puts == []


def test_a_user_who_disabled_login_again_is_not_reset(deploy):
    server = FakeArrConfig()
    run(server)
    server.host["authenticationMethod"] = "none"
    run(server)
    assert server.host["authenticationMethod"] == "none"


def test_failed_put_is_retried_on_the_next_run(deploy):
    server = FakeArrConfig()
    real = server.__call__

    def flaky(url, method="GET", json_payload=None, headers=None, **kw):
        if method == "PUT":
            raise RuntimeError("down")
        return real(url, method, json_payload, headers)

    run(flaky)
    run(server)
    assert server.host["authenticationMethod"] == "external"
    assert server.naming["renameEpisodes"] is True


def test_records_survive_the_final_metadata_save(deploy):
    server = FakeArrConfig()
    run(server)
    assert get_metadata()["applied_settings"]["Sonarr"]


class SonarrLikeApp:
    is_configurable = False
    port = "0"
    key = name = "sonarr"

    def __init__(self, server):
        self.server = server

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        results = []
        stitch_helpers.stitch_arr_auth("Sonarr", "http://sonarr/api/v3", {}, self.server, results,
                                       rename_field="renameEpisodes")
        return results


def test_full_stitch_run_keeps_the_records_and_the_users_choice(deploy, monkeypatch):
    from src.modules import auto_configure
    server = FakeArrConfig()
    app = SonarrLikeApp(server)
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: {app.key: app})
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)

    auto_configure.auto_stitch_services(retry_delay=0)
    assert get_metadata()["applied_settings"]["Sonarr"]["authenticationMethod"] == "external"
    assert get_metadata()["auto_config_results"]

    server.host["authenticationMethod"] = "forms"
    server.naming["renameEpisodes"] = False
    from src.utils import state
    state.clear_metadata_cache()  # a fresh process reads the saved file
    auto_configure.auto_stitch_services(retry_delay=0)

    assert server.host["authenticationMethod"] == "forms"
    assert server.naming["renameEpisodes"] is False

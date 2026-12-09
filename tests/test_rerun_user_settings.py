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


# ---- Radarr uses renameMovies (Radarr NamingConfigResource: RenameMovies) ----

class RadarrFake(FakeArrConfig):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.naming = {"renameMovies": False, "other": 1}

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        if url.endswith("/config/host") or url.endswith("/config/naming"):
            return super().__call__(url, method, json_payload, headers)
        return [] if method == "GET" else {}


def test_radarr_enables_renameMovies(deploy, monkeypatch):
    from src.apps.radarr import RadarrApp
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)
    server = RadarrFake()
    RadarrApp().run_stitching({"radarr": "k"}, str(deploy), server)
    assert server.naming["renameMovies"] is True
    assert "renameEpisodes" not in server.naming


def test_install_recorded_under_the_wrong_radarr_field_is_handled_once_correctly(deploy, monkeypatch):
    from src.apps.radarr import RadarrApp
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)
    # what the old code recorded: only the wrong field
    set_metadata({"selected_services": ["radarr"],
                  "applied_settings": {"Radarr": {"authenticationMethod": "external", "renameEpisodes": True}}})
    server = RadarrFake()
    RadarrApp().run_stitching({"radarr": "k"}, str(deploy), server)
    assert server.naming["renameMovies"] is True
    server.naming["renameMovies"] = False  # the user turns it off afterwards
    RadarrApp().run_stitching({"radarr": "k"}, str(deploy), server)
    assert server.naming["renameMovies"] is False


# ---- an install that predates the records is recorded, not changed (per app) ----

def _full_run(monkeypatch, *apps):
    from src.modules import auto_configure
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: {a.key: a for a in apps})
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)
    auto_configure.auto_stitch_services(retry_delay=0)


def _jellyfin_stub():
    other = SonarrLikeApp(FakeArrConfig())
    other.key = other.name = "jellyfin"
    other.run_stitching = lambda keys, d, r: []
    return other


OLD_RUN = ["Configured Sonarr with external authentication", "Enabled renaming rules for Sonarr"]


def test_existing_install_records_state_without_changing_it(deploy):
    set_metadata({"selected_services": ["sonarr"], "legacy_apps": ["sonarr"]})
    server = FakeArrConfig(auth="forms", renaming=False)  # the user's choices
    run(server)
    assert server.puts == []
    assert server.host["authenticationMethod"] == "forms"
    assert server.naming["renameEpisodes"] is False
    assert get_metadata()["applied_settings"]["Sonarr"] == {"authenticationMethod": "forms",
                                                            "renameEpisodes": False}
    server.host["authenticationMethod"] = "none"
    run(server)
    assert server.puts == []  # recorded: still never touched


def test_old_install_with_login_still_at_default_is_recorded_not_changed(deploy, monkeypatch):
    set_metadata({"selected_services": ["sonarr"], "auto_config_results": list(OLD_RUN)})
    app = SonarrLikeApp(FakeArrConfig(auth="none", renaming=False))
    _full_run(monkeypatch, app)
    assert app.server.puts == []
    assert app.server.host["authenticationMethod"] == "none"
    assert app.server.naming["renameEpisodes"] is False
    assert get_metadata()["applied_settings"]["Sonarr"]["authenticationMethod"] == "none"


def test_old_app_unreachable_on_the_migration_run_is_still_left_alone_next_time(deploy, monkeypatch):
    set_metadata({"selected_services": ["sonarr"], "auto_config_results": list(OLD_RUN)})
    server = FakeArrConfig(auth="none", renaming=False)
    app = SonarrLikeApp(server)

    def down(url, method="GET", **kw):
        raise ConnectionError("sonarr not up yet")

    app.server = down
    _full_run(monkeypatch, app)  # migration run: nothing recorded for Sonarr
    assert "Sonarr" not in (get_metadata().get("applied_settings") or {})
    assert "Sonarr" not in " ".join(get_metadata()["auto_config_results"])  # the old results are gone

    app.server = server  # Sonarr is back, the user's choices unchanged
    _full_run(monkeypatch, app)
    assert server.puts == []
    assert get_metadata()["applied_settings"]["Sonarr"]["authenticationMethod"] == "none"


def test_app_added_during_the_migration_run_gets_first_setup(deploy, monkeypatch):
    set_metadata({"selected_services": ["sonarr", "jellyfin"],
                  "auto_config_results": ["Connected Jellyfin to something"]})
    sonarr = SonarrLikeApp(FakeArrConfig(auth="none", renaming=False))
    _full_run(monkeypatch, sonarr, _jellyfin_stub())
    assert sonarr.server.host["authenticationMethod"] == "external"
    assert sonarr.server.naming["renameEpisodes"] is True


def test_legacy_apps_are_decided_once_and_forgotten_when_removed(deploy, monkeypatch):
    set_metadata({"selected_services": ["sonarr", "jellyfin"], "auto_config_results": list(OLD_RUN)})
    sonarr = SonarrLikeApp(FakeArrConfig(auth="forms"))
    _full_run(monkeypatch, sonarr, _jellyfin_stub())
    assert get_metadata()["legacy_apps"] == ["sonarr"]
    set_metadata({**get_metadata(), "selected_services": ["jellyfin"]})  # removed
    _full_run(monkeypatch, sonarr, _jellyfin_stub())
    assert get_metadata()["legacy_apps"] == []

    sonarr.server.host["authenticationMethod"] = "none"  # re-added: a fresh Sonarr
    sonarr.server.naming["renameEpisodes"] = False
    sonarr.server.puts.clear()
    set_metadata({**get_metadata(), "selected_services": ["sonarr", "jellyfin"]})
    _full_run(monkeypatch, sonarr, _jellyfin_stub())
    assert sonarr.server.host["authenticationMethod"] == "external"  # first setup, not just recorded
    assert sonarr.server.naming["renameEpisodes"] is True


def _seed_config_xml(deploy, app, age_seconds):
    import os
    import time
    path = deploy / "appdata" / app / "config" / "config.xml"
    path.parent.mkdir(parents=True)
    path.write_text("<Config/>", encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))


def test_app_with_an_earlier_config_is_old_even_if_the_old_report_never_named_it(deploy, monkeypatch):
    """The earlier run timed out waiting for Sonarr, so its report has no line for it,
    but Sonarr's appdata already holds a config from before this run."""
    set_metadata({"selected_services": ["sonarr"], "auto_config_results": ["Something else ran"]})
    _seed_config_xml(deploy, "sonarr", age_seconds=86400)
    app = SonarrLikeApp(FakeArrConfig(auth="none", renaming=False))
    _full_run(monkeypatch, app)
    assert app.server.puts == []
    assert get_metadata()["legacy_apps"] == ["sonarr"]


def test_app_whose_config_appeared_during_this_run_is_new(deploy, monkeypatch):
    """Its container started in this very run, so config.xml is fresh: first setup."""
    set_metadata({"selected_services": ["sonarr"], "auto_config_results": ["Something else ran"]})
    _seed_config_xml(deploy, "sonarr", age_seconds=0)
    app = SonarrLikeApp(FakeArrConfig(auth="none", renaming=False))
    _full_run(monkeypatch, app)
    assert app.server.host["authenticationMethod"] == "external"
    assert get_metadata()["legacy_apps"] == []


def test_install_after_a_failed_first_run_is_still_new(deploy):
    """A first run of this version that failed to set things up recorded no
    legacy apps, so the next run sets the app up."""
    set_metadata({"selected_services": ["sonarr"], "auto_config_results": [], "legacy_apps": []})
    server = FakeArrConfig()
    run(server)
    assert server.host["authenticationMethod"] == "external"
    assert server.naming["renameEpisodes"] is True


def test_full_run_on_a_fresh_install_sets_up_and_has_no_legacy_apps(deploy, monkeypatch):
    app = SonarrLikeApp(FakeArrConfig())
    _full_run(monkeypatch, app)
    assert get_metadata()["legacy_apps"] == []
    assert app.server.host["authenticationMethod"] == "external"


# ---- removing an app forgets its records ----

def test_removed_app_loses_its_records_so_a_readded_one_is_set_up_fresh(deploy, monkeypatch):
    from src.modules import auto_configure
    sonarr = SonarrLikeApp(FakeArrConfig())
    other = SonarrLikeApp(FakeArrConfig())
    other.key = other.name = "jellyfin"
    other.run_stitching = lambda keys, d, r: []
    apps = {"sonarr": sonarr, "jellyfin": other}
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: apps)
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)
    auto_configure.auto_stitch_services(retry_delay=0)
    assert "Sonarr" in get_metadata()["applied_settings"]

    set_metadata({**get_metadata(), "selected_services": ["jellyfin"]})  # sonarr removed
    auto_configure.auto_stitch_services(retry_delay=0)
    assert "Sonarr" not in get_metadata()["applied_settings"]

    sonarr.server.host["authenticationMethod"] = "none"  # fresh app after re-adding
    sonarr.server.naming["renameEpisodes"] = False
    set_metadata({**get_metadata(), "selected_services": ["sonarr", "jellyfin"]})
    auto_configure.auto_stitch_services(retry_delay=0)
    assert sonarr.server.host["authenticationMethod"] == "external"
    assert sonarr.server.naming["renameEpisodes"] is True

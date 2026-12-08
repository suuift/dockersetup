"""Second-pass order: wizard, then Jellyfin, then everything else, Seerr last."""

import os

from src.apps.stitch_helpers import record_failure
from src.modules import auto_configure
from src.utils.state import set_metadata


class _Probe:
    is_configurable = False
    port = "0"

    def __init__(self, key, order, fail=False):
        self.key = self.name = key
        self.order = order
        self.fail = fail

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        self.order.append((self.key, bool(os.getenv("JELLYFIN_KEY"))))
        if self.fail and not os.getenv("JELLYFIN_KEY"):
            record_failure(f"{self.key}: link failed (401 Unauthorized)")
        return []


def test_retry_runs_wizard_then_jellyfin_then_others_with_seerr_last(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    monkeypatch.setenv("JELLYFIN_KEY", "x")
    monkeypatch.delenv("JELLYFIN_KEY")
    order = []
    apps = {"seerr": _Probe("seerr", order, fail=True),
            "sonarr": _Probe("sonarr", order, fail=True),
            "jellyfin": _Probe("jellyfin", order)}
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: apps)
    set_metadata({"selected_services": ["seerr", "sonarr", "jellyfin"]})
    attempts = {"n": 0}

    def link(deploy_dir, env_path):
        attempts["n"] += 1
        if attempts["n"] <= 3:  # all of pass 1
            return False, "Jellyfin: setup wizard not complete or auth failed (503)"
        auto_configure.set_env_var("JELLYFIN_KEY", "k", file_path=env_path)
        return True, "Jellyfin: API key created and saved automatically"

    monkeypatch.setattr(auto_configure, "auto_link_jellyfin", link)
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)

    auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None)

    # Pass 1 ends with seerr (sorted last); pass 2 must end with seerr again,
    # after jellyfin has run with the key.
    pass2 = order[3:]
    assert [name for name, _ in pass2][-1] == "seerr"
    assert ("jellyfin", True) in pass2
    assert pass2.index(("jellyfin", True)) < pass2.index(("seerr", True))


def test_retry_skips_selected_services_without_a_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    monkeypatch.setenv("JELLYFIN_KEY", "x")
    monkeypatch.delenv("JELLYFIN_KEY")
    order = []
    # jellyfin is selected (so its wizard runs and fails) but has no plugin
    # registered, like seerr: the retry pass must not KeyError on them.
    monkeypatch.setattr("src.apps.loader.load_apps", lambda: {"sonarr": _Probe("sonarr", order)})
    set_metadata({"selected_services": ["jellyfin", "seerr", "sonarr"]})
    monkeypatch.setattr(auto_configure, "auto_link_jellyfin",
                        lambda *a: (False, "Jellyfin: setup wizard not complete or auth failed (503)"))
    monkeypatch.setattr(auto_configure, "wait_for_jellyfin_ready", lambda *a, **k: True)

    assert auto_configure.auto_stitch_services(retry_delay=0, sleep=lambda s: None) is True

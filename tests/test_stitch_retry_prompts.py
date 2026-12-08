"""Interactive CLI runs (no DS_HEADLESS): the second stitching pass must not
re-prompt, and the prompted adds (Prowlarr premium indexer, SABnzbd USENET
server) are check-before-create so nothing is added twice."""

import os

import pytest
import questionary

from src.apps import stitch_helpers
from src.apps.prowlarr import ProwlarrApp
from src.apps.sabnzbd import SabnzbdApp
from src.modules import auto_configure
from src.utils import logger
from src.utils.state import get_metadata, set_metadata


class FakeArr:
    """REST boundary: one list per endpoint, every /test call fails while
    `test_ok` is False."""

    def __init__(self, test_ok=False):
        self.lists = {}
        self.posts = []
        self.test_ok = test_ok

    def __call__(self, url, method="GET", json_payload=None, headers=None, **kw):
        endpoint = url.split("?")[0]
        if endpoint.endswith("/test"):
            if not self.test_ok:
                raise RuntimeError("test failed: cannot reach target")
            return {}
        items = self.lists.setdefault(endpoint, [])
        if method == "GET":
            return list(items)
        self.posts.append((endpoint, json_payload.get("name")))
        obj = dict(json_payload, id=len(items) + 1)
        items.append(obj)
        return obj

    def posted(self, name):
        return [p for p in self.posts if p[1] == name]


class Prompts:
    """Scripted answers for every interactive prompt; counts the calls."""

    def __init__(self, monkeypatch, answers):
        self.answers = answers  # prompt kind -> answer
        self.calls = []
        monkeypatch.setattr(logger, "safe_confirm", lambda *a, **k: self._ask("confirm"))
        for kind in ("select", "text", "password"):
            monkeypatch.setattr(questionary, kind, lambda *a, _kind=kind, **k: self._question(_kind))

    def _ask(self, kind):
        self.calls.append(kind)
        return self.answers[kind]

    def _question(self, kind):
        outer = self

        class Q:
            def ask(self):
                return outer._ask(kind)
        return Q()


class Wrapper:
    """Runs a real plugin with fixed keys (no key extraction, no network)."""
    is_configurable = False
    port = "0"

    def __init__(self, inner, keys, server):
        self.inner, self.keys, self.server = inner, keys, server
        self.key = self.name = inner.key

    def run_stitching(self, keys, deploy_dir, rest_invoker):
        return self.inner.run_stitching(self.keys, deploy_dir, self.server)


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("HTTP_PASSWORD", "pw")
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    monkeypatch.setattr(stitch_helpers, "_seed_opt_in_cache", False)

    def install(wrapper, selected):
        monkeypatch.setattr("src.apps.loader.load_apps", lambda: {wrapper.key: wrapper})
        set_metadata({"selected_services": selected})

    return install


def _prowlarr(server, cli_env):
    app = Wrapper(ProwlarrApp(), {"prowlarr": "pk", "sonarr": "sk"}, server)
    cli_env(app, ["prowlarr", "sonarr"])


def _sabnzbd(server, cli_env):
    app = Wrapper(SabnzbdApp(), {"sabnzbd": "ak", "sonarr": "sk"}, server)
    cli_env(app, ["sabnzbd", "sonarr"])


def test_prowlarr_retry_does_not_reprompt_or_readd_the_premium_indexer(cli_env, monkeypatch):
    server = FakeArr()  # the sonarr link test keeps failing, so a retry happens
    prompts = Prompts(monkeypatch, {"confirm": True, "select": "NZBGeek", "password": "key123"})
    _prowlarr(server, cli_env)

    auto_configure.auto_stitch_services(retry_delay=0)

    assert get_metadata()["auto_config_failures"]  # the retry really happened
    assert prompts.calls == ["confirm", "select", "password"]
    assert len(server.posted("NZBGeek")) == 1


def test_prowlarr_premium_indexer_is_not_added_when_it_already_exists(cli_env, monkeypatch):
    server = FakeArr(test_ok=True)
    server.lists["http://localhost:9696/api/v1/indexer"] = [{"id": 1, "name": "NZBGeek"}]
    Prompts(monkeypatch, {"confirm": True, "select": "NZBGeek", "password": "key123"})
    _prowlarr(server, cli_env)

    auto_configure.auto_stitch_services(retry_delay=0)

    assert server.posted("NZBGeek") == []


def test_sabnzbd_retry_does_not_reprompt_or_add_a_second_server_block(cli_env, monkeypatch, tmp_path):
    server = FakeArr()
    prompts = Prompts(monkeypatch, {"confirm": True, "text": "news.example.com", "password": "pw"})
    _sabnzbd(server, cli_env)

    auto_configure.auto_stitch_services(retry_delay=0)

    ini = (tmp_path / "appdata" / "sabnzbd" / "config" / "sabnzbd.ini").read_text(encoding="utf-8")
    assert get_metadata()["auto_config_failures"]  # the retry really happened
    assert ini.count("[[news.example.com]]") == 1
    assert prompts.calls.count("confirm") == 1
    assert prompts.calls.count("password") == 1


def test_sabnzbd_server_block_is_not_added_when_it_already_exists(cli_env, monkeypatch, tmp_path):
    server = FakeArr(test_ok=True)
    ini_path = tmp_path / "appdata" / "sabnzbd" / "config" / "sabnzbd.ini"
    ini_path.parent.mkdir(parents=True)
    existing = "[misc]\n[servers]\n[[news.example.com]]\nname = news.example.com\npassword = old\n"
    ini_path.write_text(existing, encoding="utf-8")
    Prompts(monkeypatch, {"confirm": True, "text": "news.example.com", "password": "new"})
    _sabnzbd(server, cli_env)

    auto_configure.auto_stitch_services(retry_delay=0)

    assert ini_path.read_text(encoding="utf-8") == existing


def test_retry_pass_flag_is_cleared_afterwards(cli_env, monkeypatch):
    server = FakeArr()
    Prompts(monkeypatch, {"confirm": False})
    _prowlarr(server, cli_env)

    auto_configure.auto_stitch_services(retry_delay=0)

    assert stitch_helpers.is_retry_pass() is False

"""The cross-seed config.js setup generates uses only cross-seed v6 option names and shapes
(https://www.cross-seed.org/docs/v6-migration, https://www.cross-seed.org/docs/basics/options):
dataCategory is linkCategory, apiAuth is apiKey, includeEpisodes is gone (includeSingleEpisodes),
clients go in torrentClients as "qbittorrent:http://user:pass@host:port", linkDirs is plural and
action is "save" or "inject". Checked for the file written after start and the one before it.
"""
import json
import re

import pytest

from src.apps.cross_seed import CrossSeedApp

# Option names on the v6 options page, plus "action" (documented in the action section).
V6_OPTIONS = {
    "action", "apiKey", "autoResumeMaxDownload", "blockList", "dataDirs", "delay", "duplicateCategories",
    "excludeOlder", "excludeRecentSearch", "flatLinking", "fuzzySizeThreshold", "host",
    "ignoreNonRelevantFilesToResume", "includeNonVideos", "includeSingleEpisodes", "linkCategory",
    "linkDirs", "linkType", "matchMode", "maxDataDepth", "notificationWebhookUrls", "outputDir", "port",
    "radarr", "rssCadence", "searchCadence", "searchLimit", "searchTimeout", "seasonFromEpisodes",
    "skipRecheck", "snatchTimeout", "sonarr", "torrentClients", "torrentDir", "torznab", "useClientTorrents",
}
REMOVED_OR_RENAMED = {"dataCategory", "apiAuth", "includeEpisodes", "qbittorrentUrl", "rtorrentRpcUrl",
                      "transmissionRpcUrl", "delugeRpcUrl", "linkDir"}


def _options(text: str) -> dict:
    """Top-level `name: <json>,` lines of the generated module.exports object."""
    found = {}
    for line in text.splitlines():
        m = re.match(r"^  (\w+): (.*),$", line)
        if m:
            found[m.group(1)] = json.loads(m.group(2))
    return found


@pytest.fixture(params=["after_start", "before_start"])
def generated(request, monkeypatch):
    monkeypatch.setenv("HTTP_USERNAME", "admin")
    monkeypatch.setenv("HTTP_PASSWORD", "p@ss")
    client = ("qbit", "qbittorrent")
    if request.param == "after_start":
        keys = {"sonarr": "s" * 32, "radarr": "r" * 32}
        torznab = ["http://prowlarr:9696/4/api?apikey=" + "p" * 32]
    else:
        keys = {"sonarr": "PENDING_SONARR_API_KEY", "radarr": "PENDING_RADARR_API_KEY"}
        torznab = []
    text, _ = CrossSeedApp._render(client, keys, torznab)
    return text


def test_generated_config_uses_only_v6_option_names(generated):
    options = _options(generated)
    assert options, generated
    assert set(options) <= V6_OPTIONS, set(options) - V6_OPTIONS
    assert not set(options) & REMOVED_OR_RENAMED


def test_generated_config_has_the_v6_shapes(generated):
    options = _options(generated)
    clients = options["torrentClients"]
    assert clients == ["qbittorrent:http://admin:p%40ss@qbit:8081/"]
    assert all(re.match(r"^qbittorrent:https?://[^@/]+:[^@/]*@[\w.-]+:\d+/", c) for c in clients)
    assert isinstance(options["linkDirs"], list) and isinstance(options["dataDirs"], list)
    assert options["action"] in ("save", "inject")
    assert isinstance(options["torznab"], list)
    for app in ("sonarr", "radarr"):
        assert re.match(rf"^http://{app}:\d+/\?apikey=\S+$", options[app][0])


def test_generated_config_is_a_commonjs_module(generated):
    assert generated.count("module.exports = {") == 1 and generated.rstrip().endswith("};")

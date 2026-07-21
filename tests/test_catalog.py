"""Whole-catalog YAML sanity test.

For every plugin registered in src.apps.loader.load_apps(), render its
Docker Compose template (with template variables swapped for dummy values,
the same way build_compose_stacks() does), wrap it with the shared
COMPOSE_HEADER, and confirm the result is valid, parseable YAML that
defines the service keys we expect. Also enforces that any *new* host port
mapping uses the configurable ${..._PORT:-default} env-var convention,
unless it is a pre-existing, explicitly allow-listed exception.

This test intentionally does not import dockersetup.py or anything under
src/modules other than compose_build's header/indent helpers - it only
exercises the plugin registry (src/apps) through its public interface.
"""

import re

import pytest
from ruamel.yaml import YAML

from src.apps.loader import load_apps
from src.modules.compose_build import COMPOSE_HEADER, indent_service_block

# Same variable-substitution regex compose_build.write_stack_env() uses to
# discover ${VAR}, ${VAR:-default}, and $VAR references in a compose
# template. Reused here (instead of re-derived) to substitute dummy values
# so every template renders into parseable YAML regardless of what env
# vars it references.
VAR_PATTERN = re.compile(r"\$\{?(\w+)(?:[:?#-][^}]*)?\}?")

# Matches a host-port token that follows the configurable convention, e.g.
# ${SONARR_PORT:-8989} or ${KARAKEEP_PORT:-3011}.
CONFIGURABLE_PORT_PATTERN = re.compile(r"^\$\{[A-Z0-9_]+:-[^}]+\}$")

# Pre-existing host port mappings that do NOT use the ${..._PORT:-default}
# convention. These are grandfathered in as of the writing of this test;
# new plugins (or new ports added to existing plugins) must use the
# configurable convention, or be added here deliberately and reviewed.
# Format: {app_key: {"host:container[/proto]", ...}} with quotes stripped.
PORT_CONVENTION_EXCEPTIONS = {
    "adguardhome": {"3010:3000", "53:53/tcp", "53:53/udp"},
    "audiobookshelf": {"13378:80"},
    "authelia": {"9091:9090"},
    "authentik": {"9002:9000", "9443:9443"},
    "beszel": {"8090:8090"},
    "caddy": {"80:80", "443:443"},
    "calibre-web": {"8084:8083"},
    "changedetection": {"5002:5000"},
    "code-server": {"8443:8443"},
    "dashy": {"8095:80"},
    "dockge": {"5001:5001"},
    "docmost": {"3006:3000"},
    "dokploy": {"3005:3000"},
    "enshrouded": {"15637:15637/udp"},
    "fileflows": {"5001:5000"},
    "firefly-iii": {"8089:8080"},
    "gluetun": {"8000:8000"},
    "hkserver": {"2222:2222/udp"},
    "home-assistant": {"8123:8123"},
    "immich": {"2283:3001"},
    "it-tools": {"8086:80"},
    "jellyfin": {"8096:8096"},
    "kasm": {"6901:6901", "4430:443"},
    "komga": {"8088:8080"},
    "kopia": {"51515:51515"},
    "mariadb (+adminer)": {"3306:3306"},
    "mealie": {"9005:9000"},
    "mongodb (+mongo-express)": {"27017:27017"},
    "mylar": {"8090:8090"},
    "navidrome": {"4533:4533"},
    "netdata": {"19999:19999"},
    "nextcloud": {"8082:80"},
    "npm plus (+goaccess)": {"80:80", "443:443/tcp", "443:443/udp", "81:81"},
    "pangolin-newt": {"80:80/tcp", "443:443/tcp"},
    "paperless": {"8010:8000"},
    "pihole": {"53:53/tcp", "53:53/udp", "8081:80"},
    "plex": {
        "32400:32400",
        "1900:1900/udp",
        "3005:3005",
        "8324:8324/tcp",
        "32410:32410/udp",
        "32412:32412/udp",
        "32413:32413/udp",
        "32414:32414/udp",
        "32469:32469",
    },
    "portainer": {"9443:9443"},
    "postgresql (+cloudbeaver)": {"5432:5432"},
    "qbittorrent": {"6881:6881", "6881:6881/udp"},
    "qbittorrent-vpn": {"8118:8118", "6881:6881", "6881:6881/udp"},
    "satisfactory": {"8012:7777/tcp", "8012:7777/udp", "8888:8888/tcp"},
    "scrutiny": {"8086:8080"},
    "seafile": {"8083:80"},
    "searxng": {"8087:8080"},
    "seerr": {"5055:5055"},
    "sftpgo": {"8092:8080", "2022:2022"},
    "slskd": {"50300:50300", "5030:5030"},
    "stirling-pdf": {"8085:8080"},
    "syncthing": {"8384:8384", "22000:22000/tcp", "22000:22000/udp", "21027:21027/udp"},
    "tmodloader": {"7771:7777"},
    "trilium": {"8091:8080"},
    "uptime-kuma": {"3001:3001"},
    "valheim": {"2456-2457:2456-2457/udp"},
    "vaultwarden": {"8083:80"},
}


def _apps():
    apps = load_apps()
    assert apps, "src.apps.loader.load_apps() returned no plugins"
    return apps


def _expected_service_keys(raw_template: str):
    """Top-level (2-space indented) service keys defined in a raw template."""
    return re.findall(r"^  ([A-Za-z0-9_.\-]+):\s*$", raw_template, re.MULTILINE)


def _substitute_dummy_vars(raw_template: str) -> str:
    return VAR_PATTERN.sub("DUMMYVALUE", raw_template)


def _port_lines(raw_template: str):
    """Yield (host_token, raw_line) for every '- host:container[/proto]' port mapping."""
    match = re.search(r"\n\s+ports:\s*\n((?:\s*-\s*[^\n]+\n)+)", raw_template)
    if not match:
        return
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line.startswith("-"):
            continue
        token = line[1:].strip()
        # Strip a single layer of matching quotes, e.g. "80:80" or '80:80'.
        if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
            token = token[1:-1]
        host_match = re.match(r"^(\$\{[^}]+\}|[^:]+):", token)
        if not host_match:
            continue
        yield host_match.group(1), token


@pytest.mark.parametrize("app_key", sorted(_apps().keys()))
def test_app_template_parses_as_valid_yaml(app_key):
    apps = load_apps()
    app = apps[app_key]
    raw_template = app.get_compose_template()
    assert raw_template.strip(), f"{app_key} returned an empty compose template"

    expected_keys = _expected_service_keys(raw_template)
    assert expected_keys, f"{app_key} template defines no top-level service keys"

    substituted = _substitute_dummy_vars(raw_template)
    full_document = COMPOSE_HEADER + "\n" + indent_service_block(substituted)

    yaml = YAML(typ="safe")
    parsed = yaml.load(full_document)

    assert isinstance(parsed, dict)
    assert "services" in parsed
    services = parsed["services"]
    assert isinstance(services, dict)

    actual_keys = sorted(services.keys())
    assert actual_keys == sorted(expected_keys), (
        f"{app_key}: parsed service keys {actual_keys} did not match "
        f"expected {sorted(expected_keys)}"
    )


@pytest.mark.parametrize("app_key", sorted(_apps().keys()))
def test_app_port_mappings_follow_configurable_convention(app_key):
    apps = load_apps()
    app = apps[app_key]
    raw_template = app.get_compose_template()

    allowlisted = PORT_CONVENTION_EXCEPTIONS.get(app_key, set())

    for host_token, full_token in _port_lines(raw_template):
        if CONFIGURABLE_PORT_PATTERN.match(host_token):
            continue
        assert full_token in allowlisted, (
            f"{app_key}: host port mapping '{full_token}' does not use the "
            f"${{..._PORT:-default}} convention and is not in "
            f"PORT_CONVENTION_EXCEPTIONS. Either switch it to the "
            f"configurable pattern or add it to the allowlist deliberately."
        )

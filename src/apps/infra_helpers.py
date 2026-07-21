"""Shared helpers for the reverse-proxy / local-DNS / backup infra plugins
(npm_plus_goaccess.py, caddy.py, pihole.py, adguardhome.py, kopia.py).

Mirrors the spirit of stitch_helpers.py but scoped to infra concerns that
don't fit the PVR-oriented helpers there: enumerating the selected web
services to expose, deriving the host's LAN IP, and slugging service keys
into hostnames under HOME_DOMAIN.
"""
import os
import re
import socket
from typing import Dict, List

# Only one reverse-proxy app can ever be selected (exclusivity_group =
# "reverse_proxy"), but both keys are listed here so DNS plugins can check
# "is *a* proxy selected" without caring which one.
PROXY_KEYS = {"npm plus (+goaccess)", "caddy"}

# Infra plugins never proxy/DNS-record themselves or each other.
_EXCLUDED_KEYS = {"npm plus (+goaccess)", "caddy", "pihole", "adguardhome", "kopia"}
_EXCLUDED_CATEGORIES = {"proxy", "networking", "backup"}

CADDY_MARKER = "# dockersetup-managed-caddyfile"
DNS_MARKER = "# dockersetup"


def get_home_domain() -> str:
    """Base domain for generated hostnames, e.g. `sonarr.<HOME_DOMAIN>`."""
    value = os.getenv("HOME_DOMAIN", "").strip()
    return value or "home.lan"


def slugify(value: str) -> str:
    """Turn an app key (which may contain spaces/parens, e.g.
    "npm plus (+goaccess)") into a DNS-label-safe slug."""
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-") or "service"


def get_container_name(app) -> str:
    """Best-effort container name for an app, parsed from its own
    `container_name:` compose line so DNS/proxy targets match reality even
    when it diverges from the plugin key (e.g. qbittorrent -> "qbit")."""
    try:
        template = app.get_compose_template()
        match = re.search(r"container_name:\s*([^\s\n]+)", template)
        if match:
            return match.group(1).strip()
    except Exception:
        pass
    return slugify(app.key)


def get_host_lan_ip() -> str:
    """Best-effort host LAN IP for local DNS records.

    Tries the classic UDP-connect trick first (no packets are actually sent
    for a UDP "connect" - it just asks the OS to pick the outbound route),
    falling back to the first usable host in LAN_NETWORK if that fails.
    """
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and ip != "0.0.0.0":
                return ip
        finally:
            s.close()
    except Exception:
        pass

    lan_network = os.getenv("LAN_NETWORK", "").strip()
    if lan_network:
        try:
            import ipaddress
            net = ipaddress.ip_network(lan_network, strict=False)
            hosts = list(net.hosts())
            if hosts:
                return str(hosts[0])
        except Exception:
            pass

    return "127.0.0.1"


def is_reverse_proxy_selected() -> bool:
    """DNS records only make sense once something is actually terminating
    the hostnames they'd point at."""
    from src.utils.state import get_metadata
    selected = get_metadata().get("selected_services", [])
    return any(p in selected for p in PROXY_KEYS)


def get_web_service_targets() -> List[Dict]:
    """Enumerate selected web services (excluding the proxy/DNS/backup infra
    apps themselves) as [{key, name, port, container}], for reverse-proxy
    and local-DNS stitching."""
    from src.apps.loader import load_apps
    from src.utils.state import get_metadata
    from src.apps.stitch_helpers import resolve_port

    apps = load_apps()
    selected = get_metadata().get("selected_services", [])

    targets = []
    for key in selected:
        if key in _EXCLUDED_KEYS:
            continue
        app = apps.get(key)
        if not app or not app.port:
            continue
        if app.category in _EXCLUDED_CATEGORIES:
            continue
        targets.append({
            "key": key,
            "name": app.name,
            "port": resolve_port(key, app.port),
            "container": get_container_name(app),
        })
    return targets

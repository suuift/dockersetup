"""
Fixed internal (container-to-container) ports for services whose compose
templates hardcode the right-hand side of the port mapping.

resolve_port() in stitch_helpers.py returns the HOST-mapped port (left side
of "HOST:CONTAINER", overridable via {APP}_PORT env vars) which is only
correct for calls made from the host (e.g. http://localhost:<port>). Any
URL/base_url that another container uses to reach a service over the
Docker network (e.g. http://sonarr:<port>) must use the container's fixed
internal port instead - these never change regardless of host port
remapping.
"""

INTERNAL_PORTS = {
    "sonarr": 8989,
    "radarr": 7878,
    "lidarr": 8686,
    "prowlarr": 9696,
    "qbittorrent": 8081,
}


def internal_port(app_key: str, default: int = None) -> int:
    """Return the fixed internal container port for app_key, falling back
    to `default` (or the app_key's own entry) if not in the known map."""
    if app_key in INTERNAL_PORTS:
        return INTERNAL_PORTS[app_key]
    return int(default) if default is not None else 0

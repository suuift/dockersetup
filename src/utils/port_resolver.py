import os
import socket
from typing import List, Dict, Set
from src.apps.base_app import BaseApp
from src.apps.stitch_helpers import port_env_key

def is_port_in_use(port: int) -> bool:
    """Checks if a port is locally bound/in use by the host OS."""
    # Bind 0.0.0.0 (what containers publish on): a port held on any interface
    # (e.g. systemd-resolved on 127.0.0.53:53) must count as in use.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            s.bind(("0.0.0.0", port))
            return False
        except socket.error:
            return True

def resolve_port_conflicts(selected_apps: List[BaseApp], env_path: str) -> List[str]:
    """
    Scans selected apps for overlapping ports. Auto-resolves by incrementing
    and writing host environment variable overrides (e.g. KEY_PORT) to .env if in use.
    Returns a list of override notification strings.
    """
    from concurrent.futures import ThreadPoolExecutor
    
    notifications = []
    allocated_ports: Dict[int, str] = {}
    
    # 1. Gateway/Reverse Proxy services get priority ordering (checked first,
    # so they keep 80/443 whenever those are actually free). They are no
    # longer hard-immutable: a host that already owns 80/443 gets the proxy
    # remapped with a warning instead of a failed deployment.
    proxy_priority = {"caddy", "npm plus (+goaccess)"}
    
    # Track existing .env variables to keep manually configured ports
    existing_env: Dict[str, str] = {}
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    existing_env[k.strip()] = v.strip()

    # Place proxy services first
    sorted_apps = sorted(selected_apps, key=lambda a: 0 if a.key in proxy_priority else 1)

    # Perform a pre-scan check in parallel of default/configured port values to warm caches
    ports_to_check = set()
    for app in sorted_apps:
        port = int(app.port)
        if port == 0:
            continue
        env_key = port_env_key(app.key)
        if env_key in existing_env:
            try:
                port = int(existing_env[env_key])
            except ValueError:
                pass
        ports_to_check.add(port)

    # Parallel socket binds validation
    port_status: Dict[int, bool] = {}
    with ThreadPoolExecutor() as executor:
        results = executor.map(is_port_in_use, ports_to_check)
        for p, in_use in zip(ports_to_check, results):
            port_status[p] = in_use

    # Sequential logic evaluation
    for app in sorted_apps:
        port = int(app.port)
        if port == 0:
            continue

        env_key = port_env_key(app.key)
        if env_key in existing_env:
            try:
                port = int(existing_env[env_key])
            except ValueError:
                pass

        in_use_on_host = port_status.get(port, False)
        # Re-verify if not cached
        if port not in port_status:
            in_use_on_host = is_port_in_use(port)
            port_status[port] = in_use_on_host

        # Check for overlaps or host port locks
        if port in allocated_ports or in_use_on_host:
            candidate_port = port
            while is_port_in_use(candidate_port) or candidate_port in allocated_ports:
                candidate_port += 1
                
            notifications.append(
                f"Resolved port collision for {app.name}: mapped port {port} -> {candidate_port}."
            )
            port = candidate_port
            existing_env[env_key] = str(port)

        allocated_ports[port] = app.key

    # 2nd pass: secondary containers in multi-container templates declare
    # their own ${X_PORT:-default} mappings (e.g. GoAccess alongside NPM) -
    # resolve those too, or they collide unmanaged on busy hosts.
    import re
    for app in sorted_apps:
        try:
            template = app.get_compose_template()
        except Exception:
            continue
        primary_key = port_env_key(app.key)
        for var, default in set(re.findall(r"\$\{([A-Z0-9_]+_PORT):-(\d+)\}", template)):
            if var == primary_key:
                continue
            try:
                port = int(existing_env.get(var, default))
            except ValueError:
                port = int(default)
            if port in allocated_ports or is_port_in_use(port):
                candidate = port
                while is_port_in_use(candidate) or candidate in allocated_ports:
                    candidate += 1
                notifications.append(
                    f"Resolved port collision for {app.name} ({var}): mapped port {port} -> {candidate}."
                )
                port = candidate
                existing_env[var] = str(port)
            allocated_ports[port] = app.key

    # Port 53 special case: a local stub resolver (systemd-resolved, WSL's
    # DNS relay) almost always owns 0.0.0.0:53 - bind Pi-hole/AdGuard's DNS
    # to the LAN IP only so DNS still serves the network without colliding.
    dns_apps = {a.key for a in sorted_apps if a.key in ("pihole", "adguardhome")}
    if dns_apps and is_port_in_use(53) and "PIHOLE_DNS_BIND" not in existing_env:
        try:
            from src.apps.infra_helpers import get_host_lan_ip
            lan_ip = get_host_lan_ip()
            if lan_ip and lan_ip != "127.0.0.1":
                existing_env["PIHOLE_DNS_BIND"] = lan_ip
                notifications.append(
                    f"Port 53 is held by a local resolver: DNS server will bind to {lan_ip} only."
                )
        except Exception:
            pass

    # Save all resolves back to .env AND export to the process environment -
    # stitching/verification in this same run read ports via os.getenv, and
    # without the export they silently fall back to default ports (which, on
    # a host with port conflicts, can belong to a DIFFERENT instance of the
    # same app - observed in real-world validation).
    if notifications:
        lines = []
        for k, v in existing_env.items():
            lines.append(f"{k}={v}\n")
            if k.endswith("_PORT"):
                os.environ[k] = v
        with open(env_path, "w", encoding="utf-8") as f:
            f.writelines(lines)

    return notifications

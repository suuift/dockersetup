import ipaddress
import json
import os
import platform
import subprocess
from src.utils.logger import write_log, console, write_step
from src.utils.paths import get_clean_env
from src.utils.state import get_metadata, set_metadata

# Subnets the stack prefers; static addresses in the compose files (the NPM
# plus container) are derived from what was actually created (see network_ip).
DEFAULT_SUBNETS = {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}
MAX_SUBNET_TRIES = 20
# Host routes broader than this (a VPN's 0.0.0.0/1 + 128.0.0.0/1 split default,
# a 192.168.0.0/16 VPN route) steer traffic but do not make every /24 unusable
# for a docker bridge, so only routes at least this specific count as taken.
MIN_ROUTE_PREFIX = 24


def network_ip(name: str, host: int) -> str:
    """Address `host` (e.g. 254) inside the subnet the network `name` uses: the
    one recorded when it was created (it moves when the preferred /24 was
    taken), otherwise the preferred subnet."""
    subnet = (get_metadata().get("network_subnets") or {}).get(name) or DEFAULT_SUBNETS[name]
    return str(ipaddress.ip_network(subnet).network_address + host)


def _parse_networks(tokens, min_prefix: int = 1) -> list:
    """IPv4 networks from `tokens`; those less specific than /min_prefix are dropped
    (the default route /0 always is: it overlaps everything)."""
    nets = []
    for token in tokens:
        try:
            net = ipaddress.ip_network(str(token).strip(), strict=False)
        except ValueError:
            continue
        if net.version == 4 and net.prefixlen >= max(min_prefix, 1):
            nets.append(net)
    return nets


def _docker_subnets() -> list:
    """Subnets of every existing docker network ([] when they cannot be listed)."""
    try:
        ids = subprocess.run(["docker", "network", "ls", "-q"], capture_output=True, text=True,
                             check=True, env=get_clean_env()).stdout.split()
        if not ids:
            return []
        out = subprocess.run(
            ["docker", "network", "inspect", *ids, "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}"],
            capture_output=True, text=True, check=True, env=get_clean_env()).stdout
    except Exception as e:
        write_log(f"Could not list existing docker subnets: {str(e)}", level="DEBUG")
        return []
    return _parse_networks(out.split())


def _host_subnets() -> list:
    """IPv4 subnets the host itself uses: its routes of /24 or more specific
    (MIN_ROUTE_PREFIX; broader ones such as a VPN's 0.0.0.0/1 + 128.0.0.0/1 are
    ignored) and the subnets of its interface addresses (the LAN, VPNs, other
    bridges), whatever their size. Linux reads `ip -j route` / `ip -j addr`;
    Windows `Get-NetRoute`, falling back to `route print`. [] when none can be read."""
    def run(cmd):
        return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=20,
                              env=get_clean_env()).stdout
    routes, connected = [], []
    try:
        if platform.system() == "Windows":
            try:
                out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                           "Get-NetRoute -AddressFamily IPv4 | Select-Object -ExpandProperty DestinationPrefix | ConvertTo-Json -Compress"])
                data = json.loads(out) if out.strip() else []
                routes = [data] if isinstance(data, str) else list(data)
            except Exception:
                for line in run(["route", "print", "-4"]).splitlines():
                    parts = line.split()
                    if len(parts) >= 2:
                        try:
                            routes.append(f"{ipaddress.ip_address(parts[0])}/{ipaddress.ip_address(parts[1])}")
                        except ValueError:
                            pass
        else:
            for route in json.loads(run(["ip", "-j", "route"]) or "[]"):
                dst = route.get("dst")
                if dst and dst != "default":
                    routes.append(dst)
            for iface in json.loads(run(["ip", "-j", "addr"]) or "[]"):
                for addr in iface.get("addr_info", []):
                    if addr.get("family") == "inet" and addr.get("local") and addr.get("prefixlen") is not None:
                        connected.append(f"{addr['local']}/{addr['prefixlen']}")
    except Exception as e:
        write_log(f"Could not read the host's routes: {str(e)}", level="DEBUG")
    return _parse_networks(routes, MIN_ROUTE_PREFIX) + _parse_networks(connected)


def _used_subnets() -> list:
    """Subnets a new docker network must avoid: every existing docker network
    plus the host's own specific routes and interface subnets (so a LAN or VPN
    on the preferred /24 is not shadowed). Each source is [] when it cannot be read."""
    return _docker_subnets() + _host_subnets()


def _network_subnet(name: str):
    """The IPv4 subnet an existing docker network really uses, or None."""
    try:
        out = subprocess.run(
            ["docker", "network", "inspect", name, "--format", "{{range .IPAM.Config}}{{.Subnet}} {{end}}"],
            capture_output=True, text=True, check=True, env=get_clean_env()).stdout
    except Exception as e:
        write_log(f"Could not read the subnet of docker network {name}: {str(e)}", level="DEBUG")
        return None
    nets = _parse_networks(out.split())
    return str(nets[0]) if nets else None


def next_free_subnet(preferred: str, taken) -> str:
    """`preferred` when it overlaps nothing in `taken`, otherwise the next /24
    after it (same /16, wrapping) that does. None when the /16 is full."""
    base = ipaddress.ip_network(preferred)
    for step in range(256):
        third = (base.network_address.packed[2] + step) % 256
        octets = base.network_address.packed
        candidate = ipaddress.ip_network(f"{octets[0]}.{octets[1]}.{third}.0/24")
        if not any(candidate.overlaps(t) for t in taken):
            return str(candidate)
    return None


def setup_networks() -> bool:
    write_step("Configuring external Docker networks")

    if os.getenv("TEST_MODE") == "true":
        write_log("TEST_MODE enabled. Skipping live docker network configuration.", level="INFO")
        return True

    headless = os.getenv("DS_HEADLESS") == "true"
    required_networks = [{"name": n, "subnet": s} for n, s in DEFAULT_SUBNETS.items()]
    taken = None  # subnets in use, listed lazily (only when a network must be created)
    created = {}   # network -> subnet we created
    existing_subnets = {}   # network -> real subnet of one that was already there

    for net in required_networks:
        net_name = net["name"]
        subnet = net["subnet"]

        try:
            # Check if network exists
            proc = subprocess.run(
                ["docker", "network", "ls", "--filter", f"name=^{net_name}$", "--format", "{{.Name}}"],
                capture_output=True,
                text=True,
                check=True,
                env=get_clean_env()
            )
            exists = proc.stdout.strip()
            
            if not exists:
                if headless:
                    # Unattended runs cannot ask: take the next free /24 when the
                    # preferred one clashes with a docker network or the host's
                    # own routes/interfaces (the LAN, a VPN).
                    if taken is None:
                        taken = _used_subnets()
                    attempts = 0
                    no_free = False
                    while True:
                        chosen = next_free_subnet(subnet, taken)
                        if chosen is None:
                            # Nothing looks free: try the configured subnet anyway and
                            # let docker's own overlap check decide (the behaviour
                            # before free-subnet selection existed).
                            write_log(f"No free /24 found near {subnet} for {net_name}; trying {subnet} and "
                                      "leaving the overlap check to docker.", level="WARN")
                            chosen, no_free = subnet, True
                        if chosen != net["subnet"]:
                            write_log(f"Subnet {net['subnet']} for {net_name} is taken; using {chosen}.", level="WARN")
                        write_log(f"Creating external network: {net_name} ({chosen})", level="INFO")
                        res = subprocess.run(["docker", "network", "create", net_name, f"--subnet={chosen}"],
                                             capture_output=True, text=True, env=get_clean_env())
                        if res.returncode == 0:
                            break
                        attempts += 1
                        clash = any(w in (res.stderr or "").lower() for w in ("overlap", "pool"))
                        if no_free or not clash or attempts >= MAX_SUBNET_TRIES:
                            raise subprocess.CalledProcessError(res.returncode, res.args, res.stdout, res.stderr)
                        taken = list(taken) + [ipaddress.ip_network(chosen)]
                    taken = list(taken) + [ipaddress.ip_network(chosen)]
                    created[net_name] = chosen
                else:
                    write_log(f"Creating external network: {net_name} ({subnet})", level="INFO")
                    subprocess.run(
                        ["docker", "network", "create", net_name, f"--subnet={subnet}"],
                        check=True,
                        env=get_clean_env()
                    )
                    created[net_name] = subnet
                write_log(f"Network '{net_name}' created", level="DEBUG")
            else:
                write_log(f"Network '{net_name}' already exists", level="DEBUG")
                # Static addresses (the NPM plus container) must match the subnet
                # the existing network really has, not the preferred default.
                real = _network_subnet(net_name)
                if real:
                    existing_subnets[net_name] = real
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to check or create Docker network: {net_name}. Ensure Docker is running. Error: {str(e)}")

    recorded = {**existing_subnets, **created}
    if recorded:
        metadata = get_metadata()
        subnets = dict(metadata.get("network_subnets") or {})
        if any(subnets.get(k) != v for k, v in recorded.items()):
            subnets.update(recorded)
            metadata["network_subnets"] = subnets
            set_metadata(metadata)

    console.print("[✓] Docker networks configured", style="green")
    return True

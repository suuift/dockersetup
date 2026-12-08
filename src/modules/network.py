import ipaddress
import os
import subprocess
from src.utils.logger import write_log, console, write_step
from src.utils.paths import get_clean_env
from src.utils.state import get_metadata, set_metadata

# Subnets the stack prefers; static addresses in the compose files (the NPM
# plus container) are derived from what was actually created (see network_ip).
DEFAULT_SUBNETS = {"npm_proxy": "192.168.89.0/24", "media-internal": "192.168.90.0/24"}
MAX_SUBNET_TRIES = 20


def network_ip(name: str, host: int) -> str:
    """Address `host` (e.g. 254) inside the subnet the network `name` uses: the
    one recorded when it was created (it moves when the preferred /24 was
    taken), otherwise the preferred subnet."""
    subnet = (get_metadata().get("network_subnets") or {}).get(name) or DEFAULT_SUBNETS[name]
    return str(ipaddress.ip_network(subnet).network_address + host)


def _used_subnets() -> list:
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
    used = []
    for token in out.split():
        try:
            used.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            pass
    return used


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
    created = {}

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
                    # preferred one clashes with another network (or the LAN).
                    if taken is None:
                        taken = _used_subnets()
                    attempts = 0
                    while True:
                        chosen = next_free_subnet(subnet, taken)
                        if chosen is None:
                            raise RuntimeError(f"No free /24 subnet found near {subnet} for Docker network {net_name}.")
                        if chosen != net["subnet"]:
                            write_log(f"Subnet {net['subnet']} for {net_name} is taken; using {chosen}.", level="WARN")
                        write_log(f"Creating external network: {net_name} ({chosen})", level="INFO")
                        res = subprocess.run(["docker", "network", "create", net_name, f"--subnet={chosen}"],
                                             capture_output=True, text=True, env=get_clean_env())
                        if res.returncode == 0:
                            break
                        attempts += 1
                        clash = any(w in (res.stderr or "").lower() for w in ("overlap", "pool"))
                        if not clash or attempts >= MAX_SUBNET_TRIES:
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
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to check or create Docker network: {net_name}. Ensure Docker is running. Error: {str(e)}")

    if created:
        metadata = get_metadata()
        subnets = dict(metadata.get("network_subnets") or {})
        subnets.update(created)
        metadata["network_subnets"] = subnets
        set_metadata(metadata)

    console.print("[✓] Docker networks configured", style="green")
    return True

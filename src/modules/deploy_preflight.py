import errno
import os
import shutil
import platform
import subprocess
import socket
import re
import questionary
from src.utils.paths import get_project_root, get_deploy_dir, get_resource_path
from src.utils.logger import write_log, console, write_step, safe_confirm
from src.utils.state import get_metadata
from src.utils.yaml_parser import get_yaml_content, get_registry_list

def get_port_owner(port: int) -> str:
    """
    Query the system to identify the name/PID of the application currently binding to the specified port.
    """
    try:
        if platform.system() == "Windows":
            # Find PID using netstat
            netstat_proc = subprocess.run(
                f'netstat -ano | findstr ":{port} "',
                shell=True,
                capture_output=True,
                text=True,
                timeout=10
            )
            lines = netstat_proc.stdout.strip().splitlines()
            if lines:
                # Match last column (PID)
                match = re.search(r"(\d+)\s*$", lines[0])
                if match:
                    pid = match.group(1)
                    # Resolve process name
                    task_proc = subprocess.run(
                        f'tasklist /FI "PID eq {pid}"',
                        shell=True,
                        capture_output=True,
                        text=True,
                        timeout=10
                    )
                    task_lines = task_proc.stdout.strip().splitlines()
                    if len(task_lines) >= 3:
                        parts = task_lines[3].split()
                        if parts:
                            return f"{parts[0]} (PID: {pid})"
                    return f"PID: {pid}"
        else:
            # Linux port owner checks (ss -tulpn or netstat -tulpn)
            for cmd in [["ss", "-tulpn"], ["netstat", "-tulpn"]]:
                if shutil.which(cmd[0]):
                    proc = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=10
                    )
                    for line in proc.stdout.splitlines():
                        if f":{port} " in line or f":{port}\t" in line or f":{port}" in line:
                            match_pid = re.search(r"users:\(\(\"([^\"]+)\",pid=(\d+)", line)
                            if match_pid:
                                return f"{match_pid.group(1)} (PID: {match_pid.group(2)})"
                            # General parsing fallback
                            match_gen = re.search(r"(\d+)/(.*)$", line.strip().split()[-1])
                            if match_gen:
                                return f"{match_gen.group(2)} (PID: {match_gen.group(1)})"
    except Exception as e:
        write_log(f"Failed to resolve port owner for port {port}: {str(e)}", level="DEBUG")
    
    return "Unknown Process"

# Upper bound on candidate ports probed when relocating a conflicting service.
MAX_PORT = 65535
MAX_ALT_PORT_TRIES = 100


def _port_in_use(port: int, timeout: float = 0.5) -> bool:
    """True if the port is busy: something accepts connections on
    127.0.0.1:port, or 0.0.0.0:port cannot be bound (a listener on any other
    local address, which is what a published container port needs free).
    Windows binds with SO_EXCLUSIVEADDRUSE, otherwise a bind next to a
    listener on a specific address would wrongly succeed (any bind error counts
    as busy there). Elsewhere the bind sets SO_REUSEADDR (TIME_WAIT is not
    busy) and only EADDRINUSE counts as busy (EACCES on a privileged port as
    non-root is not)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        pass
    finally:
        try:
            s.close()
        except Exception:
            pass

    b = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        windows = hasattr(socket, "SO_EXCLUSIVEADDRUSE")
        if windows:
            b.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Like dockerd's own listener: a port in TIME_WAIT is bindable.
            b.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        b.bind(("0.0.0.0", port))
        return False
    except OSError as e:
        if windows:
            return True
        # Elsewhere only EADDRINUSE means busy; EACCES (privileged port probed
        # as non-root) and the like say nothing about the port being taken.
        return e.errno == errno.EADDRINUSE
    finally:
        try:
            b.close()
        except Exception:
            pass


def _effective_port(svc: str, reg, metadata: dict):
    """Port the service will actually be published on: the *_PORT override
    (exported from the deployment .env), then a previously resolved port from
    metadata, then the app's default. None when the app has no host port."""
    from src.apps.stitch_helpers import port_env_key
    env_val = os.getenv(port_env_key(svc))
    if env_val and env_val.isdigit():
        return int(env_val)
    resolved = (metadata.get("resolved_ports") or {}).get(svc)
    try:
        if resolved:
            return int(resolved)
    except (TypeError, ValueError):
        pass
    if reg and reg.port and int(reg.port) != 0:
        return int(reg.port)
    return None


def _containers_publishing(port: int) -> list:
    """Names of docker containers publishing the given host port."""
    try:
        from src.utils.paths import get_clean_env
        res = subprocess.run(
            ["docker", "ps", "--filter", f"publish={port}", "--format", "{{.Names}}"],
            capture_output=True, text=True, env=get_clean_env(), timeout=10
        )
        return [n.strip() for n in res.stdout.splitlines() if n.strip()]
    except subprocess.TimeoutExpired:
        write_log(f"docker ps timed out probing port {port}", level="WARN")
        return []
    except Exception:
        return []


def _own_container_name(reg) -> str:
    """The container name this stack gives the app (from its compose template)."""
    try:
        from src.apps.infra_helpers import get_container_name
        return get_container_name(reg)
    except Exception:
        return reg.key


def _find_alternative_port(start: int, reserved: set, in_use=_port_in_use,
                           max_tries: int = MAX_ALT_PORT_TRIES):
    """First free port above `start` that is not reserved, probing at most
    `max_tries` candidates and never past 65535. None when none is found."""
    candidate = start
    tries = 0
    while tries < max_tries and candidate < MAX_PORT:
        candidate += 1
        if candidate in reserved:
            continue
        tries += 1
        if not in_use(candidate, 0.2):
            return candidate
    return None

# Rough disk need per service in GB (image plus first-run data; media is not
# counted). Estimates, not measurements: images move with every release. Apps
# not listed count DEFAULT_SERVICE_GB. See docs/DECISIONS.md.
SERVICE_DISK_GB = {
    "immich": 8.0, "kasm": 8.0, "satisfactory": 10.0, "enshrouded": 8.0, "valheim": 3.0,
    "tmodloader": 2.0, "nextcloud": 3.0, "seafile": 3.0, "paperless": 3.0, "home-assistant": 2.0,
    "plex": 1.5, "jellyfin": 1.5, "authentik": 3.0, "karakeep": 3.0, "fileflows": 2.0,
    "mongodb (+mongo-express)": 2.0, "postgresql (+cloudbeaver)": 2.0, "mariadb (+adminer)": 1.5,
    "dokploy": 3.0, "code-server": 2.0, "stirling-pdf": 2.0, "kopia": 1.0, "lidarr": 1.0,
}
DEFAULT_SERVICE_GB = 0.5   # a typical linuxserver-style image
BASE_DISK_GB = 2.0         # compose files, logs, docker overhead
FALLBACK_DISK_GB = 10.0    # no selection to estimate from


def estimate_required_gb(selected_services) -> float:
    """Disk the selected services need on the deployment drive; FALLBACK_DISK_GB
    when nothing is selected."""
    if not selected_services:
        return FALLBACK_DISK_GB
    return round(BASE_DISK_GB + sum(SERVICE_DISK_GB.get(s, DEFAULT_SERVICE_GB) for s in selected_services), 1)


def run_deploy_preflight() -> bool:
    write_step("Running deployment preflight checks")

    if os.getenv("TEST_MODE") == "true":
        write_log("[TEST] Bypassing Deployment Preflight Checks", level="WARN")
        return True

    project_root = get_project_root()
    deploy_dir = get_deploy_dir()

    if not os.path.exists(deploy_dir):
        raise FileNotFoundError(f"Target deployment directory does not exist: {deploy_dir}")

    # 1. Check disk space on target drive
    try:
        total, used, free = shutil.disk_usage(deploy_dir)
        free_gb = round(free / (1024 ** 3), 2)
        selected_for_disk = get_metadata().get("selected_services", [])
        required_gb = estimate_required_gb(selected_for_disk)

        if free_gb < required_gb:
            write_log(f"Low disk space on target directory ({free_gb} GB free). Recommended: {required_gb}GB+ "
                      f"for {len(selected_for_disk) or 'the default'} service(s)", level="WARN")
        else:
            write_log(f"Sufficient disk space ({free_gb} GB free, about {required_gb} GB needed)", level="DEBUG")
    except Exception as e:
        write_log(f"Failed to check disk space: {str(e)}", level="WARN")

    # GPU: detect it and decide hardware transcoding for Plex/Jellyfin (before the compose files are built)
    from src.utils.gpu import configure_hw_transcoding
    configure_hw_transcoding(get_metadata().get("selected_services", []))

    # 2. Check for port conflicts based on selected services
    metadata = get_metadata()
    selected_services = metadata.get("selected_services", [])
    
    if selected_services:
        write_log("Auditing active network port mappings...", level="DEBUG")
        from src.apps.loader import get_apps_list
        registry_list = get_apps_list()
        
        resolved_ports = metadata.get("resolved_ports", {})
        conflicts = []
        
        for svc in selected_services:
            reg = next((e for e in registry_list if e.key == svc), None)
            port_num = _effective_port(svc, reg, metadata) if reg else None
            if not port_num:
                continue

            if not _port_in_use(port_num):
                continue

            containers = _containers_publishing(port_num)
            own_name = _own_container_name(reg).lower()
            if any(c.lower() == own_name for c in containers):
                # Re-run: the port is held by this stack's own container.
                write_log(f"Port {port_num} ({svc}) is held by this stack's own container '{own_name}'; not a conflict.", level="DEBUG")
                continue

            owner = get_port_owner(port_num)
            conflicts.append((svc, port_num, owner, containers))

        if conflicts:
            from src.utils.state import set_metadata
            console.print("\n[bold red][!] PORT CONFLICTS DETECTED[/bold red]")
            
            for svc, port_num, owner, containers in conflicts:
                write_log(f"Conflict: Port {port_num} ({svc}) occupied by {owner}", level="WARN")
                
                # 1. Identify container details
                container_name = containers[0] if containers else ""
                is_same_type = container_name and svc.lower() in container_name.lower()

                # Find alternative port: skip ports already assigned in this
                # run and the effective ports of the other selected services.
                reserved = set(resolved_ports.values())
                for other in selected_services:
                    if other == svc:
                        continue
                    other_reg = next((e for e in registry_list if e.key == other), None)
                    if not other_reg:
                        continue
                    other_port = _effective_port(other, other_reg, metadata)
                    if other_port:
                        reserved.add(other_port)
                    if other_reg.port:
                        reserved.add(int(other_reg.port))
                reserved.discard(resolved_ports.get(svc))
                alt_port = _find_alternative_port(port_num, reserved)
                if alt_port is None:
                    msg = (f"No free alternative port found for '{svc}' above {port_num} "
                           f"(tried {MAX_ALT_PORT_TRIES} ports, limit {MAX_PORT}). "
                           f"Free a port or set {svc.upper()}_PORT manually.")
                    write_log(msg, level="ERROR")
                    console.print(f"[bold red][!] {msg}[/bold red]")
                    return False

                # Headless (unattended) mode cannot ask: shift to the free
                # alternative the interactive paths would offer, and record it
                # in resolved_ports so the .env and compose files use it.
                if os.getenv("DS_HEADLESS") == "true" and os.getenv("DS_GUI_MODE") != "true":
                    resolved_ports[svc] = alt_port
                    write_log(f"Headless mode: port {port_num} ({svc}) is occupied by {owner}; shifted {svc} to port {alt_port}.", level="WARN")
                    console.print(f"[✓] Reallocated {svc} to port {alt_port}.", style="green")
                    continue

                resolved_choice = None
                
                if os.getenv("DS_GUI_MODE") == "true":
                    from tkinter import messagebox
                    if is_same_type:
                        gui_choice = messagebox.askyesnocancel(
                            "Port Conflict Detected",
                            f"Port {port_num} is occupied by an existing {svc.upper()} container ('{container_name}').\n\n"
                            f"Click YES to Stop & Replace the existing container.\n"
                            f"Click NO to Coexist (run this new instance on port {alt_port}).\n"
                            f"Click CANCEL to abort installation."
                        )
                        if gui_choice is None:
                            resolved_choice = "cancel"
                        elif gui_choice is True:
                            resolved_choice = "replace"
                        else:
                            resolved_choice = "coexist"
                    else:
                        gui_shift = messagebox.askyesno(
                            "Port Conflict",
                            f"Port {port_num} ({svc}) is occupied by process:\n{owner}\n\n"
                            f"Would you like to automatically switch '{svc}' to port {alt_port}?"
                        )
                        resolved_choice = "coexist" if gui_shift else "cancel"
                else:
                    # CLI prompt
                    if is_same_type:
                        console.print(f"\n[bold yellow][i] Port {port_num} is occupied by an existing {svc.upper()} container ('{container_name}')[/bold yellow]")
                        cli_choice = questionary.select(
                            "What would you like to do?",
                            choices=[
                                questionary.Choice("Stop & Replace the existing container", value="replace"),
                                questionary.Choice("Coexist (Run new instance on a different port)", value="coexist"),
                                questionary.Choice("Cancel installation", value="cancel")
                            ]
                        ).ask()
                        resolved_choice = cli_choice or "cancel"
                    else:
                        console.print(f"\n[bold yellow][!] Port conflict detected on port {port_num} for service '{svc}'[/bold yellow]")
                        console.print(f"Occupant: {owner}")
                        shift = safe_confirm(f"Would you like to automatically switch '{svc}' to port {alt_port}?", default=True)
                        resolved_choice = "coexist" if shift else "cancel"
                
                if resolved_choice == "cancel":
                    write_log("User aborted installation due to port conflicts.", level="INFO")
                    return False
                elif resolved_choice == "replace":
                    write_step(f"Stopping and removing conflicting container '{container_name}'...")
                    try:
                        from src.utils.paths import get_clean_env
                        subprocess.run(["docker", "stop", container_name], env=get_clean_env(), capture_output=True, timeout=60)
                        subprocess.run(["docker", "rm", container_name], env=get_clean_env(), capture_output=True, timeout=60)
                        console.print(f"[✓] Removed container '{container_name}'. Port {port_num} is now available.", style="green")
                    except Exception as e:
                        write_log(f"Failed to remove container: {str(e)}", level="ERROR")
                        # Fallback to coexist
                        resolved_choice = "coexist"
                        
                if resolved_choice == "coexist":
                    resolved_ports[svc] = alt_port
                    write_log(f"Reallocated {svc} to alternative port {alt_port}.", level="INFO")
                    console.print(f"[✓] Reallocated {svc} to port {alt_port}.", style="green")
            
            metadata["resolved_ports"] = resolved_ports
            set_metadata(metadata)
        else:
            write_log("All matching ports are open and available.", level="DEBUG")
            console.print("[✓] All matching ports are open and available", style="green")

    console.print("[✓] Deployment preflight checks completed", style="green")
    return True


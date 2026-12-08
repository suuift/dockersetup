"""Post-deploy smoke-test report.

Probes every selected service after stacking completes: is its container
running (docker inspect / compose ps), does its HTTP endpoint respond on the
resolved port, and (where applicable) did its auto-stitch step succeed. The
result is rendered as a rich table and stored in
``metadata["last_verification"]`` so the GUI can render it later, plus a
PASS/PARTIAL/FAIL summary line suitable for unattended/config-driven runs.
"""

import os
import re
from typing import Any, Dict, List, Optional

from rich.table import Table

from src.utils.logger import write_log, write_step, console
from src.utils.paths import get_clean_env
from src.utils.state import get_metadata, set_metadata

STATUS_OK = "OK"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"
STATUS_INFO = "INFO"

_STATUS_STYLE = {STATUS_OK: "green", STATUS_WARN: "yellow", STATUS_FAIL: "red", STATUS_INFO: "cyan"}

# Stable markers identifying stitch failures that are actually a documented,
# expected one-time manual step rather than a real failure - e.g. Kopia's
# repository has no unattended "create repository" entrypoint hook (see
# src/apps/kopia.py record_failure() call), so it always reports a
# stitch "failure" even on an otherwise-healthy deployment. These should
# surface as an informational action item, not push the run to PARTIAL/FAIL.
_ACTION_NEEDED_MARKERS = [
    "kopia: repository initialization needs one manual step",
    # Tautulli auto-injection needs a Plex account token, which headless/
    # unattended installs legitimately may not have yet.
    "no Plex token available",
    # Plex only auto-configures once the user supplies PLEX_TOKEN (see
    # src/apps/plex.py); a documented one-time step, not a deployment defect.
    "plex: PLEX_TOKEN not set",
    # qBittorrent images generate a random first-boot password; securing it
    # needs the user to read `docker logs` once.
    "docker logs",
    # Seerr's settings API is unreachable until the user signs in once with
    # Plex/Jellyfin - a documented first-run step.
    "requires first sign-in",
    # Free public indexer sites change domains/go down constantly - a failed
    # seed is an external-site condition, not a deployment defect.
    "failed to seed free indexer",
]


def _is_action_needed(failure_msg: str) -> bool:
    return any(marker in failure_msg for marker in _ACTION_NEEDED_MARKERS)


def _resolved_port(svc: str, reg_port: Optional[str], metadata: Dict[str, Any]) -> Optional[int]:
    # Prefer the *_PORT override exported from the deployment .env - probing
    # the default port on a busy host can hit a different app instance.
    try:
        from src.apps.stitch_helpers import port_env_key
        env_val = os.getenv(port_env_key(svc))
        if env_val and env_val.isdigit():
            return int(env_val)
    except Exception:
        pass
    resolved_ports = metadata.get("resolved_ports", {}) or {}
    if svc in resolved_ports:
        try:
            return int(resolved_ports[svc])
        except (TypeError, ValueError):
            pass
    if reg_port and reg_port != "0":
        try:
            return int(reg_port)
        except (TypeError, ValueError):
            pass
    return None


def _container_name(svc: str) -> str:
    """Container name from the plugin's own compose template - it can differ
    from the service key (e.g. qbittorrent -> 'qbit')."""
    try:
        from src.apps.loader import load_apps
        from src.apps.infra_helpers import get_container_name
        app = load_apps().get(svc)
        if app:
            return get_container_name(app)
    except Exception:
        pass
    return svc


def _container_running(svc: str) -> bool:
    """Checks `docker inspect` for a running container using the plugin's
    declared container_name."""
    try:
        import subprocess
        proc = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", _container_name(svc)],
            capture_output=True, text=True, timeout=5, env=get_clean_env()
        )
        if proc.returncode != 0:
            return False
        return proc.stdout.strip().lower() == "true"
    except Exception as e:
        write_log(f"docker inspect failed for '{svc}': {str(e)}", level="DEBUG")
        return False


def _http_responds(port: Optional[int], timeout: int = 2) -> bool:
    if not port:
        return False
    from src.modules.auto_configure import test_port
    return test_port("127.0.0.1", port, timeout=timeout)


def verify_service(svc: str, reg_port: Optional[str], metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Probes a single service and returns a structured result row."""
    running = _container_running(svc)
    port = _resolved_port(svc, reg_port, metadata)
    http_ok = _http_responds(port) if running else False

    stitch_results = metadata.get("auto_config_results", []) or []
    stitch_failures = metadata.get("auto_config_failures", []) or []

    def _owned_by(msg: str) -> bool:
        # Failures belong to the acting service named before the first ':'
        # (or before '->' for "X -> Y" link messages). Substring matching
        # over the whole prose over-attributes (e.g. Seerr's message
        # mentioning "Sonarr/Radarr" is not a sonarr failure). The match is
        # exact: a prefix match let "qBittorrent-VPN: ..." count against
        # qbittorrent. Two real message forms are normalised first: a
        # "<App> library '<name>'" owner (Jellyfin/Plex library creation) and
        # a registry key with a parenthetical suffix ("npm plus (+goaccess)"
        # is reported as "npm plus").
        owner = msg.split(":", 1)[0].split("->", 1)[0].strip().lower()
        owner = re.sub(r"\s+library\s+'.*'$", "", owner)
        s = svc.lower()
        return owner in (s, re.sub(r"\s*\(.*\)$", "", s))

    stitch_ok = any(svc.lower() in r.lower() for r in stitch_results)
    stitch_fail = any(_owned_by(r) for r in stitch_failures if not _is_action_needed(r))
    stitch_action_needed = any(_owned_by(r) for r in stitch_failures if _is_action_needed(r))

    if stitch_action_needed and not stitch_fail:
        # A documented one-time manual step is pending (e.g. Kopia repo init,
        # Seerr sign-in). The service may legitimately be down/unresponsive
        # until the user completes it - report INFO, not WARN/FAIL.
        status, reason = STATUS_INFO, "A documented one-time manual step is required (see auto-configuration log)"
    elif not running:
        status, reason = STATUS_FAIL, "Container is not running"
    elif port and not http_ok:
        status, reason = STATUS_WARN, f"Container running but port {port} did not respond"
    elif stitch_fail:
        status, reason = STATUS_WARN, "Running, but auto-configuration/stitching reported a failure"
    elif stitch_action_needed:
        status, reason = STATUS_INFO, "Running - a documented one-time manual step is required (see auto-configuration log)"
    else:
        status, reason = STATUS_OK, "Running" + (f" (port {port} responding)" if port else "")
        if stitch_ok:
            reason += ", stitched"

    return {
        "service": svc,
        "status": status,
        "reason": reason,
        "container_running": running,
        "port": port,
        "http_ok": http_ok,
    }


def run_verification(selected_services: Optional[List[str]] = None, print_report: bool = True) -> Dict[str, Any]:
    """Probes every selected service and returns/stores the structured
    result. Also renders a rich table + PASS/PARTIAL/FAIL summary unless
    print_report=False (used by callers that only want the data, e.g. GUI)."""
    write_step("Verifying deployment")

    from src.utils.state import export_port_overrides
    export_port_overrides()

    metadata = get_metadata()
    services = selected_services if selected_services is not None else metadata.get("selected_services", [])

    from src.apps.loader import load_apps
    port_by_key = {key: app.port for key, app in load_apps().items()}

    results = []
    for svc in services:
        results.append(verify_service(svc, port_by_key.get(svc), metadata))

    n_ok = sum(1 for r in results if r["status"] == STATUS_OK)
    n_warn = sum(1 for r in results if r["status"] == STATUS_WARN)
    n_fail = sum(1 for r in results if r["status"] == STATUS_FAIL)
    n_info = sum(1 for r in results if r["status"] == STATUS_INFO)

    if not results:
        # Zero services means the deployment never happened - never a PASS.
        summary = "FAIL"
    elif n_fail:
        summary = "FAIL"
    elif n_warn:
        summary = "PARTIAL"
    else:
        summary = "PASS"

    report = {
        "summary": summary,
        "counts": {"ok": n_ok, "warn": n_warn, "fail": n_fail, "info": n_info, "total": len(results)},
        "services": results,
    }

    metadata = get_metadata()
    metadata["last_verification"] = report
    set_metadata(metadata)

    if print_report:
        table = Table(title="Deployment Verification")
        table.add_column("Service")
        table.add_column("Status")
        table.add_column("Reason")
        for r in results:
            style = _STATUS_STYLE.get(r["status"], "white")
            table.add_row(r["service"], f"[{style}]{r['status']}[/{style}]", r["reason"])
        console.print(table)

        summary_style = {"PASS": "green", "PARTIAL": "yellow", "FAIL": "red"}[summary]
        console.print(
            f"\nVerification result: [{summary_style}]{summary}[/{summary_style}] "
            f"({n_ok} OK, {n_warn} warn, {n_fail} fail of {len(results)})",
            style=summary_style
        )

    write_log(f"Verification summary: {summary} (ok={n_ok} warn={n_warn} fail={n_fail})", level="INFO")
    return report

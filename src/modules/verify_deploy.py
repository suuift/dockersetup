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
import subprocess
import time
from typing import Any, Dict, List, Optional

from rich.table import Table

from src.utils.logger import write_log, write_step, console
from src.utils.paths import get_clean_env
from src.utils.state import get_metadata, set_metadata

STATUS_OK = "OK"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"
STATUS_INFO = "INFO"

# Pauses (seconds) between probe rounds. A service that is not up yet gets one
# more probe after each pause, so a slow first boot has sum() = 60 s in total
# before it is reported WARN/FAIL. All services share this budget: each round
# probes every still-pending service once.
VERIFY_BACKOFF_SECONDS = (2, 4, 8, 16, 30)

# Overall wall-clock budget (seconds) for the work verification adds on top of
# one probe per service: retry rounds, backoff pauses and `docker logs` fetches
# all draw on it. Retries stop _LOG_RESERVE_SECONDS before the deadline so the
# FAIL rows can still get their log tail; a log fetch is skipped once the
# deadline has passed and never runs longer than the time left. The first
# probe round is not cut short (every service needs a row).
VERIFY_DEADLINE_SECONDS = 120
_LOG_RESERVE_SECONDS = 15

# Lines of `docker logs` attached to a FAIL row, and the cap per line.
LOG_TAIL_LINES = 20
_LOG_LINE_MAX_CHARS = 300
_LOG_FETCH_TIMEOUT_SECONDS = 10

# Injectable for tests so nothing really waits.
_sleep = time.sleep
_clock = time.monotonic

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


_SECRET_WORDS = r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|credential|claim)s?"
_REDACTED = "[REDACTED]"
# A value: a whole quoted string (spaces included), "Bearer x" / "Basic x", or
# a bare run of non-delimiter characters.
_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|(?:Bearer|Basic)\s+[^\s"',;&]+|[^\s"',;&]+)"""
# key=value / key: value / "key": "value" / ?apikey=value / Authorization: Bearer value
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b[\w.-]*" + _SECRET_WORDS + r"""[\w.-]*["']?\s*[:=]\s*)""" + _VALUE)
# *arr field lists: {"name": "apiKey", "value": "..."} (either order)
_NAME_VALUE_FIELD = re.compile(
    r'(?i)("name"\s*:\s*"[^"]*' + _SECRET_WORDS + r'[^"]*"\s*,\s*"value"\s*:\s*)' + _VALUE)
_VALUE_NAME_FIELD = re.compile(
    r'(?i)("value"\s*:\s*)(' + _VALUE + r')(\s*,\s*"name"\s*:\s*"[^"]*' + _SECRET_WORDS + r'[^"]*")')
# Cookie / Set-Cookie headers: the rest of the line is the value.
_COOKIE_HEADER = re.compile(r"(?i)(\b(?:set-)?cookie2?\s*:[ \t]*)[^\n]+")
# "apikey <value>" with a space separator; the value must contain a digit so
# that ordinary prose ("apikey rejected") is left alone.
_APIKEY_SPACE = re.compile(r"(?i)(\bapi[_-]?key\s+)(?=[\w+/=.-]*\d)[\w+/=.-]{8,}")
# Prose such as qBittorrent's "A temporary password is provided for this
# session: X" - a qualified secret word, then a colon later on the same line.
# Plain words ("Token validation failed: expired") are not secrets.
_SECRET_PROSE = re.compile(
    r"(?i)(\b(?:(?:temporary|generated|initial|default|random|one-time)\s+"
    r"(?:pass(?:word|wd|phrase)|secret|token|api[_-]?key)|"
    r"(?:pass(?:word|wd|phrase)|secret|token|api[_-]?key)\s+(?:is|was))\b[^\n:=]{0,80}?:[ \t]*)[^\s\"',;]+")
_URL_CREDENTIALS = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s/:@]+:)[^\s/@]+(@)")
# Bare JWTs (header.payload.signature).
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]*")
# Bare 32+ character hex strings: *arr API keys and similar tokens. A 64+ digit
# string (container ID, image digest, longer) is an identifier, not a secret.
_LONG_HEX = re.compile(r"(?<!sha256:)\b[0-9a-fA-F]{32,}\b")


def _mask_long_hex(match: "re.Match") -> str:
    return match.group(0) if len(match.group(0)) >= 64 else _REDACTED


def _masked_value(value: str) -> str:
    """[REDACTED] wrapped in the same quotes as `value`, if it had any."""
    return value[0] + _REDACTED + value[0] if value[:1] in ("'", '"') else _REDACTED


def _secret_env_values() -> list:
    """Values of secret-looking environment variables: by name pattern, or
    flagged is_secret in an app's config schema (e.g. TS_AUTHKEY)."""
    names = set()
    try:
        from src.apps.loader import load_apps
        for app in load_apps().values():
            model = getattr(app, "config_model", None)
            for field_name, info in (getattr(model, "model_fields", None) or {}).items():
                if (info.json_schema_extra or {}).get("is_secret"):
                    names.add(field_name)
    except Exception:
        pass
    return [value for name, value in os.environ.items()
            if len(value) >= 6 and (name in names or re.search(_SECRET_WORDS, name, re.IGNORECASE))]


def _mask_after_prefix(match: "re.Match") -> str:
    """Keeps group 1 (key and separator) and masks the rest of the match."""
    return match.group(1) + _masked_value(match.group(0)[len(match.group(1)):])


def redact_secrets(text: str) -> str:
    """Masks passwords, tokens and API keys in container log text before it is
    stored in the metadata or shown. Pattern based (key=value pairs, JSON
    name/value fields, cookies, prose like qBittorrent's temporary password
    line, URL credentials, JWTs, long hex strings) plus the exact values of
    secret-looking environment variables."""
    for value in _secret_env_values():
        text = text.replace(value, _REDACTED)
    text = _COOKIE_HEADER.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _NAME_VALUE_FIELD.sub(_mask_after_prefix, text)
    text = _VALUE_NAME_FIELD.sub(lambda m: m.group(1) + _masked_value(m.group(2)) + m.group(3), text)
    text = _SECRET_ASSIGNMENT.sub(_mask_after_prefix, text)
    text = _APIKEY_SPACE.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _SECRET_PROSE.sub(lambda m: m.group(1) + _REDACTED, text)
    text = _URL_CREDENTIALS.sub(lambda m: m.group(1) + _REDACTED + m.group(2), text)
    text = _JWT.sub(_REDACTED, text)
    return _LONG_HEX.sub(_mask_long_hex, text)


def _docker_logs_tail(svc: str, lines: int = LOG_TAIL_LINES, timeout: float = _LOG_FETCH_TIMEOUT_SECONDS) -> str:
    """Last `lines` lines of `docker logs` for the service's container (stdout
    then stderr), or "" if they cannot be read. Never raises."""
    try:
        proc = subprocess.run(
            ["docker", "logs", "--tail", str(lines), _container_name(svc)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=get_clean_env()
        )
    except Exception as e:
        write_log(f"docker logs failed for '{svc}': {str(e)}", level="DEBUG")
        return ""
    text = redact_secrets((proc.stdout or "") + (proc.stderr or ""))
    tail = text.splitlines()[-lines:]
    return "\n".join(line[:_LOG_LINE_MAX_CHARS] for line in tail)


def _stitch_flags(svc: str, metadata: Dict[str, Any]) -> tuple:
    """(stitch_ok, stitch_fail, stitch_action_needed) for one service."""
    stitch_results = metadata.get("auto_config_results", []) or []
    stitch_failures = metadata.get("auto_config_failures", []) or []

    def _owned_by(msg: str) -> bool:
        # Failures belong to the acting service named before the first ':'
        # (or before '->' for "X -> Y" link messages). Substring matching
        # over the whole prose over-attributes (e.g. Seerr's message
        # mentioning "Sonarr/Radarr" is not a sonarr failure).
        owner = msg.split(":", 1)[0].split("->", 1)[0].strip().lower()
        s = svc.lower()
        return owner == s or owner.startswith(s) or s.startswith(owner)

    stitch_ok = any(svc.lower() in r.lower() for r in stitch_results)
    stitch_fail = any(_owned_by(r) for r in stitch_failures if not _is_action_needed(r))
    stitch_action_needed = any(_owned_by(r) for r in stitch_failures if _is_action_needed(r))
    return stitch_ok, stitch_fail, stitch_action_needed


def _probe(svc: str, reg_port: Optional[str], metadata: Dict[str, Any]) -> Dict[str, Any]:
    """One container + port check."""
    running = _container_running(svc)
    port = _resolved_port(svc, reg_port, metadata)
    http_ok = _http_responds(port) if running else False
    return {"running": running, "port": port, "http_ok": http_ok}


def _needs_retry(svc: str, probe: Dict[str, Any], metadata: Dict[str, Any]) -> bool:
    """Not running or port closed, unless a documented manual step already
    decides the row (INFO regardless of the probe)."""
    if probe["running"] and (not probe["port"] or probe["http_ok"]):
        return False
    _, stitch_fail, stitch_action_needed = _stitch_flags(svc, metadata)
    return not (stitch_action_needed and not stitch_fail)


def _build_row(svc: str, probe: Dict[str, Any], metadata: Dict[str, Any], attempts: int = 1,
               deadline: Optional[float] = None) -> Dict[str, Any]:
    running, port, http_ok = probe["running"], probe["port"], probe["http_ok"]
    stitch_ok, stitch_fail, stitch_action_needed = _stitch_flags(svc, metadata)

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

    row = {
        "service": svc,
        "status": status,
        "reason": reason,
        "container_running": running,
        "port": port,
        "http_ok": http_ok,
        "attempts": attempts,
    }
    if status == STATUS_FAIL:
        left = _LOG_FETCH_TIMEOUT_SECONDS if deadline is None else deadline - _clock()
        if left > 0:
            tail = _docker_logs_tail(svc, timeout=min(_LOG_FETCH_TIMEOUT_SECONDS, left))
            if tail:
                row["logs_tail"] = tail
        else:
            write_log(f"Verification deadline reached; not fetching docker logs for '{svc}'.", level="DEBUG")
    return row


def verify_services(entries: List[tuple], metadata: Dict[str, Any],
                    backoff: Optional[tuple] = None) -> List[Dict[str, Any]]:
    """Probes (svc, reg_port) entries and returns one result row each.

    Services that are not up (container not running, or port closed) are
    re-probed after each pause in `backoff` (default VERIFY_BACKOFF_SECONDS),
    so a slow first boot is not reported as a failure. One shared budget: each
    round pauses once and re-probes every still-pending service. The whole
    thing (retry probes, pauses, docker logs) also stops at
    VERIFY_DEADLINE_SECONDS after the first probe round starts."""
    backoff = VERIFY_BACKOFF_SECONDS if backoff is None else backoff
    deadline = _clock() + VERIFY_DEADLINE_SECONDS
    probe_deadline = deadline - _LOG_RESERVE_SECONDS
    probes = [_probe(svc, reg_port, metadata) for svc, reg_port in entries]
    attempts = [1] * len(entries)
    pending = [i for i, (svc, _) in enumerate(entries) if _needs_retry(svc, probes[i], metadata)]

    for pause in backoff:
        if not pending:
            break
        left = probe_deadline - _clock()
        if left <= 0:
            write_log("Verification deadline reached; reporting the services that are still not up.", level="DEBUG")
            break
        _sleep(min(pause, left))
        still_pending = []
        for n, i in enumerate(pending):
            if _clock() >= probe_deadline:
                still_pending.extend(pending[n:])  # out of time: keep their last result
                break
            svc, reg_port = entries[i]
            probes[i] = _probe(svc, reg_port, metadata)
            attempts[i] += 1
            if _needs_retry(svc, probes[i], metadata):
                still_pending.append(i)
        pending = still_pending

    return [_build_row(svc, probes[i], metadata, attempts[i], deadline) for i, (svc, _) in enumerate(entries)]


def verify_service(svc: str, reg_port: Optional[str], metadata: Dict[str, Any],
                   backoff: Optional[tuple] = None) -> Dict[str, Any]:
    """Probes a single service (with backoff, see verify_services) and returns
    a structured result row."""
    return verify_services([(svc, reg_port)], metadata, backoff)[0]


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

    results = verify_services([(svc, port_by_key.get(svc)) for svc in services], metadata)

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

        for r in results:
            if r.get("logs_tail"):
                console.print(f"\nLast container log lines for {r['service']}:", style="red")
                console.print(r["logs_tail"], style="grey50", markup=False, highlight=False)

        summary_style = {"PASS": "green", "PARTIAL": "yellow", "FAIL": "red"}[summary]
        console.print(
            f"\nVerification result: [{summary_style}]{summary}[/{summary_style}] "
            f"({n_ok} OK, {n_warn} warn, {n_fail} fail of {len(results)})",
            style=summary_style
        )

    write_log(f"Verification summary: {summary} (ok={n_ok} warn={n_warn} fail={n_fail})", level="INFO")
    return report

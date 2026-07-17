"""
Shared helper functions for app stitching (idempotent linking helpers).

Extracted from duplicated logic previously living independently in
prowlarr.py / sonarr.py / radarr.py / lidarr.py / mylar.py /
qbittorrent.py / qbittorrent_vpn.py / sabnzbd.py. Behavior-preserving refactor
plus idempotency (GET-before-POST) and post-link /test verification.
"""
import os
from src.utils.logger import write_log

# Legacy linuxserver/qbittorrent images defaulted to admin/adminadmin on first
# boot. Newer images generate a random password printed to container logs
# instead, so this fallback credential attempt may simply fail there - see
# the stitch_failures message pointing the user at `docker logs <container>`.
LEGACY_QBIT_DEFAULT_PASSWORD = "adminadmin"

# PVR apps that share the same downloadclient / importlist / rootfolder API
# shape used by the helpers below. Mylar has its own, sufficiently different
# API and is intentionally excluded here (see mylar.py).
_PVR_API_META = {
    "sonarr":  {"port": 8989, "api": "v3"},
    "radarr":  {"port": 7878, "api": "v3"},
    "lidarr":  {"port": 8686, "api": "v1"},
}

_stitch_failures = []


def record_failure(message: str):
    """Record a stitching failure to be surfaced in the run summary
    (auto_configure.auto_stitch_services collects these via pop_failures())."""
    _stitch_failures.append(message)
    write_log(f"Stitch failure recorded: {message}", level="WARN")


def pop_failures() -> list:
    """Return and clear all failures recorded since the last call."""
    global _stitch_failures
    failures = list(_stitch_failures)
    _stitch_failures = []
    return failures


_seed_opt_in_cache = None


def get_seed_opt_in() -> bool:
    """
    Single shared prompt for opinionated seeding (free Prowlarr indexers, the
    Radarr StevenLu list, Plex-watchlist search-on-add for sonarr/radarr).
    Cached for the duration of the run so all callers share one answer.
    Headless runs (DS_HEADLESS=true) always seed, matching prior behavior.
    """
    global _seed_opt_in_cache
    if _seed_opt_in_cache is not None:
        return _seed_opt_in_cache

    if os.getenv("DS_HEADLESS") == "true":
        _seed_opt_in_cache = True
        return True

    cached_env = os.environ.get("DS_SEED_OPT_IN")
    if cached_env is not None:
        _seed_opt_in_cache = cached_env == "true"
        return _seed_opt_in_cache

    try:
        from src.utils.logger import safe_confirm
        answer = safe_confirm("Seed recommended indexers and auto-download lists?", default=True)
    except Exception:
        answer = True

    _seed_opt_in_cache = bool(answer)
    os.environ["DS_SEED_OPT_IN"] = "true" if answer else "false"
    return _seed_opt_in_cache


def get_existing_names(list_url: str, rest_invoker) -> set:
    """Names already configured at an additive list-style REST endpoint, so
    re-running the wizard doesn't create duplicate entries. Promoted from
    the copy that used to live only in prowlarr.py."""
    try:
        existing = rest_invoker(list_url, method="GET")
        if isinstance(existing, list):
            return {item.get("name", "").lower() for item in existing if isinstance(item, dict)}
    except Exception as e:
        write_log(f"Could not list existing entries at {list_url.split('?')[0]}: {str(e)}", level="DEBUG")
    return set()


def resolve_port(app_key: str, default_port: int) -> int:
    """Resolve the effective port for an app: {APP_KEY}_PORT env var if set
    and numeric, otherwise the app's declared default port."""
    env_key = f"{app_key.replace('-', '_').upper()}_PORT"
    env_port = os.getenv(env_key)
    if env_port and env_port.isdigit():
        return int(env_port)
    return int(default_port)


def stitch_arr_auth(app_name: str, base_url: str, headers: dict, rest_invoker, results: list, rename_field: str = None):
    """
    Shared X-Api-Key + authenticationMethod:external + optional renaming-rule
    pattern duplicated across sonarr/radarr/lidarr/mylar.
    """
    from src.utils.logger import write_step
    write_step(f"Injecting Authentication for {app_name}...")
    try:
        current_config = rest_invoker(f"{base_url}/config/host", method="GET", headers=headers)
        if current_config:
            current_config["authenticationMethod"] = "external"
            rest_invoker(f"{base_url}/config/host", method="PUT", json_payload=current_config, headers=headers)
            results.append(f"Configured {app_name} with external authentication")
    except Exception as e:
        write_log(f"Failed to inject auth for {app_name}: {str(e)}", level="WARN")

    if rename_field:
        try:
            naming_config = rest_invoker(f"{base_url}/config/naming", method="GET", headers=headers)
            if naming_config:
                naming_config[rename_field] = True
                rest_invoker(f"{base_url}/config/naming", method="PUT", json_payload=naming_config, headers=headers)
                results.append(f"Enabled renaming rules for {app_name}")
        except Exception as e:
            write_log(f"Failed to enable renaming for {app_name}: {str(e)}", level="WARN")


def ensure_root_folder(base_url: str, headers: dict, rest_invoker, path: str, results: list, app_name: str, name: str = None):
    """GET-before-POST root folder creation so re-runs don't duplicate entries."""
    try:
        existing = rest_invoker(f"{base_url}/rootfolder", method="GET", headers=headers)
        if isinstance(existing, list) and any(
            isinstance(item, dict) and item.get("path") == path for item in existing
        ):
            write_log(f"{app_name} root folder '{path}' already configured; skipping.", level="DEBUG")
            return
    except Exception as e:
        write_log(f"Could not list existing root folders for {app_name}: {str(e)}", level="DEBUG")

    payload = {"path": path}
    if name:
        payload["name"] = name
    try:
        rest_invoker(f"{base_url}/rootfolder", method="POST", json_payload=payload, headers=headers)
        results.append(f"Configured default root path '{path}' for {app_name}")
    except Exception as e:
        write_log(f"Failed to configure root folder for {app_name}: {str(e)}", level="DEBUG")


def ensure_import_list(base_url: str, headers: dict, rest_invoker, payload: dict, results: list, app_name: str, success_msg: str = None) -> bool:
    """GET-before-POST import list creation, keyed by name (case-insensitive)."""
    list_name = payload.get("name", "")
    try:
        existing_lists = rest_invoker(f"{base_url}/importlist", method="GET", headers=headers)
        if isinstance(existing_lists, list) and any(
            isinstance(item, dict) and item.get("name", "").lower() == list_name.lower() for item in existing_lists
        ):
            write_log(f"{app_name} import list '{list_name}' already configured; skipping.", level="DEBUG")
            return True
    except Exception as e:
        write_log(f"Could not list existing import lists for {app_name}: {str(e)}", level="DEBUG")

    try:
        rest_invoker(f"{base_url}/importlist", method="POST", json_payload=payload, headers=headers)
        results.append(success_msg or f"Configured import list '{list_name}' for {app_name}")
        return True
    except Exception as e:
        write_log(f"Failed to configure import list '{list_name}' for {app_name}: {str(e)}", level="WARN")
        return False


def link_download_client_to_pvrs(client_name: str, client_host: str, client_port: int,
                                  extra_fields: list, implementation: str, config_contract: str,
                                  keys: dict, rest_invoker, results: list, pvr_apps=None):
    """
    Shared idempotent download-client linking loop, previously triplicated
    across qbittorrent.py / qbittorrent_vpn.py / sabnzbd.py. GET-before-POST
    by name, then verifies the link with the PVR's /downloadclient/test
    endpoint (test failures are recorded but never fail the whole run).
    """
    if pvr_apps is None:
        pvr_apps = list(_PVR_API_META.keys())

    for app in pvr_apps:
        if app not in keys or app not in _PVR_API_META:
            continue
        meta = _PVR_API_META[app]
        pvr_port = resolve_port(app, meta["port"])
        api_v = meta["api"]
        api_key = keys[app]
        list_url = f"http://localhost:{pvr_port}/api/{api_v}/downloadclient?apikey={api_key}"
        test_url = f"http://localhost:{pvr_port}/api/{api_v}/downloadclient/test?apikey={api_key}"

        existing = get_existing_names(list_url, rest_invoker)
        if client_name.lower() in existing:
            write_log(f"{app} already linked to {client_name}; skipping.", level="DEBUG")
            continue

        payload = {
            "enable": True,
            "priority": 1,
            "name": client_name,
            "implementation": implementation,
            "configContract": config_contract,
            "fields": [
                {"name": "host", "value": client_host},
                {"name": "port", "value": client_port},
            ] + extra_fields,
        }

        try:
            rest_invoker(list_url, method="POST", json_payload=payload)
            results.append(f"Connected {client_name} to {app}")
        except Exception as e:
            write_log(f"Failed to connect {client_name} to {app}: {str(e)}", level="WARN")
            record_failure(f"{client_name} -> {app}: link failed ({str(e)})")
            continue

        try:
            rest_invoker(test_url, method="POST", json_payload=payload)
        except Exception as e:
            record_failure(f"{client_name} -> {app}: post-link connectivity test failed ({str(e)})")


def stitch_qbittorrent(app, keys: dict, rest_invoker, results: list, qbit_host: str, client_name: str):
    """
    Shared qBittorrent stitching used by both qbittorrent.py and
    qbittorrent_vpn.py (the two are ~95% identical): secures the web UI
    credentials, then links the client into sonarr/radarr/lidarr.
    """
    from src.utils.logger import write_step
    from src.utils.state import get_metadata
    import json
    import requests

    if app.key not in keys:
        return

    metadata = get_metadata()
    selected = metadata.get("selected_services", [])
    sso_enabled = any(provider in selected for provider in ["authelia", "authentik"])
    tier = os.getenv("DEPLOY_TIER", "1")
    http_user = os.getenv("HTTP_USERNAME", "admin")
    http_pass = os.getenv("HTTP_PASSWORD", "")

    if sso_enabled:
        write_log("Skipping qBittorrent credentials injection (delegated to SSO gateway).", level="DEBUG")
        results.append("qBittorrent configured with default credentials (delegated to SSO gateway)")
    elif tier == "1":
        write_log("Skipping qBittorrent credentials injection for minimal installation.", level="DEBUG")
        results.append("qBittorrent configured with default credentials")
    else:
        qbit_port = resolve_port(app.key, app.port)
        write_step(f"Injecting Authentication for {app.name}...")

        creds_to_try = [
            {"u": http_user, "p": http_pass},
            {"u": "admin", "p": LEGACY_QBIT_DEFAULT_PASSWORD},
        ]

        login_success = False
        qbit_session = requests.Session()

        for cred in creds_to_try:
            try:
                payload = {"username": cred["u"], "password": cred["p"]}
                res = qbit_session.post(
                    f"http://localhost:{qbit_port}/api/v2/auth/login",
                    data=payload,
                    timeout=5,
                    verify=False,
                )
                if res.text.strip() == "Ok.":
                    login_success = True
                    break
            except Exception:
                pass

        if login_success:
            try:
                prefs = {"web_ui_username": http_user, "web_ui_password": http_pass}
                qbit_session.post(
                    f"http://localhost:{qbit_port}/api/v2/app/setPreferences",
                    data={"json": json.dumps(prefs)},
                    timeout=5,
                    verify=False,
                )
                results.append("Secured qBittorrent with management credentials")
            except Exception as e:
                write_log(f"Failed to set qBittorrent preferences: {str(e)}", level="WARN")
        else:
            record_failure(
                f"{app.name}: could not log in with configured or legacy default (admin/adminadmin) "
                f"credentials. Check `docker logs {qbit_host}` for a generated first-boot password "
                f"and set HTTP_PASSWORD accordingly, or configure it manually."
            )

    link_user = http_user if not sso_enabled and tier != "1" else "admin"
    link_pass = http_pass if not sso_enabled and tier != "1" else LEGACY_QBIT_DEFAULT_PASSWORD

    link_download_client_to_pvrs(
        client_name=client_name,
        client_host=qbit_host,
        client_port=8081,
        extra_fields=[
            {"name": "username", "value": link_user},
            {"name": "password", "value": link_pass},
            {"name": "movieCategory", "value": "movies"},
            {"name": "tvCategory", "value": "tv"},
        ],
        implementation="Qbittorrent",
        config_contract="QbittorrentSettings",
        keys=keys,
        rest_invoker=rest_invoker,
        results=results,
        pvr_apps=["sonarr", "radarr", "lidarr"],
    )

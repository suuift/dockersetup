"""
Shared helper functions for app stitching (idempotent linking helpers).

Extracted from duplicated logic previously living independently in
prowlarr.py / sonarr.py / radarr.py / lidarr.py / mylar.py /
qbittorrent.py / qbittorrent_vpn.py / sabnzbd.py. Behavior-preserving refactor
plus idempotency (GET-before-POST) and post-link /test verification.
"""
import os
import re
from src.utils.logger import write_log
from src.utils.redaction import redact_secrets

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
    (auto_configure.auto_stitch_services collects these via pop_failures()).
    The message is redacted first: exception text from REST calls routinely
    embeds the request URL, including `?apikey=<key>`."""
    message = redact_secrets(message)
    _stitch_failures.append(message)
    write_log(f"Stitch failure recorded: {message}", level="WARN")


_retry_pass = False


def set_retry_pass(value: bool) -> None:
    """Marks the second stitching pass (auto_configure sets it around the
    retry). Plugins must not prompt the user or add prompted entries again
    while it is set."""
    global _retry_pass
    _retry_pass = bool(value)


def is_retry_pass() -> bool:
    return _retry_pass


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


def set_seed_opt_in(value: bool) -> None:
    """Records the answer up front (the GUI's seed checkbox) instead of
    prompting. Sets the shared cache directly, which get_seed_opt_in() checks
    before DS_HEADLESS (the GUI always runs headless, so without this an
    opt-out could never take effect), and mirrors it into DS_SEED_OPT_IN."""
    global _seed_opt_in_cache
    _seed_opt_in_cache = bool(value)
    os.environ["DS_SEED_OPT_IN"] = "true" if value else "false"


def get_existing_items(list_url: str, rest_invoker) -> dict:
    """Entries already configured at an additive list-style REST endpoint,
    keyed by lower-cased name (value: the server's own object). Empty when the
    list cannot be read."""
    try:
        existing = rest_invoker(list_url, method="GET")
        if isinstance(existing, list):
            return {item.get("name", "").lower(): item for item in existing if isinstance(item, dict)}
    except Exception as e:
        write_log(f"Could not list existing entries at {list_url.split('?')[0]}: {str(e)}", level="DEBUG")
    return {}


def get_existing_names(list_url: str, rest_invoker) -> set:
    """Names already configured at an additive list-style REST endpoint, so
    re-running the wizard doesn't create duplicate entries. Promoted from
    the copy that used to live only in prowlarr.py."""
    return set(get_existing_items(list_url, rest_invoker))


def run_link_test(test_url: str, resource: dict, rest_invoker, description: str) -> bool:
    """POST a full resource object to an *arr /test endpoint. A failure is
    recorded (never raised). Used for freshly created entries and for entries
    that already existed, so a re-run or a second stitching pass cannot hide a
    link that still does not work."""
    try:
        rest_invoker(test_url, method="POST", json_payload=resource)
        return True
    except Exception as e:
        record_failure(f"{description}: post-link connectivity test failed ({str(e)})")
        return False


def port_env_key(app_key: str) -> str:
    """Canonical derivation of an app's host-port override env-var name from
    its app key, e.g. "sonarr" -> "SONARR_PORT", "npm plus (+goaccess)" ->
    "NPM_PLUS_PORT". Every call site that needs to read/write a *_PORT
    override should derive the name via this function so they all agree.
    """
    key = app_key.replace(" (+goaccess)", "")
    key = re.sub(r"[^A-Za-z0-9]+", "_", key)
    key = key.strip("_").upper()
    return f"{key}_PORT"


def resolve_port(app_key: str, default_port: int) -> int:
    """Resolve the effective port for an app: {APP_KEY}_PORT env var if set
    and numeric, otherwise the app's declared default port."""
    env_key = port_env_key(app_key)
    env_port = os.getenv(env_key)
    if env_port and env_port.isdigit():
        return int(env_port)
    return int(default_port)


def resolve_quality_profile_id(base_url: str, headers: dict, rest_invoker, preferred_names=None) -> int:
    """
    Fetch quality profiles from an *arr (GET /qualityprofile) and pick one by
    a preferred-name list (case-insensitive substring match), falling back to
    the first profile returned, and finally to 1 if the call fails entirely.
    Replaces hardcoded qualityProfileId/activeProfileId=1 across plugins.
    """
    if preferred_names is None:
        preferred_names = ["HD-1080p", "HD - 720p/1080p", "Any"]
    try:
        profiles = rest_invoker(f"{base_url}/qualityprofile", method="GET", headers=headers)
        if isinstance(profiles, list) and profiles:
            for wanted in preferred_names:
                for profile in profiles:
                    if isinstance(profile, dict) and wanted.lower() in str(profile.get("name", "")).lower():
                        return profile.get("id", 1)
            first = profiles[0]
            if isinstance(first, dict) and "id" in first:
                return first["id"]
    except Exception as e:
        write_log(f"Could not resolve quality profile at {base_url}: {str(e)}", level="DEBUG")
    return 1


def ensure_media_server_notification(base_url: str, headers: dict, rest_invoker, results: list, app_name: str,
                                      server_kind: str, server_host: str, server_port: int, token_or_key: str,
                                      use_ssl: bool = False):
    """
    Idempotent (by name) Plex/Emby(Jellyfin) media-server-connection creation
    under an *arr's /notification endpoint, so imports trigger a library
    refresh. server_kind is "plex" or "jellyfin".
    """
    if not token_or_key:
        return
    name = f"{server_kind.title()} (Auto)"
    try:
        existing = rest_invoker(f"{base_url}/notification", method="GET", headers=headers)
        if isinstance(existing, list) and any(
            isinstance(item, dict) and item.get("name", "").lower() == name.lower() for item in existing
        ):
            write_log(f"{app_name} already has a {server_kind} notification connection; skipping.", level="DEBUG")
            return
    except Exception as e:
        write_log(f"Could not list existing notifications for {app_name}: {str(e)}", level="DEBUG")

    if server_kind == "plex":
        implementation = "PlexServer"
        config_contract = "PlexServerSettings"
        fields = [
            {"name": "host", "value": server_host},
            {"name": "port", "value": server_port},
            {"name": "useSsl", "value": use_ssl},
            {"name": "authToken", "value": token_or_key},
        ]
    else:
        implementation = "Emby"
        config_contract = "EmbySettings"
        fields = [
            {"name": "host", "value": server_host},
            {"name": "port", "value": server_port},
            {"name": "useSsl", "value": use_ssl},
            {"name": "apiKey", "value": token_or_key},
        ]

    payload = {
        "name": name,
        "onGrab": False,
        "onDownload": True,
        "onUpgrade": True,
        "onRename": True,
        "onHealthIssue": False,
        "supportsOnGrab": True,
        "supportsOnDownload": True,
        "supportsOnUpgrade": True,
        "supportsOnRename": True,
        "supportsOnHealthIssue": False,
        "implementation": implementation,
        "configContract": config_contract,
        "fields": fields,
    }
    try:
        rest_invoker(f"{base_url}/notification", method="POST", json_payload=payload, headers=headers)
        results.append(f"Connected {app_name} to {server_kind.title()} for library refresh notifications")
    except Exception as e:
        write_log(f"Failed to connect {app_name} to {server_kind}: {str(e)}", level="WARN")
        record_failure(f"{app_name} -> {server_kind}: notification link failed ({str(e)})")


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


def ensure_import_list(base_url: str, headers: dict, rest_invoker, payload: dict, results: list, app_name: str, success_msg: str = None,
                       record_on_failure: bool = False) -> bool:
    """GET-before-POST import list creation, keyed by name (case-insensitive).
    record_on_failure=True also records a stitch failure (shown in the run
    report) when the list cannot be created; callers with fallback payloads
    leave it off."""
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
        if record_on_failure:
            record_failure(f"{app_name}: import list '{list_name}' could not be configured ({str(e)})")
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

        existing = get_existing_items(list_url, rest_invoker)
        if client_name.lower() in existing:
            # Check-before-create must not skip the connectivity test: a
            # persistent failure has to stay recorded on a re-run / retry.
            write_log(f"{app} already linked to {client_name}; testing the existing link.", level="DEBUG")
            run_link_test(test_url, existing[client_name.lower()], rest_invoker,
                          f"{client_name} -> {app}")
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
            created = rest_invoker(list_url, method="POST", json_payload=payload)
            results.append(f"Connected {client_name} to {app}")
        except Exception as e:
            write_log(f"Failed to connect {client_name} to {app}: {str(e)}", level="WARN")
            record_failure(f"{client_name} -> {app}: link failed ({str(e)})")
            continue

        # /test validates a full resource object - use the server's own
        # created object (with id/defaults), not the creation payload.
        test_payload = created if isinstance(created, dict) and created.get("id") else payload
        run_link_test(test_url, test_payload, rest_invoker, f"{client_name} -> {app}")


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

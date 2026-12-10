"""
Shared helper functions for app stitching (idempotent linking helpers).

Extracted from duplicated logic previously living independently in
prowlarr.py / sonarr.py / radarr.py / lidarr.py / mylar.py /
qbittorrent.py / qbittorrent_vpn.py / sabnzbd.py. Behavior-preserving refactor
plus idempotency (GET-before-POST) and post-link /test verification.
"""
import base64
import hashlib
import os
import re
import subprocess
import time
from src.utils.logger import write_log
from src.utils.redaction import redact_secrets

# Legacy linuxserver/qbittorrent images defaulted to admin/adminadmin on first
# boot. Newer images generate a random password printed to container logs
# instead, so this fallback credential attempt may simply fail there - see
# the stitch_failures message pointing the user at `docker logs <container>`.
LEGACY_QBIT_DEFAULT_PASSWORD = "adminadmin"

# Written next to qBittorrent's config the first time we seed the web-UI
# credentials. qBittorrent rewrites qBittorrent.conf on every exit (comments
# included), so the marker lives in a separate file; once it exists we never
# seed again, whatever the user later does to the conf.
QBIT_SEED_MARKER = ".dockersetup-qbit-seeded"

# linuxserver/qbittorrent copies this file (/defaults/qBittorrent.conf) into
# /config/qBittorrent/ only when the file is missing, so a seeded conf has to
# carry the same defaults.
_QBIT_DEFAULT_CONF = r"""[AutoRun]
enabled=false
program=

[LegalNotice]
Accepted=true

[Preferences]
Connection\UPnP=false
Connection\PortRangeMin=6881
Downloads\SavePath=/downloads/
Downloads\ScanDirsV2=@Variant(\0\0\0\x1c\0\0\0\0)
Downloads\TempPath=/downloads/incomplete/
WebUI\Address=*
WebUI\ServerDomains=*
"""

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


def read_existing_items(list_url: str, rest_invoker):
    """Like get_existing_items, but None when the list cannot be read, so "nothing
    there" and "could not look" stay apart."""
    try:
        existing = rest_invoker(list_url, method="GET")
        if isinstance(existing, list):
            return {item.get("name", "").lower(): item for item in existing if isinstance(item, dict)}
    except Exception as e:
        write_log(f"Could not list existing entries at {list_url.split('?')[0]}: {str(e)}", level="DEBUG")
    return None


def get_existing_items(list_url: str, rest_invoker) -> dict:
    """Entries already configured at an additive list-style REST endpoint,
    keyed by lower-cased name (value: the server's own object). Empty when the
    list cannot be read."""
    return read_existing_items(list_url, rest_invoker) or {}


def relink_requested() -> bool:
    """True for a run started with --relink: links a user deleted are created again."""
    return os.environ.get("DS_RELINK") == "true"


def link_recorded(link: str) -> bool:
    """True when metadata links_created lists `link` ("qBittorrent->sonarr"): setup
    created it, or found it there, on an earlier run."""
    from src.utils.state import get_metadata
    created = get_metadata().get("links_created")
    return isinstance(created, list) and link.lower() in {str(x).lower() for x in created}


def record_link(link: str):
    """Remember that `link` exists because of setup, so a later run can tell a link
    the user deleted from one that was never made."""
    from src.utils.state import get_metadata, set_metadata
    if link_recorded(link):
        return
    metadata = dict(get_metadata())
    metadata["links_created"] = list(metadata.get("links_created") or []) + [link]
    set_metadata(metadata)


def link_left_alone(link: str, results: list) -> bool:
    """True when `link` is missing in the app although setup made it before: the user
    removed it, so it stays removed (--relink creates it again)."""
    if relink_requested() or not link_recorded(link):
        return False
    write_log(f"{link} was removed in the app; leaving it (run with --relink to create it again).", level="INFO")
    results.append(f"{link}: removed in the app, left as is (run with --relink to create it again)")
    return True


# Apps whose links live in a config file setup writes, not in the other app. Their
# links_created entries ("recyclarr->sonarr") are not download clients or Prowlarr
# applications, so the link probe (current_state) leaves them out.
CONFIG_FILE_LINK_SOURCES = ("recyclarr", "unpackerr", "notifiarr", "homepage", "cross-seed", "autobrr", "cleanuparr", "mylar")


def _tracked_metadata(deploy_dir: str):
    """Metadata of the deployment in `deploy_dir`, or None when .metadata.json belongs to
    another folder (a test or script handing stitching a scratch dir): nothing is recorded
    then, so a config file is only ever created, never refreshed."""
    from src.utils.state import get_metadata, get_metadata_path
    here = os.path.normcase(os.path.abspath(deploy_dir))
    if os.path.normcase(os.path.abspath(os.path.dirname(get_metadata_path()))) != here:
        return None
    return get_metadata()


def _record_generated(app: str, rel_path: str, digest: str):
    from src.utils.state import get_metadata, set_metadata
    metadata = dict(get_metadata())
    generated = dict(metadata.get("generated_configs") or {})
    files = dict(generated.get(app) or {})
    files[rel_path] = digest
    generated[app] = files
    metadata["generated_configs"] = generated
    set_metadata(metadata)


def placeholder_key(app: str) -> str:
    """Stand-in for an API key that does not exist yet (the app has not started): config
    files written before the containers start carry it until the stitching after start
    rewrites the file with the real key."""
    return f"PENDING_{app.upper()}_API_KEY"


def _written_this_run(path: str) -> bool:
    """True when `path` was written at or after this deploy run started (auto_configure.
    mark_run_start; the process start until a run begins): no earlier run and no user edit
    from before this run can have made it, so it is something an image generated when its
    container started (or a file nothing else owns yet)."""
    from src.modules.auto_configure import _PROCESS_START  # looked up per call (tests move it)
    try:
        return os.path.getmtime(path) >= _PROCESS_START
    except OSError:
        return False


def entries_run_would_drop(deploy_dir: str, rel_path: str, apps, keys: dict) -> list:
    """Of `apps` (app keys), those that are selected and have no key in `keys` this run but that the
    generated file `rel_path` already lists with a real key (an entry for the app, not the PENDING_
    placeholder written before start). Rewriting the file from `keys` would drop those entries, so
    a generator that sees any keeps the file as it is until the key is back (a restart, a Prowlarr
    that does not answer yet: the next run has it)."""
    from src.utils.state import get_metadata
    try:
        with open(os.path.join(deploy_dir, *rel_path.split("/")), "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    selected = get_metadata().get("selected_services", [])
    return [app for app in apps
            if app in selected and not keys.get(app)
            and f"http://{app}:" in text and placeholder_key(app) not in text]


def keep_config_for_missing_keys(label: str, file_name: str, dropped, what: str = "key") -> None:
    """Records that a generator kept `file_name` as it is because `dropped` (app keys) have no
    `what` this run and rewriting would lose their entries. It is a stitching failure (shown in
    the run summary, and the app is retried once, which fixes a key that was only slow to arrive),
    not a silent log line. Names the apps only: no key or file content."""
    names = ", ".join(dropped)
    record_failure(f"{label}: no {names} {what} this run; kept {file_name} as it is, so its "
                   f"{names} entries stay. Run DockerSetup again once those apps are running.")


def write_tracked_config(app: str, deploy_dir: str, rel_path: str, content: str, results: list,
                         label: str, links=(), create_only: bool = False) -> str:
    """Writes a config file setup generates for `app` without ever overwriting a user's edit.
    The SHA-256 of what was written is kept in metadata generated_configs[app][rel_path].
      - absent: created (unless we wrote it before and the user deleted it; --relink creates it)
      - identical to `content`: left, the digest is recorded
      - differs, but still exactly what we wrote last time: rewritten (the user did not touch it)
      - differs otherwise (edited, or from before digests were kept): left alone, except an
        untracked file (no digest recorded) written at or after this process started: an image
        generated it when its container started, so it is replaced. A file whose digest differs
        from the recorded one is never replaced.
    `create_only` (config files written before the containers start): an existing file is
    left as it is, whatever it holds.
    `links` ("recyclarr->sonarr") are recorded in links_created whenever the file holds them.
    Returns "created", "updated", "unchanged" or "left". The content is never logged: it holds keys."""
    path = os.path.join(deploy_dir, *rel_path.split("/"))
    data = content.encode("utf-8")
    new_digest = hashlib.sha256(data).hexdigest()
    metadata = _tracked_metadata(deploy_dir)
    recorded = ((metadata or {}).get("generated_configs") or {}).get(app, {}).get(rel_path)

    outcome = "created"
    if os.path.exists(path):
        if create_only:
            return "left"
        try:
            with open(path, "rb") as f:
                current = f.read()
        except OSError as e:
            write_log(f"Could not read {rel_path}: {str(e)}", level="DEBUG")
            return "left"
        current_digest = hashlib.sha256(current).hexdigest()
        if current_digest == new_digest:
            outcome = "unchanged"
        elif recorded == current_digest:
            outcome = "updated"
        elif metadata is not None and recorded is None and _written_this_run(path):
            write_log(f"{rel_path} was generated after this run started (by the image); replacing it.", level="DEBUG")
            outcome = "updated"
        else:
            write_log(f"{rel_path} was changed by hand (or is not ours); leaving it untouched.", level="DEBUG")
            return "left"
    elif recorded and not relink_requested():
        write_log(f"{rel_path} was removed; leaving it (run with --relink to create it again).", level="INFO")
        results.append(f"{rel_path}: removed by hand, left as is (run with --relink to create it again)")
        return "left"

    if outcome != "unchanged":
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        except OSError as e:
            write_log(f"Could not write {rel_path}: {redact_secrets(str(e))}", level="WARN")
            return "left"
        results.append(f"{'Updated' if outcome == 'updated' else 'Generated'} {label}")
    if metadata is not None:
        if recorded != new_digest:
            _record_generated(app, rel_path, new_digest)
        for link in links:
            record_link(link)
    return outcome


# Apps whose image writes a default config file when its container starts and none exists
# (cross-seed's config.js; Unpackerr and Notifiarr likely do too - unverified). Setup writes
# the file first, before deploy_stacks starts anything.
PRESTART_CONFIG_APPS = ("cross-seed", "unpackerr", "notifiarr")


def write_prestart_configs(deploy_dir: str, selected: list) -> list:
    """Creates the config files of the selected PRESTART_CONFIG_APPS that are still missing,
    with placeholder keys, before any container is started by this run. Existing files are
    never touched; the stitching after start fills in the real keys (the digest recorded here
    lets it rewrite the file). A failure is logged, never raised."""
    from src.apps.loader import load_apps
    results = []
    wanted = {str(svc).lower() for svc in selected or []}
    apps = load_apps()
    for key in PRESTART_CONFIG_APPS:
        app = apps.get(key)
        if key not in wanted or app is None or not hasattr(app, "prestart_config"):
            continue
        try:
            results.extend(app.prestart_config(deploy_dir, list(selected)))
        except Exception as e:
            write_log(f"{key}: could not write its config file before start: {redact_secrets(str(e))}", level="WARN")
    return results


def wait_for_service_quietly(name: str, port: int, max_timeout_seconds: int = 120) -> bool:
    """Waits for a keyless app's web port before its API is used; False when it never answered
    (the calls after it then fail and are recorded, which triggers the second pass)."""
    try:
        from src.modules.auto_configure import wait_for_service
        return wait_for_service(name, port, max_timeout_seconds=max_timeout_seconds)
    except Exception as e:
        write_log(f"{name}: readiness wait failed: {str(e)}", level="DEBUG")
        return False


def restart_container(container: str) -> bool:
    """`docker restart <container>` so an app picks up a config file written after it started."""
    return _docker_lifecycle("restart", container)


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


def _setting_handled(app_name: str, field: str) -> bool:
    """True once a setup run has dealt with this app setting (applied it, or
    found the user's own choice there). From then on it is the user's."""
    from src.utils.state import get_metadata
    applied = get_metadata().get("applied_settings")
    return isinstance(applied, dict) and field in (applied.get(app_name) or {})


def _mark_setting_handled(app_name: str, field: str, value):
    from src.utils.state import get_metadata, set_metadata
    metadata = dict(get_metadata())
    applied = dict(metadata.get("applied_settings") or {})
    app_settings = dict(applied.get(app_name) or {})
    app_settings[field] = value
    applied[app_name] = app_settings
    metadata["applied_settings"] = applied
    set_metadata(metadata)


def _predates_records(app_name: str) -> bool:
    """True for an app an earlier run, from before applied_settings existed,
    already stitched (auto_configure marks it in metadata legacy_apps). Its
    current settings are the user's: they are recorded as found and never
    changed. An app that run did not reach (unreachable now) records nothing
    and stays marked, so a later run treats it the same way."""
    from src.utils.state import get_metadata
    return str(app_name).lower() in {str(a).lower() for a in get_metadata().get("legacy_apps") or []}


# authenticationMethod values meaning "login not set up yet" (the app default);
# the API sends the enum name, older builds the number.
_AUTH_DEFAULT = (None, "", "none", 0)
_AUTH_EXTERNAL = ("external", 3)


def stitch_arr_auth(app_name: str, base_url: str, headers: dict, rest_invoker, results: list, rename_field: str = None):
    """
    Shared X-Api-Key + authenticationMethod:external + optional renaming-rule
    pattern duplicated across sonarr/radarr/lidarr/mylar.

    First setup only (a deployment from before these records existed is only
    recorded, never changed): the login mode is set to external while it is still at
    the app default, and renaming is enabled once. A user's own choice
    (Forms/Basic login, renaming switched off) is never overwritten on a
    re-run; metadata applied_settings records what setup already handled.
    """
    from src.utils.logger import write_step
    write_step(f"Injecting Authentication for {app_name}...")
    try:
        if _setting_handled(app_name, "authenticationMethod"):
            write_log(f"{app_name} login mode was already handled by an earlier run; leaving it.", level="DEBUG")
        else:
            current_config = rest_invoker(f"{base_url}/config/host", method="GET", headers=headers)
            if current_config:
                method = current_config.get("authenticationMethod")
                if isinstance(method, str):
                    method = method.strip().lower()
                if _predates_records(app_name) and method not in _AUTH_EXTERNAL:
                    write_log(f"{app_name} was set up by an earlier version; recording its login mode ({method}) and leaving it.", level="INFO")
                    _mark_setting_handled(app_name, "authenticationMethod", "none" if method in _AUTH_DEFAULT else str(method))
                elif method in _AUTH_DEFAULT:
                    current_config["authenticationMethod"] = "external"
                    rest_invoker(f"{base_url}/config/host", method="PUT", json_payload=current_config, headers=headers)
                    results.append(f"Configured {app_name} with external authentication")
                    _mark_setting_handled(app_name, "authenticationMethod", "external")
                elif method in _AUTH_EXTERNAL:
                    _mark_setting_handled(app_name, "authenticationMethod", "external")
                else:
                    write_log(f"{app_name} already uses its own login mode ({method}); leaving it.", level="INFO")
                    _mark_setting_handled(app_name, "authenticationMethod", str(method))
    except Exception as e:
        write_log(f"Failed to inject auth for {app_name}: {str(e)}", level="WARN")

    if rename_field:
        try:
            if _setting_handled(app_name, rename_field):
                write_log(f"{app_name} renaming setting was already handled by an earlier run; leaving it.", level="DEBUG")
            else:
                naming_config = rest_invoker(f"{base_url}/config/naming", method="GET", headers=headers)
                if naming_config:
                    if not naming_config.get(rename_field) and not _predates_records(app_name):
                        naming_config[rename_field] = True
                        rest_invoker(f"{base_url}/config/naming", method="PUT", json_payload=naming_config, headers=headers)
                        results.append(f"Enabled renaming rules for {app_name}")
                    _mark_setting_handled(app_name, rename_field, bool(naming_config.get(rename_field)))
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

        listing = read_existing_items(list_url, rest_invoker)
        existing = listing or {}
        link = f"{client_name}->{app}"
        if client_name.lower() in existing:
            # Check-before-create must not skip the connectivity test: a
            # persistent failure has to stay recorded on a re-run / retry.
            write_log(f"{app} already linked to {client_name}; testing the existing link.", level="DEBUG")
            record_link(link)
            run_link_test(test_url, existing[client_name.lower()], rest_invoker,
                          f"{client_name} -> {app}")
            continue
        if listing is not None and link_left_alone(link, results):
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
            record_link(link)
        except Exception as e:
            write_log(f"Failed to connect {client_name} to {app}: {str(e)}", level="WARN")
            record_failure(f"{client_name} -> {app}: link failed ({str(e)})")
            continue

        # /test validates a full resource object - use the server's own
        # created object (with id/defaults), not the creation payload.
        test_payload = created if isinstance(created, dict) and created.get("id") else payload
        run_link_test(test_url, test_payload, rest_invoker, f"{client_name} -> {app}")


def qbittorrent_pbkdf2(password: str, salt: bytes = None) -> str:
    r"""qBittorrent's `WebUI\Password_PBKDF2` payload: base64(salt):base64(key)
    from PBKDF2-HMAC-SHA512, 100000 iterations, 16-byte salt, 64-byte key
    (qBittorrent src/base/utils/password.cpp)."""
    if salt is None:
        salt = os.urandom(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, 100000, 64)
    return base64.b64encode(salt).decode("ascii") + ":" + base64.b64encode(key).decode("ascii")


def _qbit_conf_path(config_dir: str) -> str:
    return os.path.join(config_dir, "qBittorrent", "qBittorrent.conf")


def qbittorrent_seed_needed(config_dir: str) -> bool:
    """True only while the web-UI credentials are still ours to seed: we have
    not seeded before (marker) and the conf holds no password yet. Anything
    else means the user (or an earlier run) owns the credentials."""
    if os.path.exists(os.path.join(config_dir, QBIT_SEED_MARKER)):
        return False
    conf = _qbit_conf_path(config_dir)
    if not os.path.exists(conf):
        return True
    with open(conf, "r", encoding="utf-8", errors="replace") as f:
        # Password_ha1 is the legacy password format; a conf that still has one
        # also belongs to a user.
        return not any(line.startswith(("WebUI\\Password_PBKDF2=", "WebUI\\Password_ha1="))
                       for line in f.read().splitlines())


def seed_qbittorrent_credentials(config_dir: str, username: str, password: str) -> str:
    r"""Writes `WebUI\Username` and `WebUI\Password_PBKDF2` into
    <config_dir>/qBittorrent/qBittorrent.conf so the web UI starts with a known
    login instead of a random one printed to `docker logs`. The container must
    not be running (qBittorrent rewrites the conf on exit).

    Returns "seeded", "marker" (we seeded before) or "user-managed" (the conf
    already has a password). The latter two never touch any file."""
    if os.path.exists(os.path.join(config_dir, QBIT_SEED_MARKER)):
        return "marker"
    if not qbittorrent_seed_needed(config_dir):
        return "user-managed"

    conf = _qbit_conf_path(config_dir)
    cred_lines = [
        "WebUI\\Username=" + username,
        'WebUI\\Password_PBKDF2="@ByteArray(' + qbittorrent_pbkdf2(password) + ')"',
    ]
    os.makedirs(os.path.dirname(conf), exist_ok=True)

    if os.path.exists(conf):
        with open(conf, "r", encoding="utf-8", newline="") as f:
            raw = f.read()
        nl = "\r\n" if "\r\n" in raw else "\n"
        lines = [l for l in raw.split(nl) if not l.startswith("WebUI\\Username=")]
        if "[Preferences]" in lines:
            at = lines.index("[Preferences]") + 1
            lines[at:at] = cred_lines
        else:
            if lines and lines[-1] == "":
                lines.pop()
            lines += ["", "[Preferences]"] + cred_lines + [""]
        text = nl.join(lines)
    else:
        text = _QBIT_DEFAULT_CONF + "\n".join(cred_lines) + "\n"

    tmp = conf + ".dockersetup.tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, conf)
    with open(os.path.join(config_dir, QBIT_SEED_MARKER), "w", encoding="utf-8") as f:
        f.write("qBittorrent web-UI credentials were seeded by dockersetup; it will not touch them again.\n")
    return "seeded"


def _docker_lifecycle(action: str, container: str) -> bool:
    """`docker stop|start <container>` through the shared subprocess boundary."""
    try:
        from src.utils.paths import get_clean_env
        proc = subprocess.run(["docker", action, container], capture_output=True, text=True,
                              timeout=120, env=get_clean_env())
        return proc.returncode == 0
    except Exception as e:
        write_log(f"docker {action} {container} failed: {str(e)}", level="DEBUG")
        return False


def _seed_qbittorrent_with_restart(container: str, config_dir: str, username: str, password: str) -> bool:
    """Stop the (already running) container, seed its conf, start it again.
    The container is always started again once it was stopped, even when
    seeding fails."""
    if not _docker_lifecycle("stop", container):
        return False
    seeded = False
    try:
        seeded = seed_qbittorrent_credentials(config_dir, username, password) == "seeded"
    except Exception as e:
        write_log(f"qBittorrent: could not seed credentials in {config_dir}: {str(e)}", level="WARN")
    started = _docker_lifecycle("start", container)
    return seeded and started


def stitch_qbittorrent(app, keys: dict, rest_invoker, results: list, qbit_host: str, client_name: str,
                       deploy_dir: str = None, seed_credentials: bool = False):
    """
    Shared qBittorrent stitching used by both qbittorrent.py and
    qbittorrent_vpn.py (the two are ~95% identical): secures the web UI
    credentials, then links the client into sonarr/radarr/lidarr.
    """
    from src.utils.logger import write_step
    from src.utils.state import get_metadata
    import json
    import requests

    metadata = get_metadata()
    selected = metadata.get("selected_services", [])
    # qBittorrent has no API key (auto_configure.KEYLESS_APPS), so it never
    # appears in `keys`; gate on the selection instead.
    if app.key not in selected:
        return
    sso_enabled = any(provider in selected for provider in ["authelia", "authentik"])
    tier = os.getenv("DEPLOY_TIER", "1")
    http_user = os.getenv("HTTP_USERNAME", "admin")
    http_pass = os.getenv("HTTP_PASSWORD", "")

    # Only the management-credential change itself is skipped with SSO or the
    # minimal tier (the gateway / minimal install owns access). The login check
    # and first-boot seeding still run, because the download-client link needs a
    # credential that really works.
    secure_webui = not sso_enabled and tier != "1"
    qbit_port = resolve_port(app.key, app.port)
    if secure_webui:
        write_step(f"Injecting Authentication for {app.name}...")
    else:
        write_log("Not changing qBittorrent management credentials "
                  "(delegated to the SSO gateway / minimal installation); verifying the login for the link.",
                  level="DEBUG")

    creds_to_try = [
        {"u": http_user, "p": http_pass},
        {"u": "admin", "p": LEGACY_QBIT_DEFAULT_PASSWORD},
    ]

    qbit_session = requests.Session()

    # Keyless apps are not waited for during key extraction, so give the
    # web UI time to come up before judging the login.
    try:
        from src.modules.auto_configure import wait_for_service
        wait_for_service(qbit_host, qbit_port, max_timeout_seconds=120)
    except Exception as e:
        write_log(f"qBittorrent: readiness wait failed: {str(e)}", level="DEBUG")

    def _try_logins(attempts: int = 1):
        """The (user, password) that logs in, or None."""
        for attempt in range(attempts):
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
                        return cred["u"], cred["p"]
                except Exception:
                    pass
            if attempt + 1 < attempts:
                time.sleep(3)
        return None

    # The credential that is verified to work right now; the PVR link uses
    # exactly this and nothing else.
    effective = _try_logins()

    # First boot: neither the configured nor the legacy password works
    # because the image printed a random temporary one to `docker logs`.
    # Seed our known credentials into the conf (stop -> write -> start;
    # qBittorrent rewrites its conf on exit) unless the user already owns
    # them. Marker-gated, so this happens at most once per config dir.
    if effective is None and seed_credentials and deploy_dir and http_pass:
        config_dir = os.path.join(deploy_dir, "appdata", qbit_host, "config")
        try:
            needed = qbittorrent_seed_needed(config_dir)
        except Exception as e:
            write_log(f"qBittorrent: could not inspect {config_dir}: {str(e)}", level="WARN")
            needed = False
        if needed:
            write_log(f"qBittorrent: seeding web-UI credentials into {config_dir}", level="INFO")
            if _seed_qbittorrent_with_restart(qbit_host, config_dir, http_user, http_pass):
                effective = _try_logins(attempts=10)

    secured = False
    if effective is not None and secure_webui:
        try:
            prefs = {"web_ui_username": http_user, "web_ui_password": http_pass}
            qbit_session.post(
                f"http://localhost:{qbit_port}/api/v2/app/setPreferences",
                data={"json": json.dumps(prefs)},
                timeout=5,
                verify=False,
            )
            secured = True
        except Exception as e:
            write_log(f"Failed to set qBittorrent preferences: {str(e)}", level="WARN")
        # Whatever happened above, link with the login that works afterwards.
        # No fallback to the earlier credential: if setPreferences changed the
        # password it is stale, and linking with it would store a dead login in
        # the PVRs. None here means the link is skipped (Action Needed below).
        effective = _try_logins()
        if secured and effective is not None:
            results.append("Secured qBittorrent with management credentials")
    elif effective is not None:
        results.append("qBittorrent web-UI login verified for the download-client link")

    if effective is None and secured:
        # setPreferences was sent and the login afterwards fails: the change
        # may or may not have applied, so the stale credential is not an answer.
        # "docker logs" keeps verify_deploy classifying this as Action Needed.
        record_failure(
            f"{app.name}: the management credentials were sent to qBittorrent, but logging in again failed, "
            f"so the Sonarr/Radarr/Lidarr download-client link was skipped. The credential change may "
            f"have applied: try logging in to the web UI with HTTP_USERNAME/HTTP_PASSWORD from .env. "
            f"If that fails, check `docker logs {qbit_host}` for a generated password, then add "
            f"{app.name} as a download client in Sonarr/Radarr/Lidarr manually."
        )
        return

    if effective is None:
        record_failure(
            f"{app.name}: could not log in with configured or legacy default (admin/adminadmin) "
            f"credentials, so the Sonarr/Radarr/Lidarr download-client link was skipped. "
            f"Check `docker logs {qbit_host}` for a generated first-boot password "
            f"and set HTTP_PASSWORD accordingly, or configure it and add {app.name} as a "
            f"download client in Sonarr/Radarr/Lidarr manually."
        )
        return

    link_user, link_pass = effective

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

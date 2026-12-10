import os
import sys
import re
import time
import socket
import ipaddress
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
import configparser
import requests
import questionary
from src.utils.paths import get_project_root, get_deploy_dir, get_resource_path
from src.utils.logger import write_log, console, write_step, invoke_external_command
from src.utils.state import get_metadata, set_metadata, set_env_var
from src.utils.yaml_parser import get_yaml_content, get_registry_list



def test_port(host: str, port: int, timeout: int = 2) -> bool:
    """
    Cross-platform socket connectivity check replacing Test-NetConnection (Edge Case 13).
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False

def is_private_address(url: str) -> bool:
    """
    Determines if a URL points to a private/local address to decide on SSL verification.
    """
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        if not hostname:
            return True # Assume local if no host
            
        if hostname.lower() == "localhost" or hostname == "127.0.0.1" or hostname == "::1":
            return True
            
        # Check if it's an IP
        try:
            ip = ipaddress.ip_address(hostname)
            return ip.is_private
        except ValueError:
            # Not an IP, check if it's a .local domain or single label (no dots)
            if "." not in hostname or hostname.lower().endswith(".local"):
                return True
                
        return False
    except Exception:
        return False

def wait_for_service(name: str, port: int, max_timeout_seconds: int = 180) -> bool:
    if os.getenv("TEST_MODE") == "true":
        console.print(f"Waiting for {name}... [SKIPPED (TEST MODE)]", style="grey50")
        return False

    console.print(f"Waiting for {name} to initialize (Port {port})... ", end="", style="white")
    sys.stdout.flush()

    start_time = time.time()
    retry_interval = 5
    tcp_ready = False

    while (time.time() - start_time) < max_timeout_seconds:
        # 1. TCP Check
        if test_port("127.0.0.1", port):
            if not tcp_ready:
                console.print("(TCP Ready) ", end="")
                sys.stdout.flush()
                tcp_ready = True
                time.sleep(5)

            # 2. HTTP Check
            try:
                # Use Smart Verify logic for wait_for_service
                url = f"http://127.0.0.1:{port}"
                verify = True
                if os.getenv("DS_ALLOW_INSECURE_SSL") == "true" or is_private_address(url):
                    verify = False
                
                response = requests.get(url, timeout=2, verify=verify)
                if response is not None:
                    console.print("[OK]", style="green")
                    return True
            except Exception:
                pass
        
        console.print(".", end="")
        sys.stdout.flush()
        time.sleep(retry_interval)
        if retry_interval < 20:
            retry_interval += 5

    console.print("[TIMEOUT]", style="yellow")
    return False

# Apps that are is_configurable but have no extractable config-file API key
# (FlareSolverr is keyless; qBittorrent auths with user/pass in its own
# stitching) - attempting extraction for these only produces noise failures.
# Mylar keeps its API key in config.ini and has none until its own stitching generates it
# (src/apps/mylar.py publishes it in `keys`), so extraction here would only fail the first run.
KEYLESS_APPS = {"flaresolverr", "qbittorrent", "qbittorrent-vpn", "mylar"}

_KEY_CHECK_PATHS = {
    "sonarr": "/api/v3/system/status",
    "radarr": "/api/v3/system/status",
    "lidarr": "/api/v1/system/status",
    "prowlarr": "/api/v1/system/status",
}

def validate_or_refresh_key(svc: str, port: int, key: str, deploy_dir: str) -> str:
    """Validates an extracted API key against the live service and returns a
    WORKING key (possibly different from the input), or None.

    Real-world finding: on first boot the *arr apps rewrite the seeded
    config.xml with a freshly generated key, so a key extracted early can be
    stale even though the file on disk is (by then) correct again. On 401,
    re-read the key from disk and retry; restart the container only as a
    last resort."""
    path = _KEY_CHECK_PATHS.get(svc)
    if not path:
        return key

    url = f"http://localhost:{port}{path}"

    def _works(k: str) -> bool:
        try:
            invoke_robust_rest_method(url, method="GET", headers={"X-Api-Key": k}, max_retries=1)
            return True
        except Exception:
            return False

    if _works(key):
        return key

    # The app may still be rewriting its config on first boot - poll the
    # on-disk key until it becomes valid (fresh reads pick up rotations).
    deadline = time.time() + (5 if os.getenv("TEST_MODE") == "true" else 90)
    while time.time() < deadline:
        fresh = _get_api_key_once(svc, deploy_dir)
        if fresh and _works(fresh):
            if fresh != key:
                write_log(f"{svc} rotated its API key on first boot; using the refreshed key.", level="INFO")
            return fresh
        if os.getenv("TEST_MODE") == "true":
            return None
        time.sleep(5)

    # Last resort: restart so in-memory and on-disk state reconcile.
    container = svc
    try:
        from src.apps.loader import load_apps
        from src.apps.infra_helpers import get_container_name
        app_obj = load_apps().get(svc)
        if app_obj:
            container = get_container_name(app_obj)
    except Exception:
        pass

    write_log(f"{svc} still rejecting keys; restarting '{container}' to reconcile...", level="WARN")
    try:
        import subprocess
        from src.utils.paths import get_clean_env
        subprocess.run(["docker", "restart", container], check=True, capture_output=True, timeout=120, env=get_clean_env())
    except Exception as e:
        write_log(f"Failed to restart {container}: {str(e)}", level="WARN")
        return None

    wait_for_service(svc, port)
    deadline = time.time() + 60
    while time.time() < deadline:
        fresh = _get_api_key_once(svc, deploy_dir) or key
        if _works(fresh):
            return fresh
        time.sleep(5)
    return None

def get_api_key(app: str, deploy_dir: str, max_attempts: int = 5, retry_delay: int = 3) -> str:
    """
    Extract an app's API key from its config file, retrying briefly since the
    HTTP service can come up (and pass wait_for_service) before its config
    file is fully written to disk.
    """
    for attempt in range(1, max_attempts + 1):
        key = _get_api_key_once(app, deploy_dir)
        if key:
            return key
        if attempt < max_attempts and os.getenv("TEST_MODE") != "true":
            time.sleep(retry_delay)
    return None


def _get_api_key_once(app: str, deploy_dir: str) -> str:
    config_path = os.path.join(deploy_dir, "appdata", app, "config", "config.xml")
    if app == "sabnzbd":
        config_path = os.path.join(deploy_dir, "appdata", "sabnzbd", "config", "sabnzbd.ini")
    elif app == "tautulli":
        config_path = os.path.join(deploy_dir, "appdata", "tautulli", "config", "config.ini")
        if not os.path.exists(config_path):
            config_path = os.path.join(deploy_dir, "appdata", "tautulli", "config.ini")
    elif app == "bazarr":
        # Bazarr stores its key in YAML (config/config/config.yaml), not XML.
        config_path = os.path.join(deploy_dir, "appdata", "bazarr", "config", "config", "config.yaml")

    if not os.path.exists(config_path):
        return None

    try:
        if app == "sabnzbd":
            try:
                config = configparser.ConfigParser(strict=False, empty_lines_in_values=False)
                config.read(config_path, encoding="utf-8")
                for section in config.sections():
                    if "api_key" in config[section]:
                        return config[section]["api_key"].strip()
            except Exception:
                pass
            
            # Simple text fallback if configparser fails on non-standard ini
            with open(config_path, "r", encoding="utf-8") as f:
                for line in f:
                    match = re.match(r"^api_key\s*=\s*(.*)", line)
                    if match:
                        return match.group(1).strip()
        elif app == "bazarr":
            with open(config_path, "r", encoding="utf-8") as f:
                for line in f:
                    match = re.match(r"^\s*apikey:\s*['\"]?([A-Za-z0-9]+)", line)
                    if match:
                        return match.group(1).strip()
        elif app == "tautulli":
            try:
                config = configparser.ConfigParser(strict=False, empty_lines_in_values=False)
                config.read(config_path, encoding="utf-8")
                for section in config.sections():
                    if "api_key" in config[section]:
                        return config[section]["api_key"].strip()
            except Exception:
                pass
            
            # Fallback
            with open(config_path, "r", encoding="utf-8") as f:
                for line in f:
                    match = re.match(r"^api_key\s*=\s*(.*)", line)
                    if match:
                        return match.group(1).strip()
        else:
            tree = ET.parse(config_path)
            root = tree.getroot()
            apikey_el = root.find("ApiKey")
            if apikey_el is not None and apikey_el.text:
                return apikey_el.text.strip()
    except Exception as e:
        write_log(f"Failed to parse API Key for {app}: {str(e)}", level="DEBUG")
        return None
    return None

def invoke_robust_rest_method(url: str, method: str = "GET", json_payload: dict = None, headers: dict = None, max_retries: int = 3, form_payload=None) -> dict:
    """form_payload: sent form-encoded (a dict, or a list of (key, value) pairs
    to repeat a key). For APIs that read request.form, e.g. Bazarr's settings."""
    session = requests.Session()
    
    # Smart Verify logic
    verify = True
    if os.getenv("DS_ALLOW_INSECURE_SSL") == "true":
        verify = False
        write_log(f"DS_ALLOW_INSECURE_SSL is enabled. SSL verification disabled for {url}", level="DEBUG")
    elif is_private_address(url):
        verify = False
        # Only log bypass for local addresses at DEBUG to keep output clean
        write_log(f"Private address detected for {url}. Bypassing SSL verification.", level="DEBUG")
    
    attempts = 0
    while attempts < max_retries:
        attempts += 1
        try:
            res = session.request(
                method=method,
                url=url,
                json=json_payload,
                data=form_payload,
                headers=headers,
                timeout=10,
                verify=verify
            )
            res.raise_for_status()
            try:
                return res.json()
            except Exception:
                return {"status": "ok", "content": res.text}
        except Exception as e:
            if attempts < max_retries:
                sleep_time = 2 * (2 ** (attempts - 1))
                write_log(f"Transient REST failure on attempt {attempts} of {max_retries} for {url}. Retrying in {sleep_time}s. Error: {str(e)}", level="WARN")
                time.sleep(sleep_time)
            else:
                raise e

def _read_env_content(env_path: str) -> str:
    if not os.path.exists(env_path):
        return ""
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def auto_link_jellyfin(deploy_dir: str, env_path: str) -> tuple:
    """
    Attempts to script Jellyfin's Homepage API key creation, but only if the
    first-run setup wizard has already been completed (otherwise the auth
    endpoints reject requests). Returns (success: bool, message: str).
    """
    jf_port = os.getenv("JELLYFIN_PORT", "8096")
    base_url = f"http://localhost:{jf_port}"

    username = os.getenv("JELLYFIN_USERNAME") or os.getenv("HTTP_USERNAME") or "admin"
    password = os.getenv("JELLYFIN_PASSWORD") or os.getenv("HTTP_PASSWORD") or ""

    if not password:
        return False, "Jellyfin: no credentials available for automated auth"

    auth_header = (
        f'MediaBrowser Client="DockerSetup", Device="HomeServer", '
        f'DeviceId="DockerSetup-MediaStack", Version="1.0"'
    )
    startup_headers = {"Content-Type": "application/json", "X-Emby-Authorization": auth_header}

    # Complete the first-run wizard programmatically if it hasn't been done -
    # the /Startup/* endpoints are public only while the wizard is pending,
    # so a 401/404 here just means it was already completed.
    try:
        invoke_robust_rest_method(f"{base_url}/Startup/Configuration", method="POST",
                                  json_payload={"UICulture": "en-US", "MetadataCountryCode": "US",
                                                "PreferredMetadataLanguage": "en"},
                                  headers=startup_headers, max_retries=1)
        invoke_robust_rest_method(f"{base_url}/Startup/User", method="GET",
                                  headers=startup_headers, max_retries=1)
        invoke_robust_rest_method(f"{base_url}/Startup/User", method="POST",
                                  json_payload={"Name": username, "Password": password},
                                  headers=startup_headers, max_retries=1)
        invoke_robust_rest_method(f"{base_url}/Startup/RemoteAccess", method="POST",
                                  json_payload={"EnableRemoteAccess": True,
                                                "EnableAutomaticPortMapping": False},
                                  headers=startup_headers, max_retries=1)
        invoke_robust_rest_method(f"{base_url}/Startup/Complete", method="POST",
                                  headers=startup_headers, max_retries=1)
        write_log("Jellyfin first-run wizard completed automatically.", level="INFO")
        time.sleep(3)
    except Exception as e:
        write_log(f"Jellyfin startup wizard skipped (likely already completed): {str(e)}", level="DEBUG")

    try:
        auth_res = invoke_robust_rest_method(
            f"{base_url}/Users/AuthenticateByName",
            method="POST",
            json_payload={"Username": username, "Pw": password},
            headers={
                "Content-Type": "application/json",
                "X-Emby-Authorization": auth_header,
            },
            max_retries=1,
        )
    except Exception as e:
        return False, f"Jellyfin: setup wizard not complete or auth failed ({str(e)})"

    access_token = auth_res.get("AccessToken") if isinstance(auth_res, dict) else None
    if not access_token:
        return False, "Jellyfin: authentication did not return an access token"

    key_auth_header = auth_header + f', Token="{access_token}"'

    try:
        invoke_robust_rest_method(
            f"{base_url}/Auth/Keys?App=Homepage",
            method="POST",
            headers={"X-Emby-Authorization": key_auth_header},
            max_retries=1,
        )
        keys_res = invoke_robust_rest_method(
            f"{base_url}/Auth/Keys",
            method="GET",
            headers={"X-Emby-Authorization": key_auth_header},
            max_retries=1,
        )
    except Exception as e:
        return False, f"Jellyfin: API key creation failed ({str(e)})"

    items = keys_res.get("Items") if isinstance(keys_res, dict) else None
    if not items:
        return False, "Jellyfin: no API keys found after creation"

    homepage_key = None
    for item in items:
        if item.get("AppName") == "Homepage":
            homepage_key = item.get("AccessToken")
            break
    if not homepage_key:
        homepage_key = items[0].get("AccessToken")

    if not homepage_key:
        return False, "Jellyfin: could not extract API key value"

    set_env_var("JELLYFIN_KEY", homepage_key, file_path=env_path)
    return True, "Jellyfin: API key created and saved automatically"


JELLYFIN_WIZARD = "jellyfin-wizard"  # pseudo app name for the wizard step's second-pass retry
JELLYFIN_WIZARD_ATTEMPTS = 3
JELLYFIN_WIZARD_RETRY_PAUSE = 5


def wait_for_jellyfin_ready(port: int, max_timeout_seconds: int = 120, sleep=None,
                            should_cancel=None, clock=None) -> bool:
    """True once Jellyfin answers /System/Info/Public with 200 and a JSON
    server description. Unlike wait_for_service this does not accept any HTTP
    reply (a 503 while the server is still starting would count there).
    The wait is bounded by a wall-clock deadline of max_timeout_seconds that
    includes the request time (a hanging request cannot stretch it), and
    should_cancel (the GUI's Cancel flag) ends it early with False.
    sleep / clock are injectable for tests."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    url = f"http://127.0.0.1:{port}/System/Info/Public"
    deadline = clock() + max_timeout_seconds
    while True:
        if should_cancel is not None and should_cancel():
            return False
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        try:
            res = requests.get(url, timeout=min(5, remaining))
            if res.status_code == 200:
                data = res.json()
                if isinstance(data, dict) and (data.get("Version") or data.get("Id")):
                    return True
        except Exception:
            pass
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        if not _wait_before_retry(min(5, remaining), sleep, should_cancel):
            return False


def _jellyfin_key_from_env_file(env_path: str):
    match = re.search(r"^JELLYFIN_KEY=(.+)$", _read_env_content(env_path), re.MULTILINE)
    return match.group(1).strip().strip("'\"") if match else None


def _export_jellyfin_key(env_path: str):
    """Makes this process's JELLYFIN_KEY match the current deployment's .env:
    set when the .env has one, removed when it does not, so a key from an
    earlier deploy directory in the same process is never reused."""
    key = _jellyfin_key_from_env_file(env_path)
    if key:
        os.environ["JELLYFIN_KEY"] = key
    else:
        os.environ.pop("JELLYFIN_KEY", None)
    return key


def _complete_jellyfin_setup(selected, deploy_dir, env_path, sleep=None, should_cancel=None) -> tuple:
    """Completes Jellyfin's startup wizard and creates its API key (once: skipped
    when JELLYFIN_KEY is already in the .env). Waits for a real ready response
    and retries a few times. On success the key is also exported to the process
    environment for the Jellyfin plugin's library step.
    Returns (results, failures)."""
    if "jellyfin" not in selected:
        return [], []
    if _export_jellyfin_key(env_path):
        return [], []
    sleep = sleep or time.sleep
    try:
        port = int(os.getenv("JELLYFIN_PORT", "8096"))
    except ValueError:
        port = 8096
    console.print("Waiting for jellyfin to become ready... ", end="", style="white")
    if not wait_for_jellyfin_ready(port, 120, sleep=sleep, should_cancel=should_cancel):
        if should_cancel is not None and should_cancel():
            console.print("[CANCELLED]", style="yellow")
            return [], ["Jellyfin: cancelled while waiting for it to become ready; "
                        "first-run wizard and API key were not created"]
        console.print("[TIMEOUT]", style="yellow")
        return [], [f"Jellyfin: did not become ready on port {port} (/System/Info/Public); "
                    f"first-run wizard and API key were not created"]
    console.print("[OK]", style="green")
    msg = "Jellyfin: setup did not run"
    for attempt in range(1, JELLYFIN_WIZARD_ATTEMPTS + 1):
        try:
            ok, msg = auto_link_jellyfin(deploy_dir, env_path)
        except Exception as e:
            ok, msg = False, f"Jellyfin: unexpected error ({str(e)})"
        if ok:
            _export_jellyfin_key(env_path)
            return [msg], []
        if attempt < JELLYFIN_WIZARD_ATTEMPTS:
            write_log(f"Jellyfin wizard attempt {attempt} of {JELLYFIN_WIZARD_ATTEMPTS} failed: {msg}", level="WARN")
            sleep(JELLYFIN_WIZARD_RETRY_PAUSE)
    return [], [msg]


def auto_link_portainer(deploy_dir: str, env_path: str) -> tuple:
    """
    Attempts to script Portainer's first-run admin init + API token creation.
    Only works within Portainer's ~5 minute first-start window before an
    admin account exists. Returns (success: bool, message: str).
    """
    base_url = "https://localhost:9443"

    username = os.getenv("PORTAINER_USERNAME") or os.getenv("HTTP_USERNAME") or "admin"
    password = os.getenv("PORTAINER_PASSWORD") or os.getenv("HTTP_PASSWORD") or ""

    if not password:
        return False, "Portainer: no credentials available for automated init"

    admin_existed = False
    try:
        invoke_robust_rest_method(
            f"{base_url}/api/users/admin/init",
            method="POST",
            json_payload={"Username": username, "Password": password},
            max_retries=1,
        )
    except Exception as e:
        # Admin may already exist (outside the first-start window) - try to
        # authenticate with the same credentials before giving up.
        admin_existed = True
        write_log(f"Portainer admin init skipped/failed (may already be initialized): {str(e)}", level="DEBUG")

    try:
        auth_res = invoke_robust_rest_method(
            f"{base_url}/api/auth",
            method="POST",
            json_payload={"Username": username, "Password": password},
            max_retries=1,
        )
    except Exception as e:
        reason = "admin already initialized with different credentials" if admin_existed else str(e)
        return False, f"Portainer: authentication failed ({reason})"

    jwt = auth_res.get("jwt") if isinstance(auth_res, dict) else None
    if not jwt:
        return False, "Portainer: auth did not return a JWT"

    try:
        import base64
        import json as _json
        payload_b64 = jwt.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = _json.loads(base64.urlsafe_b64decode(padded))
        user_id = payload.get("id") or payload.get("Id")
    except Exception:
        user_id = None

    if not user_id:
        return False, "Portainer: could not determine user id from JWT"

    try:
        token_res = invoke_robust_rest_method(
            f"{base_url}/api/users/{user_id}/tokens",
            method="POST",
            json_payload={"description": "Homepage"},
            headers={"Authorization": f"Bearer {jwt}"},
            max_retries=1,
        )
    except Exception as e:
        return False, f"Portainer: access token creation failed ({str(e)})"

    access_token = token_res.get("rawAPIKey") if isinstance(token_res, dict) else None
    if not access_token:
        return False, "Portainer: could not extract access token value"

    set_env_var("PORTAINER_KEY", access_token, file_path=env_path)
    return True, "Portainer: admin initialized and API token created automatically"


def auto_link_tautulli(deploy_dir: str, plex_token: str) -> tuple:
    """
    Injects a known PLEX_TOKEN into Tautulli's config.ini ([PMS] pms_token)
    so Tautulli doesn't need a separate manual token entry. Returns
    (success: bool, message: str).
    """
    if not plex_token:
        return False, "Tautulli: no Plex token available to inject"

    config_path = os.path.join(deploy_dir, "appdata", "tautulli", "config.ini")
    if not os.path.exists(config_path):
        return False, "Tautulli: config.ini not found (container may not have started yet)"

    try:
        config = configparser.ConfigParser(strict=False, empty_lines_in_values=False)
        config.read(config_path, encoding="utf-8")
        if not config.has_section("PMS"):
            config.add_section("PMS")
        config.set("PMS", "pms_token", plex_token)
        with open(config_path, "w", encoding="utf-8") as f:
            config.write(f)
    except Exception as e:
        return False, f"Tautulli: failed to write pms_token to config.ini ({str(e)})"

    return True, "Tautulli: Plex token injected into config.ini automatically"


# Seconds to wait before the single second stitching pass. Slow first boots
# (config rewrites, DB migrations) often finish within this window.
STITCH_RETRY_DELAY_SECONDS = 30


def _run_app_stitching(app, keys: dict, deploy_dir: str) -> tuple:
    """Runs one app's stitching and returns (results, failures). Failures
    include a raised exception plus any granular ones recorded by shared
    stitching helpers (e.g. link_download_client_to_pvrs test failures)."""
    from src.apps.stitch_helpers import pop_failures

    results, failures = [], []
    try:
        results = app.run_stitching(keys, deploy_dir, invoke_robust_rest_method) or []
    except Exception as e:
        write_log(f"Stitching failed for service {app.key}: {str(e)}", level="ERROR")
        failures.append(f"{app.key}: {str(e)}")
    finally:
        failures.extend(pop_failures())
    return list(results), failures


def _wait_before_retry(seconds, sleep=None, should_cancel=None) -> bool:
    """Waits `seconds` before the second stitching pass. Without should_cancel
    it is one sleep; with it the wait is cut into 1 s slices so a Cancel press
    ends it promptly. Returns False if cancelled."""
    sleep = sleep or time.sleep
    if should_cancel is None:
        sleep(seconds)
        return True
    remaining = seconds
    while remaining > 0:
        if should_cancel():
            return False
        step = min(1, remaining)
        sleep(step)
        remaining -= step
    return not should_cancel()


_PROCESS_START = time.time()


def mark_run_start() -> None:
    """Stamps the start of a deploy run (CLI, unattended and GUI call it before the first step).
    "Written during this run" is judged against this, not against the process start: the GUI
    stays open across deploys, and a file the user edited between two of them must not count
    as something the image generated during the second."""
    global _PROCESS_START
    _PROCESS_START = time.time()


def _config_predates_this_run(deploy_dir: str, service: str) -> bool:
    """True when appdata/<service>/config/config.xml (the *arr apps' config)
    was written before this process started, i.e. by an earlier run. A
    container started by this run has a newer file and counts as new."""
    path = os.path.join(deploy_dir, "appdata", service, "config", "config.xml")
    try:
        return os.path.getmtime(path) < _PROCESS_START
    except OSError:
        return False


def stitch_order(selected) -> list:
    """Order the first stitching pass runs the apps in: Seerr last (its wizard needs the media
    server's libraries); Mylar before Prowlarr (Mylar publishes the API key Prowlarr's application
    for it needs); otherwise the selection order."""
    ordered = sorted(selected, key=lambda name: name == "seerr")
    if "mylar" in ordered and "prowlarr" in ordered and ordered.index("mylar") > ordered.index("prowlarr"):
        ordered.remove("mylar")
        ordered.insert(ordered.index("prowlarr"), "mylar")
    return ordered


def auto_stitch_services(retry_delay=None, sleep=None, should_cancel=None) -> bool:
    """retry_delay / sleep make the second-pass delay injectable (tests).
    retry_delay=None means STITCH_RETRY_DELAY_SECONDS (0 under TEST_MODE).
    should_cancel (the GUI passes its Cancel flag) is polled during the delay
    and between retried apps; once it returns True the second pass is skipped."""
    write_step("Running automated service configuration and stitching")

    from src.utils.state import export_port_overrides
    export_port_overrides()

    project_root = get_project_root()
    deploy_dir = get_deploy_dir()
    env_path = os.path.join(deploy_dir, ".env")
    metadata = get_metadata()
    selected = metadata.get("selected_services", [])
    if not selected:
        write_log("No selected services found in metadata. Skipping configuration.", level="WARN")
        return True

    # Per-app memory of what earlier runs left alone (see stitch_helpers):
    # - legacy_apps: apps an earlier run, from before applied_settings existed,
    #   already stitched. Decided once, from the previous run's report; their
    #   current settings are recorded as the user's and never changed.
    # - applied_settings: an app that is no longer selected loses its records
    #   (and its legacy mark), so adding it again later is set up from scratch.
    wanted = {str(svc).lower() for svc in selected}
    updated = dict(metadata)
    if "legacy_apps" not in updated:
        report = " ".join(str(line) for key in ("auto_config_results", "auto_config_failures")
                          for line in (updated.get(key) or [])).lower()
        if "auto_config_results" in updated:
            # Also an app whose appdata already holds a config from before this
            # process started: an earlier run reached it even if its report has
            # no line for it (it timed out waiting for the service).
            updated["legacy_apps"] = sorted(
                svc for svc in wanted if svc in report or _config_predates_this_run(deploy_dir, svc))
        else:
            updated["legacy_apps"] = []
    else:
        updated["legacy_apps"] = [svc for svc in updated["legacy_apps"] if str(svc).lower() in wanted]
    applied = updated.get("applied_settings")
    if isinstance(applied, dict):
        updated["applied_settings"] = {name: v for name, v in applied.items() if str(name).lower() in wanted}
    # generated_configs (digests of config files setup wrote, see stitch_helpers): an app
    # that is gone loses them too, so adding it again creates its file from scratch.
    generated = updated.get("generated_configs")
    if isinstance(generated, dict):
        updated["generated_configs"] = {name: v for name, v in generated.items() if str(name).lower() in wanted}
    if updated != metadata:
        metadata = updated
        set_metadata(metadata)

    from src.apps.loader import load_apps
    apps_dict = load_apps()

    # links_created: a link whose source or target app is no longer selected is
    # forgotten, so adding that app again later links it from scratch.
    app_keys = {}
    for app in apps_dict.values():
        app_keys[str(app.key).lower()] = str(app.key).lower()
        app_keys[str(getattr(app, "name", app.key)).lower()] = str(app.key).lower()
    links = metadata.get("links_created")
    if isinstance(links, list):
        def _still_wanted(link) -> bool:
            ends = [part.strip().lower() for part in str(link).split("->")]
            return all(app_keys.get(end, end) in wanted for end in ends if end in app_keys)
        kept = [link for link in links if _still_wanted(link)]
        if kept != links:
            metadata = {**metadata, "links_created": kept}
            set_metadata(metadata)

    configurable_apps = [app.key for app in apps_dict.values() if app.is_configurable]

    # --- 1. Service Readiness & Key Extraction ---
    keys = {}
    config_results = []
    stitch_failures = []

    for app in apps_dict.values():
        svc = app.key
        try:
            from src.apps.stitch_helpers import port_env_key
            env_port = os.getenv(port_env_key(svc))
            if env_port and env_port.isdigit():
                port = int(env_port)
            else:
                port = int(app.port)
        except ValueError:
            port = 0

        if svc in selected and port > 0:
            if svc in configurable_apps and svc not in KEYLESS_APPS:
                write_step(f"Checking Service Availability: {svc}")
                if wait_for_service(svc, port):
                    # Slow first-boot writers (config.ini-based apps) need a
                    # longer extraction window than the *arr config.xml seeds.
                    attempts = 10 if svc in ("bazarr", "tautulli", "sabnzbd") else 5
                    key = get_api_key(svc, deploy_dir, max_attempts=attempts)
                    if not key:
                        stitch_failures.append(f"{svc}: could not extract API key after retries (config file may not have been written yet)")
                    else:
                        key = validate_or_refresh_key(svc, port, key, deploy_dir)
                        if not key:
                            stitch_failures.append(f"{svc}: live service rejected its API key even after refresh and restart")
                        else:
                            keys[svc] = key
                            write_log(f"Extracted {svc} API Key.", level="INFO")
                            env_key = f"{svc}_API_KEY".upper().replace("-", "_")
                            set_env_var(env_key, key, file_path=env_path)

    # --- 2. Load Management Credentials ---
    http_user = "admin"
    http_pass = os.getenv("HTTP_PASSWORD", "")
    http_user_env = os.getenv("HTTP_USERNAME", "")
    if http_user_env:
        http_user = http_user_env

    # Fallback to loading from env file
    if not http_pass and os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                match_u = re.match(r"^HTTP_USERNAME=(.*)", line)
                match_p = re.match(r"^HTTP_PASSWORD=(.*)", line)
                if match_u:
                    http_user = match_u.group(1).strip()
                if match_p:
                    http_pass = match_p.group(1).strip()

    if not http_pass:
        write_log("HTTP_PASSWORD not found. Skipping credential-dependent automation.", level="WARN")
    
    # --- 2a. Export management credentials for the plugins ---
    os.environ["HTTP_USERNAME"] = http_user
    os.environ["HTTP_PASSWORD"] = http_pass
    tier = metadata.get("tier", "1")
    os.environ["DEPLOY_TIER"] = tier

    # --- 2b. Jellyfin first-run wizard ---
    # Has to be completed before any plugin runs: Seerr signs in with the
    # Jellyfin admin account and Jellyfin's own library step needs the key.
    _export_jellyfin_key(env_path)  # also drops a key left over from another deploy dir
    # Failures are tracked per app so a second pass can replace (not append
    # to) an app's first-pass failures. The wizard step is one of them.
    app_failures = {}
    if os.getenv("TEST_MODE") != "true":
        results, failures = _complete_jellyfin_setup(selected, deploy_dir, env_path, sleep, should_cancel)
        config_results.extend(results)
        if failures:
            app_failures[JELLYFIN_WIZARD] = failures

    # --- 3. Execute Strategies dynamically via App Plugins ---
    # Seerr last: its setup wizard needs the media server's libraries, which
    # the Jellyfin/Plex plugins create in this loop.
    for svc in stitch_order(selected):
        app = apps_dict.get(svc)
        if app:
            results, failures = _run_app_stitching(app, keys, deploy_dir)
            config_results.extend(results)
            if failures:
                app_failures[svc] = failures

    # --- 3a. Second pass: retry apps that recorded failures, once ---
    # Expected one-time manual steps (Kopia init, Seerr sign-in, ...) cannot be
    # fixed by retrying, so they do not trigger a pass or the delay.
    from src.modules.verify_deploy import _is_action_needed
    retry_apps = [svc for svc, fails in app_failures.items()
                  if not all(_is_action_needed(f) for f in fails)]
    if JELLYFIN_WIZARD in retry_apps:
        # The plugins that need the wizard's key skip quietly without it, so
        # they run again after the wizard succeeds.
        # Only those that have a plugin: a selected service without one is
        # never stitched (the first pass skips it too).
        retry_apps.extend(svc for svc in ("jellyfin", "seerr")
                          if svc in selected and svc in apps_dict and svc not in retry_apps)
    # Dependency order: the wizard makes the key, Jellyfin's plugin creates the
    # libraries with it, Seerr (which signs in and enables those libraries) is
    # last. Stable sort keeps the first-pass order for every other app.
    retry_rank = {JELLYFIN_WIZARD: 0, "jellyfin": 1, "seerr": 3}
    retry_apps.sort(key=lambda name: retry_rank.get(name, 2))
    if retry_apps:
        if retry_delay is None:
            retry_delay = 0 if os.getenv("TEST_MODE") == "true" else STITCH_RETRY_DELAY_SECONDS
        # Plain INFO line (not write_step): ">>" step lines are hidden in the
        # GUI at normal verbosity, and this is a visible 30 s pause.
        suffix = f" in {retry_delay} s" if retry_delay > 0 else ""
        cancel_hint = " (press Cancel to skip)" if should_cancel is not None and retry_delay > 0 else ""
        write_log(f"Retrying stitching{suffix} for {len(retry_apps)} app(s) that reported failures: "
                  f"{', '.join(retry_apps)}{cancel_hint}", level="INFO")
        proceed = True
        if retry_delay > 0:
            proceed = _wait_before_retry(retry_delay, sleep, should_cancel)
        if not proceed:
            write_log("Cancel requested: skipping the stitching retry.", level="WARN")
        else:
            from src.apps.stitch_helpers import set_retry_pass
            set_retry_pass(True)  # plugins skip their interactive prompts
            try:
                for svc in retry_apps:
                    if should_cancel is not None and should_cancel():
                        write_log("Cancel requested: skipping the remaining stitching retries.", level="WARN")
                        break
                    if svc == JELLYFIN_WIZARD:
                        results, failures = _complete_jellyfin_setup(selected, deploy_dir, env_path, sleep, should_cancel)
                    else:
                        results, failures = _run_app_stitching(apps_dict[svc], keys, deploy_dir)
                    # The re-run repeats the lines for work the first pass
                    # already reported; only add the ones that are new.
                    config_results.extend(r for r in results if r not in config_results)
                    if failures:
                        app_failures[svc] = failures
                    else:
                        app_failures.pop(svc, None)
                        write_log(f"Stitching for {svc} succeeded on the second pass.", level="INFO")
            finally:
                set_retry_pass(False)
    for failures in app_failures.values():
        stitch_failures.extend(failures)

    # --- 3b. Token Automation: Portainer / Tautulli (Jellyfin ran in step 2b) ---
    if os.getenv("TEST_MODE") != "true":
        if "portainer" in selected and not re.search(r"^PORTAINER_KEY=.+$", _read_env_content(env_path), re.MULTILINE):
            try:
                ok, msg = auto_link_portainer(deploy_dir, env_path)
                if ok:
                    config_results.append(msg)
                else:
                    stitch_failures.append(msg)
            except Exception as e:
                stitch_failures.append(f"Portainer: unexpected error ({str(e)})")

        if "tautulli" in selected:
            plex_token = None
            env_content = _read_env_content(env_path)
            match = re.search(r"^PLEX_TOKEN=(.*)$", env_content, re.MULTILINE)
            if match:
                plex_token = match.group(1).strip()
            try:
                ok, msg = auto_link_tautulli(deploy_dir, plex_token)
                if ok:
                    config_results.append(msg)
                else:
                    stitch_failures.append(msg)
            except Exception as e:
                stitch_failures.append(f"Tautulli: unexpected error ({str(e)})")

    # --- 4. Stitching Summary Report ---
    console.print("\n--- Service Stitching Report ---", style="bold yellow")
    if config_results:
        for res in config_results:
            console.print(f" [✓] {res}", style="green")
    else:
        console.print(" No automated stitching actions were required or performed.", style="grey50")

    if stitch_failures:
        console.print("\n--- Partially Failed Automations ---", style="bold red")
        for fail in stitch_failures:
            console.print(f" [x] {fail}", style="red")

    # Update metadata. Re-read it: stitching saves records of its own
    # (applied_settings) that the copy loaded at the start does not have.
    metadata = dict(get_metadata())
    metadata["auto_config_results"] = config_results
    metadata["auto_config_failures"] = stitch_failures
    set_metadata(metadata)

    # --- 5. Sync and Restart Dependent Stacks ---
    write_log("Syncing environment variables and reloading dashboard/maintenance stacks to apply new keys...")
    from dockersetup import sync_dot_env
    sync_dot_env(env_path, deploy_dir)

    stacks_to_reload = ["maintenance", "media-server"]
    for st in stacks_to_reload:
        st_path = os.path.join(deploy_dir, "stacks", st)
        if os.path.exists(st_path):
            write_log(f"Reloading stack: {st}", level="DEBUG")
            if os.getenv("TEST_MODE") == "true":
                write_log("TEST_MODE enabled. Skipping live docker stack reload.", level="INFO")
                continue
            try:
                invoke_external_command(
                    "docker compose up -d --remove-orphans",
                    description=f"Reloading {st}",
                    cwd=st_path
                )
            except Exception:
                pass

    write_log("Automated stitching complete.", level="DEBUG")
    console.print("[✓] Automated stitching complete", style="green")
    return True

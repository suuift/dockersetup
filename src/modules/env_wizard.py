import os
import sys
import secrets
import string
import platform
import subprocess
import re
import socket
import shutil
import datetime
import questionary
from zoneinfo import ZoneInfo
from tzlocal import get_localzone_name
from src.utils.paths import get_project_root, get_deploy_dir, resolve_path_slash
from src.utils.logger import write_log, console, write_step, safe_confirm
from src.utils.state import get_metadata, save_env_vars, set_env_var
from src.apps.stitch_helpers import port_env_key
try:
    from src.utils.validation import is_secret_field
except ImportError:
    is_secret_field = None

def check_keyboard_locks():
    """
    Checks the system state for Caps Lock and Num Lock to warn the user before typing passwords.
    """
    caps_on = False
    num_off = False
    
    if platform.system() == "Windows":
        try:
            import ctypes
            VK_CAPITAL = 0x14
            VK_NUMLOCK = 0x90
            caps_on = ctypes.windll.user32.GetKeyState(VK_CAPITAL) & 1 == 1
            num_off = ctypes.windll.user32.GetKeyState(VK_NUMLOCK) & 1 == 0
        except Exception:
            pass
    elif platform.system() == "Linux":
        try:
            # Best-effort X11 check (fails gracefully if headless/Wayland)
            res = subprocess.run(["xset", "q"], capture_output=True, text=True, timeout=1)
            if res.returncode == 0:
                caps_on = "Caps Lock:   on" in res.stdout
                num_off = "Num Lock:    off" in res.stdout
        except Exception:
            pass
            
    if caps_on:
        console.print("[!] WARNING: Caps Lock is ON.", style="bold yellow")
    if num_off:
        console.print("[i] Notice: Num Lock is OFF.", style="grey50")

def new_random_password(length: int = 24) -> str:
    # Alphanumeric plus safe symbols to prevent escaping breakages in templates (Edge Case 2)
    chars = string.ascii_letters + string.digits + "!@#_-"
    return "".join(secrets.choice(chars) for _ in range(length))

def unquote_env_value(raw: str) -> str:
    """Real value of a .env right-hand side, as docker compose reads it: a
    double-quoted value loses its quotes and its backslash escapes (what
    format_env_line writes); a single-quoted value loses its quotes; a
    trailing ` # comment` after a quoted value is dropped; an unquoted value
    loses an inline comment (whitespace then #) and surrounding whitespace."""
    m = re.fullmatch(r'"((?:[^"\\]|\\.)*)"(?:\s+#.*)?', raw)
    if m:
        return re.sub(r'\\(["\\$])', r"\1", m.group(1))
    m = re.fullmatch(r"'([^']*)'(?:\s+#.*)?", raw)
    if m:
        return m.group(1)
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        return re.sub(r'\\(["\\$])', r"\1", raw[1:-1])
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1]
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()

def quote_env_value(value: str) -> str:
    """Inverse of unquote_env_value: wraps a value that a dotenv parser would
    misread when unquoted (leading quote, surrounding whitespace, whitespace
    then `#` comment marker, or `$`, which compose would expand); other values
    are returned unchanged. A value with `$` and no `'` goes in single quotes
    (literal); anything else is double-quoted with backslash, `"` and `$`
    backslash-escaped."""
    if "$" in value and "'" not in value:
        return f"'{value}'"
    if (value != value.strip() or value[:1] in ("'", '"') or re.search(r"\s#", value)
            or "$" in value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
        return f'"{escaped}"'
    return value

def read_env_file(file_path: str) -> dict:
    """Parse an existing .env into {key: value} (last occurrence wins). Returns
    {} when the file is missing or unreadable; never raises. Values are
    returned unquoted and unescaped (the real secret), so callers re-quote
    them on write (quote_env_value / format_env_line) and the form shows the
    password, not its quoted spelling."""
    values = {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                match = re.match(r"^([^=#\s][^=]*)=(.*?)\r?\n?$", line)
                if match:
                    values[match.group(1).strip()] = unquote_env_value(match.group(2))
    except OSError:
        return {}
    return values

def existing_secret(existing_env: dict, *keys: str) -> str:
    """First non-blank value among `keys` in an existing .env mapping, or "".
    The one rule every path (CLI wizard, answer file, GUI) uses to decide
    whether a secret is reused or generated."""
    for key in keys:
        if existing_env.get(key):
            return existing_env[key]
    return ""

_schema_secret_names = None

def schema_secret_names() -> set:
    """Config-field names any app's schema flags is_secret (cached)."""
    global _schema_secret_names
    if _schema_secret_names is None:
        names = set()
        try:
            from src.apps.loader import load_apps
            for app in load_apps().values():
                for name, info in (getattr(app.config_model, "model_fields", None) or {}).items():
                    if (info.json_schema_extra or {}).get("is_secret"):
                        names.add(name)
        except Exception:
            # Do not cache a partial or empty set: the next call retries, so a
            # transient load failure cannot hide schema-flagged secrets for good.
            return names
        _schema_secret_names = names
    return _schema_secret_names

def is_secret_name(name: str) -> bool:
    """True for .env keys that hold a secret: flagged is_secret in an app
    schema, or a secret word (PASS, PASSWORD, PASSWD, PWD, PASSPHRASE, KEY, APIKEY,
    TOKEN, SECRET, PSK, AUTHKEY, CREDENTIALS, SALT) as a whole token of the name."""
    if name in schema_secret_names():
        return True
    if is_secret_field is not None:
        return is_secret_field(name, {})
    return False

# Non-secret keys that belong to a secret and must survive with it: the NPM
# admin login is meaningless without its email.
CARRIED_WITH_SECRETS = {"NPM_ADMIN_EMAIL"}

def secrets_missing_from(env_vars: dict, existing_env: dict) -> dict:
    """Secret-named entries of the existing .env that `env_vars` lacks (e.g.
    keys stitching wrote: NPM_ADMIN_PASSWORD, JELLYFIN_KEY, <SVC>_API_KEY),
    plus the non-secret keys kept alongside them (NPM_ADMIN_EMAIL)."""
    return {k: v for k, v in existing_env.items()
            if v and k not in env_vars and (is_secret_name(k) or k in CARRIED_WITH_SECRETS)}

def split_secret_env(env_vars: dict):
    """(non_secret, secret) halves of an env mapping, by is_secret_name. The
    GUI keeps only the first half in .metadata.json; secrets live in .env."""
    plain, secret = {}, {}
    for k, v in env_vars.items():
        (secret if is_secret_name(k) else plain)[k] = v
    return plain, secret

def _folder_key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path))) if path else ""

def session_secrets(holder, deploy_dir) -> dict:
    """The secrets a wizard session (the GUI controller) holds in memory for
    `deploy_dir`; {} when it holds none or holds them for another folder, so
    one deployment's passwords never reach another."""
    secrets = getattr(holder, "secret_env_vars", None)
    if secrets and getattr(holder, "secret_env_dir", None) == _folder_key(deploy_dir):
        return dict(secrets)
    return {}

def remember_session_secrets(holder, deploy_dir, secrets: dict):
    holder.secret_env_vars = dict(secrets)
    holder.secret_env_dir = _folder_key(deploy_dir)

# env.* answer-file keys the wizard consumes through its own prompts; every
# other ANSWER_ENV_<KEY> is a pass-through (see answer_file.apply_answer_file).
ANSWER_ENV_PREFIX = "ANSWER_ENV_"
ANSWER_ENV_BUILTINS = {"TZ", "PUID", "PGID", "DATADRIVE", "HTTP_USERNAME", "HTTP_PASSWORD"}

def answer_env_override(name: str):
    """Value the answer file gave for env var `name` (ANSWER_ENV_<NAME>), or
    None when not in answer-file mode or not provided."""
    if os.getenv("ANSWER_FILE_MODE") != "true":
        return None
    return os.environ.get(ANSWER_ENV_PREFIX + name) or None

# Keys the installer derives itself; an answer file cannot override them
# (they would desync the compose files and the stack layout).
ANSWER_ENV_DENYLIST = {"DOCKERDIR", "USERDIR", "MYSQL_USER", "CROWDSEC_ENABLED"}
# The shared database password lives under two names; giving either sets both.
DB_PASSWORD_KEYS = ("MYSQL_PASSWORD", "DB_PASS")

def answer_env_extras() -> dict:
    """Answer-file env.* pass-through keys as {KEY: value}: built-ins and
    installer-owned keys excluded, MYSQL_PASSWORD/DB_PASS kept in step."""
    if os.getenv("ANSWER_FILE_MODE") != "true":
        return {}
    extras = {}
    for env_key, value in os.environ.items():
        if not env_key.startswith(ANSWER_ENV_PREFIX):
            continue
        name = env_key[len(ANSWER_ENV_PREFIX):]
        if name in ANSWER_ENV_BUILTINS or not re.match(r"^[A-Z][A-Z0-9_]*$", name) or not value:
            continue
        if name in ANSWER_ENV_DENYLIST:
            write_log(f"Ignoring answer-file env key {name}: it is set by the installer.", level="WARN")
            continue
        if any(c in value for c in ("\n", "\r", "\x00")):
            write_log(f"Ignoring answer-file env key {name}: the value spans several lines.", level="WARN")
            continue
        extras[name] = value
    given = [k for k in DB_PASSWORD_KEYS if k in extras]
    if given:
        shared = extras[given[0]]
        if len({extras[k] for k in given}) > 1:
            write_log(f"Answer file gives different values for {' and '.join(given)}; "
                      f"using {given[0]} for both.", level="WARN")
        for k in DB_PASSWORD_KEYS:
            extras[k] = shared
    return extras

def get_validated_input(prompt: str, default: str, regex: str = None, error_msg: str = "", env_override_key: str = None) -> str:
    if os.getenv("ANSWER_FILE_MODE") == "true" and env_override_key:
        override = os.environ.get(env_override_key)
        if override:
            return override

    if os.getenv("DS_HEADLESS") == "true":
        return default

    val = questionary.text(f"{prompt} (default: {default}):").ask()
    if not val or not val.strip():
        return default
        
    val = val.strip()
    if regex and not re.match(regex, val):
        write_log(f"{error_msg}. Using default: {default}", level="WARN")
        return default
        
    return val

def get_multiline_input(prompt: str, default: str) -> str:
    if os.getenv("DS_HEADLESS") == "true":
        return default

    console.print(f"\n{prompt}", style="cyan")
    console.print("Provide input via one of these options:", style="grey50")
    console.print("1. Paste content (Press Enter twice / empty line to finish)")
    console.print("2. Provide absolute file path to read from")
    
    choice = questionary.select(
        "Select option:",
        choices=[
            questionary.Choice("Paste content", value="1"),
            questionary.Choice("Read from file path", value="2")
        ]
    ).ask()

    if choice == "2":
        path = questionary.text("Enter absolute file path:").ask()
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return f.read().strip()
            except Exception as e:
                write_log(f"Failed to read file: {path}. Using default. Error: {str(e)}", level="WARN")
                return default
        else:
            write_log(f"File not found: {path}. Using default.", level="WARN")
            return default
    else:
        console.print("Paste your multi-line content below. Press Enter on an empty line to finish:", style="yellow")
        lines = []
        while True:
            try:
                line = input()
                if not line:
                    break
                lines.append(line)
            except EOFError:
                break
        if not lines:
            return default
        return "\n".join(lines).strip()

def detect_lan_network() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        parts = ip.split(".")
        return f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
    except Exception:
        return "192.168.1.0/24"

def detect_timezone() -> str:
    # Calculate system offset in hours
    system_offset = 0.0
    try:
        utc_now = datetime.datetime.now(datetime.timezone.utc)
        local_now = utc_now.astimezone()
        system_offset = local_now.utcoffset().total_seconds() / 3600.0
    except Exception:
        pass

    # Helper to check if a zone has a specific offset right now
    def offset_matches(zone_name, target_offset):
        try:
            utc_now = datetime.datetime.now(datetime.timezone.utc)
            tz_offset = utc_now.astimezone(ZoneInfo(zone_name)).utcoffset().total_seconds() / 3600.0
            return abs(tz_offset - target_offset) < 0.01
        except Exception:
            return False

    tz = None
    if platform.system() == "Windows":
        try:
            tz = get_localzone_name()
            if tz and tz != "None" and offset_matches(tz, system_offset):
                return tz
        except Exception:
            pass
    else:
        # Linux/macOS robust detection
        try:
            # 1. TZ env variable
            if os.environ.get("TZ"):
                tz = os.environ["TZ"]
                
            # 2. /etc/timezone file
            if not tz and os.path.exists("/etc/timezone"):
                with open("/etc/timezone", "r") as f:
                    val = f.read().strip()
                    if val:
                        tz = val
                        
            # 3. /etc/localtime symlink resolution
            if not tz and os.path.exists("/etc/localtime"):
                real_path = os.path.realpath("/etc/localtime")
                if "zoneinfo/" in real_path:
                    tz = real_path.split("zoneinfo/")[-1]
                    
            # 4. timedatectl query
            if not tz and shutil.which("timedatectl"):
                res = subprocess.run(
                    ["timedatectl", "show", "--property=Timezone", "--value"],
                    capture_output=True, text=True, timeout=2
                )
                if res.returncode == 0:
                    val = res.stdout.strip()
                    if val:
                        tz = val
        except Exception:
            pass

    if tz and tz != "None" and offset_matches(tz, system_offset):
        return tz

    # Fallback regional selection from COMMON_ZONES using current offset
    matching_zones = []
    for zone in COMMON_ZONES:
        if offset_matches(zone, system_offset):
            matching_zones.append(zone)

    if matching_zones:
        priority_map = {
            -4: ["America/New_York", "America/Toronto", "America/Halifax"],
            -5: ["America/Chicago", "America/Toronto", "America/Bogota", "America/Lima"],
            -6: ["America/Denver", "America/Chicago", "America/Mexico_City"],
            -7: ["America/Phoenix", "America/Los_Angeles", "America/Denver"],
            -8: ["America/Los_Angeles", "America/Vancouver"],
            0: ["UTC", "Europe/London"],
            1: ["Europe/London", "Europe/Paris", "Europe/Berlin"],
            2: ["Europe/Berlin", "Europe/Rome"],
            3: ["Europe/Moscow", "Asia/Riyadh"],
        }
        rounded_offset = round(system_offset)
        if rounded_offset in priority_map:
            for p_zone in priority_map[rounded_offset]:
                if p_zone in matching_zones:
                    return p_zone
        return matching_zones[0]

    try:
        val = get_localzone_name()
        if val and val != "None":
            return val
    except Exception:
        pass

    return "UTC"
        
COMMON_ZONES = [
    "UTC", "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles",
    "America/Phoenix", "America/Anchorage", "Pacific/Honolulu", "America/Halifax",
    "America/Toronto", "America/Vancouver", "America/Mexico_City", "America/Bogota", 
    "America/Lima", "America/Santiago", "America/Argentina/Buenos_Aires", "America/Sao_Paulo",
    "Europe/London", "Europe/Paris", "Europe/Berlin", "Europe/Rome", "Europe/Moscow",
    "Africa/Lagos", "Africa/Cairo", "Africa/Nairobi", "Asia/Jerusalem", "Asia/Riyadh",
    "Asia/Tehran", "Asia/Dubai", "Asia/Kabul", "Asia/Karachi", "Asia/Kolkata", 
    "Asia/Colombo", "Asia/Bangkok", "Asia/Jakarta", "Asia/Shanghai", "Asia/Singapore", 
    "Asia/Taipei", "Asia/Tokyo", "Asia/Seoul", "Australia/Perth", "Australia/Adelaide", 
    "Australia/Darwin", "Australia/Sydney", "Australia/Melbourne", "Pacific/Auckland", 
    "Pacific/Fiji"
]

def _primary_gid(uid: int):
    """The user's primary group from the passwd database, or None. Unlike
    os.getgid() this ignores the effective group of the running process, which
    `sg docker ...` / `newgrp docker` change to the docker group."""
    try:
        import pwd
        return pwd.getpwuid(uid).pw_gid
    except (ImportError, KeyError, OSError):
        return None

def _is_id(value) -> bool:
    """True for a uid/gid string: ASCII digits only (str.isdigit() alone also accepts
    other scripts' digits and superscripts, which are not ids and break int())."""
    return isinstance(value, str) and value.isascii() and value.isdigit()

def _numeric_env(name: str):
    value = os.environ.get(name, "")
    return value if _is_id(value) else None

def _root_fallback_ids(deploy_dir, existing_env) -> tuple:
    """(PUID, PGID) for root with no sudo invoker to learn from. Per key: what the
    .env already has (when it is an id), else the owner of the deploy dir when
    that is not root, else 1000 (with a warning, since root-owned files would be
    wrong for the containers' user). A bad .env value is named in a warning, not echoed."""
    existing_env = existing_env or {}
    ids = {}
    for key in ("PUID", "PGID"):
        value = existing_env.get(key)
        if _is_id(value):
            ids[key] = value
        elif value:
            write_log(f"{key} in .env is not a plain number; ignoring it.", level="WARN")
    if len(ids) == 2:
        return ids["PUID"], ids["PGID"]
    if deploy_dir:
        try:
            st = os.stat(deploy_dir)
            if st.st_uid != 0:
                write_log(f"Running as root without sudo: PUID/PGID default to the owner of "
                          f"{deploy_dir} ({st.st_uid}:{st.st_gid}).", level="WARN")
                ids.setdefault("PUID", str(st.st_uid))
                ids.setdefault("PGID", str(st.st_gid))
                return ids["PUID"], ids["PGID"]
        except OSError:
            pass
    write_log("Running as root without sudo and no existing PUID/PGID: defaulting to 1000:1000. "
              "Set PUID/PGID to the user that should own the media files.", level="WARN")
    return ids.get("PUID", "1000"), ids.get("PGID", "1000")

def detect_puid_pgid(deploy_dir: str = None, existing_env: dict = None) -> tuple:
    """(PUID, PGID) defaults for the containers. Under sudo: the invoking user
    (a numeric, non-zero SUDO_UID) and that user's primary group from the passwd
    database (SUDO_GID only when passwd has no entry). As root with no sudo invoker
    (including SUDO_UID=0):
    the existing .env values, else the owner of `deploy_dir` when not root,
    else 1000:1000 with a warning. Otherwise the current user's uid and primary
    group (os.getgid() only when passwd has no entry) where the OS has them
    (Linux/macOS), or "1000" on Windows. The one rule the CLI wizard, the GUI
    form and the sample answer file share."""
    sudo_uid = _numeric_env("SUDO_UID")
    if sudo_uid is not None and int(sudo_uid) == 0:
        sudo_uid = None  # sudo run from a root shell: no regular invoker, same as root without sudo
    if sudo_uid is not None:
        primary = _primary_gid(int(sudo_uid)) if platform.system() != "Windows" else None
        if primary is not None:
            return sudo_uid, str(primary)
        sudo_gid = _numeric_env("SUDO_GID")
        if sudo_gid is not None:
            return sudo_uid, sudo_gid
        return sudo_uid, sudo_uid
    if platform.system() == "Windows" or not hasattr(os, "getuid"):
        return "1000", "1000"
    uid = os.getuid()
    if uid == 0:
        return _root_fallback_ids(deploy_dir, existing_env)
    primary = _primary_gid(uid)
    return str(uid), str(primary if primary is not None else os.getgid())

def select_timezone_interactive(detected_tz: str, existing_tz: str = "") -> str:
    # Normalize None / "None" input
    if not detected_tz or detected_tz == "None":
        detected_tz = "UTC"

    if os.getenv("ANSWER_FILE_MODE") == "true":
        tz_override = os.environ.get("ANSWER_ENV_TZ")
        if tz_override:
            return tz_override

    if os.getenv("DS_HEADLESS") == "true":
        # A re-run keeps the zone already in the .env; detection is the fallback.
        if existing_tz:
            return existing_tz
        if detected_tz == "UTC":
            try:
                utc_now = datetime.datetime.now(datetime.timezone.utc)
                local_now = utc_now.astimezone()
                user_offset = local_now.utcoffset().total_seconds() / 3600.0
                if user_offset != 0:
                    for zone in COMMON_ZONES:
                        try:
                            tz_offset = utc_now.astimezone(ZoneInfo(zone)).utcoffset().total_seconds() / 3600.0
                            if tz_offset == user_offset:
                                return zone
                        except Exception:
                            pass
            except Exception:
                pass
        return detected_tz

    # Get active local offset
    try:
        utc_now = datetime.datetime.now(datetime.timezone.utc)
        local_now = utc_now.astimezone()
        offset_seconds = local_now.utcoffset().total_seconds()
        user_offset = offset_seconds / 3600.0
    except Exception:
        return get_validated_input("System Timezone", detected_tz)

    guessed_tz = detected_tz
    if guessed_tz == "UTC" and user_offset != 0:
        # Find a better regional guess from offset
        for zone in COMMON_ZONES:
            try:
                tz_offset = utc_now.astimezone(ZoneInfo(zone)).utcoffset().total_seconds() / 3600.0
                if tz_offset == user_offset:
                    guessed_tz = zone
                    break
            except Exception:
                pass

    confirm_msg = f"We detected your timezone as '{guessed_tz}'. Is this correct?"
    confirm = safe_confirm(confirm_msg, default=True)
    if confirm:
        return guessed_tz

    # Filter common timezones matching user's offset
    matching_choices = []
    for zone in COMMON_ZONES:
        try:
            tz_offset = utc_now.astimezone(ZoneInfo(zone)).utcoffset().total_seconds() / 3600.0
            if tz_offset == user_offset:
                matching_choices.append(zone)
        except Exception:
            pass

    # Ensure POSIX Etc/GMT fallback is present
    sign = "+" if user_offset < 0 else "-"
    hours = abs(round(user_offset))
    gmt_zone = "UTC" if user_offset == 0 else f"Etc/GMT{sign}{hours}"
    if gmt_zone not in matching_choices:
        matching_choices.append(gmt_zone)

    matching_choices.sort()
    manual_option = "[Type timezone manually]"
    matching_choices.append(manual_option)

    choice = questionary.select(
        f"Select your timezone (matching UTC offset {user_offset:+.1f}):",
        choices=matching_choices
    ).ask()

    if choice == manual_option:
        return get_validated_input("System Timezone", guessed_tz)

    return choice

def configure_environment() -> bool:
    write_step("Configuring environment settings")
    
    project_root = get_project_root()
    deploy_dir = get_deploy_dir()

    # Load State
    metadata = get_metadata()
    selected_services = metadata.get("selected_services", [])

    # Dynamic app parameters loading using Pydantic config models
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import check_exclusivity_conflicts, resolve_database_dependencies
    from src.utils.port_resolver import resolve_port_conflicts

    apps_dict = load_apps()

    # 1. CLI Exclusivity Checks
    selected_instances = [apps_dict[s] for s in selected_services if s in apps_dict]
    conflicts = check_exclusivity_conflicts(selected_instances)
    if conflicts:
        console.print("[!] EXCLUSIVITY WARNING:", style="bold yellow")
        for grp, names in conflicts.items():
            console.print(f"  - Exclusivity Group '{grp}': {', '.join(names)} are all selected.", style="yellow")
        if not os.getenv("DS_HEADLESS") == "true":
            proceed = safe_confirm("Running multiple services in the same group is not recommended. Proceed anyway?", default=True)
            if not proceed:
                return False

    # 2. CLI Database Dependencies Resolution
    updated_keys, db_notifs = resolve_database_dependencies(selected_services, apps_dict)
    if len(updated_keys) > len(selected_services):
        for notif in db_notifs:
            console.print(f"[i] {notif}", style="green")
        selected_services = updated_keys
        metadata["selected_services"] = selected_services
        from src.utils.state import set_metadata
        set_metadata(metadata)

    # 3. CLI Port Conflict Checks
    env_path = os.path.join(deploy_dir, ".env")
    port_notifs = resolve_port_conflicts([apps_dict[s] for s in selected_services if s in apps_dict], env_path)
    if port_notifs:
        for notif in port_notifs:
            console.print(f"[i] {notif}", style="green")

    # A re-run must not rotate secrets that live databases and backup repos
    # already depend on: read what is on disk and reuse it below.
    existing_env = read_env_file(resolve_path_slash(os.path.join(deploy_dir, ".env")))

    console.print("\n--- System Configuration ---", style="yellow")

    # Timezone detection
    detected_tz = detect_timezone()
    headless = os.getenv("DS_HEADLESS") == "true"

    def headless_default(key: str, builtin: str) -> str:
        """Headless default for a prompt: the value already in .env, then the built-in one."""
        return (existing_env.get(key) or builtin) if headless else builtin

    tz = select_timezone_interactive(detected_tz, existing_env.get("TZ", "") if headless else "")
    default_puid, default_pgid = detect_puid_pgid(deploy_dir, existing_env)

    def headless_id(key: str, detected: str) -> str:
        """headless_default for PUID/PGID: the .env value must be numeric (the interactive
        prompt validates its input, headless returns the default unchecked); otherwise
        the detected id is used and a warning says so."""
        value = headless_default(key, detected)
        if headless and not _is_id(value):
            write_log(f"{key} in .env is not a plain number; using {detected} instead.", level="WARN")
            return detected
        return value

    default_puid = headless_id("PUID", default_puid)
    default_pgid = headless_id("PGID", default_pgid)
    puid = get_validated_input("PUID (User ID)", default_puid, r"^[0-9]+$", "Must be numeric", env_override_key="ANSWER_ENV_PUID")
    pgid = get_validated_input("PGID (Group ID)", default_pgid, r"^[0-9]+$", "Must be numeric", env_override_key="ANSWER_ENV_PGID")

    # Management Credentials
    http_user = get_validated_input("Management Username", headless_default("HTTP_USERNAME", "admin"), env_override_key="ANSWER_ENV_HTTP_USERNAME")

    if os.getenv("DS_HEADLESS") == "true":
        answer_pass = os.environ.get("ANSWER_ENV_HTTP_PASSWORD") if os.getenv("ANSWER_FILE_MODE") == "true" else None
        http_pass = answer_pass or existing_env.get("HTTP_PASSWORD") or new_random_password()
    else:
        while True:
            check_keyboard_locks()
            http_pass = questionary.password("Management Password (leave blank to generate random):").ask()
            
            # Handle Ctrl+C abort
            if http_pass is None:
                write_log("User aborted setup.", level="WARN")
                sys.exit(1)
                
            # Handle blank input (generate random)
            if not http_pass:
                if existing_env.get("HTTP_PASSWORD"):
                    http_pass = existing_env["HTTP_PASSWORD"]
                    write_log("[!] Keeping the existing management password from .env.", level="WARN")
                    break
                http_pass = new_random_password()
                write_log("[!] Using generated password for this session.", level="WARN")
                break
                
            # Double-entry confirmation for manually entered passwords
            check_keyboard_locks()
            confirm_pass = questionary.password("Confirm Management Password:").ask()
            
            if confirm_pass is None:
                write_log("User aborted setup.", level="WARN")
                sys.exit(1)
                
            if http_pass == confirm_pass:
                break
            else:
                console.print("[!] The passwords don't match, please try again.", style="bold red")

    console.print("\n--- Path Configuration ---", style="yellow")
    docker_dir = resolve_path_slash(deploy_dir)
    write_log(f"Docker Directory: {docker_dir}")
    default_drive_pool = "D:/Media" if platform.system() == "Windows" else resolve_path_slash(os.path.expanduser("~/media"))
    default_drive_pool = headless_default("DATADRIVE", default_drive_pool)
    drive_pool = resolve_path_slash(get_validated_input("Media folder directory", default_drive_pool, env_override_key="ANSWER_ENV_DATADRIVE"))

    # File browser extra mounts (Edge Case 16)
    extra_mounts = ""
    if "filebrowser" in selected_services or "cloudcmd" in selected_services:
        console.print("\n--- Multi-Drive Configuration ---", style="yellow")
        console.print("FileBrowser/CloudCmd detected. You can map additional system drives for web access.", style="grey50")

        # Basic Windows/Linux drive detection
        drives_to_mount = []
        if platform.system() == "Windows":
            # List possible drives (simple check from D to Z)
            import string
            available_drives = []
            for letter in string.ascii_uppercase:
                if letter in ["C", "A", "B"]:
                    continue
                if os.path.exists(f"{letter}:\\"):
                    available_drives.append(letter)
            
            for drive in available_drives:
                if os.getenv("DS_HEADLESS") == "true":
                    continue
                mount = safe_confirm(f"Mount drive {drive}:\\?", default=False)
                if mount:
                    drives_to_mount.append(f"{drive}:/")
        else:
            # On Linux list mount points under /mnt or /media
            for p in ["/mnt", "/media"]:
                if os.path.exists(p):
                    for d in os.listdir(p):
                        full_p = resolve_path_slash(os.path.join(p, d))
                        if os.path.ismount(full_p):
                            if os.getenv("DS_HEADLESS") == "true":
                                continue
                            mount = safe_confirm(f"Mount path {full_p}?", default=False)
                            if mount:
                                drives_to_mount.append(full_p)
        
        if drives_to_mount:
            extra_mounts = ",".join(drives_to_mount)

    # Generate secure backend passwords
    write_log("Generating secure application passwords...", level="DEBUG")
    # Existing .env values win; only keys that are missing or blank are generated.
    def keep_or_new(*keys):
        return existing_secret(existing_env, *keys) or new_random_password()

    db_root_pass = keep_or_new("MYSQL_ROOT_PASSWORD")
    # MYSQL_PASSWORD and DB_PASS hold one shared value; each keeps its own
    # existing entry and falls back to the other (or a new value) when blank.
    db_pass = keep_or_new("MYSQL_PASSWORD", "DB_PASS")
    mysql_password = existing_env.get("MYSQL_PASSWORD") or db_pass
    db_pass_value = existing_env.get("DB_PASS") or db_pass
    mongo_pass = keep_or_new("MONGO_PASS")
    kopia_pass = keep_or_new("KOPIA_PASSWORD")
    crowdsec_enabled = "true" if "crowdsec" in selected_services else "false"
    crowdsec_key = keep_or_new("CROWDSEC_API_KEY") if crowdsec_enabled == "true" else ""

    # Compile environment variables
    vars_dict = {
        "TZ": tz, "PUID": puid, "PGID": pgid, "DOCKERDIR": docker_dir, "DATADRIVE": drive_pool,
        "EXTRA_MOUNTS": extra_mounts, "USERDIR": docker_dir, "MYSQL_ROOT_PASSWORD": db_root_pass,
        "MYSQL_USER": "mediauser", "MYSQL_PASSWORD": mysql_password, "HTTP_USERNAME": http_user,
        "HTTP_PASSWORD": http_pass, "DB_PASS": db_pass_value, "MONGO_PASS": mongo_pass,
        "KOPIA_PASSWORD": kopia_pass, "CROWDSEC_ENABLED": crowdsec_enabled, "CROWDSEC_API_KEY": crowdsec_key
    }

    # Passive help-URL affordance: print the URL dimmed instead of blocking on a
    # confirm prompt every field. The user opens it themselves by typing '?'.
    def show_help_url(url: str):
        if os.getenv("DS_HEADLESS") == "true":
            return
        console.print(f"    help: {url}  (enter '?' at the prompt to open)", style="grey50")

    def maybe_open_help(url: str, entered_value):
        if entered_value == "?":
            try:
                import webbrowser
                webbrowser.open(url)
                console.print(f"[OK] Opened {url} in your browser.", style="green")
            except Exception as e:
                write_log(f"Failed to launch browser automatically: {str(e)}", level="WARN")
                console.print(f"[!] Please open this URL manually: {url}", style="cyan")
            return True
        return False

    console.print("\n--- Service Secrets & Tokens ---", style="yellow")

    # Dynamic app parameters loading using Pydantic config models
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    
    for svc in selected_services:
        if svc in apps_dict:
            app = apps_dict[svc]
            if app.config_model:
                console.print(f"\n--- {app.name} Settings ---", style="yellow")
                model = app.config_model
                for field_name, field_info in model.model_fields.items():
                    default_val = field_info.default if field_info.default is not None else ""
                    description = field_info.description or field_name
                    
                    extra = field_info.json_schema_extra or {}
                    help_url = extra.get("help_url")
                    if help_url:
                        show_help_url(help_url)

                    if is_secret_field is not None:
                        is_secret = is_secret_field(field_name, extra)
                    else:
                        # Fallback heuristic (validation.is_secret_field not available)
                        is_secret = bool(extra.get("is_secret", False)) or "pass" in field_name.lower() or "key" in field_name.lower() or "token" in field_name.lower()

                    # A secret already in .env (API key, token, VPN key) is kept on a
                    # re-run instead of being reset to the field's blank default.
                    # Headless runs (--defaults, answer file) keep non-secret settings too.
                    if existing_env.get(field_name) and (is_secret or headless):
                        default_val = existing_env[field_name]

                    answer_val = answer_env_override(field_name)
                    if answer_val is not None:
                        # Value given in the answer file (env.<FIELD_NAME>).
                        val = answer_val
                    elif os.getenv("DS_HEADLESS") == "true":
                        val = default_val
                    else:
                        if is_secret:
                            val = questionary.password(f"{description} (default: [hidden]):").ask()
                        else:
                            val = questionary.text(f"{description} (default: {default_val}):").ask()

                        if val is None:
                            write_log("User aborted setup.", level="WARN")
                            sys.exit(1)

                        val = val.strip()
                        if help_url and maybe_open_help(help_url, val):
                            # Re-prompt for the actual value after opening help
                            val = questionary.text(f"{description} (default: {default_val}):").ask()
                            if val is None:
                                write_log("User aborted setup.", level="WARN")
                                sys.exit(1)
                            val = val.strip()
                        if not val:
                            val = default_val

                    vars_dict[field_name] = str(val)

    # Answer-file env.* keys that are not one of the built-in settings or a
    # per-service field above (e.g. SONARR_API_KEY) are written to the .env as-is.
    vars_dict.update(answer_env_extras())

    # Inject dynamically resolved alternative ports
    resolved_ports = metadata.get("resolved_ports", {})
    port_vars = {port_env_key(svc): str(alt_port) for svc, alt_port in resolved_ports.items()}
    vars_dict.update(port_vars)

    env_file = resolve_path_slash(os.path.join(docker_dir, ".env"))
    if os.path.exists(env_file) and os.getenv("DS_HEADLESS") != "true":
        overwrite = safe_confirm(f".env already exists in {docker_dir}. Overwrite?", default=False)
        if not overwrite:
            # Keep the user's existing values, but the compose file we are
            # about to generate relies on the remapped host ports, so persist
            # just those *_PORT overrides into the existing .env.
            for key, value in port_vars.items():
                set_env_var(key, value, file_path=env_file)
            write_log("Skipping .env creation (existing values kept; resolved port overrides updated).", level="INFO")
            return True

    write_log("Writing environment variables...", level="DEBUG")
    # Values are stored dotenv-safe (quoted when needed) so read_env_file's
    # unquoting round-trips them on the next run.
    save_env_vars({k: quote_env_value(str(v)) for k, v in vars_dict.items()}, file_path=env_file)

    # Restrict permissions (Edge Case 7 - Windows NTFS icacls, Linux POSIX chmod).
    # save_env_vars() already applies this via state.restrict_file_permissions(),
    # but call it again explicitly here so this remains the documented,
    # canonical place callers can point to for "how .env gets hardened".
    from src.utils.state import restrict_file_permissions
    restrict_file_permissions(env_file)
    write_log("Restricted permissions on .env.", level="DEBUG")

    write_log(f".env file successfully synchronized in {docker_dir}", level="DEBUG")
    console.print("[✓] Environment configuration synchronized", style="green")
    return True

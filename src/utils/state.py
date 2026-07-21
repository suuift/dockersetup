import os
import json
import re
import platform
import subprocess
from typing import Any, Dict
from src.utils.paths import get_deploy_dir, resolve_path_slash
from src.utils.logger import write_log

# Caching variables
_metadata_cache = None
_env_cache = {}

def get_metadata_path() -> str:
    deploy_dir = get_deploy_dir()
    return resolve_path_slash(os.path.join(deploy_dir, ".metadata.json"))

def get_metadata() -> Dict[str, Any]:
    global _metadata_cache
    if _metadata_cache is not None:
        return _metadata_cache

    path = get_metadata_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                _metadata_cache = data
                return data
        except Exception:
            return {}
    return {}

MANAGED_BY_MARKER = "dockersetup"

def export_port_overrides(env_path: str = None):
    """Loads every *_PORT override from the deployment .env into os.environ.

    Remapped ports are persisted to .env for compose, but stitching and
    verification code reads them via os.getenv - any entry point that can
    run in a fresh process (re-stitch, Verify Deployment) must call this
    first or it will probe/configure the DEFAULT ports, which may belong to
    an unrelated instance of the same app on a busy host."""
    if not env_path:
        deploy_dir = get_deploy_dir()
        if not deploy_dir:
            return
        env_path = os.path.join(deploy_dir, ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                match = re.match(r"^([A-Z0-9_]+_PORT)=(\d+)\s*$", line)
                if match:
                    os.environ[match.group(1)] = match.group(2)
    except Exception as e:
        write_log(f"Failed to export port overrides from {env_path}: {str(e)}", level="WARN")

def clear_metadata_cache():
    """Invalidate the in-process metadata cache after .metadata.json is
    deleted or replaced outside of set_metadata() (e.g. Full Reset)."""
    global _metadata_cache
    _metadata_cache = None

def restrict_file_permissions(file_path: str):
    """Restrict a sensitive file (secrets/tokens/metadata) to the owner only.

    POSIX: chmod 600. Windows: NTFS icacls, mirroring the hardening applied
    to .env in src/modules/env_wizard.py (inheritance reset + grant current
    user + Administrators full control). Best-effort - failures are logged
    but never raised, since a permissions tweak should never abort a setup
    or teardown flow.
    """
    if not os.path.exists(file_path):
        return
    if platform.system() == "Windows":
        try:
            import getpass
            username = getpass.getuser()
            subprocess.run(
                f'icacls "{file_path}" /inheritance:r /grant "{username}:F" /grant "*S-1-5-32-544:F"',
                shell=True,
                capture_output=True,
            )
        except Exception as e:
            write_log(f"Failed to restrict permissions on {file_path} via icacls: {str(e)}", level="WARN")
    else:
        try:
            os.chmod(file_path, 0o600)
        except Exception as e:
            write_log(f"Failed to restrict permissions on {file_path} via chmod: {str(e)}", level="WARN")

def set_metadata(data: Dict[str, Any]):
    global _metadata_cache
    path = get_metadata_path()
    # Stamp every metadata write with an ownership marker so other tooling (e.g.
    # uninstall) can distinguish a real DockerSetup deployment dir from a folder
    # that merely happens to contain a same-named file.
    data = dict(data)
    data["managed_by"] = MANAGED_BY_MARKER
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
        _metadata_cache = data
        restrict_file_permissions(path)
    except Exception as e:
        write_log(f"Failed to save .metadata.json: {str(e)}", level="ERROR")

def _restrict_env_permissions(file_path: str):
    """.env holds plaintext secrets/tokens; kept for backward-compat call
    sites - delegates to the shared restrict_file_permissions() helper."""
    restrict_file_permissions(file_path)

def set_env_var(key: str, value: str, file_path: str = None):
    if not file_path:
        deploy_dir = get_deploy_dir()
        if deploy_dir:
            file_path = os.path.join(deploy_dir, ".env")
        else:
            raise ValueError("DEPLOY_DIR not set")

    # Clear cached env if exists
    if file_path in _env_cache:
        del _env_cache[file_path]

    # Handle null/None values safely
    if value is None:
        value = ""

    # Handle multi-line secrets escaping
    formatted_val = value
    if "\n" in value or "\r" in value:
        formatted_val = f'"{value.replace(chr(34), chr(92) + chr(34))}"'  # Replace " with \"

    if not os.path.exists(file_path):
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(f"{key}={formatted_val}\n")
        _restrict_env_permissions(file_path)
        return

    with open(file_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    found = False
    new_lines = []
    escaped_key = re.escape(key)
    
    for line in lines:
        if re.match(f"^{escaped_key}=", line):
            new_lines.append(f"{key}={formatted_val}\n")
            found = True
        else:
            new_lines.append(line)

    if not found:
        new_lines.append(f"{key}={formatted_val}\n")

    with open(file_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
    _restrict_env_permissions(file_path)

def save_env_vars(vars_dict: Dict[str, str], file_path: str = None):
    if not file_path:
        deploy_dir = get_deploy_dir()
        if deploy_dir:
            file_path = os.path.join(deploy_dir, ".env")
        else:
            raise ValueError("DEPLOY_DIR not set")

    if file_path in _env_cache:
        del _env_cache[file_path]

    lines = []
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

    updated_keys = set()
    new_lines = []

    for line in lines:
        match = re.match(r"^([^=]+)=(.*)$", line)
        if match:
            k = match.group(1).strip()
            if k in vars_dict:
                val = vars_dict[k]
                if "\n" in val or "\r" in val:
                    val = f'"{val.replace(chr(34), chr(92) + chr(34))}"'
                new_lines.append(f"{k}={val}\n")
                updated_keys.add(k)
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)

    for k, val in vars_dict.items():
        if k not in updated_keys:
            if "\n" in val or "\r" in val:
                val = f'"{val.replace(chr(34), chr(92) + chr(34))}"'
            new_lines.append(f"{k}={val}\n")

    with open(file_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
    _restrict_env_permissions(file_path)

"""GUI-native wrappers around the CLI's "Force Update All Containers" and
"Uninstall Stack" actions (dockersetup.py's interactive menu, choice "2",
and src/utils/uninstall.py respectively).

The actual subprocess/rmtree mechanics live in src/utils/stack_ops.py,
shared with the CLI call sites in dockersetup.py and src/utils/uninstall.py.
This file only adds the GUI-specific framing around those shared helpers:
the managed-deployment marker check, and the .env backup step (the GUI is
expected to have already obtained user confirmation - and the remove_volumes
choice - via its own dialog before calling uninstall_all).
"""

import json
import os
import shutil

from src.utils.state import MANAGED_BY_MARKER, restrict_file_permissions
from src.utils.stack_ops import (
    delete_stack_directories,
    force_update_all_stacks,
    is_docker_online,
    teardown_all_stacks,
)


def is_managed_deployment(deploy_dir: str) -> bool:
    """Mirrors src.utils.uninstall._is_managed_deployment(): only treat a
    folder as a real DockerSetup deployment if its .metadata.json carries
    the marker stamped by state.set_metadata()."""
    metadata_path = os.path.join(deploy_dir, ".metadata.json")
    if not os.path.exists(metadata_path):
        return False
    try:
        with open(metadata_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("managed_by") == MANAGED_BY_MARKER
    except Exception:
        return False


def force_update_all(deploy_dir: str, log=None):
    """Pulls the latest images and recreates every stack's containers.

    Equivalent to dockersetup.py's "[2] Force Update All Containers"
    headless action. Returns (ok: bool, failed_stacks: list[str]).
    """
    log = log or (lambda msg: None)
    return force_update_all_stacks(deploy_dir, progress_cb=log)


def uninstall_all(deploy_dir: str, remove_volumes: bool, log=None):
    """Tears down every stack and deletes the local stack/config folders.

    Non-interactive equivalent of src/utils/uninstall.main() for use from
    the GUI - the GUI is expected to have already obtained user confirmation
    (and the remove_volumes choice) via its own dialog before calling this.

    Returns (ok: bool, message: str).
    """
    log = log or (lambda msg: None)
    deploy_dir = os.path.abspath(deploy_dir)
    stacks_dir = os.path.join(deploy_dir, "stacks")
    metadata_path = os.path.join(deploy_dir, ".metadata.json")
    env_path = os.path.join(deploy_dir, ".env")

    if not os.path.exists(stacks_dir) or not is_managed_deployment(deploy_dir):
        return False, f"'{deploy_dir}' does not appear to be a valid DockerSetup directory."

    # Backup env file for safety, same as the CLI uninstall flow.
    if os.path.exists(env_path):
        try:
            backup_path = env_path + ".bak"
            shutil.copy2(env_path, backup_path)
            restrict_file_permissions(backup_path)
            log(f"[INFO] Saved backup of configuration to {backup_path}")
        except Exception as e:
            log(f"[WARN] Could not create .env backup: {str(e)}")

    docker_online = is_docker_online()

    failed_stacks = []
    if docker_online and os.path.exists(stacks_dir):
        ok, failed_stacks = teardown_all_stacks(deploy_dir, remove_volumes=remove_volumes, progress_cb=log)
    elif not docker_online:
        log("[WARN] Docker daemon is not running - containers/volumes cannot be stopped automatically.")

    if failed_stacks:
        return False, (
            "The following stacks failed to teardown cleanly and configuration "
            f"folders were left in place to avoid orphaning running containers: {', '.join(failed_stacks)}"
        )

    try:
        delete_stack_directories(deploy_dir, progress_cb=log)
        if os.path.exists(metadata_path):
            os.remove(metadata_path)
            log("[SUCCESS] Metadata file removed.")
    except Exception as e:
        return False, f"Error during file deletion: {str(e)}"

    return True, "Uninstall complete. Configuration folders and metadata removed."

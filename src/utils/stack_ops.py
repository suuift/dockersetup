"""Shared docker-compose stack force-update/teardown mechanics.

Consolidates the subprocess sequences and rmtree fallback that were
previously near-duplicated across dockersetup.py (the CLI "Force Update All
Containers" menu choice and the "Full Reset" teardown flow),
src/utils/uninstall.py, and src/gui/actions.py.

This module intentionally only contains the mechanics (subprocess calls,
filesystem cleanup). Interactive prompts (confirmations, console prints
aimed at CLI users) stay in their original call sites; callers pass an
optional progress_cb(str) to observe/report progress instead.
"""

import os
import shutil
import stat
import subprocess
import sys

from src.utils.paths import get_clean_env


def force_delete_fallback(func, path, exc_info):
    """shutil.rmtree onerror/onexc handler: clear read-only bit and retry.

    Best-effort - swallows any secondary failure so a single locked/
    root-owned file doesn't abort the whole cleanup.
    """
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        pass


def get_rmtree_opts() -> dict:
    """Returns the correct shutil.rmtree kwarg (onexc vs onerror) for the
    running Python version, wired to force_delete_fallback."""
    if sys.version_info >= (3, 12):
        return {"onexc": force_delete_fallback}
    return {"onerror": force_delete_fallback}


def rmtree_forced(path: str):
    """shutil.rmtree with the shared force-delete fallback applied."""
    shutil.rmtree(path, **get_rmtree_opts())


def force_update_all_stacks(deploy_dir: str, progress_cb=None):
    """Pulls the latest images and recreates every stack's containers.

    `docker compose up -d --pull always --remove-orphans` in every stack
    directory under <deploy_dir>/stacks.

    progress_cb, if given, is called with short status strings for each
    stack (e.g. "[INFO] Updating stack: sonarr...").

    Returns (ok: bool, failed_stacks: list[str]).
    """
    progress_cb = progress_cb or (lambda msg: None)
    stacks_dir = os.path.join(deploy_dir, "stacks")
    if not os.path.exists(stacks_dir):
        progress_cb("[ERROR] No stacks directory found - nothing to update.")
        return False, []

    failed_stacks = []
    for stack in sorted(os.listdir(stacks_dir)):
        full_path = os.path.join(stacks_dir, stack)
        if not os.path.isdir(full_path):
            continue
        if not os.path.exists(os.path.join(full_path, "docker-compose.yml")):
            continue
        progress_cb(f"[INFO] Updating stack: {stack}...")
        try:
            result = subprocess.run(
                ["docker", "compose", "up", "-d", "--pull", "always", "--remove-orphans"],
                cwd=full_path,
                env=get_clean_env(),
                capture_output=True,
            )
            if result.returncode != 0:
                progress_cb(f"[ERROR] Failed to update stack '{stack}': {result.stderr.decode('utf-8', errors='ignore').strip()}")
                failed_stacks.append(stack)
            else:
                progress_cb(f"[SUCCESS] Stack '{stack}' updated.")
        except Exception as e:
            progress_cb(f"[ERROR] Failed to update stack '{stack}': {str(e)}")
            failed_stacks.append(stack)

    return len(failed_stacks) == 0, failed_stacks


def teardown_all_stacks(deploy_dir: str, remove_volumes: bool = False, progress_cb=None):
    """Runs `docker compose down [--remove-orphans] [-v]` for every stack
    directory under <deploy_dir>/stacks.

    Returns (ok: bool, failed_stacks: list[str]). Does NOT delete any
    files - callers decide whether/how to clean up directories afterward
    based on the result (e.g. asking for confirmation on partial failure).
    """
    progress_cb = progress_cb or (lambda msg: None)
    stacks_dir = os.path.join(deploy_dir, "stacks")
    if not os.path.exists(stacks_dir):
        progress_cb("[ERROR] No stacks directory found - nothing to tear down.")
        return False, []

    down_args = ["docker", "compose", "down", "--remove-orphans"]
    if remove_volumes:
        down_args.append("-v")

    failed_stacks = []
    for stack in sorted(os.listdir(stacks_dir)):
        full_path = os.path.join(stacks_dir, stack)
        if not os.path.isdir(full_path):
            continue
        progress_cb(f"[INFO] Stopping stack: {stack}...")
        try:
            result = subprocess.run(down_args, cwd=full_path, env=get_clean_env(), capture_output=True)
            if result.returncode != 0:
                progress_cb(f"[WARN] docker compose down failed for stack '{stack}'.")
                failed_stacks.append(stack)
        except Exception as e:
            progress_cb(f"[ERROR] Error running docker compose for stack '{stack}': {str(e)}")
            failed_stacks.append(stack)

    return len(failed_stacks) == 0, failed_stacks


def is_docker_online() -> bool:
    """Best-effort check that the Docker daemon is reachable, used before
    attempting a teardown/force-update so callers can warn the user rather
    than have every subprocess call fail individually."""
    try:
        subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            env=get_clean_env(),
            timeout=4,
        )
        return True
    except Exception:
        return False


def delete_stack_directories(deploy_dir: str, extra_dirs=None, progress_cb=None):
    """Force-deletes <deploy_dir>/stacks (and any extra_dirs, e.g. appdata)
    using the shared force-delete rmtree fallback. Missing directories are
    silently skipped.
    """
    progress_cb = progress_cb or (lambda msg: None)
    stacks_dir = os.path.join(deploy_dir, "stacks")
    dirs_to_remove = [stacks_dir] + list(extra_dirs or [])
    for d in dirs_to_remove:
        if os.path.exists(d):
            try:
                rmtree_forced(d)
                progress_cb(f"[SUCCESS] Removed directory: {d}")
            except Exception as e:
                progress_cb(f"[ERROR] Failed to remove directory '{d}': {str(e)}")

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
import re
import shutil
import stat
import subprocess
import sys
import time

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
        if not os.path.isdir(full_path) or stack.startswith("."):
            continue  # ".removed" holds stacks retired by retire_stale_stacks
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


# Output of list_compose_containers(): project, service, state and name, tab separated.
_CONTAINER_FORMAT = ('{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.service"}}'
                     '\t{{.State}}\t{{.Names}}')


def list_compose_containers(timeout: float = 15):
    """Read-only `docker ps -a` of every compose-managed container, as a list of
    (project, service, state, name) tuples (state: running, exited, created, ...).
    None when docker cannot be asked (not installed, daemon down, timeout): the
    containers are then unknown, not absent."""
    try:
        result = subprocess.run(
            ["docker", "ps", "-a", "--filter", "label=com.docker.compose.project",
             "--format", _CONTAINER_FORMAT],
            capture_output=True, text=True, env=get_clean_env(), timeout=timeout,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    found = []
    for line in str(result.stdout or "").splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) == 4 and parts[0]:
            found.append(tuple(parts))
    return found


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


REMOVED_DIR_NAME = ".removed"
# Present in every compose file build_compose_stacks writes (COMPOSE_HEADER);
# a folder under stacks/ without it is not one of ours and is never touched.
_GENERATED_COMPOSE_MARKER = "x-common-keys-apps"


def _generated_compose_text(stack_dir: str):
    """The compose file text of a stack folder this tool generated, else None."""
    compose = os.path.join(stack_dir, "docker-compose.yml")
    if not os.path.isfile(compose):
        return None
    try:
        with open(compose, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except OSError:
        return None
    return text if _GENERATED_COMPOSE_MARKER in text else None


def find_stale_stacks(deploy_dir: str, active_names) -> list:
    """Names of generated stack folders under <deploy_dir>/stacks that are not
    in active_names, i.e. stacks whose selected services were all removed."""
    stacks_dir = os.path.join(deploy_dir, "stacks")
    if not os.path.isdir(stacks_dir):
        return []
    active = set(active_names)
    stale = []
    for name in sorted(os.listdir(stacks_dir)):
        full_path = os.path.join(stacks_dir, name)
        if name.startswith(".") or name in active or not os.path.isdir(full_path):
            continue
        if _generated_compose_text(full_path) is not None:
            stale.append(name)
    return stale


def retire_stale_stacks(deploy_dir: str, active_names, progress_cb=None, now=None):
    """Stops and retires stacks that no longer have any selected service.

    For each stale stack: `docker compose -p <stack> down --remove-orphans`
    (no -v: named volumes and appdata stay), then the stack folder (compose
    file and its .env) moves to <deploy_dir>/stacks/.removed/<stack>-<stamp>/
    so it is not started again. When `down` fails the folder is left in place
    (the next deploy retries) and the stack is reported as failed.

    An empty active_names retires nothing (see below).

    Returns (retired: list[str], failed: list[str]).
    """
    progress_cb = progress_cb or (lambda msg: None)
    if not list(active_names):
        # An empty selection is far more likely a lost or unsaved selection than
        # a wish to stop everything; removing every app is done with Full Reset.
        if find_stale_stacks(deploy_dir, []):
            progress_cb("[WARN] The service selection is empty; not stopping any stack.")
        return [], []
    stacks_dir = os.path.join(deploy_dir, "stacks")
    stamp = time.strftime("%Y%m%d-%H%M%S", now or time.localtime())
    retired, failed = [], []
    for name in find_stale_stacks(deploy_dir, active_names):
        full_path = os.path.join(stacks_dir, name)
        text = _generated_compose_text(full_path) or ""
        containers = re.findall(r"^\s*container_name:\s*(\S+)", text, re.MULTILINE)
        shown = f" ({', '.join(containers)})" if containers else ""
        progress_cb(f"[INFO] Stack '{name}' has no selected apps any more; stopping it{shown}...")
        try:
            result = subprocess.run(
                ["docker", "compose", "-p", name, "down", "--remove-orphans"],
                cwd=full_path, env=get_clean_env(), capture_output=True,
            )
            if result.returncode != 0:
                detail = (result.stderr or b"")
                detail = detail.decode("utf-8", errors="ignore").strip() if isinstance(detail, bytes) else str(detail).strip()
                progress_cb(f"[WARN] Could not stop stack '{name}'; leaving it in place: {detail}")
                failed.append(name)
                continue
        except Exception as e:
            progress_cb(f"[WARN] Could not stop stack '{name}'; leaving it in place: {str(e)}")
            failed.append(name)
            continue

        removed_dir = os.path.join(stacks_dir, REMOVED_DIR_NAME)
        target = os.path.join(removed_dir, f"{name}-{stamp}")
        n = 1
        while os.path.exists(target):
            target = os.path.join(removed_dir, f"{name}-{stamp}-{n}")
            n += 1
        try:
            os.makedirs(removed_dir, exist_ok=True)
            shutil.move(full_path, target)
        except Exception as e:
            progress_cb(f"[WARN] Stopped stack '{name}' but could not move its folder to {target}: {str(e)}")
            failed.append(name)
            continue
        retired.append(name)
        progress_cb(f"[SUCCESS] Stopped and removed stack '{name}'; its data was kept "
                    f"(appdata and volumes). Old compose file: {target}")
    return retired, failed

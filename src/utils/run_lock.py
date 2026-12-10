"""One apply at a time per deployment folder: `<deploy>/.dockersetup.lock`.

A run (GUI, `--config`, `--defaults` or the menu) takes the lock before it changes anything
and removes it when it ends. The file holds the process id and the start time as JSON. A lock
whose process is gone (a crashed or killed run) is stale and is taken over; a lock whose
process is alive refuses the second run with a message naming it. `--plan` only reads and
never takes the lock.

A stale lock is removed only by the run that holds `<lock>.takeover` (created O_EXCL), and only
after it has looked at the lock again under that guard: two runs that both saw the same stale lock
cannot both remove it, so the later one never deletes the lock the earlier one just took.
"""

import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Optional

LOCK_NAME = ".dockersetup.lock"
# A lock file that cannot be read is given this long before it counts as stale: the run that
# created it may be between creating the file and writing its pid into it.
_UNREADABLE_GRACE_SECONDS = 30
_GUARD_SUFFIX = ".takeover"


class RunLockedError(RuntimeError):
    """Another DockerSetup run holds the deployment's lock."""


class RunLockUnavailableError(RuntimeError):
    """The lock file cannot be created because access to the deployment folder keeps being
    denied. Not RunLockedError: no other run is involved."""


def lock_path(deploy_dir: str) -> str:
    return os.path.join(deploy_dir, LOCK_NAME)


def pid_alive(pid: int) -> bool:
    """True when a process with this id exists. Conservative: an answer that cannot be
    determined counts as alive, so a live run is never taken over by mistake."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists, we may not look
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _read_lock(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("pid"), int) else None


def _is_stale(path: str, holder: Optional[dict]) -> bool:
    if holder is None:
        try:
            return time.time() - os.path.getmtime(path) > _UNREADABLE_GRACE_SECONDS
        except OSError:
            return True  # it vanished: nothing holds it
    return not pid_alive(holder["pid"])


def _describe(holder: Optional[dict]) -> str:
    if not holder:
        return "another run"
    return f"another run (process {holder['pid']}, started {holder.get('started', 'at an unknown time')})"


def _refused(holder: Optional[dict], deploy_dir: str, path: str) -> RunLockedError:
    return RunLockedError(
        f"{_describe(holder)} is already working on {deploy_dir}. Wait for it to finish; if it "
        f"crashed, delete {path} and run again.")


def _remove_stale(path: str, deploy_dir: str) -> None:
    """Removes the stale lock `path` under the takeover guard, after checking it again. Raises
    RunLockedError when it turned out to be live meanwhile (another run took it over first).
    Returns without removing when another run holds the guard; the caller tries again. Raises
    PermissionError when the guard cannot be created: on Windows that is also what creating a
    file another run just unlinked (handle still open) reports, so the caller retries it."""
    guard = path + _GUARD_SUFFIX
    try:
        guard_fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(guard) > _UNREADABLE_GRACE_SECONDS:
                os.remove(guard)  # left behind by a run that died while taking over
        except OSError:
            pass
        time.sleep(0.05)
        return
    os.close(guard_fd)
    try:
        holder = _read_lock(path)
        if not os.path.lexists(path):
            # Already gone. Creating a lock does not take the guard, so a run may create a fresh one
            # right now; removing "the stale lock" here would delete that live lock.
            return
        if not _is_stale(path, holder):
            raise _refused(holder, deploy_dir, path)
        try:
            os.remove(path)  # stale: its process is gone
        except FileNotFoundError:
            pass
        except OSError as e:
            raise RunLockedError(f"The stale lock {path} could not be removed ({e}).")
    finally:
        try:
            os.remove(guard)
        except OSError:
            pass


def acquire_run_lock(deploy_dir: str) -> str:
    """Takes `<deploy>/.dockersetup.lock` and returns its path. Raises RunLockedError when a
    live run holds it; a stale one (its process is gone) is removed and taken over."""
    os.makedirs(deploy_dir, exist_ok=True)
    path = lock_path(deploy_dir)
    payload = json.dumps({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"),
                          "started_epoch": time.time()})
    denied: Optional[PermissionError] = None
    for _attempt in range(40):
        denied = None
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _read_lock(path)
            if not _is_stale(path, holder):
                raise _refused(holder, deploy_dir, path)
            try:
                _remove_stale(path, deploy_dir)
            except PermissionError as e:
                denied = e  # Windows: the guard was unlinked a moment ago; retry like FileExistsError
                time.sleep(0.05)
            continue
        except PermissionError as e:
            denied = e  # Windows: the lock was unlinked a moment ago and a handle is still open
            time.sleep(0.05)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        return path
    if denied is not None:
        raise RunLockUnavailableError(
            f"Could not take the lock {path}: access to it was denied on every attempt ({denied}). "
            f"Check that {deploy_dir} is writable.") from denied
    raise RunLockedError(f"Could not take the lock {path}: it keeps being recreated by another run.")


def release_run_lock(deploy_dir: str) -> None:
    """Removes the lock when this process holds it. Never raises; a lock of another process stays."""
    path = lock_path(deploy_dir)
    holder = _read_lock(path)
    if holder is not None and holder["pid"] != os.getpid():
        return
    try:
        os.remove(path)
    except OSError:
        pass


@contextmanager
def run_lock(deploy_dir: str):
    """`with run_lock(dir):` holds the lock for the block; RunLockedError on entry when taken."""
    acquire_run_lock(deploy_dir)
    try:
        yield
    finally:
        release_run_lock(deploy_dir)

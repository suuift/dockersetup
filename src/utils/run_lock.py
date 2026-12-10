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
# On Windows, deleting a file fails with PermissionError while another run has it open to read it (a
# `_read_lock` in a run that is checking the lock). That lasts for microseconds, so deleting retries.
_UNLINK_ATTEMPTS = 20
_UNLINK_PAUSE_SECONDS = 0.05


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
            text = f.read()  # the handle is closed right here: it blocks deleting the file on Windows
        data = json.loads(text)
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


def _unlink(path: str) -> None:
    """os.remove that retries PermissionError (Windows: a reader has the file open for a moment).
    A file that is already gone is fine. Raises the last error when the retries run out."""
    for attempt in range(_UNLINK_ATTEMPTS):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if attempt == _UNLINK_ATTEMPTS - 1:
                raise
            time.sleep(_UNLINK_PAUSE_SECONDS)


def _describe(holder: Optional[dict]) -> str:
    if not holder:
        return "another run"
    return f"another run (process {holder['pid']}, started {holder.get('started', 'at an unknown time')})"


def _refused(holder: Optional[dict], deploy_dir: str, path: str) -> RunLockedError:
    return RunLockedError(
        f"{_describe(holder)} is already working on {deploy_dir}. Wait for it to finish; if it "
        f"crashed, delete {path} and run again.")


def _remove_stale(path: str, deploy_dir: str) -> bool:
    """Removes the stale lock `path` under the takeover guard, after checking it again. Raises
    RunLockedError when it turned out to be live meanwhile (another run took it over first).
    Returns True without removing when another run holds the guard (the caller tries again), False
    otherwise. Raises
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
        return True
    os.close(guard_fd)
    try:
        holder = _read_lock(path)
        if not os.path.lexists(path):
            # Already gone. Creating a lock does not take the guard, so a run may create a fresh one
            # right now; removing "the stale lock" here would delete that live lock.
            return False
        if not _is_stale(path, holder):
            raise _refused(holder, deploy_dir, path)
        try:
            _unlink(path)  # stale: its process is gone
        except OSError as e:
            raise RunLockedError(f"The stale lock {path} could not be removed ({e}).")
    finally:
        try:
            _unlink(guard)
        except OSError:
            pass
    return False


def acquire_run_lock(deploy_dir: str) -> str:
    """Takes `<deploy>/.dockersetup.lock` and returns its path. Raises RunLockedError when a
    live run holds it; a stale one (its process is gone) is removed and taken over."""
    os.makedirs(deploy_dir, exist_ok=True)
    path = lock_path(deploy_dir)
    payload = json.dumps({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"),
                          "started_epoch": time.time()})
    denied: Optional[PermissionError] = None
    guard_busy = False  # the last attempt found the takeover guard held by someone else
    for _attempt in range(40):
        denied = None
        guard_busy = False
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _read_lock(path)
            if not _is_stale(path, holder):
                raise _refused(holder, deploy_dir, path)
            try:
                guard_busy = _remove_stale(path, deploy_dir)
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
    if guard_busy:
        raise RunLockedError(
            f"Could not take the lock {path}: a previous takeover of it was interrupted and left "
            f"{path + _GUARD_SUFFIX} behind. Run again in about {_UNREADABLE_GRACE_SECONDS} seconds, or "
            f"delete that file if no other run is working on {deploy_dir}.")
    raise RunLockedError(f"Could not take the lock {path}: it keeps being recreated by another run.")


def release_run_lock(deploy_dir: str) -> None:
    """Removes the lock when this process holds it. Never raises; a lock of another process stays.
    When the file cannot be deleted even after retrying (Windows: another program keeps it open), it
    is overwritten with pid 0, which no process has, so the next run counts it as stale and takes it
    over; a warning says what happened. Treating our own pid as reclaimable instead would let two
    threads of one process (same pid) both take the lock."""
    path = lock_path(deploy_dir)
    holder = _read_lock(path)
    if holder is not None and holder["pid"] != os.getpid():
        return
    try:
        _unlink(path)
        return
    except OSError as e:
        error = e
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"pid": 0, "released_by": os.getpid()}, f)
        outcome = "marked it released (pid 0), so the next run takes it over"
    except OSError:
        outcome = f"could not mark it released either; delete {path} before the next run"
    try:
        from src.utils.logger import write_log
        write_log(f"Could not delete the run lock {path} ({error}); {outcome}.", "WARNING")
    except Exception:
        pass


@contextmanager
def run_lock(deploy_dir: str):
    """`with run_lock(dir):` holds the lock for the block; RunLockedError on entry when taken."""
    acquire_run_lock(deploy_dir)
    try:
        yield
    finally:
        release_run_lock(deploy_dir)

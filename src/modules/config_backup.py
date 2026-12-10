"""Config backup and restore (--backup-config / --restore-config).

A backup is a timestamped zip in <deploy dir>/backups holding only the
generated configuration: the master .env, .metadata.json, the setup file
dockersetup.yml and every stack's docker-compose.yml and .env. Appdata is
NOT included. The zip contains secrets (passwords, API keys), so it is
restricted to the owner and the command warns about it.
"""

import os
import platform
import re
import stat
import subprocess
import tempfile
import zipfile
from datetime import datetime

from src.modules.answer_file import SETUP_FILE_NAME
from src.utils.logger import write_log
from src.utils.paths import resolve_path_slash
from src.utils.state import clear_metadata_cache, restrict_file_permissions

BACKUP_DIR_NAME = "backups"
BACKUP_PREFIX = "dockersetup-config-"
PRE_RESTORE_PREFIX = "dockersetup-pre-restore-"

# The only names a backup may contain (and a restore may write). Anything else,
# including absolute paths and "..", is rejected before a single file is
# written, so a hand-made zip cannot write outside the deployment folder.
# A stack name may not contain control characters or end in a dot or space, so
# "." and ".." (and "..." on Windows) cannot be used as one. Matched with
# fullmatch: "$" would also accept a trailing newline.
_STACK_NAME = r"[^/\\:\x00-\x1f]*[^/\\:\x00-\x1f. ]"
_ALLOWED_NAME = re.compile(rf"\.env|\.metadata\.json|dockersetup\.yml|stacks/{_STACK_NAME}/(docker-compose\.yml|\.env)")


def _is_allowed(name: str) -> bool:
    return _ALLOWED_NAME.fullmatch(name) is not None


def _restrict_dir(path: str):
    """Owner-only folder: chmod 700 on POSIX; on Windows the inheritance is
    reset and the current user and Administrators get full control, passed on
    to new files and folders inside (OI)(CI). Best-effort, like
    restrict_file_permissions: a failure is logged, never raised."""
    try:
        if platform.system() == "Windows":
            import getpass
            result = subprocess.run(
                ["icacls", path, "/inheritance:r",
                 "/grant", f"{getpass.getuser()}:(OI)(CI)F", "/grant", "*S-1-5-32-544:(OI)(CI)F"],
                capture_output=True, text=True)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip()
                write_log(f"icacls failed (exit {result.returncode}) restricting {path}: {detail}", level="WARN")
        else:
            os.chmod(path, 0o700)
    except Exception as e:
        write_log(f"Failed to restrict permissions on {path}: {str(e)}", level="WARN")


def _collect(deploy_dir: str) -> list:
    """(absolute path, archive name) of every config file that exists."""
    found = []
    for name in (".env", ".metadata.json", SETUP_FILE_NAME):
        path = os.path.join(deploy_dir, name)
        if os.path.isfile(path):
            found.append((path, name))
    stacks = os.path.join(deploy_dir, "stacks")
    if os.path.isdir(stacks):
        for stack in sorted(os.listdir(stacks)):
            for name in ("docker-compose.yml", ".env"):
                path = os.path.join(stacks, stack, name)
                if os.path.isfile(path):
                    found.append((path, f"stacks/{stack}/{name}"))
    return [(p, a) for p, a in found if _is_allowed(a)]


def backup_config(deploy_dir: str, prefix: str = BACKUP_PREFIX, now: datetime = None) -> str:
    """Writes the zip and returns its path. Raises ValueError when the folder
    has no .env (nothing worth backing up)."""
    files = _collect(deploy_dir)
    if not any(a == ".env" for _, a in files):
        raise ValueError(f"No .env found in {deploy_dir}; there is no deployment configuration to back up.")
    backups = os.path.join(deploy_dir, BACKUP_DIR_NAME)
    os.makedirs(backups, exist_ok=True)
    _restrict_dir(backups)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    zip_path = os.path.join(backups, f"{prefix}{stamp}.zip")
    counter = 1
    while os.path.exists(zip_path):  # two backups in the same second
        counter += 1
        zip_path = os.path.join(backups, f"{prefix}{stamp}-{counter}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, arcname in files:
            zf.write(path, arcname)
    restrict_file_permissions(zip_path)
    return resolve_path_slash(zip_path)


def _read_backup(zip_path: str) -> dict:
    """Validated {archive name: bytes}. Raises ValueError on a bad zip."""
    if not os.path.isfile(zip_path):
        raise ValueError(f"Backup file not found: {zip_path}")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = [i.filename for i in zf.infolist() if not i.is_dir()]
            bad = [n for n in names if not _is_allowed(n)]
            if bad:
                raise ValueError(f"Not a DockerSetup config backup (unexpected entries: {', '.join(bad[:3])}).")
            if ".env" not in names:
                raise ValueError("Not a DockerSetup config backup (no .env inside).")
            return {n: zf.read(n) for n in names}
    except zipfile.BadZipFile:
        raise ValueError(f"Not a valid zip file: {zip_path}")


# Files that hold secrets: owner-only. Every other restored file (the compose
# files) keeps normal permissions.
_PRIVATE_NAMES = (".env", ".metadata.json")
_DEFAULT_MODE = 0o644


class RestoreFailed(OSError):
    """A restore could not finish. The message is meant to be shown as is: it
    says what failed, what was rolled back and which pre-restore zip holds the
    previous files."""


def _write_temp(target: str, data: bytes) -> str:
    """Writes data to a new temp file in target's folder and returns its path.
    mkstemp creates it owner-only (mode 600). A secrets file (.env,
    .metadata.json) keeps that and, on Windows, its ACL is restricted while it
    is still empty, so the contents are never readable by anyone else. Any
    other file (compose) gets the mode of the file it replaces, else 0644 (on
    Windows it keeps the folder's inherited ACL). Permissions travel with the
    file through os.replace."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".restore-", suffix=".tmp")
    try:
        os.close(fd)
        if os.path.basename(target) in _PRIVATE_NAMES:
            restrict_file_permissions(tmp)
        else:
            try:
                mode = stat.S_IMODE(os.stat(target).st_mode)
            except OSError:
                mode = _DEFAULT_MODE
            try:
                os.chmod(tmp, mode)
            except OSError as e:
                write_log(f"Failed to set permissions on {tmp}: {str(e)}", level="WARN")
        with open(tmp, "wb") as f:
            f.write(data)
    except BaseException:
        _remove_quietly(tmp)
        raise
    return tmp


def _remove_quietly(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


def _make_dirs(path: str, created: list):
    """makedirs that records which folders it had to create (outermost first)."""
    missing = []
    while path and not os.path.isdir(path):
        missing.append(path)
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    if missing:
        os.makedirs(missing[0], exist_ok=True)
    created.extend(reversed(missing))


def _remove_created_dirs(created: list):
    for path in reversed(created):  # innermost first; rmdir only removes empty folders
        try:
            os.rmdir(path)
        except OSError:
            pass


def _roll_back(deploy_dir: str, replaced: list, new_names: set, saved) -> list:
    """Puts back every file in `replaced` (archive names): from the pre-restore
    zip when it held the file, else it is deleted when the restore created it
    (`new_names`). Returns the names that could not be put back."""
    previous = {}
    if saved:
        try:
            previous = _read_backup(saved)
        except (ValueError, OSError) as e:
            write_log(f"Could not read the pre-restore backup {saved}: {str(e)}", level="ERROR")
            return list(replaced)
    failed = []
    for name in reversed(replaced):
        target = os.path.join(deploy_dir, *name.split("/"))
        try:
            if name in previous:
                tmp = _write_temp(target, previous[name])
                try:
                    os.replace(tmp, target)
                except BaseException:
                    _remove_quietly(tmp)
                    raise
            elif name in new_names:
                os.remove(target)  # created by this restore
            else:
                failed.append(name)  # existed but was not in a pre-restore backup
        except OSError as e:
            write_log(f"Rollback of {target} failed: {str(e)}", level="ERROR")
            failed.append(name)
    return failed


def restore_config(zip_path: str, deploy_dir: str) -> list:
    """Writes the backup's files into deploy_dir (overwriting) and returns the
    restored names. The caller has already confirmed. The current files are
    saved first as a pre-restore backup so a wrong restore can be undone.
    Raises RestoreFailed (after rolling back) when a file cannot be replaced."""
    contents = _read_backup(zip_path)
    saved = None
    try:
        saved = backup_config(deploy_dir, prefix=PRE_RESTORE_PREFIX)
        write_log(f"Saved the current config to {saved} before restoring.", level="INFO")
    except ValueError:
        pass  # nothing there yet (restoring onto a fresh folder)
    # Phase 1: every file goes to its own temp file next to its target (secrets
    # owner-only before any data is written). Phase 2: replace. A failure in
    # phase 1 leaves the deployment untouched and removes the temp files and
    # the folders created for them. A failure in phase 2 rolls back the files
    # already replaced from the pre-restore backup.
    staged = []
    created_dirs = []
    try:
        for name, data in contents.items():
            target = os.path.join(deploy_dir, *name.split("/"))
            _make_dirs(os.path.dirname(target), created_dirs)
            staged.append((name, _write_temp(target, data), target))
    except BaseException:
        for _, tmp, _ in staged:
            _remove_quietly(tmp)
        _remove_created_dirs(created_dirs)
        raise
    replaced = []
    new_names = {name for name, _, target in staged if not os.path.exists(target)}
    for name, tmp, target in staged:
        try:
            os.replace(tmp, target)
        except OSError as e:
            for _, leftover, _ in staged:
                _remove_quietly(leftover)  # already replaced ones no longer exist
            failed = _roll_back(deploy_dir, replaced, new_names, saved)
            _remove_created_dirs(created_dirs)
            clear_metadata_cache()
            write_log(f"Restore failed replacing {target}: {str(e)}", level="ERROR")
            raise RestoreFailed(_failure_message(name, e, replaced, failed, saved)) from e
        replaced.append(name)
    clear_metadata_cache()
    return sorted(contents)


def _failure_message(name: str, error: Exception, replaced: list, failed: list, saved) -> str:
    text = f"Restore failed while replacing {name}: {error}."
    if failed:
        text += f" Could not put back {', '.join(failed)}; the deployment is only partly restored."
    else:
        text += (f" The {len(replaced)} file(s) already replaced were put back; the configuration is as it was."
                 if replaced else " Nothing was changed.")
    if saved:
        text += f" The previous files are in the pre-restore backup {saved}."
    else:
        text += " There was no .env to back up, so there is no pre-restore backup."
    return text


def _cli_value(argv: list, flag: str):
    for i, arg in enumerate(argv):
        if arg == flag and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
            return argv[i + 1]
        if arg.startswith(flag + "="):
            return arg.split("=", 1)[1]
    return None


def run_config_cli(argv: list, default_dir: str, headless: bool, confirm=None, out=print) -> int:
    """Handles --backup-config and --restore-config <zip>. Returns an exit code.

    Deployment folder: --deploy-dir, else the DEPLOY_DIR environment variable,
    else default_dir. Restore asks for confirmation; with no terminal
    (headless) it refuses unless --yes is given. `confirm(message) -> bool`
    is the interactive prompt (injected for tests)."""
    deploy_dir = resolve_path_slash(_cli_value(argv, "--deploy-dir") or os.environ.get("DEPLOY_DIR") or default_dir)

    if "--backup-config" in argv:
        try:
            path = backup_config(deploy_dir)
        except ValueError as e:
            out(f"[!] {e}")
            return 1
        out(f"[OK] Config backup written to {path}")
        out("[!] The backup contains secrets (.env passwords and API keys). Keep it private and do not commit it.")
        out("    Not included: appdata (your apps' own data).")
        return 0

    zip_path = _cli_value(argv, "--restore-config")
    if not zip_path:
        out("[!] --restore-config needs the path of a backup zip.")
        return 1
    try:
        contents = _read_backup(zip_path)
    except ValueError as e:
        out(f"[!] {e}")
        return 1
    if "--yes" not in argv:
        if headless:
            out("[!] Restore overwrites the current .env, .metadata.json and compose files. "
                "Run it with --yes to confirm when there is no terminal.")
            return 1
        message = (f"Restore {len(contents)} file(s) from {zip_path} into {deploy_dir}? "
                   "This overwrites the current .env, .metadata.json and compose files.")
        if confirm is None or not confirm(message):
            out("Restore cancelled; nothing was changed.")
            return 1
    # A restore rewrites .env, .metadata.json and the compose files, so it takes the run lock: it must
    # not change them under a run that is applying to the same folder.
    from src.utils.run_lock import RunLockedError, RunLockUnavailableError, acquire_run_lock, release_run_lock
    try:
        acquire_run_lock(deploy_dir)
    except (RunLockedError, RunLockUnavailableError) as e:
        out(f"[!] {e} Nothing was restored.")
        return 1
    try:
        restored = restore_config(zip_path, deploy_dir)
    except RestoreFailed as e:
        out(f"[!] {e}")
        return 1
    finally:
        release_run_lock(deploy_dir)
    out(f"[OK] Restored {len(restored)} file(s) into {deploy_dir}.")
    out("[!] The restored .env contains secrets. Re-run the setup (or 'docker compose up -d' in each stack) to apply it.")
    return 0

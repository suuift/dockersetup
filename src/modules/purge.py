"""`--purge`: delete the data of apps a run removed.

Build-order step 11 of the apply design. A removal stops an app and keeps its data;
only `--purge`, confirmed on its own, deletes it: the app's appdata folder(s) and its
named docker volumes. Nothing here runs without the flag, and nothing is deleted
outside <deploy dir>/appdata (a folder that resolves elsewhere is refused).

What belongs to an app is read from its compose template, not guessed from its key: the
qbittorrent app keeps its data in appdata/qbit, a PostgreSQL app in appdata/postgres.
A folder or volume that an app that stays also uses is never touched. Only folders the app
owns are targeted: a read-only (`:ro`) mount is another app's folder it merely reads (crowdsec
reads appdata/npm/logs), and a folder another catalog app, selected or not, keeps its data in
is never the target of this app's purge.
"""

import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

APPDATA = "appdata"
_APPDATA_REF = re.compile(r"\$\{?(?:DOCKERDIR|DEPLOY_DIR)\}?[/\\]appdata[/\\]([^/\\\s:\"']+)")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SERVICE_NAME = re.compile(r"^  ([A-Za-z0-9][A-Za-z0-9_.-]*):\s*$", re.MULTILINE)


@dataclass
class PurgeTargets:
    """What purging one app would delete, from its template."""
    key: str
    stack: str = ""
    dirs: List[str] = field(default_factory=list)      # folder names under appdata/
    volumes: List[str] = field(default_factory=list)   # docker volume names, project-prefixed
    services: List[str] = field(default_factory=list)  # compose service names, for the "still running" check


def _template(app) -> str:
    try:
        return app.get_compose_template() or ""
    except Exception:
        return ""


def _is_read_only(line: str) -> bool:
    """True when a volume line mounts its source read-only (`src:/path:ro`, `:ro,z`)."""
    parts = line.strip().rstrip("\"'").split(":")
    return len(parts) >= 3 and "ro" in parts[-1].split(",")


def _appdata_dirs(template: str, include_read_only: bool = False) -> List[str]:
    """Folders under appdata/ a template mounts. Read-only mounts are left out unless
    `include_read_only`: an app only reads those, it does not own them."""
    found = []
    for line in template.splitlines():
        if not include_read_only and _is_read_only(line):
            continue
        found.extend(m for m in _APPDATA_REF.findall(line) if _SAFE_NAME.match(m))
    return list(dict.fromkeys(found))


def _named_volumes(template: str) -> List[str]:
    """Volume names a template's service `volumes:` lists as `name:/path` (a bare name is a
    docker named volume; a path, an env reference or a ./ source is not)."""
    names, in_volumes = [], False
    for line in template.splitlines():
        stripped = line.strip()
        if re.match(r"^volumes:\s*$", stripped):
            in_volumes = True
            continue
        if not in_volumes:
            continue
        if stripped.startswith("-"):
            source = stripped[1:].strip().strip("\"'").split(":")[0]
            if source and _SAFE_NAME.match(source):
                names.append(source)
        elif stripped and not stripped.startswith("#"):
            in_volumes = False
    return list(dict.fromkeys(names))


def purge_targets(key: str, apps: dict, keep: Iterable[str] = ()) -> PurgeTargets:
    """The appdata folders and named volumes only `key` uses: those an app in `keep` (the apps
    that stay) also uses are left out. An app without an appdata reference in its template
    falls back to appdata/<key>."""
    app = apps.get(key)
    template = _template(app) if app else ""
    stack = (getattr(app, "stack_group", "") or "utilities") if app else ""
    dirs = _appdata_dirs(template) or ([key] if _SAFE_NAME.match(key) else [])
    # A folder another catalog app (selected or not) keeps its data in is not this app's to delete.
    owned_elsewhere = set()
    for other_key, other_app in apps.items():
        if other_key != key:
            owned_elsewhere.update(_appdata_dirs(_template(other_app)))
    dirs = [d for d in dirs if d not in owned_elsewhere]
    volumes = _named_volumes(template)
    for other_key in keep:
        if other_key == key or other_key not in apps:
            continue
        other = _template(apps[other_key])
        shared_dirs = set(_appdata_dirs(other, include_read_only=True))
        dirs = [d for d in dirs if d not in shared_dirs]
        if (getattr(apps[other_key], "stack_group", "") or "utilities") == stack:
            volumes = [v for v in volumes if v not in set(_named_volumes(other))]
    return PurgeTargets(key=key, stack=stack, dirs=dirs, volumes=[f"{stack}_{v}" for v in volumes],
                        services=_SERVICE_NAME.findall(template))


def describe_targets(targets: PurgeTargets) -> str:
    """The plan line for one purge."""
    parts = [f"{APPDATA}/{d}" for d in targets.dirs] + [f"volume {v}" for v in targets.volumes]
    what = ", ".join(parts) if parts else "nothing (it has no data folder or volume of its own)"
    return f"delete the data of {targets.key}: {what}"


def is_inside(root: str, path: str) -> bool:
    """True when `path` resolves (links followed) to somewhere strictly below `root`."""
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    if real_path == real_root:
        return False
    try:
        return os.path.commonpath([real_root, real_path]) == real_root
    except ValueError:  # another drive
        return False


def _running_services(stack: str, services: List[str]) -> Optional[List[str]]:
    """Which of `services` still have a running container in project `stack`; None when
    docker cannot be asked (then nothing is known, so nothing is deleted)."""
    from src.utils.stack_ops import list_compose_containers
    rows = list_compose_containers()
    if rows is None:
        return None
    return sorted({svc for project, svc, state, _ in rows
                   if project == stack and svc in services and state in ("running", "restarting")})


def _remove_volume(name: str) -> Tuple[bool, str]:
    from src.utils.paths import get_clean_env
    try:
        result = subprocess.run(["docker", "volume", "rm", name], capture_output=True, text=True,
                                env=get_clean_env(), timeout=60)
    except Exception as e:
        return False, str(e)
    if result.returncode == 0:
        return True, ""
    detail = str(result.stderr or "").strip()
    return ("no such volume" in detail.lower()), detail  # already gone is fine


def purge_service(deploy_dir: str, targets: PurgeTargets, progress_cb: Optional[Callable] = None) -> bool:
    """Deletes one app's appdata folders and named volumes. Returns False when something
    could not be deleted, or was refused. Nothing is deleted while a container of the
    app still runs or docker cannot be asked."""
    say = progress_cb or (lambda message: None)
    appdata_root = os.path.join(deploy_dir, APPDATA)
    running = _running_services(targets.stack, targets.services) if targets.services else []
    if running is None:
        say(f"[WARN] {targets.key}: docker cannot be asked whether its container still runs; its data is kept.")
        return False
    if running:
        say(f"[WARN] {targets.key}: its container is still running ({', '.join(running)}); its data is kept.")
        return False

    ok = True
    from src.utils.stack_ops import rmtree_forced
    for name in targets.dirs:
        path = os.path.join(appdata_root, name)
        if not os.path.lexists(path):
            continue
        if not _SAFE_NAME.match(name) or not is_inside(appdata_root, path) \
                or not is_inside(deploy_dir, path) or os.path.islink(path):
            say(f"[WARN] {targets.key}: refused to delete {path}: it is not a folder inside {appdata_root}.")
            ok = False
            continue
        try:
            rmtree_forced(path)
        except Exception as e:
            say(f"[ERROR] {targets.key}: could not delete {path}: {str(e)}")
            ok = False
            continue
        if os.path.lexists(path):
            say(f"[WARN] {targets.key}: some files in {path} could not be deleted (locked or owned by another user).")
            ok = False
        else:
            say(f"[SUCCESS] Deleted {path}")
    for volume in targets.volumes:
        removed, detail = _remove_volume(volume)
        if removed:
            say(f"[SUCCESS] Deleted docker volume {volume}")
        else:
            say(f"[WARN] {targets.key}: could not delete docker volume {volume}: {detail}")
            ok = False
    return ok


def purge_removed(deploy_dir: str, keys: Iterable[str], apps: Optional[Dict] = None, keep: Iterable[str] = (),
                  progress_cb: Optional[Callable] = None) -> Tuple[List[str], List[str]]:
    """Purges every app in `keys` that is not in `keep` (an app that stays is never purged).
    Returns (purged, failed) app keys."""
    if apps is None:
        from src.apps.loader import load_apps
        apps = load_apps()
    keep = list(keep)
    purged, failed = [], []
    for key in dict.fromkeys(keys):
        if key in keep:
            (progress_cb or (lambda m: None))(f"[WARN] {key} is still selected; its data is kept.")
            failed.append(key)
            continue
        if purge_service(deploy_dir, purge_targets(key, apps, keep), progress_cb):
            purged.append(key)
        else:
            failed.append(key)
    return purged, failed

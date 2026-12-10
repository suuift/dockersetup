"""The plan: what a run would change, from the setup file and the current state.

Build-order step 4 of the apply design. `make_plan(desired, current)` compares
what the user wants (an AnswerFile, normally <deploy>/dockersetup.yml) with
what `current_state.snapshot()` found and lists the differences as `Change`
items. It only reads: nothing here writes a file or runs a process.

Kinds in this version: add_service, remove_service, change_setting,
update_templates, start_container (a stack on disk whose container docker does
not report as running; only when the snapshot asked docker), broken_link and
missing_link (from the link probe, only when the snapshot asked for it; report only, a
run changes nothing for them, so they do not make the plan "pending"), and purge_data
(only when `make_plan(..., purge=True)`, i.e. with --purge: one per removed service, listing the
appdata folders and volumes that would be deleted). A removal stops the app's container and keeps its data
(`destructive=True` marks it for the confirmation that a later step adds).
Hand edits to a non-secret .env value that differ from the setup file are
shown as "change ... back": the setup file wins, nothing is silent.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.modules.answer_file import AnswerFile, is_generate_sentinel
from src.modules.current_state import LINK_BROKEN, LINK_MISSING, LINK_UNREACHABLE, CurrentState, is_private_key
from src.utils.paths import resolve_path_slash

ADD_SERVICE = "add_service"
REMOVE_SERVICE = "remove_service"
CHANGE_SETTING = "change_setting"
UPDATE_TEMPLATES = "update_templates"
START_CONTAINER = "start_container"
BROKEN_LINK = "broken_link"
MISSING_LINK = "missing_link"
PURGE_DATA = "purge_data"
# Reported, never applied: they do not count as changes pending.
REPORT_ONLY = (BROKEN_LINK, MISSING_LINK)

# Answer-file env names that map to a differently named .env key.
_BUILTIN_ENV_KEYS = {"tz": "TZ", "puid": "PUID", "pgid": "PGID", "datadrive": "DATADRIVE",
                     "http_username": "HTTP_USERNAME", "http_password": "HTTP_PASSWORD"}


@dataclass(frozen=True)
class Change:
    kind: str
    target: str
    detail: str
    destructive: bool = False


@dataclass
class Plan:
    changes: List[Change] = field(default_factory=list)
    # Things worth knowing that are not changes (an unreadable compose file).
    problems: List[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return any(c.kind not in REPORT_ONLY for c in self.changes)

    def of_kind(self, kind: str) -> List[Change]:
        return [c for c in self.changes if c.kind == kind]


def _desired_env(desired: AnswerFile) -> Dict[str, str]:
    """The .env key -> value pairs the setup file states (unset ones left out)."""
    wanted: Dict[str, str] = {}
    for name, env_key in _BUILTIN_ENV_KEYS.items():
        value = getattr(desired.env, name)
        if value is not None:
            wanted[env_key] = str(value)
    for key, value in (desired.env.model_extra or {}).items():
        if value is None:
            continue
        text = ("true" if value else "false") if isinstance(value, bool) else str(value)
        wanted.setdefault(str(key), text)
    return wanted


def desired_env_values(desired: AnswerFile) -> Dict[str, str]:
    """The non-secret .env values the setup file states, as .env keys: "generate" entries
    and private keys (secrets, account names) are left out, so the result is safe to show
    and to prefill a form with."""
    return {key: value for key, value in _desired_env(desired).items()
            if not is_generate_sentinel(value) and not is_private_key(key)}


def review_plan(desired: AnswerFile, deploy_dir: str) -> Plan:
    """The plan a GUI review page shows: the files, the containers docker reports
    (read-only `docker ps -a`) and the links setup created (reads and /test only).
    Reads only. Raises ValueError when the deployment's metadata cannot be read: its
    state is then unknown, and a plan from it would list everything as new."""
    from src.modules.current_state import snapshot

    state = snapshot(deploy_dir, containers=True, links=True)
    if state.metadata_error:
        raise ValueError(f"{state.metadata_error}. Fix or restore {deploy_dir}/.metadata.json "
                         "(see --restore-config), then review the plan again.")
    return make_plan(desired, state)


def _same(key: str, a: str, b: str) -> bool:
    """Equal .env values; paths compare by their normalised form (D:/Media is D:\\Media/)."""
    if key == "DATADRIVE":
        return _norm_path(a) == _norm_path(b)
    return a == b


def _norm_path(value: str) -> str:
    """Forward slashes, no trailing slash (a drive root such as D:/ keeps it)."""
    norm = resolve_path_slash(value)
    return norm if len(norm) <= 3 else norm.rstrip("/")


def _setting_changes(desired: AnswerFile, current: CurrentState) -> List[Change]:
    from src.modules.env_wizard import is_secret_name

    changes = []
    for key, value in sorted(_desired_env(desired).items()):
        if is_generate_sentinel(value):
            continue  # keep the value in .env, or create one: not a change
        if is_private_key(key):
            if current.secret_matches(key, value):
                continue
            verb = "change" if key in current.secrets_set else "set"
            # Secret-named keys are "secret"; the others kept private (account names) are "private".
            label = "secret" if is_secret_name(key) else "private"
            changes.append(Change(CHANGE_SETTING, key, f"{verb} {key} ({label}; the value is not shown)"))
            continue
        wanted = resolve_path_slash(value) if key == "DATADRIVE" else value
        have = current.env.get(key)
        if have is None or have == "":
            changes.append(Change(CHANGE_SETTING, key, f"set {key} to {wanted}"))
        elif not _same(key, have, wanted):
            changes.append(Change(CHANGE_SETTING, key, f"change {key} from {have} to {wanted}"))
    return changes


def _stack_of(key: str, apps: dict) -> str:
    """The stack folder an app is generated into (compose_build: its stack_group, else "utilities")."""
    app = apps.get(key)
    return (getattr(app, "stack_group", "") or "utilities") if app else ""


def _removal_detail(key: str, wanted: List[str], apps: dict, purge: bool = False) -> str:
    """What a run does when `key` is no longer selected. The app is left out of its
    stack's compose file and the stack is started again with --remove-orphans, which
    removes its container. When that was the last app of its stack, deploy_stacks
    retires the stack instead (stack_ops.retire_stale_stacks: `docker compose -p <stack>
    down --remove-orphans`, no -v, and the stack folder moves to stacks/.removed).
    The data folder is never touched, except by --purge (`purge`), which the next line of the plan says."""
    stack = _stack_of(key, apps)
    data = "its data is deleted, see below" if purge else "its data folder is kept"
    if stack and any(_stack_of(k, apps) == stack for k in wanted):
        return f"remove {key} (its container is removed when stack '{stack}' is started again; {data})"
    return (f"remove {key} (stack '{stack}' is then empty: the run stops it and moves stacks/{stack} to "
            f"stacks/.removed; {data})")


def _container_changes(current: CurrentState, removing: List[str]) -> List[Change]:
    """A service in a stack on disk with no running container. Services the plan
    removes are skipped; nothing is said when docker was not asked or not reachable."""
    if current.containers is None:
        return []
    up = {(c.project, c.service) for c in current.containers if c.is_up}
    existing = {(c.project, c.service): c for c in current.containers}
    changes = []
    for stack in current.stacks:
        for service in stack.services:
            if service in removing or (stack.name, service) in up:
                continue
            seen = existing.get((stack.name, service))
            why = f"its container is {seen.state}" if seen else "it has no container"
            changes.append(Change(START_CONTAINER, service,
                                  f"start {service} (stack '{stack.name}' is on disk but {why})"))
    return changes


def _link_changes(current: CurrentState, plan: "Plan") -> List[Change]:
    """Broken and missing links from the probe; an app that did not answer is a problem line,
    not a verdict on its links."""
    changes = []
    for status in current.links or []:
        if status.status == LINK_BROKEN:
            changes.append(Change(BROKEN_LINK, status.link,
                                  f"{status.link} is set up but {status.detail}; check it in the app"))
        elif status.status == LINK_MISSING:
            changes.append(Change(MISSING_LINK, status.link,
                                  f"{status.link} was removed in the app; it is left as is "
                                  "(run with --relink to create it again)"))
        elif status.status == LINK_UNREACHABLE:
            plan.problems.append(f"Could not check the link {status.link}: {status.detail}.")
    return changes


def make_plan(desired: AnswerFile, current: CurrentState, apps: Optional[dict] = None, purge: bool = False) -> Plan:
    """The changes that bring `current` to `desired`. An empty plan means nothing to do.
    `purge` (the --purge flag) adds a `purge_data` item per removed service; without it the
    plan never mentions deleting data."""
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import resolve_database_dependencies

    apps = apps if apps is not None else load_apps()
    # A required database is added by the run itself, so it is wanted, not a removal.
    wanted, _ = resolve_database_dependencies(list(dict.fromkeys(desired.selected_services)), apps)
    plan = Plan(problems=list(current.problems))

    for key in wanted:
        if key not in current.selected_services:
            plan.changes.append(Change(ADD_SERVICE, key, f"add {key}"))
    if not current.deployed:
        return plan  # a first deployment: everything is new, per-setting diffs would only be noise

    for key in current.selected_services:
        if key not in wanted:
            plan.changes.append(Change(REMOVE_SERVICE, key, _removal_detail(key, wanted, apps, purge), destructive=True))
            if purge:
                from src.modules.purge import describe_targets, purge_targets
                plan.changes.append(Change(PURGE_DATA, key, describe_targets(purge_targets(key, apps, wanted)),
                                           destructive=True))
    plan.changes.extend(_setting_changes(desired, current))
    plan.changes.extend(_container_changes(current, [k for k in current.selected_services if k not in wanted]))
    plan.changes.extend(_link_changes(current, plan))
    if current.templates_fingerprint and current.template_hash != current.templates_fingerprint:
        plan.changes.append(Change(UPDATE_TEMPLATES, "templates",
                                   "regenerate the stacks from the current templates"))
    return plan


_GROUPS = (("Will add", (ADD_SERVICE,)), ("Will remove", (REMOVE_SERVICE,)), ("Will delete (--purge)", (PURGE_DATA,)),
           ("Will change", (CHANGE_SETTING, UPDATE_TEMPLATES)), ("Will start", (START_CONTAINER,)),
           ("Links to look at", (BROKEN_LINK, MISSING_LINK)))


def format_plan(plan: Plan) -> List[str]:
    """The plan as printable lines, grouped add / remove / change / problems."""
    if not plan.changes and not plan.problems:
        return ["Nothing to change."]
    lines = []
    for title, kinds in _GROUPS:
        items = [c for c in plan.changes if c.kind in kinds]
        if items:
            lines.append(f"{title}:")
            lines.extend(f"  - {c.detail}" for c in items)
    if not plan.has_changes:
        lines.append("Nothing to change.")
    if plan.problems:
        lines.append("Problems:")
        lines.extend(f"  - {p}" for p in plan.problems)
    return lines

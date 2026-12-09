"""The plan: what a run would change, from the setup file and the current state.

Build-order step 4 of the apply design. `make_plan(desired, current)` compares
what the user wants (an AnswerFile, normally <deploy>/dockersetup.yml) with
what `current_state.snapshot()` found and lists the differences as `Change`
items. It only reads: nothing here writes a file or runs a process.

Kinds in this version: add_service, remove_service, change_setting,
update_templates. A removal stops the app's container and keeps its data
(`destructive=True` marks it for the confirmation that a later step adds).
Hand edits to a non-secret .env value that differ from the setup file are
shown as "change ... back": the setup file wins, nothing is silent.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.modules.answer_file import AnswerFile, is_generate_sentinel
from src.modules.current_state import CurrentState, is_private_key
from src.utils.paths import resolve_path_slash

ADD_SERVICE = "add_service"
REMOVE_SERVICE = "remove_service"
CHANGE_SETTING = "change_setting"
UPDATE_TEMPLATES = "update_templates"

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
        return bool(self.changes)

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


def _removal_detail(key: str, wanted: List[str], apps: dict) -> str:
    """What a run does today when `key` is no longer selected. The app is left out of
    its stack's compose file and the stack is started again with --remove-orphans, which
    removes its container. When that was the last app of its stack, the stack is skipped
    and nothing stops the container (the emptied-stack step of the design is not built
    yet). The data folder is never touched."""
    stack = _stack_of(key, apps)
    if stack and any(_stack_of(k, apps) == stack for k in wanted):
        return f"remove {key} (its container is removed when stack '{stack}' is started again; its data folder is kept)"
    return (f"remove {key} (leaves it out of the generated files; stack '{stack}' is then empty and a run "
            f"does not stop the container, stop it with 'docker compose -p {stack} down' in stacks/{stack}; "
            "its data folder is kept)")


def make_plan(desired: AnswerFile, current: CurrentState, apps: Optional[dict] = None) -> Plan:
    """The changes that bring `current` to `desired`. An empty plan means nothing to do."""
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
            plan.changes.append(Change(REMOVE_SERVICE, key, _removal_detail(key, wanted, apps), destructive=True))
    plan.changes.extend(_setting_changes(desired, current))
    if current.templates_fingerprint and current.template_hash != current.templates_fingerprint:
        plan.changes.append(Change(UPDATE_TEMPLATES, "templates",
                                   "regenerate the stacks from the current templates"))
    return plan


_GROUPS = (("Will add", (ADD_SERVICE,)), ("Will remove", (REMOVE_SERVICE,)),
           ("Will change", (CHANGE_SETTING, UPDATE_TEMPLATES)))


def format_plan(plan: Plan) -> List[str]:
    """The plan as printable lines, grouped add / remove / change / problems."""
    if not plan.has_changes and not plan.problems:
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

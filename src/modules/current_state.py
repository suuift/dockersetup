"""Read-only snapshot of what a deployment folder holds right now.

Build-order steps 3 and 5 of the apply design (docs: README, "Plan"). `snapshot()`
looks at the files: .metadata.json, .env, the stack folders and the current
template fingerprint. With `containers=True` it also asks docker which compose
containers exist (one read-only `docker ps -a`, nothing else). It never writes,
never moves a file and never starts, stops or changes a container: a corrupt .metadata.json is reported in `problems`, not
backed up aside like `state.get_metadata()` does, and the process-wide
metadata cache is not used, so any folder can be snapshotted at any time.

Secret values are not exposed: `secrets_set` lists the names of the secret
keys that have a value. Whether a value typed into the setup file equals the
one in the .env is answered by `secret_matches()`, from digests that are kept
out of the repr and never printed.
"""

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.utils.paths import resolve_path_slash


def is_private_key(name: str) -> bool:
    """True for .env keys whose value is kept out of the setup file and the plan:
    secret-named keys (env_wizard.is_secret_name) and account names such as
    OPENVPN_USER or VPN_USER (a name token USER or USERNAME). HTTP_USERNAME is the
    one account name the setup file carries on purpose."""
    from src.modules.env_wizard import is_secret_name
    if name == "HTTP_USERNAME":
        return False
    return is_secret_name(name) or bool({"USER", "USERNAME"} & set(name.upper().split("_")))


@dataclass
class StackOnDisk:
    """One stacks/<name>/ folder that has a docker-compose.yml."""
    name: str
    services: List[str] = field(default_factory=list)
    error: Optional[str] = None  # set when the compose file could not be read


@dataclass(frozen=True)
class ContainerOnHost:
    """One compose-managed container as `docker ps -a` reports it."""
    project: str  # the compose project, which is the stack folder name
    service: str
    state: str    # running, exited, created, restarting, paused, dead
    name: str

    @property
    def is_up(self) -> bool:
        return self.state in ("running", "restarting")


@dataclass
class CurrentState:
    deploy_dir: str
    # False when the folder has no .metadata.json: nothing was deployed here yet.
    has_metadata: bool = False
    selected_services: List[str] = field(default_factory=list)
    template_hash: Optional[str] = None
    generated_stacks: List[dict] = field(default_factory=list)
    seed_opt_in: Optional[bool] = None
    tier: Optional[str] = None
    # Non-secret .env entries, values as written.
    env: Dict[str, str] = field(default_factory=dict)
    # Names of the secret .env keys that hold a value (never the values).
    secrets_set: List[str] = field(default_factory=list)
    stacks: List[StackOnDisk] = field(default_factory=list)
    # Fingerprint of the templates this DockerSetup would generate from.
    templates_fingerprint: Optional[str] = None
    # Compose containers docker reported; None when not asked (snapshot(containers=False))
    # or docker could not be reached: then they are unknown, never "absent".
    containers: Optional[List[ContainerOnHost]] = None
    # Things that could not be read (corrupt metadata, unreadable compose file).
    problems: List[str] = field(default_factory=list)
    # Set when .metadata.json exists but cannot be read: the state is then unknown,
    # not "empty", so a plan from it would be wrong.
    metadata_error: Optional[str] = None
    _secret_digests: Dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def deployed(self) -> bool:
        return bool(self.selected_services)

    def secret_matches(self, key: str, value: str) -> bool:
        """True when the .env holds exactly `value` for the secret key `key`."""
        digest = self._secret_digests.get(key)
        return digest is not None and digest == _digest(value)


def _digest(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _read_metadata(deploy_dir: str, problems: List[str], errors: List[str]) -> Optional[dict]:
    """The parsed .metadata.json, or None when absent or unreadable (then also
    recorded in `errors`)."""
    path = resolve_path_slash(os.path.join(deploy_dir, ".metadata.json"))
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("the root is not a JSON object")
        return data
    except (OSError, ValueError) as e:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        message = f".metadata.json could not be read ({e})"
        problems.append(message + "; treating the deployment as empty.")
        errors.append(message)
        return None


def _read_stacks(deploy_dir: str, problems: List[str]) -> List[StackOnDisk]:
    stacks_dir = os.path.join(deploy_dir, "stacks")
    if not os.path.isdir(stacks_dir):
        return []
    from ruamel.yaml import YAML
    reader = YAML(typ="safe")
    found = []
    for name in sorted(os.listdir(stacks_dir)):
        compose = os.path.join(stacks_dir, name, "docker-compose.yml")
        # Folders starting with "." (stacks/.removed/...) are archives, not stacks.
        if name.startswith(".") or not os.path.isfile(compose):
            continue
        try:
            with open(compose, "r", encoding="utf-8") as f:
                data = reader.load(f) or {}
            services = sorted((data.get("services") or {}).keys()) if isinstance(data, dict) else []
            found.append(StackOnDisk(name=name, services=[str(s) for s in services]))
        except Exception as e:
            found.append(StackOnDisk(name=name, error=str(e)))
            problems.append(f"stacks/{name}/docker-compose.yml could not be read ({e}).")
    return found


def snapshot(deploy_dir: str, containers: bool = False) -> CurrentState:
    """What `deploy_dir` holds now, from its files; with `containers=True` also the
    compose containers docker knows (`state.containers` stays None when docker
    cannot be reached). Read-only."""
    from src.modules.env_wizard import read_env_file

    deploy_dir = resolve_path_slash(deploy_dir)
    problems: List[str] = []
    errors: List[str] = []
    metadata = _read_metadata(deploy_dir, problems, errors)
    state = CurrentState(deploy_dir=deploy_dir, has_metadata=metadata is not None, problems=problems,
                         metadata_error=errors[0] if errors else None)

    if metadata is not None:
        services = metadata.get("selected_services")
        state.selected_services = list(dict.fromkeys(services)) if isinstance(services, list) else []
        state.template_hash = metadata.get("template_hash")
        stacks = metadata.get("generated_stacks")
        state.generated_stacks = [s for s in stacks if isinstance(s, dict)] if isinstance(stacks, list) else []
        if isinstance(metadata.get("seed_opt_in"), bool):
            state.seed_opt_in = metadata["seed_opt_in"]
        state.tier = metadata.get("tier")

    for key, value in read_env_file(resolve_path_slash(os.path.join(deploy_dir, ".env"))).items():
        if is_private_key(key):
            if value:
                state.secrets_set.append(key)
                state._secret_digests[key] = _digest(value)
        else:
            state.env[key] = value
    state.secrets_set.sort()

    state.stacks = _read_stacks(deploy_dir, problems)
    if containers:
        from src.utils.stack_ops import list_compose_containers
        rows = list_compose_containers()
        state.containers = None if rows is None else [ContainerOnHost(*row) for row in rows]
    if state.metadata_error:
        return state  # state is unknown; nothing below may touch the unreadable file
    state.templates_fingerprint = _templates_fingerprint(deploy_dir, problems)
    return state


def _templates_fingerprint(deploy_dir: str, problems: List[str]) -> Optional[str]:
    """The template fingerprint as a run in `deploy_dir` would compute it. Some app
    templates read that deployment's .metadata.json through state.get_metadata()
    (GPU settings, network address), so DEPLOY_DIR points at it while this runs.
    That reader only reads a readable file; a corrupt one is handled before this call."""
    from src.utils.state import clear_metadata_cache
    saved = os.environ.get("DEPLOY_DIR")
    os.environ["DEPLOY_DIR"] = deploy_dir
    clear_metadata_cache()
    try:
        from src.apps.loader import get_templates_fingerprint
        return get_templates_fingerprint()
    except Exception as e:
        problems.append(f"The template fingerprint could not be computed ({e}).")
        return None
    finally:
        if saved is None:
            os.environ.pop("DEPLOY_DIR", None)
        else:
            os.environ["DEPLOY_DIR"] = saved
        clear_metadata_cache()

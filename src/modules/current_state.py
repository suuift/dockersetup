"""Read-only snapshot of what a deployment folder holds right now.

Build-order steps 3 and 5 of the apply design (docs: README, "Plan"). `snapshot()`
looks at the files: .metadata.json, .env, the stack folders and the current
template fingerprint. With `containers=True` it also asks docker which compose
containers exist (one read-only `docker ps -a`, nothing else). It never writes,
never moves a file and never starts, stops or changes a container: a corrupt .metadata.json is reported in `problems`, not
backed up aside like `state.get_metadata()` does, and the process-wide
metadata cache is not used, so any folder can be snapshotted at any time.

Build-order step 10: with `links=True` it also probes the links setup created
(metadata `links_created`) inside the apps: GETs of the app lists and POSTs to
the apps' own `/test` endpoints, nothing else (`_read_only` refuses any other
call). An app that does not answer is "unreachable", never a crash.

Secret values are not exposed: `secrets_set` lists the names of the secret
keys that have a value. Whether a value typed into the setup file equals the
one in the .env is answered by `secret_matches()`, from digests that are kept
out of the repr and never printed.
"""

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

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


# Link probe results (LinkStatus.status).
LINK_OK = "ok"                    # listed in the app and its /test passes
LINK_BROKEN = "broken"            # listed in the app, its /test fails
LINK_MISSING = "missing"          # setup created it, it is no longer in the app
LINK_UNREACHABLE = "unreachable"  # the app did not answer: nothing is known


@dataclass(frozen=True)
class LinkStatus:
    """What the probe found for one link of metadata `links_created` ("qBittorrent->sonarr")."""
    link: str
    status: str
    detail: str = ""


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
    # Links setup created ("qBittorrent->sonarr"), as .metadata.json records them.
    links_created: List[str] = field(default_factory=list)
    # The probe of those links; None when not asked (snapshot(links=False)).
    links: Optional[List[LinkStatus]] = None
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


def snapshot(deploy_dir: str, containers: bool = False, links: bool = False,
             rest_invoker: Optional[Callable] = None) -> CurrentState:
    """What `deploy_dir` holds now, from its files; with `containers=True` also the
    compose containers docker knows (`state.containers` stays None when docker
    cannot be reached); with `links=True` also the probe of the links setup created
    (`state.links`, via `rest_invoker` or the shared REST helper). Read-only."""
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
        created = metadata.get("links_created")
        if isinstance(created, list):
            state.links_created = [str(x) for x in created if isinstance(x, str)]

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
    if links:
        state.links = probe_links(state, rest_invoker)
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


# Apps a Prowlarr "applications" entry can point at, and the *arr API of the download-client hosts.
_PROWLARR_TARGETS = ("sonarr", "radarr", "lidarr", "mylar")
_PROWLARR_PORT = 9696


def _read_only(invoker: Callable) -> Callable:
    """Wraps a REST invoker so only reads get through: GET, and the POST that an app's
    own `/test` endpoint takes. Anything else raises before it reaches the app."""
    def call(url, method="GET", json_payload=None, headers=None, **kwargs):
        verb = str(method).upper()
        path = url.split("?")[0]
        if not (verb == "GET" or (verb == "POST" and path.endswith("/test"))):
            raise RuntimeError(f"the link probe only reads: refused {verb} {path}")
        return invoker(url, method=method, json_payload=json_payload, headers=headers, **kwargs)
    return call


def _default_invoker(url, **kwargs):
    from src.modules.auto_configure import invoke_robust_rest_method
    return invoke_robust_rest_method(url, max_retries=1, **kwargs)  # one try: a probe must not stall


def _app_port(state: CurrentState, app: str, default: int) -> int:
    from src.apps.stitch_helpers import port_env_key
    value = state.env.get(port_env_key(app)) or os.environ.get(port_env_key(app)) or ""
    return int(value) if value.isdigit() else int(default)


def _link_target(link: str):
    """(app that holds the link, API version, list resource, entry name, target app) for a link
    setup creates, or None for one this probe does not know."""
    from src.apps.stitch_helpers import _PVR_API_META, CONFIG_FILE_LINK_SOURCES
    source, sep, target = link.partition("->")
    target = target.strip().lower()
    if not sep or not source.strip():
        return None
    if source.strip().lower() in CONFIG_FILE_LINK_SOURCES:
        return None  # a config-file link: nothing in the target app to look at
    if source.strip().lower() == "prowlarr":
        return ("prowlarr", "v1", "applications", target, target) if target in _PROWLARR_TARGETS else None
    meta = _PVR_API_META.get(target)
    return (target, meta["api"], "downloadclient", source.strip(), target) if meta else None


def _unreachable_error(error: Exception) -> bool:
    import requests
    return isinstance(error, (requests.ConnectionError, requests.Timeout))


def _probe_link(link: str, state: CurrentState, invoker: Callable, port_open: Callable) -> Optional[LinkStatus]:
    from src.apps.stitch_helpers import _PVR_API_META
    from src.modules.auto_configure import _get_api_key_once
    from src.utils.redaction import redact_secrets

    found = _link_target(link)
    if found is None or found[4] not in state.selected_services:
        return None  # not a link this probe knows, or its app is not deployed any more
    holder, api, resource, name, _ = found
    port = _app_port(state, holder, _PROWLARR_PORT if holder == "prowlarr" else _PVR_API_META[holder]["port"])
    if not port_open("127.0.0.1", port):
        return LinkStatus(link, LINK_UNREACHABLE, f"{holder} does not answer on port {port}")
    key = _get_api_key_once(holder, state.deploy_dir)
    if not key:
        return LinkStatus(link, LINK_UNREACHABLE, f"no API key found for {holder}")

    base = f"http://localhost:{port}/api/{api}/{resource}"
    try:
        listing = invoker(f"{base}?apikey={key}", method="GET")
    except Exception as e:
        return LinkStatus(link, LINK_UNREACHABLE, f"{holder} could not be read ({redact_secrets(str(e))[:120]})")
    if not isinstance(listing, list):
        return LinkStatus(link, LINK_UNREACHABLE, f"{holder} gave no list of {resource}")
    entry = next((item for item in listing
                  if isinstance(item, dict) and str(item.get("name", "")).lower() == name.lower()), None)
    if entry is None:
        return LinkStatus(link, LINK_MISSING, f"not in {holder} any more")
    try:
        invoker(f"{base}/test?apikey={key}", method="POST", json_payload=entry)
    except Exception as e:
        reason = redact_secrets(str(e))[:120]
        if _unreachable_error(e):
            return LinkStatus(link, LINK_UNREACHABLE, f"{holder} did not answer the test ({reason})")
        return LinkStatus(link, LINK_BROKEN, f"its test fails ({reason})")
    return LinkStatus(link, LINK_OK)


def probe_links(state: CurrentState, rest_invoker: Optional[Callable] = None,
                port_open: Optional[Callable] = None) -> List[LinkStatus]:
    """Looks at every link of `state.links_created` inside its app. Read-only: GETs of the
    list and POSTs to the app's `/test` endpoint, through `_read_only`. An app that is down or
    slow gives "unreachable"; nothing here raises."""
    if not state.links_created:
        return []
    if port_open is None:
        from src.modules.auto_configure import test_port
        port_open = test_port
    invoker = _read_only(rest_invoker or _default_invoker)
    results = []
    for link in state.links_created:
        try:
            status = _probe_link(link, state, invoker, port_open)
        except Exception as e:  # a probe never takes the plan down
            status = LinkStatus(link, LINK_UNREACHABLE, f"could not be checked ({type(e).__name__})")
        if status is not None:
            results.append(status)
    return results

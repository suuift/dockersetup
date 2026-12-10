"""Answer-file (unattended) install mode.

Lets a deployment be driven entirely from a YAML config file instead of the
interactive wizard: ``--config <path>`` feeds selections into the same
metadata/env mechanisms the interactive flow uses, so the rest of the
pipeline (preflight -> ... -> stitching) runs unchanged with zero prompts.

The config file necessarily holds secrets (passwords, API keys) in plain
text, so treat it like any other credentials file: keep it out of version
control and restrict its permissions. ``--generate-config`` writes a
commented sample capturing the *current* deployment's selections for reuse,
and hardens the file's permissions on write.
"""

import json
import os
import platform
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ValidationError, ConfigDict, field_validator, model_validator
from ruamel.yaml import YAML

from src.utils.logger import write_log, console
from src.utils.paths import resolve_path_slash

yaml_rt = YAML()
yaml_rt.preserve_quotes = True

GENERATE_SENTINEL = "generate"
ENV_OVERRIDE_PREFIX = "ANSWER_ENV_"
# Names accepted for env.* keys beyond the built-in six (written to .env as-is);
# other names are ignored with a warning.
ENV_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")

# The setup file DockerSetup writes into the deploy folder after every run: the
# answer-file schema, holding the apps and the non-secret choices (never a secret value).
SETUP_FILE_NAME = "dockersetup.yml"
SETUP_FILE_VERSION = 1


class AnswerFileEnv(BaseModel):
    """Environment-variable selections. Values are free-form strings; the
    literal string "generate" is a sentinel meaning "generate a random
    secret" (mirrors the interactive wizard's blank-password behavior)."""
    model_config = ConfigDict(extra="allow")

    tz: Optional[str] = None
    puid: Optional[str] = None
    pgid: Optional[str] = None
    datadrive: Optional[str] = None
    http_username: Optional[str] = None
    http_password: Optional[str] = None

    @model_validator(mode="after")
    def _validate_extra_keys(self):
        """Any other env.* key is written to the .env (per-service fields such
        as SONARR_API_KEY), so it must be a plain scalar that cannot inject
        extra .env lines. Keys the pass-through does not accept are warned
        about and ignored, as they were before the pass-through existed."""
        from src.modules.env_wizard import ANSWER_ENV_DENYLIST

        extras = self.model_extra if self.model_extra is not None else {}
        for key in list(extras):
            value = extras[key]
            if not ENV_KEY_PATTERN.match(str(key)):
                write_log(f"Ignoring env key {str(key)!r} in the answer file: extra env keys must be "
                          "UPPER_SNAKE_CASE (^[A-Z][A-Z0-9_]*$), e.g. SONARR_API_KEY.", level="WARN")
                del extras[key]
            elif key in ANSWER_ENV_DENYLIST:
                write_log(f"Ignoring env key {key} in the answer file: it is set by the installer "
                          "(deploy_dir / selected services) and cannot be overridden.", level="WARN")
                del extras[key]
            elif value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError(
                    f"env.{key} must be a single string, number or boolean, not "
                    f"{type(value).__name__}. Quote the value if it is meant to be text."
                )
            elif isinstance(value, str) and any(c in value for c in ("\n", "\r", "\x00")):
                raise ValueError(
                    f"env.{key} contains a newline, carriage return or NUL character; "
                    "a .env value must be a single line (it would inject extra .env entries)."
                )
        return self


class AnswerFileFlags(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # None = not stated in the file: seed, same as a headless run always did.
    seed_opt_in: Optional[bool] = None
    skip_sections: List[str] = []
    # None = not stated in the file: an answer-file run installs Docker/WSL2 itself
    # (nobody is there to do it); an explicit false still wins.
    auto_install: Optional[bool] = None


class AnswerFile(BaseModel):
    """Top-level schema for --config. Unknown keys raise a validation error
    (extra="forbid") so typos in a hand-edited file fail loudly instead of
    silently no-op'ing."""
    model_config = ConfigDict(extra="forbid")

    # Schema version. Absent = a file written before versions existed (version 1).
    version: int = 1
    deploy_dir: str
    selected_services: List[str]
    env: AnswerFileEnv = AnswerFileEnv()
    flags: AnswerFileFlags = AnswerFileFlags()

    @field_validator("version")
    @classmethod
    def _known_version(cls, v):
        if v != SETUP_FILE_VERSION:
            raise ValueError(
                f"version {v} is not supported by this DockerSetup (it reads version {SETUP_FILE_VERSION}); "
                "update DockerSetup or remove the version line."
            )
        return v

    @field_validator("selected_services")
    @classmethod
    def _non_empty_services(cls, v):
        if not v:
            raise ValueError("selected_services must contain at least one service key")
        return v


def load_answer_file(path: str) -> AnswerFile:
    """Parse and validate a --config YAML file. Raises ValueError with a
    human-readable message on any schema/parse problem."""
    if not os.path.exists(path):
        raise ValueError(f"Config file not found: {path}")

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml_rt.load(f)
    except Exception as e:
        raise ValueError(f"Failed to parse config file '{path}': {str(e)}")

    if not raw:
        raise ValueError(f"Config file '{path}' is empty")

    try:
        return AnswerFile.model_validate(dict(raw))
    except ValidationError as e:
        raise ValueError(f"Invalid config file '{path}':\n{str(e)}")


def validate_selected_services(answer: AnswerFile) -> List[str]:
    """Cross-checks selected_services against the live plugin registry.
    Raises ValueError listing any unknown keys."""
    from src.apps.loader import load_apps
    apps = load_apps()
    unknown = [s for s in answer.selected_services if s not in apps]
    if unknown:
        raise ValueError(
            f"Unknown service key(s) in config: {', '.join(unknown)}. "
            f"Valid keys: {', '.join(sorted(apps.keys()))}"
        )
    return answer.selected_services


def recommended_services() -> List[str]:
    """The recommended (minimal tier) preset, in registry order, limited to the
    services the registry actually has."""
    from src.apps.loader import get_apps_list
    from src.modules.tier_select import MINIMAL_KEYS
    return [app.key for app in get_apps_list() if app.key in MINIMAL_KEYS]


def build_defaults_answer(deploy_dir: str, existing_services: Optional[List[str]] = None) -> AnswerFile:
    """AnswerFile for ``--defaults``: the recommended preset (or, over an
    existing deployment, the services it already has) with every env value left
    unset, so the wizard's detected values and defaults apply and secrets are
    generated or kept."""
    services = list(existing_services) if existing_services else recommended_services()
    return AnswerFile(deploy_dir=deploy_dir, selected_services=services)


def apply_answer_file(answer: AnswerFile, keep_saved_choices: bool = False) -> str:
    """Feeds an AnswerFile's selections into the existing metadata/env
    mechanisms so the standard pipeline runs with zero prompts. Returns the
    resolved deploy_dir. Sets DS_HEADLESS-equivalent env flags but leaves
    normal console output (write_log/console.print) intact - this is
    "non-interactive", not "silent".

    keep_saved_choices (--defaults over an existing deployment): a tier and a
    seed opt-in already saved in the metadata are kept instead of reset to
    "config" / seeding, unless the answer states the seed flag itself."""
    from src.utils.state import get_metadata, set_metadata

    deploy_dir = resolve_path_slash(answer.deploy_dir)
    selected_services = validate_selected_services(answer)

    os.environ["DEPLOY_DIR"] = deploy_dir
    # Reuse the existing non-interactive code paths (they all gate on
    # DS_HEADLESS) while keeping console output on, per the spec.
    os.environ["DS_HEADLESS"] = "true"
    os.environ["ANSWER_FILE_MODE"] = "true"
    os.environ["SKIP_SELECTION"] = "false"
    # Unset means true in answer-file mode; only an explicit false opts out.
    if answer.flags.auto_install is False:
        os.environ["AUTO_INSTALL"] = "false"
    else:
        os.environ["AUTO_INSTALL"] = "true"

    # Persist env.* values so headless env_wizard.configure_environment() can
    # prefer them over its computed defaults (ANSWER_FILE_MODE-gated lookup).
    # The "generate" sentinel is resolved to a concrete random secret now, so
    # a stable value is available to env_wizard rather than the literal string.
    from src.modules.env_wizard import new_random_password

    env_overrides = {
        "ANSWER_ENV_TZ": answer.env.tz,
        "ANSWER_ENV_PUID": answer.env.puid,
        "ANSWER_ENV_PGID": answer.env.pgid,
        "ANSWER_ENV_DATADRIVE": answer.env.datadrive,
        "ANSWER_ENV_HTTP_USERNAME": answer.env.http_username,
        "ANSWER_ENV_HTTP_PASSWORD": answer.env.http_password,
    }
    # Every other env.* key passes through as ANSWER_ENV_<KEY>; env_wizard reads
    # them for per-service fields and writes the rest to the .env as-is.
    # Built-ins keep precedence if both spellings are given.
    for extra_key, extra_val in (answer.env.model_extra or {}).items():
        if extra_val is None:
            continue
        if isinstance(extra_val, bool):
            extra_val = "true" if extra_val else "false"
        override_key = ENV_OVERRIDE_PREFIX + str(extra_key)
        if env_overrides.get(override_key) is None:
            env_overrides[override_key] = str(extra_val)
    # A re-run over an existing .env must not rotate secrets: "generate" means
    # "create one if missing", so a value already on disk is kept (an explicit
    # value in the file still wins).
    from src.modules.env_wizard import read_env_file
    existing_env = read_env_file(resolve_path_slash(os.path.join(deploy_dir, ".env")))

    for env_key, val in env_overrides.items():
        if val is None:
            continue
        if is_generate_sentinel(str(val)) and existing_env.get(env_key[len(ENV_OVERRIDE_PREFIX):]):
            continue
        resolved = resolve_generated_value(str(val), new_random_password)
        if resolved:
            os.environ[env_key] = resolved

    # set_metadata writes into deploy_dir, which setup_directories hasn't
    # created yet at this point in the pipeline - create it now or the write
    # fails silently and the whole run deploys zero services.
    os.makedirs(deploy_dir, exist_ok=True)

    metadata = get_metadata()
    metadata["selected_services"] = selected_services
    seed_opt_in = answer.flags.seed_opt_in
    if keep_saved_choices:
        if not metadata.get("tier"):
            metadata["tier"] = "config"
        if seed_opt_in is None and isinstance(metadata.get("seed_opt_in"), bool):
            seed_opt_in = metadata["seed_opt_in"]
    else:
        metadata["tier"] = "config"
    # Record the effective choice (unset seeds), so a stale value left by an
    # earlier run in this deploy dir cannot contradict what this run does.
    metadata["seed_opt_in"] = True if seed_opt_in is None else bool(seed_opt_in)
    set_metadata(metadata)

    # Headless runs always seed unless the answer is recorded up front, so
    # hand an explicit flags.seed_opt_in to the stitching phase (the same
    # hand-off the GUI's seed checkbox uses).
    if seed_opt_in is not None:
        from src.apps.stitch_helpers import set_seed_opt_in
        set_seed_opt_in(seed_opt_in)

    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    persisted = get_metadata()
    if persisted.get("selected_services") != selected_services:
        raise RuntimeError(
            f"Failed to persist service selections to {deploy_dir}/.metadata.json - "
            "check directory permissions."
        )

    write_log(f"Answer file applied: {len(selected_services)} service(s) selected for {deploy_dir}", level="INFO")
    console.print(f"[✓] Loaded config: {len(selected_services)} service(s) -> {deploy_dir}", style="green")

    return deploy_dir


def is_generate_sentinel(value: Optional[str]) -> bool:
    return value is not None and value.strip().lower() == GENERATE_SENTINEL


def resolve_generated_value(value: Optional[str], generator) -> Optional[str]:
    """Resolves the "generate" sentinel to a freshly generated secret,
    otherwise passes the value through unchanged."""
    if is_generate_sentinel(value):
        return generator()
    return value


def _restrict_file_permissions(file_path: str):
    """Config files may hold plaintext secrets - lock them down like .env."""
    if platform.system() != "Windows":
        try:
            os.chmod(file_path, 0o600)
        except Exception:
            pass
    else:
        try:
            import getpass
            import subprocess
            username = getpass.getuser()
            subprocess.run(
                [
                    "icacls", file_path,
                    "/inheritance:r",
                    "/grant", f"{username}:F",
                    "/grant", "*S-1-5-32-544:F",
                ],
                capture_output=True
            )
        except Exception:
            pass


SAMPLE_CONFIG_HEADER = """\
# DockerSetup answer file (unattended install config).
#
# WARNING: This file can contain PLAINTEXT SECRETS (passwords, API keys).
# Treat it like a credentials file - do not commit it to version control,
# and keep its file permissions restrictive.
#
# Usage: dockersetup.py --config this-file.yml
#
# Use the special value "generate" for any secret field to have DockerSetup
# generate a fresh random value at install time (same behavior as leaving a
# password blank in the interactive wizard).
"""


_PLAIN_YAML = re.compile(r"[A-Za-z0-9_./\\][A-Za-z0-9_./\\ :+-]*")
_YAML_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "~", "y", "n"}


def _yaml_scalar(value: Any) -> str:
    """A string as a YAML scalar that loads back as the same string: plain when
    that is unambiguous, otherwise double-quoted."""
    text = str(value)
    plain = (_PLAIN_YAML.fullmatch(text) and not text.endswith(" ") and ": " not in text
             and text.lower() not in _YAML_WORDS and not re.fullmatch(r"[0-9.+-]+", text))
    return text if plain else json.dumps(text)


def _per_service_setting_lines(services: List[str], env_vars: Dict[str, str]) -> List[str]:
    """Commented-out `env:` entries for every per-service setting (the apps'
    config fields) of the given services: description, the default, and
    a blank for secrets, so they are never copied from a live deployment."""
    from src.apps.loader import load_apps
    from src.utils.validation import is_secret_field

    try:
        apps = load_apps()
    except Exception as e:
        write_log(f"Could not list per-service settings for the sample answer file: {str(e)}", level="WARN")
        return []

    lines: List[str] = []
    seen = set()  # a field shared by several apps (BASE_DOMAIN) is one env key
    for svc in services:
        app = apps.get(svc)
        model = getattr(app, "config_model", None) if app else None
        fields = getattr(model, "model_fields", None) or {}
        if not fields:
            continue
        header_at = len(lines)
        lines.append(f"  # {app.name} settings (optional; uncomment to set):")
        for field_name, info in fields.items():
            if field_name in seen:
                continue
            seen.add(field_name)
            extra = info.json_schema_extra or {}
            if is_secret_field(field_name, extra):
                # A token or key you get from the service itself: a generated
                # value would be wrong, so it stays blank until you fill it in.
                value = '""'
            else:
                default = env_vars.get(field_name, info.default if info.default is not None else "")
                value = _yaml_scalar(str(default).lower() if isinstance(default, bool) else default)
            description = " ".join((info.description or field_name).split())
            lines.append(f"  # {field_name}: {value}  # {description}")
        if len(lines) == header_at + 1:
            del lines[header_at]  # every field was already listed under another app
    return lines


def generate_sample_config(output_path: str, metadata: Dict[str, Any] = None, env_vars: Dict[str, str] = None) -> str:
    """Dumps a commented sample YAML for reuse: the *current* deployment's
    selections when there is one, otherwise a template with the recommended
    service preset and the values detected on this machine (timezone,
    PUID/PGID). Every supported key is present and explained; secrets are left
    as `generate` and never copied. Works without any deployment. Sets
    restrictive permissions on the written file since users add secrets to it."""
    from src.modules.env_wizard import detect_timezone, detect_puid_pgid

    metadata = metadata or {}
    env_vars = env_vars or {}

    selected_services = metadata.get("selected_services") or recommended_services()
    deploy_dir = os.environ.get("DEPLOY_DIR") or ("C:/docker" if platform.system() == "Windows" else "/opt/docker")
    detected_puid, detected_pgid = detect_puid_pgid(os.environ.get("DEPLOY_DIR"), env_vars)
    default_datadrive = "D:/Media" if platform.system() == "Windows" else resolve_path_slash(os.path.expanduser("~/media"))

    def env_or(key, fallback):
        return env_vars.get(key, fallback)

    def known_service_keys() -> List[str]:
        try:
            from src.apps.loader import load_apps
            return sorted(load_apps())
        except Exception:
            return []

    lines = [SAMPLE_CONFIG_HEADER]
    lines.append("# File format version (optional; this DockerSetup reads version 1).")
    lines.append(f"version: {SETUP_FILE_VERSION}")
    lines.append("")
    lines.append("# Folder the stack is deployed into (compose files, appdata, .env).")
    lines.append(f"deploy_dir: {deploy_dir}")
    lines.append("")
    lines.append("# Services to install (one key per line).")
    all_keys = known_service_keys()
    if all_keys:
        lines.append("# Available keys:")
        row = "#  "
        for key in all_keys:  # keys stay whole: some contain spaces or hyphens
            if len(row) + len(key) + 2 > 96 and row.strip("# "):
                lines.append(row)
                row = "#  "
            row += f" {key},"
        lines.append(row.rstrip(","))
    lines.append("selected_services:")
    for s in selected_services:
        lines.append(f"  - {s}")
    lines.append("")
    lines.append("env:")
    lines.append("  # Timezone, detected from this machine. Any IANA name, e.g. Europe/Paris.")
    lines.append(f"  tz: {_yaml_scalar(env_or('TZ', detect_timezone()))}")
    lines.append("  # User and group ids the containers run as (default: the user running DockerSetup).")
    lines.append(f"  puid: {json.dumps(str(env_or('PUID', detected_puid)))}")
    lines.append(f"  pgid: {json.dumps(str(env_or('PGID', detected_pgid)))}")
    lines.append("  # Media library folder (movies, tv, music ... live under it).")
    lines.append(f"  datadrive: {_yaml_scalar(env_or('DATADRIVE', default_datadrive))}")
    lines.append("  # Login for the management tools.")
    lines.append(f"  http_username: {_yaml_scalar(env_or('HTTP_USERNAME', 'admin'))}")
    lines.append("  http_password: generate  # or set a plaintext password here")
    lines.append("  # Database, MongoDB, Kopia and CrowdSec passwords are generated when left out (and kept on a re-run).")
    lines.append("  # Any other UPPER_SNAKE_CASE key is written to the .env as-is.")
    lines.extend(_per_service_setting_lines(selected_services, env_vars))
    lines.append("")
    lines.append("flags:")
    lines.append("  # false skips seeding the free Prowlarr indexers and auto-download lists.")
    lines.append(f"  seed_opt_in: {str(bool(metadata.get('seed_opt_in', True))).lower()}")
    lines.append("  # Section names to skip (reserved; leave empty).")
    lines.append("  skip_sections: []")
    lines.append("  auto_install: true  # default when omitted; false stops instead of installing Docker/WSL2")
    lines.append("")

    content = "\n".join(lines)
    output_path = resolve_path_slash(output_path)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)
    _restrict_file_permissions(output_path)
    return output_path


# ---------------------------------------------------------------------------
# The setup file (<deploy>/dockersetup.yml), written after every run
# ---------------------------------------------------------------------------

SETUP_FILE_HEADER = """# DockerSetup setup file. DockerSetup rewrites this file after every run.
#
# It lists your apps and your non-secret choices. Passwords and keys are NOT
# stored here; they stay in the .env file next to it ("generate" means: keep the
# value in .env, or create one when there is none).
#
# Reuse it with: dockersetup.py --config <this file>
# Show what a run would change, without changing anything: dockersetup.py --plan
"""

# .env keys the setup file carries under the answer file's own env names.
_SETUP_BUILTIN_ENV = (("TZ", "tz"), ("PUID", "puid"), ("PGID", "pgid"),
                      ("DATADRIVE", "datadrive"), ("HTTP_USERNAME", "http_username"))
_PORT_KEY = re.compile(r"^[A-Z][A-Z0-9_]*_PORT$")


def setup_file_path(deploy_dir: str) -> str:
    return resolve_path_slash(os.path.join(deploy_dir, SETUP_FILE_NAME))


def _setup_file_env(selected_services: List[str], env_values: Dict[str, str]) -> Dict[str, str]:
    """The non-secret `env:` entries of the setup file, from the deployment's
    .env: the built-in settings, the host-port overrides and the per-service
    settings of the selected apps. Anything secret-named is left out (it stays
    in the .env); only the management password is written, as "generate"."""
    from src.apps.loader import load_apps
    from src.modules.current_state import is_private_key
    from src.modules.env_wizard import ANSWER_ENV_DENYLIST, ANSWER_ENV_BUILTINS

    def usable(key: str) -> bool:
        value = env_values.get(key)
        return (bool(value) and ENV_KEY_PATTERN.match(key) is not None and key not in ANSWER_ENV_DENYLIST
                and key not in ANSWER_ENV_BUILTINS and not is_private_key(key)
                and not any(c in value for c in ("\n", "\r", "\x00")))

    entries: Dict[str, str] = {}
    for env_key, name in _SETUP_BUILTIN_ENV:
        value = env_values.get(env_key)
        if value and not any(c in value for c in ("\n", "\r", "\x00")):
            entries[name] = value
    entries["http_password"] = GENERATE_SENTINEL

    extras: List[str] = [k for k in env_values if _PORT_KEY.match(k) and str(env_values[k]).isdigit() and usable(k)]
    try:
        apps = load_apps()
    except Exception as e:
        write_log(f"Could not list per-service settings for the setup file: {str(e)}", level="WARN")
        apps = {}
    for svc in selected_services:
        model = getattr(apps.get(svc), "config_model", None)
        for field_name in (getattr(model, "model_fields", None) or {}):
            if field_name not in extras and usable(field_name):
                extras.append(field_name)
    for key in sorted(extras):
        entries[key] = env_values[key]
    return entries


def build_setup_file_text(deploy_dir: str, metadata: Dict[str, Any], env_values: Dict[str, str]) -> Optional[str]:
    """YAML text of the setup file for this deployment, or None when no services
    are selected (nothing worth recording; the schema needs at least one)."""
    services = list(dict.fromkeys(metadata.get("selected_services") or []))
    if not services:
        return None
    lines = [SETUP_FILE_HEADER, f"version: {SETUP_FILE_VERSION}",
             f"deploy_dir: {_yaml_scalar(resolve_path_slash(deploy_dir))}", "selected_services:"]
    lines += [f"  - {_yaml_scalar(s)}" for s in services]
    lines.append("env:")
    lines += [f"  {key}: {_yaml_scalar(value)}" for key, value in _setup_file_env(services, env_values).items()]
    lines.append("flags:")
    if isinstance(metadata.get("seed_opt_in"), bool):
        lines.append(f"  seed_opt_in: {str(metadata['seed_opt_in']).lower()}")
    lines.append("  skip_sections: []")
    if os.environ.get("AUTO_INSTALL") == "false":
        lines.append("  auto_install: false")
    return "\n".join(lines) + "\n"


def write_setup_file(deploy_dir: Optional[str] = None) -> Optional[str]:
    """Writes <deploy>/dockersetup.yml from the deployment's metadata and .env
    (atomically, owner-only) and returns its path. Never raises: the setup file
    is a record of the run, so a failure to write it is logged and the run goes
    on. Returns None when nothing was written."""
    from src.modules.env_wizard import read_env_file
    from src.utils.paths import get_deploy_dir
    from src.utils.state import _atomic_write_text, get_metadata, restrict_file_permissions

    try:
        deploy_dir = deploy_dir or get_deploy_dir()
        if not deploy_dir:
            return None
        text = build_setup_file_text(deploy_dir, get_metadata(),
                                     read_env_file(resolve_path_slash(os.path.join(deploy_dir, ".env"))))
        if text is None:
            return None
        path = setup_file_path(deploy_dir)
        _atomic_write_text(path, text)
        restrict_file_permissions(path)
        write_log(f"Setup file written to {path}", level="DEBUG")
        return path
    except Exception as e:
        write_log(f"Could not write the setup file {SETUP_FILE_NAME}: {str(e)}", level="WARN")
        return None


def build_desired_answer(deploy_dir: str, services: List[str], env_values: Dict[str, str],
                         seed_opt_in: Optional[bool] = None) -> AnswerFile:
    """The AnswerFile (what the user wants) for a selection and form values that are not
    saved yet, built the way the setup file is written, so a plan compares like with like.
    Secrets in `env_values` never get in (the setup file leaves them out). Raises ValueError
    when no app is selected."""
    metadata: Dict[str, Any] = {"selected_services": list(services)}
    if isinstance(seed_opt_in, bool):
        metadata["seed_opt_in"] = seed_opt_in
    text = build_setup_file_text(deploy_dir, metadata, env_values)
    if text is None:
        raise ValueError("No app is selected: select at least one app.")
    return AnswerFile.model_validate(dict(yaml_rt.load(text)))


def load_desired_answer(deploy_dir: str):
    """(AnswerFile, note) for the deployment in `deploy_dir`: its setup file when there is a
    valid one, else what its metadata and .env hold (a deployment from before the setup file
    existed, or a file that no longer parses). `note` says which and why, or is None."""
    from src.modules.env_wizard import read_env_file
    from src.utils.state import get_metadata

    path = setup_file_path(deploy_dir)
    note = None
    if os.path.isfile(path):
        try:
            answer = load_answer_file(path)
            validate_selected_services(answer)
            return answer, None
        except ValueError as e:
            note = f"{SETUP_FILE_NAME} could not be used ({str(e).splitlines()[0]}); using the saved selection instead."
    else:
        note = f"There is no {SETUP_FILE_NAME} yet; using the saved selection. It is written by the next run."
    env_values = read_env_file(resolve_path_slash(os.path.join(deploy_dir, ".env")))
    metadata = get_metadata()
    return build_desired_answer(deploy_dir, metadata.get("selected_services") or [], env_values,
                                metadata.get("seed_opt_in")), note

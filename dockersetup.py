import os
import re
import sys
import shutil
import hashlib
import platform
import subprocess
import questionary
from rich.console import Console

# Bootstrap utilities
from src.utils.paths import get_project_root, get_deploy_dir, resolve_path_slash, get_resource_path
from src.utils.logger import write_log, write_step, set_log_path, enable_debug_logging, get_log_path, invoke_external_command, safe_confirm
from src.utils.state import get_metadata, set_metadata
from src.utils.yaml_parser import get_yaml_content, get_registry_list
from src.utils.updater import invoke_self_update, VERSION

# Import modules locally in main or methods for lazy loading performance optimization
# from src.modules.preflight import run_system_preflight
# from src.modules.deploy_preflight import run_deploy_preflight
# from src.modules.tier_select import select_services
# from src.modules.env_wizard import configure_environment
# from src.modules.directories import setup_directories
# from src.modules.network import setup_networks
# from src.modules.compose_build import build_compose_stacks
# from src.modules.deploy_start import deploy_stacks
# from src.modules.auto_configure import auto_stitch_services, test_port

console = Console()

def sync_dot_env(source_env: str, target_dir: str):
    """Refresh each stack's local .env from the master .env, filtered to only
    the variables that stack's compose file references (same isolation rules
    as build_compose_stacks) — never blanket-copy every secret everywhere."""
    write_log("Syncing environment variables to stack folders...", level="DEBUG")
    from src.modules.compose_build import write_stack_env
    stacks_dir = resolve_path_slash(os.path.join(target_dir, "stacks"))
    if os.path.exists(stacks_dir):
        for name in os.listdir(stacks_dir):
            folder_path = resolve_path_slash(os.path.join(stacks_dir, name))
            if os.path.isdir(folder_path):
                compose_file = resolve_path_slash(os.path.join(folder_path, "docker-compose.yml"))
                if not os.path.exists(compose_file):
                    continue
                try:
                    with open(compose_file, "r", encoding="utf-8") as f:
                        compose_content = f.read()
                    write_stack_env(folder_path, name, compose_content, source_env)
                except Exception as e:
                    write_log(f"Failed to sync .env to {folder_path}: {str(e)}", level="WARN")

def invoke_token_wizard(target_dir: str):
    metadata = get_metadata()
    selected = metadata.get("selected_services", [])
    if not selected:
        return

    env_path = resolve_path_slash(os.path.join(target_dir, ".env"))
    if not os.path.exists(env_path):
        return

    manual_services = {
        "plex": {"Name": "Plex", "Var": "PLEX_TOKEN", "Url": "http://localhost:32400", "Hint": "Open Plex -> Settings -> Web Client (General) -> 'Show Advanced' -> Scroll to bottom for 'Plex Token'."},
        "jellyfin": {"Name": "Jellyfin", "Var": "JELLYFIN_KEY", "Url": "http://localhost:8096", "Hint": "Open Jellyfin -> Dashboard -> API Keys -> Create a new key named 'Homepage'."},
        "portainer": {"Name": "Portainer", "Var": "PORTAINER_KEY", "Url": "http://localhost:9443", "Hint": "Open Portainer -> User Settings -> Access Tokens -> Create a new token named 'Homepage'."}
    }

    to_configure = []
    # Read env file content
    env_content = ""
    with open(env_path, "r", encoding="utf-8") as f:
        env_content = f.read()

    for svc, info in manual_services.items():
        if svc in selected:
            if not re.search(fr"^{info['Var']}=", env_content, re.MULTILINE):
                to_configure.append(svc)

    if to_configure and os.getenv("DS_HEADLESS") != "true":
        console.print("\n----------------------------------------------------------", style="cyan")
        console.print("             HOMEPAGE WIDGET SETUP", style="cyan")
        console.print("----------------------------------------------------------", style="cyan")
        console.print("I noticed some services are running that require a manual")
        console.print("API token to enable rich data widgets in your Dashboard:")
        for s in to_configure:
            console.print(f" - {manual_services[s]['Name']}", style="yellow")
        console.print("")
        
        do_setup = safe_confirm("Would you like to set these up now?", default=False)
        if do_setup:
            from src.utils.state import set_env_var
            for s in to_configure:
                cfg = manual_services[s]
                console.print(f"\n>> Configuring {cfg['Name']}", style="cyan")
                
                token = None
                if s == "plex":
                    auth_choice = safe_confirm("Would you like to automatically link your Plex account using Plex PIN flow?", default=True)
                    if auth_choice:
                        from src.utils.plex_oauth import request_plex_token
                        token = request_plex_token()
                    else:
                        console.print(f"1. Open: {cfg['Url']}", style="grey50")
                        console.print(f"2. {cfg['Hint']}", style="grey50")
                        token = questionary.password(f"Paste the Token/Key here (leave blank to skip):").ask()
                elif s == "jellyfin":
                    console.print("Attempting to auto-configure Jellyfin API key...", style="grey50")
                    try:
                        from src.modules.auto_configure import auto_link_jellyfin
                        ok, msg = auto_link_jellyfin(target_dir, env_path)
                        if ok:
                            console.print(f"[OK] {msg}", style="green")
                            continue
                        else:
                            console.print(f"[!] {msg}", style="yellow")
                    except Exception as e:
                        console.print(f"[!] Jellyfin auto-configure failed: {str(e)}", style="yellow")
                    console.print(f"1. Open: {cfg['Url']}", style="grey50")
                    console.print(f"2. {cfg['Hint']}", style="grey50")
                    token = questionary.password(f"Paste the Token/Key here (leave blank to skip):").ask()
                elif s == "portainer":
                    console.print("Attempting to auto-configure Portainer API token...", style="grey50")
                    try:
                        from src.modules.auto_configure import auto_link_portainer
                        ok, msg = auto_link_portainer(target_dir, env_path)
                        if ok:
                            console.print(f"[OK] {msg}", style="green")
                            continue
                        else:
                            console.print(f"[!] {msg}", style="yellow")
                    except Exception as e:
                        console.print(f"[!] Portainer auto-configure failed: {str(e)}", style="yellow")
                    console.print(f"1. Open: {cfg['Url']}", style="grey50")
                    console.print(f"2. {cfg['Hint']}", style="grey50")
                    token = questionary.password(f"Paste the Token/Key here (leave blank to skip):").ask()
                else:
                    console.print(f"1. Open: {cfg['Url']}", style="grey50")
                    console.print(f"2. {cfg['Hint']}", style="grey50")
                    token = questionary.password(f"Paste the Token/Key here (leave blank to skip):").ask()
                    
                if token and token.strip():
                    set_env_var(cfg["Var"], token.strip(), file_path=env_path)
                    console.print(f"[OK] Saved {cfg['Var']} to .env", style="green")

                    if s == "plex":
                        try:
                            from src.utils.state import get_metadata as _get_metadata
                            selected_now = _get_metadata().get("selected_services", [])
                            if "tautulli" in selected_now:
                                from src.modules.auto_configure import auto_link_tautulli
                                t_ok, t_msg = auto_link_tautulli(target_dir, token.strip())
                                style = "green" if t_ok else "yellow"
                                console.print(f"[{'OK' if t_ok else '!'}] {t_msg}", style=style)
                        except Exception as e:
                            console.print(f"[!] Tautulli auto-link failed: {str(e)}", style="yellow")

            # Restart maintenance stack
            hp_path = resolve_path_slash(os.path.join(target_dir, "stacks", "maintenance"))
            if os.path.exists(hp_path):
                write_step("Reloading Dashboard to apply new tokens...")
                try:
                    invoke_external_command("docker compose up -d --remove-orphans", description="Reloading Maintenance stack")
                except Exception:
                    pass

def get_default_deployment_dir() -> str:
    if sys.platform == "win32":
        return "C:/docker"
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return "/opt/docker"
    return resolve_path_slash(os.path.expanduser("~/docker"))

def is_unsafe_deployment_dir(norm_path: str, project_root: str) -> bool:
    """
    Guards the 'Stateless Builder' rule: generated configs/.env/compose files must
    never land in the repo itself, and the chosen folder must not be a filesystem
    root or well-known OS directory (fat-finger/typo protection, not a security
    boundary against a malicious local user).
    """
    real_path = os.path.realpath(norm_path).rstrip("/\\")
    real_root = os.path.realpath(project_root).rstrip("/\\")

    # TEST_MODE deliberately deploys into <repo>/testing_sandbox (see the
    # existing SECURITY FAULT check below) - don't fight that established
    # convention, only enforce repo-containment for real deployments.
    in_test_mode = os.getenv("TEST_MODE") == "true"
    if not in_test_mode and (real_path == real_root or real_path.startswith(real_root + os.sep)):
        return True

    drive, tail = os.path.splitdrive(real_path)
    if tail in ("", os.sep):
        return True  # e.g. "C:\" or "/"

    unsafe_prefixes = [
        "/etc", "/usr", "/bin", "/sbin", "/lib", "/boot", "/sys", "/proc",
    ]
    lower_path = real_path.replace("\\", "/").lower()
    if any(lower_path == p or lower_path.startswith(p + "/") for p in unsafe_prefixes):
        return True

    windows_unsafe = ["windows", "program files", "program files (x86)"]
    if drive and tail:
        tail_parts = [p.lower() for p in tail.replace("\\", "/").split("/") if p]
        if tail_parts and tail_parts[0] in windows_unsafe:
            return True

    return False

def get_deployment_dir_interactive(project_root: str, required: bool = True) -> str:
    console.print("\n--- Deployment Folder Selection ---", style="yellow")
    default_path = get_default_deployment_dir()
    if os.getenv("DS_HEADLESS") == "true":
        path = default_path
    else:
        path = questionary.text(f"Please provide the full path to your Docker deployment folder (default: {default_path}):").ask()
        if not path or not path.strip():
            path = default_path
        else:
            path = path.strip().replace("'", "").replace('"', "")

    norm_path = resolve_path_slash(path)

    if is_unsafe_deployment_dir(norm_path, project_root):
        console.print(f"[!] '{norm_path}' is the project folder or a system/root directory and cannot be used as a deployment folder.", style="bold red")
        if os.getenv("DS_HEADLESS") == "true":
            raise RuntimeError(f"Unsafe deployment directory rejected: {norm_path}")
        return get_deployment_dir_interactive(project_root, required)

    if not os.path.exists(norm_path) and required:
        if os.getenv("DS_HEADLESS") == "true":
            create = True
        else:
            create = safe_confirm(f"Folder '{norm_path}' does not exist. Create it?", default=True)
        if create:
            os.makedirs(norm_path, exist_ok=True)
        else:
            return None

    if os.getenv("TEST_MODE") == "true":
        if "testing" not in norm_path.lower():
            raise RuntimeError(f"SECURITY FAULT: AIT tried to deploy to '{norm_path}' which is outside the testing/ sandbox.")

    return norm_path

def _get_cli_arg(flag: str):
    """Minimal flag-value parser (`--flag value` or `--flag=value`), matching
    the existing lightweight sys.argv checks in this file rather than
    introducing a new argparse dependency mid-flow."""
    for i, arg in enumerate(sys.argv):
        if arg == flag and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith(flag + "="):
            return arg.split("=", 1)[1]
    return None


def _stacks_a_run_would_retire(answer) -> list:
    """Stack folders on disk that a run for `answer` would stop and retire: generated
    stacks (stack_ops.find_stale_stacks) whose stack group no selected app belongs to.
    Read from the folders, not from .metadata.json, so a missing, corrupt or empty
    metadata file does not hide them."""
    from src.apps.loader import load_apps
    from src.utils.dependency_resolver import resolve_database_dependencies
    from src.utils.stack_ops import find_stale_stacks
    apps = load_apps()
    wanted, _ = resolve_database_dependencies(list(dict.fromkeys(answer.selected_services)), apps)
    active = {(apps[k].stack_group or "utilities") for k in wanted if k in apps}
    if not active:
        return []  # an empty build retires nothing (stack_ops.retire_stale_stacks)
    return find_stale_stacks(resolve_path_slash(answer.deploy_dir), active)


def removals_allowed(answer, assume_yes: bool, out=None) -> bool:
    """--config and --defaults over an existing deployment: what the run would remove.
    Apps that .metadata.json lists and the answer no longer does lose their container, and
    stacks on disk that no selected app belongs to are stopped and retired (data folders
    are always kept). Unattended that needs --yes; additions and changes never do.
    False, with a message naming them, when something would be removed without --yes.
    Fails closed: when the check itself cannot be made the run is refused too."""
    out = out or (lambda line: console.print(line, markup=False, style="bold red"))
    if assume_yes:
        return True
    problems = []
    removed_apps, retired_stacks = [], []
    try:
        from src.modules.current_state import snapshot
        from src.modules.plan import REMOVE_SERVICE, make_plan
        state = snapshot(resolve_path_slash(answer.deploy_dir))
        if state.deployed and not state.metadata_error:
            removed_apps = [c.target for c in make_plan(answer, state).of_kind(REMOVE_SERVICE)]
    except Exception as e:
        write_log(f"Could not check the config for removed apps: {str(e)}", level="WARN")
        problems.append(f"the apps that would be removed could not be determined ({str(e)})")
    try:
        retired_stacks = _stacks_a_run_would_retire(answer)
    except Exception as e:
        write_log(f"Could not check the config for retired stacks: {str(e)}", level="WARN")
        problems.append(f"the stacks that would be stopped could not be determined ({str(e)})")
    if not (removed_apps or retired_stacks or problems):
        return True
    if removed_apps:
        out("[!] This config removes apps from the existing deployment: " + ", ".join(removed_apps) + ".")
    if retired_stacks:
        out("[!] This config leaves these stacks without any app, so they would be stopped: "
            + ", ".join(retired_stacks) + ".")
    for problem in problems:
        out(f"[!] Not applied: {problem}.")
    out("    A removal stops the containers and keeps the data folders. Run with --plan to "
        "review the changes, then add --yes to apply them.")
    return False


def _apps_a_run_would_remove(answer) -> list:
    """Apps .metadata.json lists and `answer` no longer does (a removal's apps). Raises when
    the deployment's state cannot be read: the caller decides what that means."""
    from src.modules.current_state import snapshot
    from src.modules.plan import REMOVE_SERVICE, make_plan
    state = snapshot(resolve_path_slash(answer.deploy_dir))
    if state.metadata_error:
        raise RuntimeError(state.metadata_error)
    if not state.deployed:
        return []
    return [c.target for c in make_plan(answer, state).of_kind(REMOVE_SERVICE)]


def purge_requested() -> bool:
    return "--purge" in sys.argv


def purge_allowed(answer, assume_yes: bool, out=None):
    """--purge with --config / --defaults: (ok, apps whose data the run deletes). The flag
    deletes data for good, so a run with nothing to ask has to be told `--yes`; without
    it, or when the apps to purge cannot be determined, nothing is applied (ok False).
    Without --purge the list is empty and nothing is checked."""
    out = out or (lambda line: console.print(line, markup=False, style="bold red"))
    if not purge_requested():
        return True, []
    try:
        keys = _apps_a_run_would_remove(answer)
    except Exception as e:
        write_log(f"Could not check the config for apps to purge: {str(e)}", level="WARN")
        out(f"[!] Not applied: --purge could not determine which apps are removed ({str(e)}).")
        return False, []
    if not keys:
        console.print("[i] --purge: no app is removed by this run, so no data is deleted.", style="cyan")
        return True, []
    if not assume_yes:
        out("[!] --purge would permanently delete the data (appdata folders and docker volumes) of: "
            + ", ".join(keys) + ".")
        out("    Unattended that needs --yes. Run with --plan --purge to review it first.")
        return False, []
    return True, keys


def confirm_purge(dropped, confirm=None, out=None) -> list:
    """Menu [1] with --purge, after the removal itself was confirmed: asks separately whether
    the data of the removed apps is deleted too (default no). Returns the apps to purge:
    all of `dropped` when confirmed, none otherwise."""
    out = out or (lambda line: console.print(line, markup=False))
    confirm = confirm or (lambda message: safe_confirm(message, default=False))
    dropped = list(dropped or [])
    if not dropped:
        return []
    out("--purge: this permanently deletes the data (appdata folders and docker volumes) of: "
        + ", ".join(dropped) + ". It cannot be undone.")
    if confirm("Delete the data of these apps too?"):
        return dropped
    out("[i] Their data is kept.")
    return []


def _purge_removed_data(d_dir: str, keys) -> bool:
    """Deletes the data of the removed apps `keys` after the stacks were applied. True when
    everything was deleted. Apps that are selected now are never purged."""
    from src.apps.loader import load_apps
    from src.modules.purge import purge_removed
    from src.utils.dependency_resolver import resolve_database_dependencies
    from src.utils.state import get_metadata
    write_step("Deleting the data of the removed apps (--purge)")
    apps = load_apps()
    keep, _ = resolve_database_dependencies(list(get_metadata().get("selected_services") or []), apps)
    purged, failed = purge_removed(resolve_path_slash(d_dir), keys, apps=apps, keep=keep,
                                   progress_cb=lambda line: console.print(line, markup=False))
    if failed:
        console.print("[!] Data could not be deleted for: " + ", ".join(failed), style="bold red")
    return not failed


def adopt_setup_file(desired, d_dir: str, plan) -> None:
    """After the plan was confirmed: makes the saved selection and the non-secret settings say
    what the plan said, before the run reads them. The selection and the seed choice go to
    .metadata.json; each setting the plan changes is written to .env (the setup file wins,
    as the plan showed). Secrets are never in the setup file, so they are not touched."""
    from src.modules.env_wizard import read_env_file
    from src.modules.plan import CHANGE_SETTING, desired_env_values
    from src.utils.state import get_metadata, set_env_var, set_metadata

    metadata = get_metadata()
    metadata["selected_services"] = list(dict.fromkeys(desired.selected_services))
    if desired.flags.seed_opt_in is not None:
        metadata["seed_opt_in"] = bool(desired.flags.seed_opt_in)
    set_metadata(metadata)

    env_path = resolve_path_slash(os.path.join(d_dir, ".env"))
    changing = {c.target for c in plan.of_kind(CHANGE_SETTING)}
    have = read_env_file(env_path)
    for key, value in desired_env_values(desired).items():
        if key in changing and have.get(key) != value:
            set_env_var(key, value, file_path=env_path)


def review_existing_deployment(mode: str, d_dir: str, confirm=None, out=None):
    """Menu [1] over an existing deployment: Change setup (`mode` "change": the wizard opens on
    the apps <deploy>/dockersetup.yml lists) or Update apps (`mode` "update": the file as it is),
    then the plan, then one confirmation. The plan is worked out from the deployment as it is
    before anything is saved. Returns the apps whose data --purge deletes ([] for none), or None
    when the run must not go on (declined, or the state could not be read); a decline leaves
    the saved selection as it was. On yes, the saved selection and settings take the plan's."""
    import copy
    from src.modules.answer_file import load_desired_answer
    from src.modules.current_state import snapshot
    from src.modules.plan import REMOVE_SERVICE, format_plan, make_plan
    from src.utils.state import get_metadata, set_metadata

    out = out or (lambda line: console.print(line, markup=False))
    confirm = confirm or (lambda message, default=True: safe_confirm(message, default=default))
    deploy_dir = resolve_path_slash(d_dir)
    try:
        desired, note = load_desired_answer(deploy_dir)
    except ValueError as e:
        out(f"[!] {str(e)}")
        return None
    if note:
        out(f"[i] {note}")
    before = snapshot(deploy_dir, containers=True, links=True)
    if before.metadata_error:
        out(f"[!] {before.metadata_error}. Fix or restore {deploy_dir}/.metadata.json (see --restore-config).")
        return None

    previous = copy.deepcopy(get_metadata())
    if mode == "change":
        from src.modules.tier_select import select_services
        chosen = select_services(preselected=desired.selected_services)
        desired = desired.model_copy(update={"selected_services": list(chosen)})
        if not desired.selected_services:
            out("[!] No app is selected. Nothing was changed.")
            set_metadata(previous)
            return None

    plan = make_plan(desired, before, purge=purge_requested())
    out("The plan:")
    for line in format_plan(plan):
        out("  " + line)
    removed = [c.target for c in plan.of_kind(REMOVE_SERVICE)]
    if removed:
        go = confirm("Apply this plan? The apps to remove are stopped; their data is kept.", default=False)
    elif plan.has_changes:
        go = confirm("Apply this plan?", default=True)
    else:
        go = confirm("Nothing to change. Run anyway (it re-checks the stacks, the links and the health)?", default=True)
    if not go:
        set_metadata(previous)
        return None
    purge = confirm_purge(removed) if purge_requested() and removed else []
    adopt_setup_file(desired, deploy_dir, plan)
    return purge


def run_unattended(config_path: str, project_root: str) -> int:
    """Answer-file (--config) unattended install path: validates the config,
    feeds it into metadata/env, then runs the standard pipeline with zero
    prompts. Returns a process exit code (0 = PASS, 1 = PARTIAL/FAIL/error)."""
    from src.modules.answer_file import load_answer_file

    try:
        answer = load_answer_file(config_path)
    except ValueError as e:
        console.print(f"[!] {str(e)}", style="bold red")
        return 1

    purge_ok, purge = purge_allowed(answer, assume_yes="--yes" in sys.argv)
    if not purge_ok:
        return 1
    if not removals_allowed(answer, assume_yes="--yes" in sys.argv):
        return 1
    return _run_answer(answer, purge=purge)


def lock_or_report(d_dir: str) -> bool:
    """Takes <deploy>/.dockersetup.lock for this run. False, with a message, when another
    run holds it; the caller then does not start. Release with `release_run_lock`."""
    from src.utils.run_lock import RunLockedError, acquire_run_lock
    try:
        acquire_run_lock(resolve_path_slash(d_dir))
    except RunLockedError as e:
        console.print(f"[!] {str(e)}", style="bold red")
        return False
    return True


def _run_answer(answer, keep_saved_choices: bool = False, purge=()) -> int:
    """Applies a validated AnswerFile and runs the standard pipeline with zero
    prompts (shared by --config and --defaults). `purge`: removed apps whose data
    is deleted once the stacks are applied (--purge, already confirmed). One run at
    a time per deployment folder: a second one stops with a message (the run lock)."""
    from src.utils.run_lock import release_run_lock

    if not lock_or_report(answer.deploy_dir):
        return 1
    try:
        return _apply_answer_locked(answer, keep_saved_choices=keep_saved_choices, purge=purge)
    finally:
        release_run_lock(resolve_path_slash(answer.deploy_dir))


def _apply_answer_locked(answer, keep_saved_choices: bool = False, purge=()) -> int:
    from src.modules.answer_file import apply_answer_file

    try:
        d_dir = apply_answer_file(answer, keep_saved_choices=keep_saved_choices)
    except ValueError as e:
        console.print(f"[!] {str(e)}", style="bold red")
        return 1

    set_log_path(d_dir)
    write_log(f"Initializing unattended install at {d_dir}...", level="INFO", clear=True)

    try:
        from src.modules.preflight import run_system_preflight
        from src.modules.deploy_preflight import run_deploy_preflight
        from src.modules.env_wizard import configure_environment
        from src.modules.directories import setup_directories
        from src.modules.network import setup_networks
        from src.modules.compose_build import build_compose_stacks
        from src.modules.deploy_start import deploy_stacks
        from src.modules.auto_configure import auto_stitch_services
        from src.modules.verify_deploy import run_verification

        from src.modules.answer_file import write_setup_file

        run_system_preflight()
        if not run_deploy_preflight():
            console.print("[!] SETUP FAILED: deploy preflight declined (e.g. unresolved port conflicts).", style="bold red")
            return 1
        configure_environment()
        setup_directories()
        setup_networks()
        build_compose_stacks()
        write_setup_file()  # the record of this run, kept even if a later step fails
        deploy_stacks()
        purge_failed = bool(purge) and not _purge_removed_data(d_dir, purge)
        auto_stitch_services()

        report = run_verification()

        # Apply env-var secret generation the answer file requested via
        # its "generate" sentinel, then re-sync so stacks pick it up (the
        # HTTP password generation is already handled inside
        # configure_environment for headless runs).

        console.print(f"\nUnattended install finished at {d_dir}", style="cyan")
        console.print(f"Verification result: {report['summary']}", style="cyan")
        return 0 if report["summary"] == "PASS" and not purge_failed else 1
    except Exception as e:
        import traceback
        err_msg = traceback.format_exc()
        write_log(f"Fatal error in unattended setup execution: {err_msg}", level="ERROR")
        console.print(f"\n[!] SETUP FAILED\nReason: {str(e)}", style="bold red")
        console.print(f"Please check the log for details: {get_log_path()}", style="grey50")
        return 1


def _print_plan_for(answer) -> None:
    """A headless run (--defaults) over an existing deployment: the plan, from its files only
    (no docker, no app calls), so the log says what the run is about to do. Never stops a run."""
    try:
        from src.modules.current_state import snapshot
        from src.modules.plan import format_plan, make_plan
        state = snapshot(resolve_path_slash(answer.deploy_dir))
        if state.deployed and not state.metadata_error:
            console.print("The plan:", style="cyan")
            for line in format_plan(make_plan(answer, state, purge=purge_requested())):
                console.print("  " + line, markup=False)
    except Exception as e:
        write_log(f"Could not print the plan: {str(e)}", level="WARN")


def run_defaults(project_root: str) -> int:
    """--defaults: the zero-prompt path. Over a deployment that has <deploy>/dockersetup.yml
    it applies that file (what the last run recorded, plus the user's edits); a deployment
    from before the file existed keeps the services it has saved (until its first run writes
    the file); a fresh folder gets the recommended (minimal) preset with every detectable value
    (timezone, PUID/PGID, free ports) and default accepted, and generated secrets. Always through
    the plan and the removals/purge gates, like --config. Returns the same exit code as --config."""
    from src.modules.answer_file import (build_defaults_answer, load_answer_file, setup_file_path,
                                         validate_selected_services)
    from src.utils.state import get_metadata

    os.environ["DS_HEADLESS"] = "true"  # non-interactive: no prompts, no "Press Enter" on exit
    try:
        d_dir = get_deployment_dir_interactive(project_root)
    except RuntimeError as e:
        console.print(f"[!] {str(e)}", style="bold red")
        return 1
    if not d_dir:
        return 1
    os.environ["DEPLOY_DIR"] = d_dir

    existing = get_metadata().get("selected_services") or None
    setup_path = setup_file_path(resolve_path_slash(d_dir))
    try:
        if os.path.isfile(setup_path):
            answer = load_answer_file(setup_path)
            validate_selected_services(answer)
            # The folder the run was started for, not the one the file was written in (it may have moved).
            answer = answer.model_copy(update={"deploy_dir": d_dir})
            console.print(f"[i] Applying {setup_path}.", style="cyan")
            existing = existing or answer.selected_services
        else:
            if existing:
                console.print(f"[i] Existing deployment found at {d_dir} without a dockersetup.yml: "
                              f"keeping its current {len(existing)} service(s).", style="cyan")
            answer = build_defaults_answer(d_dir, existing_services=existing)
    except ValueError as e:
        console.print(f"[!] {str(e)}", style="bold red")
        return 1
    _print_plan_for(answer)
    # Without readable saved services (a lost or corrupt .metadata.json) the preset would
    # stop the stacks already on disk: that needs --yes like a --config removal.
    purge_ok, purge = purge_allowed(answer, assume_yes="--yes" in sys.argv)
    if not purge_ok:
        return 1
    if not removals_allowed(answer, assume_yes="--yes" in sys.argv):
        return 1
    # Over an existing deployment the saved tier and seed choice are kept.
    return _run_answer(answer, keep_saved_choices=bool(existing), purge=purge)


def normalize_existing_deploy_choice(raw) -> str:
    """Map the answer to the existing-deployment menu to its option number.
    Enter on its own picks the upgrade ([2]); Q/4/Ctrl+C (None) cancel."""
    if raw is None:
        return "4"
    choice = raw.strip().lower()
    if not choice:
        return "2"
    if choice == "q":
        return "4"
    return choice


def run_generate_config(project_root: str) -> int:
    """--generate-config [path]: when the deployment (DEPLOY_DIR or --deploy-dir) has a
    <deploy>/dockersetup.yml, that file is copied to `path`: it is the deployment's own record,
    already without secrets. Otherwise dumps a commented sample YAML capturing the current
    deployment's selections (if any), or the recommended preset, for reuse."""
    from src.modules.answer_file import _restrict_file_permissions, generate_sample_config, setup_file_path
    from src.utils.state import get_metadata

    output_path = _get_cli_arg("--generate-config")
    if not output_path or output_path.startswith("--"):
        output_path = "dockersetup-answers.yml"

    deploy_dir = _get_cli_arg("--deploy-dir") or os.environ.get("DEPLOY_DIR")
    metadata = {}
    env_vars = {}
    if deploy_dir:
        os.environ["DEPLOY_DIR"] = deploy_dir
        source = setup_file_path(resolve_path_slash(deploy_dir))
        if os.path.isfile(source):
            if os.path.abspath(source) == os.path.abspath(output_path):
                console.print(f"[✓] {source} is the setup file itself; nothing to copy.", style="green")
                return 0
            shutil.copyfile(source, output_path)
            _restrict_file_permissions(output_path)
            console.print(f"[✓] Setup file {source} copied to {output_path}", style="green")
            console.print("[i] It holds no passwords or keys (they stay in .env); use it with --config.", style="cyan")
            return 0
        metadata = get_metadata()
        from src.modules.env_wizard import read_env_file
        env_vars = read_env_file(resolve_path_slash(os.path.join(deploy_dir, ".env")))

    written = generate_sample_config(output_path, metadata=metadata, env_vars=env_vars)
    console.print(f"[✓] Sample answer file written to {written}", style="green")
    console.print("[!] This file may contain secrets. Do not commit it to version control.", style="yellow")
    return 0


def run_plan(project_root: str) -> int:
    """--plan: shows what a run would change and changes nothing. The wanted
    state is `--config <file>`, else <deploy dir>/dockersetup.yml; the deploy
    dir is --deploy-dir, else DEPLOY_DIR, else the default folder. Besides files it
    asks docker (read-only `docker ps -a`) which containers run and probes the links setup
    created (GETs and the apps' /test endpoints only); --fast skips both.
    Exit code: 0 = nothing to change, 2 = changes pending, 1 = error."""
    from src.modules.answer_file import load_answer_file, setup_file_path, validate_selected_services
    from src.modules.current_state import snapshot
    from src.modules.plan import make_plan, format_plan

    try:
        config_path = _get_cli_arg("--config")
        if config_path:
            answer = load_answer_file(config_path)
            deploy_dir = resolve_path_slash(answer.deploy_dir)
        else:
            deploy_dir = resolve_path_slash(_get_cli_arg("--deploy-dir") or os.environ.get("DEPLOY_DIR")
                                            or get_default_deployment_dir())
            setup_path = setup_file_path(deploy_dir)
            if not os.path.isfile(setup_path):
                console.print(f"[!] No setup file at {setup_path}. Run DockerSetup once, or pass --config <file>.",
                              style="bold red")
                return 1
            answer = load_answer_file(setup_path)
        validate_selected_services(answer)
        # --fast leaves docker and the apps alone; otherwise one read-only `docker ps -a` finds stopped
        # containers and the links setup created are looked at inside their apps (read-only).
        fast = "--fast" in sys.argv
        state = snapshot(deploy_dir, containers=not fast, links=not fast)
        if state.metadata_error:
            # The deployment's state is unknown, not empty: a plan from it would list everything as new.
            console.print(f"[!] {state.metadata_error}. Fix or restore {deploy_dir}/.metadata.json "
                          "(see --restore-config), then run --plan again.", style="bold red")
            return 1
        plan = make_plan(answer, state, purge=purge_requested())
    except Exception as e:
        console.print(f"[!] {str(e)}", style="bold red")
        return 1

    for line in format_plan(plan):
        console.print(line, markup=False)
    return 2 if plan.has_changes else 0


def main():
    try:
        # UTF-8 Console encoding
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

        project_root = get_project_root()

        # --relink: links the user deleted inside an app are created again, for this CLI run
        # only. A DS_RELINK inherited from the shell is cleared, so only the flag turns it on.
        os.environ.pop("DS_RELINK", None)
        if "--relink" in sys.argv:
            os.environ["DS_RELINK"] = "true"

        # --plan only reads: it wins over every flag that would write (--generate-config, --backup-config, ...).
        if "--plan" in sys.argv:
            os.environ["DS_HEADLESS"] = "true"  # read-only and non-interactive
            sys.exit(run_plan(project_root))

        if any(a == "--generate-config" or a.startswith("--generate-config=") for a in sys.argv):
            os.environ["DS_HEADLESS"] = "true"  # non-interactive: skip the "Press Enter" prompt on exit
            sys.exit(run_generate_config(project_root))

        if "--backup-config" in sys.argv or any(a == "--restore-config" or a.startswith("--restore-config=") for a in sys.argv):
            from src.modules.config_backup import run_config_cli
            # No terminal (or DS_HEADLESS) means a restore needs --yes. Decided
            # before DS_HEADLESS is set below, which only skips the exit prompt.
            headless = os.getenv("DS_HEADLESS") == "true" or not sys.stdin.isatty()
            os.environ["DS_HEADLESS"] = "true"
            sys.exit(run_config_cli(
                sys.argv, get_default_deployment_dir(), headless,
                confirm=lambda message: bool(questionary.confirm(message, default=False).ask()),
                out=lambda line: console.print(line, markup=False)))
        # Windows: ask for Administrator through the UAC prompt (README) instead of failing
        # later in preflight; a declined prompt falls through to preflight's clear error.
        if os.getenv("TEST_MODE") != "true":
            from src.modules.preflight import ensure_elevated
            ensure_elevated()

        if "--defaults" in sys.argv:
            sys.exit(run_defaults(project_root))

        config_path = _get_cli_arg("--config")
        if config_path:
            os.environ["DS_HEADLESS"] = "true"  # non-interactive: skip the "Press Enter" prompt on exit
            sys.exit(run_unattended(config_path, project_root))

        # Check if we should route to GUI mode
        use_cli = "--cli" in sys.argv
        has_display = sys.platform == "win32" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        is_gui = not use_cli and has_display

        # Self-Update check (Headless/CI skips update)
        if os.getenv("TEST_MODE") != "true" and os.getenv("DS_HEADLESS") != "true":
            if invoke_self_update(project_root, is_gui=is_gui):
                write_log("Setup updated. Please restart the script.", level="INFO")
                sys.exit(0)
        
        if is_gui:
            if os.environ.pop("DS_RELINK", None):
                # A window can deploy again and again; a flag meant for one run must not stick to all of them.
                console.print("[i] --relink applies to command-line runs only; it is ignored in the GUI.", style="yellow")
            if purge_requested():
                # Deleting data is only ever asked for in a command-line run, with its own confirmation.
                console.print("[i] --purge applies to command-line runs only; it is ignored in the GUI.", style="yellow")
            try:
                from src.gui import DockerSetupGUI
                app = DockerSetupGUI()
                app.mainloop()
                sys.exit(0)
            except Exception as e:
                # Fall back to CLI if GUI initialization fails
                print(f"[WARN] GUI initialization failed: {str(e)}. Falling back to CLI mode.")

        debug_logging_enabled = False
        exit_script = False

        while not exit_script:
            console.print(f"\n--- Media Stack Manager v{VERSION} ---", style="cyan")
            console.print("[1] Install / Reconfigure / Upgrade Stack")
            console.print("[2] Force Update All Containers (Existing Setup)")
            console.print("[3] Uninstall Stack")
            console.print("[5] Verify Deployment")
            debug_label = "[ENABLED]" if debug_logging_enabled else "[DISABLED]"
            console.print(f"[4] Toggle Verbose (Debug) Logging {debug_label}")
            console.print("[Q] Exit")
            console.print("")

            if os.getenv("DS_HEADLESS") == "true":
                choice = "1"
                exit_script = True
            else:
                choice = questionary.text("Select an option:").ask()

            if not choice or choice.strip().lower() == "q":
                exit_script = True
                break

            choice = choice.strip()
            
            if choice == "4":
                if debug_logging_enabled:
                    debug_logging_enabled = False
                    os.environ["DEBUG_LOGGING"] = "false"
                else:
                    debug_logging_enabled = True
                    enable_debug_logging()
                console.print(f"Verbose logging {'ENABLED' if debug_logging_enabled else 'DISABLED'} for this session.", style="yellow")
            
            elif choice == "1":
                d_dir = get_deployment_dir_interactive(project_root)
                if not d_dir:
                    continue
                os.environ["DEPLOY_DIR"] = d_dir

                # Smart Reconfigure / Upgrade menu
                metadata = get_metadata()
                os.environ["SKIP_SELECTION"] = "false"
                existing_mode = None  # "change" / "update": an existing deployment goes through the plan

                if metadata.get("selected_services"):
                    write_step(f"Existing Deployment Detected at {d_dir}", level="WARN")
                    
                    # Check for template updates (fingerprint of the dynamic plugin registry)
                    needs_upgrade = False
                    from src.apps.loader import get_templates_fingerprint
                    current_hash = get_templates_fingerprint()

                    if metadata.get("template_hash") != current_hash:
                        needs_upgrade = True

                    if os.getenv("DS_HEADLESS") != "true":
                        console.print("What would you like to do?")
                        console.print("[1] Change setup (pick apps, review the plan, then apply)")
                        upgrade_label = "[2] Update apps (NEW TEMPLATES AVAILABLE!): apply dockersetup.yml after a plan [default]" if needs_upgrade else "[2] Update apps: apply dockersetup.yml after a plan [default]"
                        upgrade_style = "green" if needs_upgrade else "white"
                        console.print(upgrade_label, style=upgrade_style)
                        console.print("[3] Full Reset (Wipe selection/config and start fresh)")
                        console.print("[4] Cancel")
                        
                        sub_choice = normalize_existing_deploy_choice(questionary.text("Select an option (Enter = 2):").ask())
                        if sub_choice in ("1", "2"):
                            existing_mode = "change" if sub_choice == "1" else "update"
                        elif sub_choice == "3":
                            console.print("\n[bold red][!] WARNING: A Full Reset will completely destroy all active containers,[/bold red]")
                            console.print("[bold red]    remove docker volumes, and delete all configuration folders (appdata) under:[/bold red]")
                            console.print(f"    [cyan]{d_dir}[/cyan]\n")
                            confirm = safe_confirm("Are you sure you want to permanently wipe all containers and configurations?", default=False)
                            if confirm:
                                # Stop containers and clean volumes first if stacks exist
                                from src.utils.paths import get_clean_env
                                
                                # Verify Docker daemon is online
                                docker_online = False
                                try:
                                    subprocess.run(
                                        ["docker", "info"],
                                        stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,
                                        check=True,
                                        timeout=4,
                                        env=get_clean_env()
                                    )
                                    docker_online = True
                                except Exception:
                                    docker_online = False

                                proceed_cleanup = True
                                if not docker_online:
                                    console.print("\n[bold red][!] WARNING: Docker daemon is not running.[/bold red]")
                                    console.print("Cannot automatically stop active container stacks or clean Docker volumes.")
                                    proceed_cleanup = safe_confirm("Would you like to force delete the configuration folders anyway?", default=False)
                                    if not proceed_cleanup:
                                        console.print("Reset cancelled. Config directories preserved.", style="yellow")
                                        continue

                                stacks_dir = resolve_path_slash(os.path.join(d_dir, "stacks"))
                                if docker_online and os.path.exists(stacks_dir):
                                    for stack in os.listdir(stacks_dir):
                                        full_path = resolve_path_slash(os.path.join(stacks_dir, stack))
                                        if os.path.isdir(full_path):
                                            compose_file = resolve_path_slash(os.path.join(full_path, "docker-compose.yml"))
                                            if os.path.exists(compose_file):
                                                write_step(f"Removing containers & volumes for stack: {stack}")
                                                try:
                                                    res_down = subprocess.run(
                                                        ["docker", "compose", "down", "-v", "--remove-orphans"],
                                                        cwd=full_path,
                                                        capture_output=True,
                                                        env=get_clean_env()
                                                    )
                                                    if res_down.returncode != 0:
                                                        console.print(f"\n[bold red][!] Warning: docker compose down failed for '{stack}':[/bold red]")
                                                        console.print(res_down.stderr.decode("utf-8", errors="ignore").strip())
                                                        force_del = safe_confirm(f"Remove configuration directory for stack '{stack}' anyway?", default=False)
                                                        if not force_del:
                                                            proceed_cleanup = False
                                                except Exception as e:
                                                    write_log(f"Failed to compose down stack {stack}: {str(e)}", level="WARN")

                                if proceed_cleanup:
                                    from src.utils.stack_ops import delete_stack_directories

                                    # Remove directories
                                    write_step("Deleting configuration and stack directories")
                                    appdata_dir = resolve_path_slash(os.path.join(d_dir, "appdata"))
                                    delete_stack_directories(d_dir, extra_dirs=[appdata_dir])

                                    # Double check residual files
                                    if os.path.exists(stacks_dir) or os.path.exists(os.path.join(d_dir, "appdata")):
                                        console.print("[!] Notice: Some locked or root-owned files could not be removed automatically. Please check permissions.", style="yellow")
                                else:
                                    continue

                                # Remove metadata and environment files
                                from src.utils.state import restrict_file_permissions
                                for file in [".metadata.json", ".env"]:
                                    file_p = resolve_path_slash(os.path.join(d_dir, file))
                                    if os.path.exists(file_p):
                                        try:
                                            backup_p = file_p + ".bak"
                                            shutil.copy2(file_p, backup_p)
                                            restrict_file_permissions(backup_p)
                                            console.print(f"[Backup] Saved backup to {file}.bak", style="grey50")
                                        except Exception:
                                            pass
                                        try:
                                            os.remove(file_p)
                                        except Exception:
                                            pass
                                from src.utils.state import clear_metadata_cache
                                clear_metadata_cache()
                                metadata = {}  # nothing is left to be "removed" by the fresh selection
                                console.print("Settings and configurations wiped. Starting fresh install...", style="green")
                            else:
                                console.print("[i] Reset cancelled. No containers or configurations were modified.", style="yellow")
                                continue
                        else:
                            if sub_choice != "4":
                                console.print(f"[!] '{sub_choice}' is not one of the options. Nothing was changed.", style="yellow")
                            continue
                    else:
                        os.environ["SKIP_SELECTION"] = "true"

                if not lock_or_report(d_dir):
                    continue  # another run is applying to this folder
                failed = False
                try:
                    # Inside the try: if these raise, the lock is still released and the next run is not locked out.
                    set_log_path(d_dir)
                    write_log(f"Initializing install at {d_dir}...", level="INFO", clear=True)
                    # Run linear modules loaded locally for lazy execution optimization
                    from src.modules.preflight import run_system_preflight
                    from src.modules.deploy_preflight import run_deploy_preflight
                    from src.modules.tier_select import select_services
                    from src.modules.env_wizard import configure_environment
                    from src.modules.directories import setup_directories
                    from src.modules.network import setup_networks
                    from src.modules.compose_build import build_compose_stacks
                    from src.modules.deploy_start import deploy_stacks
                    from src.modules.auto_configure import auto_stitch_services
                    from src.modules.verify_deploy import run_verification
                    from src.modules.answer_file import write_setup_file

                    run_system_preflight()
                    purge_keys = []
                    if existing_mode:
                        # Change setup / Update apps: the plan, one confirmation, then the usual run.
                        # --purge asks for the data of the removed apps separately, inside the review.
                        purge_keys = review_existing_deployment(existing_mode, d_dir)
                        if purge_keys is None:
                            console.print("[i] Cancelled. Nothing was changed.", style="yellow")
                            continue
                        os.environ["SKIP_SELECTION"] = "true"  # the selection was settled by the plan
                    select_services()
                    if not run_deploy_preflight():
                        # If user declined due to port conflicts
                        continue
                    configure_environment()
                    setup_directories()
                    setup_networks()
                    build_compose_stacks()
                    write_setup_file()  # the record of this run, kept even if a later step fails
                    deploy_stacks()
                    if purge_keys:
                        _purge_removed_data(d_dir, purge_keys)
                    auto_stitch_services()
                    run_verification()
                except Exception as e:
                    import traceback
                    err_msg = traceback.format_exc()
                    write_log(f"Fatal error in setup execution: {err_msg}", level="ERROR")
                    console.print(f"\n[!] SETUP FAILED\nReason: {str(e)}", style="bold red")
                    console.print(f"Please check the log for details: {get_log_path()}", style="grey50")
                    failed = True
                finally:
                    from src.utils.run_lock import release_run_lock
                    release_run_lock(resolve_path_slash(d_dir))

                if not failed:
                    metadata = get_metadata()  # Reload metadata
                    console.print("\n==========================================", style="cyan")
                    console.print("         INSTALLATION SUMMARY", style="cyan")
                    console.print("==========================================", style="cyan")
                    console.print(f"Docker Dir:   {d_dir}")

                    if metadata.get("generated_stacks"):
                        console.print("\nGENERATED STACKS (Managed in Dockge):")
                        for stack in metadata["generated_stacks"]:
                            console.print(f" [OK] {stack.get('Name')}: {stack.get('Apps')}", style="green")

                    # Health check summary
                    if metadata.get("selected_services") and os.getenv("TEST_MODE") != "true":
                        console.print("\nSERVICE HEALTH STATUS:", style="yellow")
                        services_path = get_resource_path("services.yml")
                        master_registry = get_yaml_content(services_path)
                        registry_list = get_registry_list(master_registry)

                        for svc in metadata["selected_services"]:
                            reg = next((e for e in registry_list if e.key == svc), None)
                            if reg and reg.port != "0":
                                port = int(reg.port)
                                status = "ONLINE " if test_port("localhost", port) else "OFFLINE"
                                color = "green" if status == "ONLINE " else "red"
                                console.print(f" [{status}] ", end="", style=color)
                                console.print(f"{svc} (Port {port})")

                    console.print("==========================================", style="cyan")
                    console.print("\nSetup Complete! Your Media Stack is running.", style="green")

                    # Copy setup.log to deploy folder
                    log_file = resolve_path_slash(get_log_path())
                    d_dir_slash = resolve_path_slash(d_dir)
                    if os.path.exists(log_file):
                        try:
                            shutil.copy(log_file, d_dir_slash)
                        except shutil.SameFileError:
                            pass
                        except Exception as e:
                            write_log(f"Failed to copy log file: {str(e)}", level="DEBUG")

                    console.print("\nNEXT STEPS:", style="yellow")
                    console.print("1. Access your Dashboard at [link=http://localhost:3000]http://localhost:3000[/link]")
                    console.print("2. Access Dockge Management at [link=http://localhost:5001]http://localhost:5001[/link]")

                    # Extract credentials for printout
                    h_user = "admin"
                    h_pass = "[CHECK .ENV]"
                    env_file = resolve_path_slash(os.path.join(d_dir, ".env"))
                    if os.path.exists(env_file):
                        with open(env_file, "r", encoding="utf-8") as f:
                            for line in f:
                                match_u = re.match(r"^HTTP_USERNAME=(.*)", line)
                                match_p = re.match(r"^HTTP_PASSWORD=(.*)", line)
                                if match_u:
                                    h_user = match_u.group(1).strip()
                                if match_p:
                                    h_pass = match_p.group(1).strip()

                    console.print("3. Web Management Credentials:", style="cyan")
                    console.print(f"   - Username: {h_user}")
                    console.print(f"   - Password: {h_pass}")

                    console.print("\n4. Automated Configurations:", style="yellow")
                    if metadata.get("auto_config_results"):
                        for r in metadata["auto_config_results"]:
                            console.print(f"   [x] {r}", style="green")
                    else:
                        console.print("   [!] No automated configurations were performed.", style="grey50")

                    if metadata.get("auto_config_failures"):
                        console.print("\n   Partially failed automations (finish these manually):", style="bold red")
                        for r in metadata["auto_config_failures"]:
                            console.print(f"   [x] {r}", style="red")

                    # Tautulli/Plex token note
                    selected_svcs = metadata.get("selected_services", [])
                    if "tautulli" in selected_svcs or "plex" in selected_svcs:
                        env_content_check = ""
                        if os.path.exists(env_file):
                            with open(env_file, "r", encoding="utf-8") as f:
                                env_content_check = f.read()
                        plex_token_present = bool(re.search(r"^PLEX_TOKEN=.+$", env_content_check, re.MULTILINE))
                        tautulli_auto_done = "tautulli" in selected_svcs and any(
                            "Tautulli: Plex token injected" in r for r in metadata.get("auto_config_results", [])
                        )
                        if tautulli_auto_done:
                            console.print("\n5. Plex Token (Tautulli):", style="yellow")
                            console.print("   [OK] Your Plex token was already injected into Tautulli's config automatically.", style="green")
                        elif "tautulli" in selected_svcs and plex_token_present:
                            console.print("\n5. Plex Token (Tautulli):", style="yellow")
                            console.print("   A Plex token is already available in .env but could not be auto-injected", style="grey50")
                            console.print("   into Tautulli (container may not have started yet). Paste it manually into", style="grey50")
                            console.print("   Tautulli → Settings → Plex Media Server → Plex Auth Token.", style="grey50")
                        else:
                            console.print("\n5. Plex Token (Required for Tautulli):", style="yellow")
                            console.print("   Tautulli needs your permanent Plex token (not the claim token).")
                            console.print("   To get it: open Plex → Settings → Troubleshooting → 'Get Online Media Info'")
                            console.print("   Copy the token from the URL (?X-Plex-Token=XXXXX) and paste it into")
                            console.print("   Tautulli → Settings → Plex Media Server → Plex Auth Token.", style="grey50")
                    if "bazarr" in selected_svcs:
                        console.print("\n6. Bazarr Subtitle Setup:", style="yellow")
                        console.print("   Bazarr is auto-linked to Radarr/Sonarr, but subtitles providers require configuration.")
                        console.print("   Access http://localhost:6767 → Settings → Languages/Providers to set up.", style="grey50")
                    # Seerr Interactive Setup Assistant
                    if "seerr" in selected_svcs:
                        console.print("\n----------------------------------------------------------", style="cyan")
                        console.print("             SEERR DASHBOARD SYNC ASSISTANT", style="cyan")
                        console.print("----------------------------------------------------------", style="cyan")
                        console.print("Let's configure Seerr for your dashboard now.")
                        
                        do_seerr_setup = False
                        if os.getenv("DS_HEADLESS") != "true":
                            do_seerr_setup = safe_confirm("Would you like to complete Seerr's first-time configuration now?", default=True)
                            
                        if do_seerr_setup:
                            # Prompt user to open browser
                            launch = safe_confirm("Shall I open http://localhost:5055 in your browser now?", default=True)
                            if launch:
                                try:
                                    import webbrowser
                                    webbrowser.open("http://localhost:5055")
                                except Exception:
                                    console.print("[!] Failed to open browser. Please visit http://localhost:5055 manually.", style="yellow")
                                    
                            # Conditionally output checklist instructions
                            from rich.panel import Panel
                            checklist = "[bold white]SEERR FIRST-TIME CONFIGURATION CHECKLIST:[/bold white]\n\n"
                            checklist += "1. Sign in to Seerr with your Plex or Jellyfin account.\n"
                            
                            services_details = []
                            if "radarr" in selected_svcs:
                                services_details.append("Radarr (Host: 'radarr', Port: '7878')")
                            if "sonarr" in selected_svcs:
                                services_details.append("Sonarr (Host: 'sonarr', Port: '8989')")
                                
                            if services_details:
                                checklist += "2. Go to Settings -> Services -> Add connection to:\n"
                                for detail in services_details:
                                    checklist += f"   - {detail}\n"
                                    
                            checklist += "3. Go to Settings -> General. Scroll down to API Key.\n"
                            checklist += "4. Copy the API Key and paste it in the prompt below."
                            
                            console.print(Panel(checklist, border_style="cyan"))
                            
                            # Prompt for API Key
                            seerr_key = questionary.password("Paste Seerr API Key (leave blank to skip / configure manually later):").ask()
                            if seerr_key and seerr_key.strip():
                                from src.utils.state import set_env_var
                                set_env_var("SEERR_API_KEY", seerr_key.strip(), file_path=env_file)
                                console.print("[✓] Saved SEERR_API_KEY to configuration .env", style="green")
                                
                                # Reload homepage to pick up key
                                hp_path = resolve_path_slash(os.path.join(d_dir, "stacks", "maintenance"))
                                if os.path.exists(hp_path):
                                    write_step("Reloading dashboard widgets...")
                                    try:
                                        subprocess.run(["docker", "compose", "up", "-d", "--remove-orphans"], cwd=hp_path, capture_output=True)
                                    except Exception:
                                        pass
                            else:
                                write_log("Seerr configuration key skipped. Seerr widgets will remain unauthenticated.", level="WARN")

                    invoke_token_wizard(d_dir)
                    exit_script = True

            elif choice == "2":
                d_dir = get_deployment_dir_interactive(project_root)
                if d_dir and os.path.exists(resolve_path_slash(os.path.join(d_dir, "stacks"))):
                    os.environ["DEPLOY_DIR"] = d_dir
                    from src.utils.stack_ops import force_update_all_stacks

                    def _progress(msg):
                        level = "ERROR" if msg.startswith("[ERROR]") else "INFO"
                        write_log(msg, level=level)

                    force_update_all_stacks(d_dir, progress_cb=_progress)
                    exit_script = True
                else:
                    console.print("[!] Error: Deployment stacks not found.", style="red")

            elif choice == "3":
                d_dir = get_deployment_dir_interactive(project_root)
                if d_dir and os.path.exists(resolve_path_slash(os.path.join(d_dir, "stacks"))):
                    os.environ["DEPLOY_DIR"] = d_dir
                    
                    # Call uninstall utility
                    uninstall_script = resolve_path_slash(os.path.join(project_root, "src", "utils", "uninstall.py"))
                    if os.path.exists(uninstall_script):
                        subprocess.run([sys.executable, uninstall_script])
                    else:
                        # Manual inline uninstall
                        console.print("\n--- Uninstalling Stack ---", style="bold red")
                        confirm = safe_confirm("Are you sure you want to completely uninstall all services and docker stacks?", default=False)
                        if confirm:
                            from src.utils.stack_ops import teardown_all_stacks, delete_stack_directories
                            teardown_all_stacks(d_dir, remove_volumes=True, progress_cb=lambda msg: write_log(msg, level="INFO"))
                            delete_stack_directories(d_dir)
                            console.print("Stacks and services successfully removed.", style="green")
                    exit_script = True
                else:
                    console.print("[!] Error: Invalid deployment folder.", style="red")

            elif choice == "5":
                d_dir = get_deployment_dir_interactive(project_root, required=False)
                if d_dir and os.path.exists(resolve_path_slash(os.path.join(d_dir, "stacks"))):
                    os.environ["DEPLOY_DIR"] = d_dir
                    from src.modules.verify_deploy import run_verification
                    run_verification()
                    exit_script = True
                else:
                    console.print("[!] Error: No deployment found at that folder to verify.", style="red")

    except Exception as e:
        import traceback
        from rich.panel import Panel
        
        # Write traceback to setup.log
        error_trace = traceback.format_exc()
        write_log(f"CRITICAL EXCEPTION OCCURRED:\n{error_trace}", level="ERROR")
        
        log_path = get_log_path()
        error_msg = f"[bold red]An unexpected error occurred during execution.[/bold red]\n\n" \
                    f"[bold white]Reason:[/bold white] {str(e)}\n\n" \
                    f"Please review the logs for the full stack trace:\n" \
                    f"[cyan]{log_path}[/cyan]"
                    
        console.print(Panel(error_msg, title="[bold red]Critical Script Error[/bold red]", border_style="red"))
        
        if os.getenv("TEST_MODE") == "true":
            sys.exit(1)
    finally:
        if os.getenv("TEST_MODE") != "true" and os.getenv("DS_HEADLESS") != "true":
            input("\nPress Enter to close this window...")

if __name__ == "__main__":
    main()

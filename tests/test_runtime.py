import os
import sys
import shutil
import time
import pytest
from unittest.mock import MagicMock, patch

# Ensure projects directory is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.paths import get_project_root, get_deploy_dir, resolve_path_slash
from src.utils.yaml_parser import get_yaml_content, get_template_blocks, get_registry_list
from src.utils.state import get_metadata, set_metadata, set_env_var, save_env_vars
from src.modules.preflight import is_admin
from src.modules.directories import setup_directories

# Temporary test directories
TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox")

@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    yield
    # Cleanup
    if os.path.exists(TEST_DEPLOY_DIR):
        shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)

def test_path_resolution():
    assert resolve_path_slash("C:\\test\\path") == "C:/test/path"
    assert resolve_path_slash("D:") == "D:/"

def test_app_loader():
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    assert len(apps_dict) > 0
    assert "sonarr" in apps_dict
    sonarr_app = apps_dict["sonarr"]
    assert sonarr_app.name == "Sonarr"
    assert sonarr_app.port == 8989

def test_metadata_read_write():
    meta = get_metadata()
    assert isinstance(meta, dict)
    
    test_data = {"test_key": "test_value", "selected_services": ["sonarr", "radarr"]}
    set_metadata(test_data)
    
    new_meta = get_metadata()
    assert new_meta["test_key"] == "test_value"
    assert "sonarr" in new_meta["selected_services"]

def test_env_file_generation():
    env_file = os.path.join(TEST_DEPLOY_DIR, ".env")
    set_env_var("TEST_KEY", "TEST_VAL", file_path=env_file)
    assert os.path.exists(env_file)
    
    with open(env_file, "r", encoding="utf-8") as f:
        content = f.read()
    assert "TEST_KEY=TEST_VAL" in content
    
    # Save bulk env vars
    vars_dict = {"VAR1": "VAL1", "VAR2": "VAL2\nmulti"}
    save_env_vars(vars_dict, file_path=env_file)
    
    with open(env_file, "r", encoding="utf-8") as f:
        content = f.read()
    assert "VAR1=VAL1" in content
    assert 'VAR2="VAL2\nmulti"' in content

def test_directory_setup():
    env_file = os.path.join(TEST_DEPLOY_DIR, ".env")
    save_env_vars({
        "DOCKERDIR": TEST_DEPLOY_DIR,
        "DATADRIVE": os.path.join(TEST_DEPLOY_DIR, "media")
    }, file_path=env_file)
    
    set_metadata({"selected_services": ["sonarr", "radarr"]})
    
    setup_directories()
    
    # Check that directories were created
    assert os.path.exists(os.path.join(TEST_DEPLOY_DIR, "appdata/sonarr/config"))
    assert os.path.exists(os.path.join(TEST_DEPLOY_DIR, "appdata/radarr/config"))
    assert os.path.exists(os.path.join(TEST_DEPLOY_DIR, "stacks"))
    assert os.path.exists(os.path.join(TEST_DEPLOY_DIR, "media/downloads"))

def test_timezone_detection():
    from src.modules.env_wizard import detect_timezone, select_timezone_interactive
    
    # 1. Test detect_timezone returns a string (not None or "None")
    tz = detect_timezone()
    assert tz is not None
    assert tz != "None"
    
    # 2. Test select_timezone_interactive behaves correctly in headless mode
    interactive_tz = select_timezone_interactive(tz)
    assert interactive_tz is not None
    assert interactive_tz != "None"
    
    # 3. Test that None/"None" input fallback logic resolves to a valid timezone/UTC
    fallback_tz = select_timezone_interactive("None")
    assert fallback_tz is not None
    assert fallback_tz != "None"

def test_compose_build_integration():
    from src.modules.compose_build import build_compose_stacks
    
    # 1. Setup metadata
    set_metadata({
        "selected_services": ["sonarr", "radarr", "homepage"],
        "tier": "1"
    })
    
    # 2. Setup master .env
    env_file = os.path.join(TEST_DEPLOY_DIR, ".env")
    save_env_vars({
        "PUID": "1000",
        "PGID": "1000",
        "TZ": "UTC",
        "DOCKERDIR": TEST_DEPLOY_DIR,
        "DATADRIVE": os.path.join(TEST_DEPLOY_DIR, "media"),
        "USERDIR": TEST_DEPLOY_DIR,
        "HTTP_USERNAME": "admin",
        "HTTP_PASSWORD": "password"
    }, file_path=env_file)
    
    # 3. Run build
    assert build_compose_stacks() is True
    
    # 4. Verify output
    stack_dir = os.path.join(TEST_DEPLOY_DIR, "stacks", "media-pvr")
    assert os.path.exists(stack_dir)
    assert os.path.exists(os.path.join(stack_dir, "docker-compose.yml"))
    assert os.path.exists(os.path.join(stack_dir, ".env"))
    
    with open(os.path.join(stack_dir, "docker-compose.yml"), "r") as f:
        content = f.read()
    assert "sonarr" in content
    assert "radarr" in content
    
    with open(os.path.join(stack_dir, ".env"), "r") as f:
        env_content = f.read()
    assert "PUID=1000" in env_content
    # HTTP_PASSWORD should be filtered out from PVR stack as it's not used in its compose
    assert "HTTP_PASSWORD" not in env_content

    # 5. Verify Homepage configuration files
    hp_config_dir = os.path.join(TEST_DEPLOY_DIR, "appdata", "homepage", "config")
    assert os.path.exists(os.path.join(hp_config_dir, "bookmarks.yaml"))
    assert os.path.exists(os.path.join(hp_config_dir, "docker.yaml"))
    assert os.path.exists(os.path.join(hp_config_dir, "widgets.yaml"))
    assert os.path.exists(os.path.join(hp_config_dir, "settings.yaml"))
    assert os.path.exists(os.path.join(hp_config_dir, "services.yaml"))

@patch("src.modules.auto_configure.wait_for_service")
@patch("requests.Session.request")
def test_auto_stitch_integration(mock_request, mock_wait):
    from src.modules.auto_configure import auto_stitch_services
    
    mock_wait.return_value = True
    
    # Mock API responses
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"status": "ok"}
    mock_request.return_value = mock_response
    
    # Setup files
    set_metadata({"selected_services": ["sonarr", "prowlarr"]})
    deploy_dir = TEST_DEPLOY_DIR
    
    # Mock sonarr config
    sonarr_cfg_path = os.path.join(deploy_dir, "appdata", "sonarr", "config", "config.xml")
    os.makedirs(os.path.dirname(sonarr_cfg_path), exist_ok=True)
    with open(sonarr_cfg_path, "w") as f:
        f.write("<Config><ApiKey>testkey</ApiKey></Config>")
        
    # Mock prowlarr config
    prowl_cfg_path = os.path.join(deploy_dir, "appdata", "prowlarr", "config", "config.xml")
    os.makedirs(os.path.dirname(prowl_cfg_path), exist_ok=True)
    with open(prowl_cfg_path, "w") as f:
        f.write("<Config><ApiKey>prowlkey</ApiKey></Config>")
        
    env_file = os.path.join(deploy_dir, ".env")
    save_env_vars({"HTTP_PASSWORD": "testpassword"}, file_path=env_file)
    
    # Run stitching
    assert auto_stitch_services() is True
    
    # Verify mock calls (should have attempted to auth sonarr and link prowlarr)
    assert mock_request.called
    
    # Verify metadata update
    meta = get_metadata()
    assert "auto_config_results" in meta
    assert len(meta["auto_config_results"]) > 0

@patch("src.modules.deploy_start.invoke_external_command")
@patch("src.modules.deploy_start.subprocess.run")
@patch("src.modules.deploy_start.test_container_conflict")
def test_deploy_stacks_success(mock_conflict, mock_run, mock_invoke):
    from src.modules.deploy_start import deploy_stacks
    
    # Mock subprocess run to succeed
    mock_run.return_value = MagicMock(returncode=0, stdout="Success")
    mock_invoke.return_value = None
    
    # Setup deployment directory and files
    set_metadata({
        "generated_stacks": [
            {"Name": "core"},
            {"Name": "media-server"}
        ]
    })
    
    stacks_dir = os.path.join(TEST_DEPLOY_DIR, "stacks")
    os.makedirs(os.path.join(stacks_dir, "core"), exist_ok=True)
    os.makedirs(os.path.join(stacks_dir, "media-server"), exist_ok=True)
    
    # Execute deploy
    assert deploy_stacks() is True
    assert mock_run.called

@patch("src.modules.deploy_start.invoke_external_command")
@patch("src.modules.deploy_start.subprocess.run")
@patch("src.modules.deploy_start.test_container_conflict")
def test_deploy_stacks_pull_failure(mock_conflict, mock_run, mock_invoke):
    from src.modules.deploy_start import deploy_stacks
    mock_invoke.return_value = None
    
    # Mock subprocess run to fail on pull
    def run_side_effect(args, **kwargs):
        if "pull" in args:
            raise subprocess.CalledProcessError(1, args)
        return MagicMock(returncode=0, stdout="Success")
        
    mock_run.side_effect = run_side_effect
    
    set_metadata({
        "generated_stacks": [
            {"Name": "core"},
            {"Name": "media-server"}
        ]
    })
    
    stacks_dir = os.path.join(TEST_DEPLOY_DIR, "stacks")
    os.makedirs(os.path.join(stacks_dir, "core"), exist_ok=True)
    os.makedirs(os.path.join(stacks_dir, "media-server"), exist_ok=True)
    
    # Under headless mode, pull failures must raise RuntimeError
    import subprocess
    with pytest.raises(RuntimeError):
        deploy_stacks()

@patch("src.utils.stack_ops.subprocess.run")
@patch("src.utils.uninstall.safe_confirm")
def test_uninstall_workflow(mock_confirm, mock_run):
    from src.utils.uninstall import main as uninstall_main
    
    # Setup environment
    os.environ["DEPLOY_DIR"] = TEST_DEPLOY_DIR
    
    # Write mock files to satisfy the validation checks in uninstall.
    # .metadata.json must be written via set_metadata so it carries the
    # managed_by marker uninstall now requires (see test_uninstall_refuses_unmanaged_directory).
    os.makedirs(os.path.join(TEST_DEPLOY_DIR, "stacks"), exist_ok=True)
    set_metadata({})
    with open(os.path.join(TEST_DEPLOY_DIR, ".env"), "w") as f:
        f.write("HTTP_PASSWORD=test")
        
    # Mock user input: confirmation to proceed and deletion of volumes
    mock_confirm.return_value = True
    mock_run.return_value = MagicMock(returncode=0)
    
    # Run uninstall main
    try:
        uninstall_main()
    except SystemExit as e:
        assert e.code == 0
        
    # Verify cleanup occurred
    assert not os.path.exists(os.path.join(TEST_DEPLOY_DIR, "stacks"))
    assert not os.path.exists(os.path.join(TEST_DEPLOY_DIR, ".metadata.json"))

def test_ast_and_syntax_validation():
    """
    Ensure all Python source files in the project are syntactically valid by parsing them with built-in ast.
    """
    import ast
    project_root = TEST_PROJECT_ROOT
    python_files = []
    
    # Traverse directories to find python files
    for root, _, files in os.walk(project_root):
        if ".venv" in root or ".pytest_cache" in root or "build" in root or "dist" in root:
            continue
        for file in files:
            if file.endswith(".py"):
                python_files.append(os.path.join(root, file))
                
    assert len(python_files) > 0, "No Python source files found to validate."
    
    for py_file in python_files:
        try:
            with open(py_file, "r", encoding="utf-8") as f:
                source = f.read()
            ast.parse(source, filename=py_file)
        except SyntaxError as e:
            pytest.fail(f"Syntax error in {py_file}: {e}")

def test_app_registry_and_schema():
    """
    Ensure the dynamically loaded apps meet basic structure and schema rules.
    """
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    assert len(apps_dict) > 0, "No apps loaded"
    
    # Verify some key apps are present
    expected_apps = ["sonarr", "radarr", "prowlarr", "bazarr", "stirling-pdf", "uptime-kuma"]
    for ea in expected_apps:
        assert ea in apps_dict, f"Expected app '{ea}' missing from loaded apps"
        app = apps_dict[ea]
        assert app.key == ea
        assert app.name is not None
        assert app.category is not None
        assert app.stack_group is not None
        assert app.port is not None
        assert app.get_compose_template() != "", f"Empty compose template for '{ea}'"

def test_exclusivity_warnings():
    from src.utils.dependency_resolver import check_exclusivity_conflicts
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    
    # Test reverse proxies conflict
    conflict_apps = [apps_dict["caddy"], apps_dict["npm plus (+goaccess)"]]
    conflicts = check_exclusivity_conflicts(conflict_apps)
    assert "reverse_proxy" in conflicts
    assert "Caddy" in conflicts["reverse_proxy"]
    assert "Nginx Proxy Manager Plus" in conflicts["reverse_proxy"]

def test_database_auto_selection():
    from src.utils.dependency_resolver import resolve_database_dependencies
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    
    # Authentik requires postgres
    updated_keys, db_notifs = resolve_database_dependencies(["authentik"], apps_dict)
    assert "postgresql (+cloudbeaver)" in updated_keys
    assert len(db_notifs) == 1

def test_port_conflict_resolution(tmp_path, monkeypatch):
    from src.utils.port_resolver import resolve_port_conflicts
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    
    env_file = tmp_path / ".env"
    env_file.write_text("DASHY_PORT=8095\n")

    # Select two apps that share port (e.g. Dashy and fileflows)
    dashy_app = apps_dict["dashy"]
    fileflows_app = apps_dict["fileflows"]

    # Manually align them to same port to force resolving
    dashy_app.port = 5001
    fileflows_app.port = 5001

    # Mock socket check to always report port 5001 in use so resolver kicks in
    import src.utils.port_resolver
    monkeypatch.setattr(src.utils.port_resolver, "is_port_in_use", lambda p: p == 5001)

    notifs = resolve_port_conflicts([dashy_app, fileflows_app], str(env_file))
    assert len(notifs) > 0
    
    # Check that file was updated and ports changed
    content = env_file.read_text()
    assert "FILEFLOWS_PORT=" in content

def test_strict_path_normalization_invariant():
    """
    Verify path normalization ensures forward slashes exclusively on Windows or other OS.
    """
    # Windows paths with backslashes
    assert resolve_path_slash("C:\\test\\path") == "C:/test/path"
    assert resolve_path_slash("appdata\\sonarr\\config") == "appdata/sonarr/config"
    assert resolve_path_slash("\\\\network-share\\share") == "//network-share/share"
    # Empty and invalid cases
    assert resolve_path_slash("") == ""
    assert resolve_path_slash(None) is None
    
    # Windows drives
    assert resolve_path_slash("D:") == "D:/"
    assert resolve_path_slash("z:") == "z:/"

def test_exe_updater_integrity(tmp_path, monkeypatch):
    """
    Automated integration tests for binary self-updater:
    - Verifies successful swap with valid MZ binary and size matching Content-Length.
    - Verifies error and cleanup on corrupted binary download (missing MZ header).
    - Verifies error and cleanup on truncated download (mismatched Content-Length).
    - Verifies error propagation on permission error / file lock.
    - Verifies disk space ENOSPC limits and lock resolution on stale backups.
    """
    from src.utils.updater import perform_binary_swap
    import urllib.error
    import json
    import io
    import errno
    import subprocess

    target_exe = tmp_path / "dockersetup.exe"
    target_exe.write_text("ORIGINAL_BINARY_CONTENT")

    # Mock dependencies
    monkeypatch.setattr(sys, "platform", "win32")

    class MockResponse:
        def __init__(self, data, headers_dict):
            self.data = data
            self.headers_dict = headers_dict
            self.read_count = 0
            
        def info(self):
            mock_headers = MagicMock()
            mock_headers.get.side_effect = lambda k: self.headers_dict.get(k)
            return mock_headers
            
        def read(self, amt=None):
            if self.read_count == 0:
                self.read_count += 1
                return self.data
            return b""
            
        def __enter__(self):
            return self
            
        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

    # Disable OS exec calls to avoid killing the test runner
    monkeypatch.setattr(os, "execve", lambda *args: None)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: MagicMock(returncode=0))
    monkeypatch.setattr(sys, "exit", lambda code: None)
    # Checksum verification is fail-closed; these cases exercise the size/MZ/rename checks
    monkeypatch.setattr("src.utils.updater._verify_download_checksum", lambda *a, **k: True)

    # 1. Success case: Valid MZ header, matching Content-Length
    success_resp = MockResponse(b"MZ_STAGING", {"Content-Length": "10"})
    mock_urlopen = MagicMock(return_value=success_resp)
    monkeypatch.setattr("urllib.request.urlopen", mock_urlopen)

    success = perform_binary_swap("https://mockurl/dockersetup.exe", str(target_exe))
    assert success is True

    # 2. Corrupt case: Missing PE Header (MZ)
    target_exe.write_text("ORIGINAL_BINARY_CONTENT")
    corrupt_resp = MockResponse(b"INVALID_HEADER", {"Content-Length": "14"})
    mock_urlopen.return_value = corrupt_resp

    success = perform_binary_swap("https://mockurl/dockersetup.exe", str(target_exe))
    assert success is False
    assert not os.path.exists(str(target_exe) + ".new")

    # 3. Truncated case: Size mismatch (Content-Length mismatch)
    target_exe.write_text("ORIGINAL_BINARY_CONTENT")
    truncated_resp = MockResponse(b"MZ_SHORT_BINARY", {"Content-Length": "200"})
    mock_urlopen.return_value = truncated_resp

    success = perform_binary_swap("https://mockurl/dockersetup.exe", str(target_exe))
    assert success is False

    # 4. Lock case: PermissionError during rename
    target_exe.write_text("ORIGINAL_BINARY_CONTENT")
    lock_resp = MockResponse(b"MZ_OK_DATA", {"Content-Length": "10"})
    mock_urlopen.return_value = lock_resp

    def mock_rename_fail(src, dst):
        raise PermissionError("Access Denied - File Locked")
    monkeypatch.setattr("os.rename", mock_rename_fail)

    success = perform_binary_swap("https://mockurl/dockersetup.exe", str(target_exe))
    assert success is False

    # 5. Disk Full: ENOSPC error
    target_exe.write_text("ORIGINAL_BINARY_CONTENT")
    def mock_rename_enospc(src, dst):
        e = OSError()
        e.errno = errno.ENOSPC
        raise e
    monkeypatch.setattr("os.rename", mock_rename_enospc)

    success = perform_binary_swap("https://mockurl/dockersetup.exe", str(target_exe))
    assert success is False





def test_updater_fails_closed_without_valid_checksum(tmp_path, monkeypatch):
    """Missing/unreadable/mismatched .sha256 aborts the update and removes the download."""
    from src.utils import updater

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "rename", lambda *a: pytest.fail("must not swap"))
    target = tmp_path / "dockersetup.exe"
    target.write_text("ORIGINAL")

    class Resp:
        def __init__(self):
            self.sent = False
        def info(self):
            m = MagicMock()
            m.get.side_effect = lambda k: "10" if k == "Content-Length" else None
            return m
        def read(self, amt=None):
            if not self.sent:
                self.sent = True
                return b"MZ_STAGING"
            return b""
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Resp())

    # No .sha256 asset at all
    assert updater.perform_binary_swap("https://m/x.exe", str(target), None) is False
    assert not os.path.exists(str(target) + ".new")
    # Asset unreadable
    monkeypatch.setattr(updater, "fetch_expected_sha256", lambda url: None)
    assert updater.perform_binary_swap("https://m/x.exe", str(target), "https://m/x.exe.sha256") is False
    assert not os.path.exists(str(target) + ".new")
    # Mismatch
    monkeypatch.setattr(updater, "fetch_expected_sha256", lambda url: "0" * 64)
    assert updater.perform_binary_swap("https://m/x.exe", str(target), "https://m/x.exe.sha256") is False
    assert not os.path.exists(str(target) + ".new")
    assert target.read_text() == "ORIGINAL"


def test_updater_checksum_helper_accepts_match(tmp_path, monkeypatch):
    import hashlib
    from src.utils import updater
    f = tmp_path / "bin"
    f.write_bytes(b"MZdata")
    monkeypatch.setattr(updater, "fetch_expected_sha256", lambda url: hashlib.sha256(b"MZdata").hexdigest())
    assert updater._verify_download_checksum(str(f), "https://m/bin.sha256") is True
    assert f.exists()


def test_docker_install_script_uses_private_tempdir(monkeypatch):
    from src.modules import preflight

    import tempfile
    seen = {}
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(preflight, "_is_headless", lambda: True)
    monkeypatch.setattr(preflight, "_should_auto_install", lambda: True)
    monkeypatch.setattr(preflight, "_detect_linux_distro", lambda: "")
    monkeypatch.setattr(preflight.shutil, "which", lambda n: "/usr/bin/curl" if n == "curl" else None)

    def fake_run(cmd, **kw):
        if cmd[0] == "curl":
            seen["script"] = cmd[cmd.index("-o") + 1]
            seen["mode"] = os.stat(os.path.dirname(seen["script"])).st_mode & 0o777 if sys.platform != "win32" else 0o700
            open(seen["script"], "w").close()
        return MagicMock(returncode=1)
    monkeypatch.setattr(preflight.subprocess, "run", fake_run)

    assert preflight._offer_docker_install_linux() is False
    assert os.path.dirname(seen["script"]) != tempfile.gettempdir()
    assert seen["mode"] == 0o700
    assert not os.path.exists(os.path.dirname(seen["script"]))


# --- Targeted regression tests for security/reliability fixes ---

@patch("src.utils.logger.subprocess.Popen")
def test_invoke_external_command_never_uses_shell(mock_popen):
    """
    invoke_external_command must always launch via an argument list with
    shell=False, even for string-form commands, so no interpolated value
    (stack name, container name) can be reinterpreted by cmd.exe/sh.
    """
    from src.utils.logger import invoke_external_command

    mock_process = MagicMock()
    mock_process.stdout.readline.side_effect = ["", ""]
    mock_process.poll.return_value = 0
    mock_process.wait.return_value = 0
    mock_popen.return_value = mock_process

    invoke_external_command("docker compose -p my-stack up -d --remove-orphans", description="test")

    assert mock_popen.called
    _, kwargs = mock_popen.call_args
    args = mock_popen.call_args[0][0]
    assert kwargs["shell"] is False
    assert isinstance(args, list)
    assert args == ["docker", "compose", "-p", "my-stack", "up", "-d", "--remove-orphans"]


@patch("src.utils.logger.subprocess.Popen")
def test_invoke_external_command_rejects_shell_metacharacters_safely(mock_popen):
    """
    A maliciously-crafted stack/container name embedded in a command string
    must not be able to chain a second shell command, since there is no shell
    involved at all - shlex.split treats it as a single literal argument.
    """
    from src.utils.logger import invoke_external_command

    mock_process = MagicMock()
    mock_process.stdout.readline.side_effect = [""]
    mock_process.poll.return_value = 0
    mock_process.wait.return_value = 0
    mock_popen.return_value = mock_process

    malicious_name = "evil; rm -rf /"
    invoke_external_command(f'docker compose -p "{malicious_name}" ps', description="test")

    args = mock_popen.call_args[0][0]
    assert "rm" not in args  # the whole quoted string is one argument, not split into a second command
    assert any("evil; rm -rf /" in a for a in args)


def test_deployment_dir_rejects_project_root_and_system_paths(monkeypatch, tmp_path):
    """
    Enforces the Stateless Builder rule: the repo directory itself, and
    well-known OS/system directories, must never be accepted as a deployment
    target even on a simple typo/fat-finger path entry. Repo-containment is
    only enforced outside TEST_MODE, since this suite's own convention
    (TEST_DEPLOY_DIR) deliberately deploys into <repo>/testing_sandbox.
    """
    from dockersetup import is_unsafe_deployment_dir

    project_root = TEST_PROJECT_ROOT
    monkeypatch.setenv("TEST_MODE", "false")
    assert is_unsafe_deployment_dir(project_root, project_root) is True
    assert is_unsafe_deployment_dir(os.path.join(project_root, "src"), project_root) is True

    if os.name == "nt":
        assert is_unsafe_deployment_dir("C:\\", project_root) is True
        assert is_unsafe_deployment_dir("C:\\Windows\\System32", project_root) is True
    else:
        assert is_unsafe_deployment_dir("/", project_root) is True
        assert is_unsafe_deployment_dir("/etc", project_root) is True

    # A legitimate deployment folder outside the repo must still be accepted
    assert is_unsafe_deployment_dir(str(tmp_path), project_root) is False


@patch("src.utils.stack_ops.subprocess.run")
@patch("src.utils.uninstall.safe_confirm")
def test_uninstall_refuses_unmanaged_directory(mock_confirm, mock_run):
    """
    A directory that merely contains a stray .env/.metadata.json (but was never
    written by state.set_metadata) must be refused by uninstall, even though
    the old presence-only check would have accepted it.
    """
    from src.utils.uninstall import main as uninstall_main

    os.environ["DEPLOY_DIR"] = TEST_DEPLOY_DIR
    os.makedirs(os.path.join(TEST_DEPLOY_DIR, "stacks"), exist_ok=True)

    # Unmanaged metadata: no "managed_by" marker, e.g. an unrelated/spoofed file
    with open(os.path.join(TEST_DEPLOY_DIR, ".metadata.json"), "w") as f:
        f.write("{}")

    mock_confirm.return_value = True
    mock_run.return_value = MagicMock(returncode=0)

    with pytest.raises(SystemExit) as exc_info:
        uninstall_main()
    assert exc_info.value.code == 1

    # Stack directory must be left untouched since validation failed
    assert os.path.exists(os.path.join(TEST_DEPLOY_DIR, "stacks"))


@patch("src.utils.stack_ops.subprocess.run")
@patch("src.utils.uninstall.safe_confirm")
def test_uninstall_accepts_managed_directory(mock_confirm, mock_run):
    """
    A directory whose .metadata.json was written via state.set_metadata (and
    therefore carries the managed_by marker) must still be uninstallable -
    this guards against the fix being overly strict.
    """
    from src.utils.uninstall import main as uninstall_main

    os.environ["DEPLOY_DIR"] = TEST_DEPLOY_DIR
    os.makedirs(os.path.join(TEST_DEPLOY_DIR, "stacks"), exist_ok=True)

    set_metadata({"generated_stacks": []})

    mock_confirm.return_value = True
    mock_run.return_value = MagicMock(returncode=0)

    try:
        uninstall_main()
    except SystemExit as e:
        assert e.code == 0

    assert not os.path.exists(os.path.join(TEST_DEPLOY_DIR, "stacks"))


def test_env_file_permissions_restricted_on_posix(tmp_path, monkeypatch):
    """
    .env stores plaintext secrets/tokens - on POSIX it must be written
    owner-read/write only (0600). No-op on Windows, where chmod is meaningless.
    """
    import stat
    env_path = tmp_path / ".env"
    set_env_var("SOME_TOKEN", "supersecret", file_path=str(env_path))

    if os.name != "nt":
        mode = stat.S_IMODE(os.stat(env_path).st_mode)
        assert mode == 0o600


def test_pull_timeout_does_not_block_indefinitely(monkeypatch):
    """
    Regression test for the fake 600s timeout: a future that never completes
    must be reported as a failed/timed-out pull within the configured budget,
    not block deploy_stacks forever via an unbounded t.result() call.
    """
    from concurrent.futures import ThreadPoolExecutor
    from src.modules.deploy_start import wait_for_pull_tasks
    import threading

    never_finish = threading.Event()

    def hang_forever():
        never_finish.wait(timeout=30)  # bounded so the test itself can't hang
        return {"name": "stuck-stack", "success": True, "error": None}

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(hang_forever)
        start = time.time()
        results = wait_for_pull_tasks([("stuck-stack", future)], overall_timeout=1)
        elapsed = time.time() - start

    never_finish.set()  # release the background thread so it doesn't leak past the test

    assert elapsed < 5  # bounded by overall_timeout, not the 30s hang
    assert results[0]["success"] is False
    assert results[0]["name"] == "stuck-stack"


# --- Prompt-then-install remediation tests (preflight.py) ---

def test_docker_missing_headless_raises():
    """
    In headless mode, missing Docker must never prompt - it should log and
    raise the existing FileNotFoundError immediately.
    """
    from src.modules import preflight

    with patch.dict(os.environ, {"TEST_MODE": "false"}), \
         patch("src.modules.preflight.shutil.which", return_value=None), \
         patch("src.modules.preflight._ensure_wsl2_ready", return_value=None), \
         patch("src.modules.preflight.is_admin", return_value=True), \
         patch("src.modules.preflight.platform.system", return_value="Windows"):
        with pytest.raises(FileNotFoundError):
            preflight.run_system_preflight()


@patch("src.modules.preflight.safe_confirm", return_value=False)
def test_docker_missing_user_declines_raises(mock_confirm):
    """
    Outside headless mode, if the user declines the auto-install offer,
    the original FileNotFoundError must still be raised.
    """
    from src.modules import preflight

    def which_side_effect(name):
        return "C:\\winget.exe" if name == "winget" else None

    with patch.dict(os.environ, {"TEST_MODE": "false", "DS_HEADLESS": "false"}), \
         patch("src.modules.preflight.shutil.which", side_effect=which_side_effect), \
         patch("src.modules.preflight._ensure_wsl2_ready", return_value=None), \
         patch("src.modules.preflight.is_admin", return_value=True), \
         patch("src.modules.preflight.platform.system", return_value="Windows"):
        with pytest.raises(FileNotFoundError):
            preflight.run_system_preflight()
    mock_confirm.assert_called()


def test_offer_docker_install_windows_headless_noop():
    """_offer_docker_install_windows must not prompt when headless."""
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "true"}):
        assert preflight._offer_docker_install_windows() is False


@patch("src.modules.preflight.safe_confirm", return_value=True)
def test_offer_docker_install_windows_invokes_winget(mock_confirm):
    """
    Docker Desktop install must mirror the Git winget invocation pattern:
    winget install -e --id Docker.DockerDesktop --accept-source-agreements
    --accept-package-agreements.
    """
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "false"}), \
         patch("src.modules.preflight.shutil.which", return_value="C:\\winget.exe"), \
         patch("src.modules.preflight.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        result = preflight._offer_docker_install_windows()

    assert result is True
    args = mock_run.call_args[0][0]
    assert args[0] == "winget"
    assert "Docker.DockerDesktop" in args
    assert "--accept-source-agreements" in args
    assert "--accept-package-agreements" in args


def test_offer_docker_install_windows_no_winget_warns():
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "false"}), \
         patch("src.modules.preflight.shutil.which", return_value=None):
        assert preflight._offer_docker_install_windows() is False


def test_wsl_status_parsing_utf16():
    """wsl --status output is UTF-16 on many systems; must decode robustly."""
    from src.modules import preflight

    raw = "Default Distribution: Ubuntu\nDefault Version: 2\n".encode("utf-16")
    parsed = preflight._parse_wsl_status(raw)
    assert "Default Version: 2" in parsed


def test_wsl_status_parsing_utf8_fallback():
    from src.modules import preflight

    raw = "Default Version: 2\n".encode("utf-8")
    parsed = preflight._parse_wsl_status(raw)
    assert "Default Version: 2" in parsed


def test_check_wsl2_status_missing_binary():
    from src.modules import preflight

    with patch("src.modules.preflight.shutil.which", return_value=None):
        assert preflight._check_wsl2_status() is False


def test_ensure_wsl2_ready_headless_raises_when_missing():
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "true"}), \
         patch("src.modules.preflight.platform.system", return_value="Windows"), \
         patch("src.modules.preflight._check_wsl2_status", return_value=False):
        with pytest.raises(RuntimeError):
            preflight._ensure_wsl2_ready()


def test_ensure_wsl2_ready_noop_on_non_windows():
    from src.modules import preflight

    with patch("src.modules.preflight.platform.system", return_value="Linux"):
        preflight._ensure_wsl2_ready()  # must not raise or prompt


@patch("src.modules.preflight.safe_confirm", return_value=True)
def test_ensure_wsl2_ready_install_requires_reboot(mock_confirm):
    """
    A successful `wsl --install --no-distribution` still requires a reboot;
    the function must raise to halt setup rather than silently continuing.
    """
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "false"}), \
         patch("src.modules.preflight.platform.system", return_value="Windows"), \
         patch("src.modules.preflight._check_wsl2_status", return_value=False), \
         patch("src.modules.preflight.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        with pytest.raises(RuntimeError):
            preflight._ensure_wsl2_ready()
    args = mock_run.call_args[0][0]
    assert args == ["wsl", "--install", "--no-distribution"]


def test_offer_compose_plugin_install_linux_headless_noop():
    from src.modules import preflight

    with patch.dict(os.environ, {"DS_HEADLESS": "true"}):
        assert preflight._offer_compose_plugin_install_linux() is False


def test_detect_linux_distro(tmp_path, monkeypatch):
    from src.modules import preflight

    fake_os_release = tmp_path / "os-release"
    fake_os_release.write_text('ID=ubuntu\nNAME="Ubuntu"\n')

    real_open = open

    def fake_open(path, *args, **kwargs):
        if path == "/etc/os-release":
            return real_open(str(fake_os_release), *args, **kwargs)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fake_open)
    assert preflight._detect_linux_distro() == "ubuntu"


# --- stitch_helpers ---

def test_stitch_helpers_resolve_port_env_override(monkeypatch):
    from src.apps.stitch_helpers import resolve_port

    monkeypatch.delenv("SONARR_PORT", raising=False)
    assert resolve_port("sonarr", 8989) == 8989

    monkeypatch.setenv("SONARR_PORT", "9999")
    assert resolve_port("sonarr", 8989) == 9999

    # Non-numeric override falls back to the default.
    monkeypatch.setenv("SONARR_PORT", "not-a-port")
    assert resolve_port("sonarr", 8989) == 8989


def test_stitch_helpers_get_existing_names():
    from src.apps.stitch_helpers import get_existing_names

    def fake_invoker(url, method="GET", **kwargs):
        return [{"name": "Sonarr"}, {"name": "RADARR"}, {"not_a_name": True}]

    names = get_existing_names("http://x/api?apikey=abc", fake_invoker)
    assert {"sonarr", "radarr"}.issubset(names)


def test_stitch_helpers_get_existing_names_swallows_errors():
    from src.apps.stitch_helpers import get_existing_names

    def failing_invoker(url, method="GET", **kwargs):
        raise RuntimeError("boom")

    assert get_existing_names("http://x/api?apikey=abc", failing_invoker) == set()


def test_stitch_helpers_record_and_pop_failures():
    from src.apps import stitch_helpers

    stitch_helpers.pop_failures()  # clear any prior state
    stitch_helpers.record_failure("thing-a: broke")
    stitch_helpers.record_failure("thing-b: also broke")

    failures = stitch_helpers.pop_failures()
    assert failures == ["thing-a: broke", "thing-b: also broke"]
    # Popping again returns nothing further.
    assert stitch_helpers.pop_failures() == []


def test_stitch_helpers_seed_opt_in_headless_always_true(monkeypatch):
    from src.apps import stitch_helpers

    stitch_helpers._seed_opt_in_cache = None
    monkeypatch.delenv("DS_SEED_OPT_IN", raising=False)
    monkeypatch.setenv("DS_HEADLESS", "true")
    assert stitch_helpers.get_seed_opt_in() is True
    stitch_helpers._seed_opt_in_cache = None


def test_stitch_helpers_link_download_client_idempotent_and_tests_link():
    from src.apps import stitch_helpers

    stitch_helpers.pop_failures()
    calls = []

    def fake_invoker(url, method="GET", json_payload=None, **kwargs):
        calls.append((url, method))
        if method == "GET":
            return []  # nothing linked yet
        return {"status": "ok"}

    results = []
    stitch_helpers.link_download_client_to_pvrs(
        client_name="SABnzbd",
        client_host="sabnzbd",
        client_port=8080,
        extra_fields=[{"name": "apiKey", "value": "abc"}],
        implementation="Sabnzbd",
        config_contract="SabnzbdSettings",
        keys={"sonarr": "sonarr-key"},
        rest_invoker=fake_invoker,
        results=results,
        pvr_apps=["sonarr"],
    )

    assert results == ["Connected SABnzbd to sonarr"]
    methods_called = [m for _, m in calls]
    assert "POST" in methods_called
    # The /downloadclient/test endpoint should have been hit after linking.
    assert any("/downloadclient/test" in url for url, m in calls if m == "POST")
    assert stitch_helpers.pop_failures() == []


def test_stitch_helpers_link_download_client_skips_existing():
    from src.apps import stitch_helpers

    def fake_invoker(url, method="GET", json_payload=None, **kwargs):
        if method == "GET":
            return [{"name": "SABnzbd"}]
        raise AssertionError("POST should not be called when already linked")

    results = []
    stitch_helpers.link_download_client_to_pvrs(
        client_name="SABnzbd",
        client_host="sabnzbd",
        client_port=8080,
        extra_fields=[],
        implementation="Sabnzbd",
        config_contract="SabnzbdSettings",
        keys={"sonarr": "sonarr-key"},
        rest_invoker=fake_invoker,
        results=results,
        pvr_apps=["sonarr"],
    )
    assert results == []


def test_stitch_helpers_link_download_client_records_failure_on_test_error():
    from src.apps import stitch_helpers

    stitch_helpers.pop_failures()

    def fake_invoker(url, method="GET", json_payload=None, **kwargs):
        if method == "GET":
            return []
        if "/downloadclient/test" in url:
            raise RuntimeError("connection refused")
        return {"status": "ok"}

    results = []
    stitch_helpers.link_download_client_to_pvrs(
        client_name="SABnzbd",
        client_host="sabnzbd",
        client_port=8080,
        extra_fields=[],
        implementation="Sabnzbd",
        config_contract="SabnzbdSettings",
        keys={"sonarr": "sonarr-key"},
        rest_invoker=fake_invoker,
        results=results,
        pvr_apps=["sonarr"],
    )
    assert results == ["Connected SABnzbd to sonarr"]
    failures = stitch_helpers.pop_failures()
    assert len(failures) == 1
    assert "post-link connectivity test failed" in failures[0]


def test_app_registry_unique_keys():
    """Every loaded plugin must have a unique key."""
    from src.apps.loader import load_apps
    apps_dict = load_apps()

    keys = [app.key for app in apps_dict.values()]
    assert len(keys) == len(set(keys)), "Duplicate plugin keys detected"


def test_new_plugins_have_unique_default_ports():
    """
    Newly added plugins must not collide with any other plugin's default
    port. (A handful of pre-existing plugins intentionally share defaults
    and rely on the runtime port_resolver to reassign one of them - those
    are out of scope here; this only guards the ports assigned to the
    catalog additions below.)
    """
    from src.apps.loader import load_apps
    apps_dict = load_apps()

    new_keys = [
        "unpackerr", "cleanuparr", "autobrr", "cross-seed", "notifiarr",
        "wizarr", "glance", "homarr", "pocket-id", "jellystat", "karakeep",
    ]
    for key in new_keys:
        assert key in apps_dict, f"Expected new plugin '{key}' to be registered"

    all_ports = {}
    for key, app in apps_dict.items():
        if app.port:
            all_ports.setdefault(app.port, []).append(key)

    for key in new_keys:
        port = apps_dict[key].port
        if not port:
            continue
        owners = all_ports.get(port, [])
        assert owners == [key], f"Port {port} for '{key}' collides with {owners}"


def test_get_api_key_retries_then_finds_config(monkeypatch, tmp_path):
    from src.modules import auto_configure

    monkeypatch.setenv("TEST_MODE", "true")  # avoids real sleeps between attempts
    deploy_dir = str(tmp_path)
    config_dir = os.path.join(deploy_dir, "appdata", "sonarr", "config")

    attempts = {"n": 0}
    real_once = auto_configure._get_api_key_once

    def fake_once(app, dd):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return None
        os.makedirs(config_dir, exist_ok=True)
        with open(os.path.join(config_dir, "config.xml"), "w", encoding="utf-8") as f:
            f.write("<Config><ApiKey>deadbeef</ApiKey></Config>")
        return real_once(app, dd)

    monkeypatch.setattr(auto_configure, "_get_api_key_once", fake_once)
    key = auto_configure.get_api_key("sonarr", deploy_dir, max_attempts=5, retry_delay=0)
    assert key == "deadbeef"
    assert attempts["n"] == 3

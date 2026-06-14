import os
import sys
import shutil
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

@patch("src.utils.uninstall.subprocess.run")
@patch("src.utils.uninstall.safe_confirm")
def test_uninstall_workflow(mock_confirm, mock_run):
    from src.utils.uninstall import main as uninstall_main
    
    # Setup environment
    os.environ["DEPLOY_DIR"] = TEST_DEPLOY_DIR
    
    # Write mock files to satisfy the validation checks in uninstall
    os.makedirs(os.path.join(TEST_DEPLOY_DIR, "stacks"), exist_ok=True)
    with open(os.path.join(TEST_DEPLOY_DIR, ".metadata.json"), "w") as f:
        f.write("{}")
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
    assert "postgresql_cloudbeaver" in updated_keys
    assert len(db_notifs) == 1

def test_port_conflict_resolution(tmp_path, monkeypatch):
    from src.utils.port_resolver import resolve_port_conflicts
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    
    env_file = tmp_path / ".env"
    env_file.write_text("FLAME_PORT=5005\n")
    
    # Select two apps that share port (e.g. Flame and fileflows)
    flame_app = apps_dict["flame"]
    fileflows_app = apps_dict["fileflows"]
    
    # Manually align them to same port to force resolving
    flame_app.port = 5001
    fileflows_app.port = 5001
    
    # Mock socket check to always report port 5001 in use so resolver kicks in
    import src.utils.port_resolver
    monkeypatch.setattr(src.utils.port_resolver, "is_port_in_use", lambda p: p == 5001)
    
    notifs = resolve_port_conflicts([flame_app, fileflows_app], str(env_file))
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




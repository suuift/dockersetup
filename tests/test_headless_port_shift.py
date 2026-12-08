"""A2 (fix/rerun-safety): headless port conflicts shift to a free port instead of being ignored.

Sockets, docker and the app registry are faked; nothing binds a real port.
"""
import os
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_rerun_safety")
ENV_FILE = os.path.join(TEST_DEPLOY_DIR, ".env")

SECRET_KEYS = [
    "MYSQL_ROOT_PASSWORD", "MYSQL_PASSWORD", "DB_PASS", "MONGO_PASS",
    "KOPIA_PASSWORD", "CROWDSEC_API_KEY", "HTTP_PASSWORD",
]


@pytest.fixture(autouse=True)
def setup_env(monkeypatch):
    saved = dict(os.environ)
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    from src.utils.state import clear_metadata_cache
    clear_metadata_cache()
    yield
    clear_metadata_cache()
    shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)
    # apply_answer_file() writes os.environ directly; restore it.
    for k in list(os.environ):
        if k not in saved:
            del os.environ[k]
    os.environ.update(saved)


def _seed_services(services, resolved_ports=None):
    from src.utils.state import get_metadata, set_metadata
    metadata = get_metadata()
    metadata["selected_services"] = services
    metadata["resolved_ports"] = resolved_ports or {}
    set_metadata(metadata)


def _read_env():
    with open(ENV_FILE, "r", encoding="utf-8") as f:
        return dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)


def _write_env(**kv):
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        for k, v in kv.items():
            f.write(f"{k}={v}\n")


def _run_wizard(overwrite=True):
    from src.modules import env_wizard
    with patch("src.modules.env_wizard.questionary") as mock_q, \
         patch("src.modules.env_wizard.safe_confirm", return_value=overwrite):
        mock_q.text.return_value.ask.return_value = ""
        mock_q.password.return_value.ask.return_value = ""
        mock_q.select.return_value.ask.return_value = ""
        assert env_wizard.configure_environment() is True


# ---------------------------------------------------------------------------
# A2: headless port conflicts shift to a free port
# ---------------------------------------------------------------------------

def _app(key, port):
    return SimpleNamespace(
        key=key, name=key, port=port,
        get_compose_template=lambda: f"services:\n  {key}:\n    container_name: {key}\n",
    )


def _preflight_harness(monkeypatch, tmp_path, apps, selected, busy):
    from src.modules import deploy_preflight

    class H:
        saved = None
        prompts = []
        metadata = {"selected_services": list(selected)}

    class FakeSocket:
        def __init__(self, *a, **k):
            pass

        def settimeout(self, t):
            pass

        def connect(self, addr):
            if addr[1] in busy:
                return
            raise OSError("refused")

        def setsockopt(self, *a):
            pass

        def bind(self, addr):
            if addr[1] in busy:
                raise OSError("address in use")

        def close(self):
            pass

    def fake_run(cmd, *a, **k):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.delenv("TEST_MODE", raising=False)
    monkeypatch.delenv("DS_GUI_MODE", raising=False)
    for app in apps:
        monkeypatch.delenv(f"{app.key.upper()}_PORT", raising=False)
    monkeypatch.setattr(deploy_preflight, "get_deploy_dir", lambda: str(tmp_path))
    monkeypatch.setattr(deploy_preflight, "get_metadata", lambda: H.metadata)
    monkeypatch.setattr("src.utils.state.set_metadata", lambda md: setattr(H, "saved", md))
    monkeypatch.setattr("src.apps.loader.get_apps_list", lambda: apps)
    monkeypatch.setattr(deploy_preflight.socket, "socket", FakeSocket)
    monkeypatch.setattr(deploy_preflight.subprocess, "run", fake_run)
    monkeypatch.setattr(deploy_preflight, "get_port_owner", lambda p: "other.exe (PID: 1)")
    monkeypatch.setattr(deploy_preflight, "safe_confirm",
                        lambda msg, default=True: H.prompts.append(msg) or True)
    return H


def test_headless_port_conflict_shifts_to_free_port(monkeypatch, tmp_path):
    """Reproducer: headless logged 'bypass' and left the conflicting port in
    place, so compose failed at start."""
    from src.modules import deploy_preflight
    apps = [_app("sonarr", 8989)]
    h = _preflight_harness(monkeypatch, tmp_path, apps, ["sonarr"], busy={8989})
    monkeypatch.setenv("DS_HEADLESS", "true")

    assert deploy_preflight.run_deploy_preflight() is True

    assert h.saved["resolved_ports"]["sonarr"] == 8990
    assert h.prompts == []


def test_headless_port_shift_skips_other_selected_apps_and_is_unique(monkeypatch, tmp_path):
    from src.modules import deploy_preflight
    apps = [_app("alpha", 7000), _app("beta", 7000), _app("gamma", 7001)]
    h = _preflight_harness(monkeypatch, tmp_path, apps, ["alpha", "beta", "gamma"], busy={7000})
    monkeypatch.setenv("DS_HEADLESS", "true")

    assert deploy_preflight.run_deploy_preflight() is True

    ports = h.saved["resolved_ports"]
    assert ports["alpha"] != ports["beta"]
    assert 7001 not in ports.values()
    assert 7000 not in ports.values()


def test_headless_port_shift_fails_when_no_free_port(monkeypatch, tmp_path):
    from src.modules import deploy_preflight
    apps = [_app("sonarr", 8989)]
    busy = set(range(8989, 8989 + deploy_preflight.MAX_ALT_PORT_TRIES + 2))
    _preflight_harness(monkeypatch, tmp_path, apps, ["sonarr"], busy=busy)
    monkeypatch.setenv("DS_HEADLESS", "true")

    assert deploy_preflight.run_deploy_preflight() is False


def test_headless_shifted_port_reaches_env_file():
    """resolved_ports in metadata is what env_wizard writes as <SVC>_PORT."""
    _seed_services(["sonarr"], resolved_ports={"sonarr": 8990})
    _run_wizard()
    assert _read_env()["SONARR_PORT"] == "8990"


# ---------------------------------------------------------------------------
# QC follow-up: a listener on a non-loopback local address counts as busy
# ---------------------------------------------------------------------------

def _non_loopback_ip():
    import socket
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        return None
    return None if ip.startswith("127.") else ip


def test_port_in_use_sees_listener_on_non_loopback_address():
    import socket
    from src.modules import deploy_preflight
    ip = _non_loopback_ip()
    if ip is None:
        pytest.skip("no non-loopback local IPv4 address on this host")
    lst = socket.socket()
    try:
        try:
            lst.bind((ip, 0))
        except OSError as e:
            pytest.skip(f"cannot bind {ip}: {e}")
        lst.listen()
        port = lst.getsockname()[1]
        assert deploy_preflight._port_in_use(port) is True
        alt = deploy_preflight._find_alternative_port(port - 1, set())
        assert alt != port
    finally:
        lst.close()


def test_port_in_use_false_for_a_free_port():
    import socket
    from src.modules import deploy_preflight
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert deploy_preflight._port_in_use(port) is False


def test_port_in_use_still_sees_loopback_listener():
    import socket
    from src.modules import deploy_preflight
    lst = socket.socket()
    lst.bind(("127.0.0.1", 0))
    lst.listen()
    try:
        assert deploy_preflight._port_in_use(lst.getsockname()[1]) is True
    finally:
        lst.close()

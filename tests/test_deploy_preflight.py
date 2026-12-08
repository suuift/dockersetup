"""Tests for src/modules/deploy_preflight.py port auditing.

Sockets, docker and the app registry are faked; nothing binds a real port.
"""
import subprocess
from types import SimpleNamespace


from src.modules import deploy_preflight


def _app(key, port, container=None):
    name = container or key
    return SimpleNamespace(
        key=key, name=key, port=port,
        get_compose_template=lambda: f"services:\n  {key}:\n    container_name: {name}\n",
    )


class _Harness:
    """Fakes the host: `busy` ports refuse-to-be-free, `containers` maps
    published port -> container name for `docker ps --filter publish=`."""

    def __init__(self, monkeypatch, tmp_path, apps, selected, busy=(), containers=None,
                 metadata=None):
        self.busy = set(busy)
        self.containers = containers or {}
        self.metadata = {"selected_services": list(selected)}
        self.metadata.update(metadata or {})
        self.saved = None
        self.prompts = []

        harness = self

        class FakeSocket:
            def __init__(self, *a, **k):
                pass

            def settimeout(self, t):
                pass

            def connect(self, addr):
                if addr[1] in harness.busy:
                    return
                raise OSError("refused")

            def setsockopt(self, *a):
                pass

            def bind(self, addr):
                if addr[1] in harness.busy:
                    raise OSError("address in use")

            def close(self):
                pass

        def fake_run(cmd, *a, **k):
            out = ""
            if isinstance(cmd, list) and cmd[:2] == ["docker", "ps"]:
                port = int(cmd[3].split("=")[1])
                out = harness.containers.get(port, "")
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

        monkeypatch.delenv("TEST_MODE", raising=False)
        monkeypatch.delenv("DS_HEADLESS", raising=False)
        monkeypatch.delenv("DS_GUI_MODE", raising=False)
        for app in apps:
            monkeypatch.delenv(f"{app.key.upper()}_PORT", raising=False)
        monkeypatch.setattr(deploy_preflight, "get_deploy_dir", lambda: str(tmp_path))
        # GPU detection is host dependent and writes metadata; it has its own tests.
        monkeypatch.setattr("src.utils.gpu.configure_hw_transcoding", lambda selected: "")
        monkeypatch.setattr(deploy_preflight, "get_metadata", lambda: self.metadata)
        monkeypatch.setattr("src.utils.state.set_metadata", lambda md: setattr(harness, "saved", md))
        monkeypatch.setattr("src.apps.loader.get_apps_list", lambda: apps)
        monkeypatch.setattr(deploy_preflight.socket, "socket", FakeSocket)
        monkeypatch.setattr(deploy_preflight.subprocess, "run", fake_run)
        monkeypatch.setattr(deploy_preflight, "get_port_owner", lambda p: "other.exe (PID: 1)")

        def confirm(msg, default=True):
            harness.prompts.append(msg)
            return True

        monkeypatch.setattr(deploy_preflight, "safe_confirm", confirm)

        class FakeSelect:
            def __init__(self, msg, choices):
                harness.prompts.append(msg)
                self.choices = choices

            def ask(self):
                return "coexist"

        monkeypatch.setattr(deploy_preflight.questionary, "select", lambda msg, choices: FakeSelect(msg, choices))


def test_rerun_own_container_on_default_port_is_not_a_conflict(monkeypatch, tmp_path):
    """Reproducer: a re-run found the stack's own container on the default
    port and bumped the app to a new port."""
    apps = [_app("sonarr", 8989)]
    h = _Harness(monkeypatch, tmp_path, apps, ["sonarr"], busy={8989}, containers={8989: "sonarr"})
    assert deploy_preflight.run_deploy_preflight() is True
    assert h.prompts == []
    assert h.saved is None  # nothing reallocated


def test_rerun_own_container_on_override_port_is_not_a_conflict(monkeypatch, tmp_path):
    apps = [_app("sonarr", 8989)]
    h = _Harness(monkeypatch, tmp_path, apps, ["sonarr"], busy={8990}, containers={8990: "sonarr"},
                 metadata={"resolved_ports": {"sonarr": 8990}})
    assert deploy_preflight.run_deploy_preflight() is True
    assert h.prompts == []
    assert h.saved is None


def test_env_override_port_is_checked_instead_of_default(monkeypatch, tmp_path):
    apps = [_app("sonarr", 8989)]
    h = _Harness(monkeypatch, tmp_path, apps, ["sonarr"], busy={9100})
    monkeypatch.setenv("SONARR_PORT", "9100")
    assert deploy_preflight.run_deploy_preflight() is True
    assert h.saved["resolved_ports"]["sonarr"] == 9101


def test_foreign_process_on_effective_port_still_conflicts(monkeypatch, tmp_path):
    apps = [_app("sonarr", 8989)]
    h = _Harness(monkeypatch, tmp_path, apps, ["sonarr"], busy={8990},
                 metadata={"resolved_ports": {"sonarr": 8990}})
    assert deploy_preflight.run_deploy_preflight() is True
    assert h.saved["resolved_ports"]["sonarr"] == 8991


def test_free_default_when_override_is_free(monkeypatch, tmp_path):
    """A stale resolved_ports entry whose port is free is simply not a conflict."""
    apps = [_app("sonarr", 8989)]
    h = _Harness(monkeypatch, tmp_path, apps, ["sonarr"], busy={8989},
                 containers={8989: "someone-else"},
                 metadata={"resolved_ports": {"sonarr": 8990}})
    assert deploy_preflight.run_deploy_preflight() is True
    assert h.saved is None


def test_alt_port_skips_other_selected_apps_defaults(monkeypatch, tmp_path):
    apps = [_app("alpha", 7000), _app("beta", 7001), _app("gamma", 7002)]
    h = _Harness(monkeypatch, tmp_path, apps, ["alpha", "beta", "gamma"], busy={7000})
    assert deploy_preflight.run_deploy_preflight() is True
    assert h.saved["resolved_ports"]["alpha"] == 7003


def test_alt_ports_are_unique_within_a_run(monkeypatch, tmp_path):
    apps = [_app("alpha", 7000), _app("beta", 7000)]
    h = _Harness(monkeypatch, tmp_path, apps, ["alpha", "beta"], busy={7000})
    assert deploy_preflight.run_deploy_preflight() is True
    ports = h.saved["resolved_ports"]
    assert ports["alpha"] != ports["beta"]
    assert 7000 not in ports.values()


def test_alt_port_search_gives_up_with_error(monkeypatch, tmp_path):
    apps = [_app("alpha", 7000)]
    h = _Harness(monkeypatch, tmp_path, apps, ["alpha"], busy=set(range(7000, 7000 + 500)))
    assert deploy_preflight.run_deploy_preflight() is False
    assert h.saved is None


def test_alt_port_search_stops_at_65535():
    assert deploy_preflight._find_alternative_port(65535, set(), lambda p, t=0: False) is None
    assert deploy_preflight._find_alternative_port(65534, set(), lambda p, t=0: False) == 65535


def test_find_alternative_port_skips_reserved_and_busy():
    port = deploy_preflight._find_alternative_port(100, {101}, lambda p, t=0: p == 102)
    assert port == 103


def test_containers_publishing_timeout_returns_empty(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    logged = []
    monkeypatch.setattr(deploy_preflight.subprocess, "run", fake_run)
    monkeypatch.setattr(deploy_preflight, "write_log",
                        lambda msg, level="INFO": logged.append((level, msg)))
    assert deploy_preflight._containers_publishing(8080) == []
    assert seen["timeout"] == 10
    assert any(level == "WARN" for level, _ in logged)

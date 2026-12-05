"""Tests for compose_build / loader robustness fixes: stack .env permissions,
non-mutating deduped selected_services, and WARN-level diagnostics."""
import os
import shutil

import pytest

TEST_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_DEPLOY_DIR = os.path.join(TEST_PROJECT_ROOT, "testing_sandbox_compose_robustness")


@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("DEPLOY_DIR", TEST_DEPLOY_DIR)
    os.makedirs(TEST_DEPLOY_DIR, exist_ok=True)
    yield
    shutil.rmtree(TEST_DEPLOY_DIR, ignore_errors=True)


def test_write_stack_env_restricts_permissions(monkeypatch, tmp_path):
    from src.modules import compose_build

    calls = []
    monkeypatch.setattr(compose_build, "restrict_file_permissions", lambda p: calls.append(p))
    master = tmp_path / "master.env"
    master.write_text("PUID=1000\nSECRET=x\n", encoding="utf-8")
    stack = tmp_path / "stack"
    stack.mkdir()
    compose_build.write_stack_env(str(stack), "core", "x: ${PUID}", str(master))
    assert calls == [os.path.join(str(stack), ".env")]
    assert "SECRET" not in (stack / ".env").read_text(encoding="utf-8")


def test_build_dedupes_without_mutating_metadata(monkeypatch):
    from src.modules import compose_build
    from src.utils.state import set_metadata, save_env_vars

    original = ["sonarr", "sonarr", "mariadb (+adminer)", "radarr"]
    seen = {}
    set_metadata({"selected_services": original, "tier": "1"})
    save_env_vars({"PUID": "1000", "PGID": "1000", "TZ": "UTC"},
                  file_path=os.path.join(TEST_DEPLOY_DIR, ".env"))

    real_get = compose_build.get_metadata

    def spy_get():
        md = real_get()
        seen["list"] = md["selected_services"]
        seen["snapshot"] = list(md["selected_services"])
        return md

    monkeypatch.setattr(compose_build, "get_metadata", spy_get)
    assert compose_build.build_compose_stacks() is True

    assert seen["list"] == seen["snapshot"]  # not mutated in place
    for stack_name in os.listdir(os.path.join(TEST_DEPLOY_DIR, "stacks")):
        path = os.path.join(TEST_DEPLOY_DIR, "stacks", stack_name, "docker-compose.yml")
        content = open(path, encoding="utf-8").read()
        assert content.count("container_name: sonarr") <= 1


def test_unknown_service_logs_warning(monkeypatch):
    from src.modules import compose_build

    logged = []
    monkeypatch.setattr(compose_build, "write_log",
                        lambda msg, level="INFO", **kw: logged.append((level, msg)))
    monkeypatch.setattr(compose_build, "write_step", lambda *a, **k: None)

    class FakeApp:
        stack_group = "core"

        def get_compose_template(self):
            return "svc:\n  container_name: svc\n"

    # "ghost" has no plugin; force it into a stack via a lookup that finds it
    # on the grouping pass but not on the render pass.
    class FlakyDict(dict):
        def __init__(self):
            super().__init__({"svc": FakeApp()})
            self.n = 0

        def get(self, key, default=None):
            if key == "ghost":
                self.n += 1
                return FakeApp() if self.n == 1 else None
            return super().get(key, default)

    monkeypatch.setattr("src.apps.loader.load_apps", lambda: FlakyDict())
    from src.utils.state import set_metadata
    set_metadata({"selected_services": ["ghost"], "tier": "1"})
    compose_build.build_compose_stacks()
    assert any(lvl == "WARN" and "ghost" in msg for lvl, msg in logged)


def test_loader_warns_on_duplicate_key(monkeypatch):
    from src.apps import loader
    from src.apps.base_app import BaseApp

    logged = []
    import src.utils.logger as logger
    monkeypatch.setattr(logger, "write_log",
                        lambda msg, level="INFO", **kw: logged.append((level, msg)))

    import sys
    import types

    class AppA(BaseApp):
        key = "dupe-key"

    class AppB(BaseApp):
        key = "dupe-key"

    names = []
    for name, cls in (("_dupe_a", AppA), ("_dupe_b", AppB)):
        mod = types.ModuleType(f"src.apps.{name}")
        setattr(mod, cls.__name__, cls)
        sys.modules[f"src.apps.{name}"] = mod
        names.append(name)
    monkeypatch.setattr(loader.pkgutil, "iter_modules",
                        lambda paths: [(None, n, False) for n in names])
    loader._loaded_apps.clear()
    try:
        loader.load_apps()
    finally:
        for n in names:
            sys.modules.pop(f"src.apps.{n}", None)
    some_key = "dupe-key"
    assert any(lvl == "WARN" and some_key in msg for lvl, msg in logged)


def test_fingerprint_logs_template_error(monkeypatch):
    from src.apps import loader
    import src.utils.logger as logger

    logged = []
    monkeypatch.setattr(logger, "write_log",
                        lambda msg, level="INFO", **kw: logged.append((level, msg)))

    class Broken:
        def get_compose_template(self):
            raise ValueError("boom")

    loader._loaded_apps.clear()
    loader._loaded_apps["broken"] = Broken()
    assert loader.get_templates_fingerprint()
    assert any(lvl == "WARN" and "broken" in msg and "boom" in msg for lvl, msg in logged)

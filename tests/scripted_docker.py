"""Scripted fake docker for the app auto-configuration tests (no real docker)."""
import pytest

from tests.gui.fake_docker import FakeDocker


class ScriptedDocker(FakeDocker):
    """FakeDocker whose `docker exec` / `docker stop|start|restart` answers are
    scripted, and which records the env each call was made with."""

    def __init__(self):
        super().__init__()
        self.rules = []       # (predicate(args after `docker`), returncode); first match wins
        self.envs = []

    def when(self, predicate, rc):
        self.rules.append((predicate, rc))

    def _answer(self, argv, cwd):
        for predicate, rc in self.rules:
            if predicate(argv[1:]):
                return rc, "", "" if rc == 0 else "scripted failure\n"
        return super()._answer(argv, cwd)

    def run(self, argv, *args, **kwargs):
        self.envs.append(kwargs.get("env"))
        return super().run(argv, *args, **kwargs)


@pytest.fixture
def docker(monkeypatch):
    fake = ScriptedDocker().install(monkeypatch)
    yield fake
    assert not fake.unexpected, f"unexpected subprocess calls: {fake.unexpected}"

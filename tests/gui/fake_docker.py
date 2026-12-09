"""A fake Docker CLI for GUI scenarios (no real docker, network or containers).

The GUI and the deployment modules shell out through the `subprocess` module
(`run`, `check_output`, `Popen`, ...) and probe the binary with
`shutil.which("docker")`; every call site does `subprocess.<fn>(...)` on the
module, so patching those attributes is the single call boundary. `install()`
swaps them for a dispatcher that:

* answers `docker ...` argv lists from a scripted mode (healthy, daemon down,
  `compose down` failing for named stacks) and records each call;
* lets `icacls` through to the real tool (the ACL hardening of `.env` is a
  real-filesystem effect the scenarios assert on);
* raises `UnexpectedSubprocess` for anything else, so a scenario can never
  start a real process by accident.

Used by the `fake_docker` pytest fixture (tests/gui/conftest.py) and by
scripts/gui_smoke.py.
"""

import io
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional

_real_run = subprocess.run
_real_popen = subprocess.Popen
_PASSTHROUGH = {"icacls"}

FAKE_DOCKER_PATH = "C:/fake-docker/docker.exe"


class UnexpectedSubprocess(RuntimeError):
    """A non-docker, non-allow-listed process was requested while faked."""


@dataclass
class DockerCall:
    argv: List[str]
    cwd: Optional[str] = None

    @property
    def stack(self) -> Optional[str]:
        """Directory name of the working dir (the compose stack name)."""
        return os.path.basename(os.path.normpath(self.cwd)) if self.cwd else None


@dataclass
class FakeDocker:
    daemon_up: bool = True
    # `docker info` succeeds this many more times even when the daemon is down
    # (the GUI probes once before it starts the worker; the worker's own
    # preflight is what then discovers the outage).
    info_ok_budget: int = 0
    compose_down_fail_stacks: set = field(default_factory=set)
    compose_up_fail_stacks: set = field(default_factory=set)
    # container name -> text returned by `docker logs` (honours --tail N)
    container_logs: dict = field(default_factory=dict)
    # container name -> list of State.Running answers for `docker inspect`, one
    # per call; the last answer repeats. Unscripted containers answer "".
    inspect_states: dict = field(default_factory=dict)
    # (compose project, service, state, container name) rows answered by
    # `docker ps -a --filter label=com.docker.compose.project --format ...`
    containers: list = field(default_factory=list)
    calls: List[DockerCall] = field(default_factory=list)
    unexpected: List[list] = field(default_factory=list)

    # -- modes ---------------------------------------------------------------
    def healthy(self):
        self.daemon_up = True
        self.compose_down_fail_stacks = set()
        return self

    def daemon_down(self, info_ok_first: int = 0):
        self.daemon_up = False
        self.info_ok_budget = info_ok_first
        return self

    def compose_down_fails(self, *stacks: str):
        self.daemon_up = True
        self.compose_down_fail_stacks = set(stacks)
        return self

    def compose_up_fails(self, *stacks: str):
        self.daemon_up = True
        self.compose_up_fail_stacks = set(stacks)
        return self

    # -- inspection ----------------------------------------------------------
    def commands(self, *prefix: str) -> List[DockerCall]:
        """Recorded docker calls whose argv (after `docker`) starts with prefix."""
        return [c for c in self.calls if c.argv[1:1 + len(prefix)] == list(prefix)]

    # -- dispatch ------------------------------------------------------------
    def _answer(self, argv, cwd):
        """Returns (returncode, stdout, stderr) for one docker argv."""
        args = argv[1:]
        if args[:1] == ["--version"]:
            return 0, "Docker version 0.0.0-fake, build fake\n", ""
        if args[:2] == ["compose", "version"]:
            return 0, "Docker Compose version v0.0.0-fake\n", ""
        if args[:1] == ["info"]:
            if self.daemon_up:
                return 0, "fake daemon\n", ""
            if self.info_ok_budget > 0:
                self.info_ok_budget -= 1
                return 0, "fake daemon\n", ""
            return 1, "", "Cannot connect to the Docker daemon (fake)\n"
        if not self.daemon_up:
            return 1, "", "Cannot connect to the Docker daemon (fake)\n"
        if args[:1] == ["inspect"] and args[-1] in self.inspect_states:
            states = self.inspect_states[args[-1]]
            running = states.pop(0) if len(states) > 1 else states[0]
            return 0, ("true" if running else "false") + "\n", ""
        if args[:1] == ["logs"]:
            text = self.container_logs.get(args[-1], "")
            if "--tail" in args:
                n = int(args[args.index("--tail") + 1])
                text = "".join(text.splitlines(keepends=True)[-n:])
            return 0, text, ""
        if args[:1] == ["compose"] and "down" in args:  # also `compose -p <name> down`
            stack = os.path.basename(os.path.normpath(cwd)) if cwd else None
            if stack in self.compose_down_fail_stacks:
                return 1, "", f"fake compose down failure for {stack}\n"
        if args[:2] == ["compose", "up"]:
            stack = os.path.basename(os.path.normpath(cwd)) if cwd else None
            if stack in self.compose_up_fail_stacks:
                return 1, "", f"fake compose up failure for {stack}\n"
        if args[:1] == ["ps"] and "--format" in args and "label=com.docker.compose.project" in args:
            return 0, "".join("\t".join(row) + "\n" for row in self.containers), ""
        if args[:1] == ["compose"] and "ps" in args and "-q" in args:
            return 0, "fakecontainer0\n", ""  # `compose ps -a -q`: the stack has a container
        return 0, "", ""

    def _is_docker(self, argv) -> bool:
        return (
            isinstance(argv, (list, tuple)) and argv
            and os.path.splitext(os.path.basename(str(argv[0])))[0].lower() == "docker"
        )

    def _is_passthrough(self, argv) -> bool:
        return bool(
            isinstance(argv, (list, tuple)) and argv
            and os.path.splitext(os.path.basename(str(argv[0])))[0].lower() in _PASSTHROUGH
        )

    def _complete(self, argv, kwargs):
        argv = [str(a) for a in argv]
        cwd = kwargs.get("cwd")
        self.calls.append(DockerCall(argv, cwd))
        rc, out, err = self._answer(argv, cwd)
        as_text = bool(kwargs.get("text") or kwargs.get("universal_newlines") or kwargs.get("encoding"))
        if not as_text:
            out, err = out.encode(), err.encode()
        return rc, out, err

    def run(self, argv, *args, **kwargs):
        if self._is_docker(argv):
            rc, out, err = self._complete(argv, kwargs)
            captured = kwargs.get("capture_output") or kwargs.get("stdout") == subprocess.PIPE
            result = subprocess.CompletedProcess(
                list(argv), rc,
                out if captured else None,
                err if (kwargs.get("capture_output") or kwargs.get("stderr") == subprocess.PIPE) else None,
            )
            if kwargs.get("check") and rc != 0:
                raise subprocess.CalledProcessError(rc, list(argv), result.stdout, result.stderr)
            return result
        if self._is_passthrough(argv):
            return _real_run(argv, *args, **kwargs)  # its Popen call lands in self.popen
        self.unexpected.append(list(argv) if isinstance(argv, (list, tuple)) else [argv])
        raise UnexpectedSubprocess(f"fake docker refused subprocess call: {argv!r}")

    def check_output(self, argv, *args, **kwargs):
        if not self._is_docker(argv):
            self.unexpected.append(list(argv) if isinstance(argv, (list, tuple)) else [argv])
            raise UnexpectedSubprocess(f"fake docker refused subprocess call: {argv!r}")
        rc, out, err = self._complete(argv, kwargs)
        if rc != 0:
            raise subprocess.CalledProcessError(rc, list(argv), out, err)
        return out

    def popen(self, argv, *args, **kwargs):
        if self._is_passthrough(argv):
            return _real_popen(argv, *args, **kwargs)
        if not self._is_docker(argv):
            self.unexpected.append(list(argv) if isinstance(argv, (list, tuple)) else [argv])
            raise UnexpectedSubprocess(f"fake docker refused subprocess call: {argv!r}")
        rc, out, err = self._complete(argv, kwargs)
        return _FakePopen(list(argv), rc, out, err, kwargs)

    def which(self, cmd, *args, **kwargs):
        if os.path.splitext(os.path.basename(str(cmd)))[0].lower() == "docker":
            return FAKE_DOCKER_PATH
        return _real_which(cmd, *args, **kwargs)

    # -- install -------------------------------------------------------------
    def install(self, monkeypatch):
        """Patch the subprocess/shutil boundary via a pytest monkeypatch (or
        any object with the same `setattr` API)."""
        monkeypatch.setattr(subprocess, "run", self.run)
        monkeypatch.setattr(subprocess, "check_output", self.check_output)
        monkeypatch.setattr(subprocess, "Popen", self.popen)
        monkeypatch.setattr(shutil, "which", self.which)
        return self


_real_which = shutil.which


class _FakePopen:
    def __init__(self, argv, rc, out, err, kwargs=None):
        kwargs = kwargs or {}
        self.args = argv
        self.returncode = rc
        self.pid = 0
        self._out, self._err = out, err
        pipe = subprocess.PIPE
        merged = kwargs.get("stderr") == subprocess.STDOUT
        text = isinstance(out, str)
        make = io.StringIO if text else io.BytesIO
        self.stdout = make(out + (err if merged else out[:0])) if kwargs.get("stdout") == pipe else None
        self.stderr = make(err) if kwargs.get("stderr") == pipe else None

    def communicate(self, *a, **k):
        return self._out, self._err

    def wait(self, *a, **k):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        pass

    terminate = kill

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

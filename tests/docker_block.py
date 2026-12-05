"""Make the owner's real Docker unreachable from tests and scripts.

`block_real_docker(dir)` creates a `docker` shim in `dir` (exit 97, "real
docker blocked in tests") and returns the environment overrides that point
DOCKER_HOST at a dead address and put the shim first on PATH. Anything that
slips past the fake docker (tests/gui/fake_docker.py) then fails loudly and
harmlessly instead of touching real containers.
"""

import os
import stat

BLOCK_MESSAGE = "real docker blocked in tests"
DEAD_DOCKER_HOST = "tcp://127.0.0.1:1"


def block_real_docker(shim_dir) -> dict:
    shim_dir = str(shim_dir)
    os.makedirs(shim_dir, exist_ok=True)
    with open(os.path.join(shim_dir, "docker.cmd"), "w", newline="\r\n") as f:
        f.write(f"@echo {BLOCK_MESSAGE} 1>&2\n@exit /b 97\n")
    posix = os.path.join(shim_dir, "docker")
    with open(posix, "w", newline="\n") as f:
        f.write(f"#!/bin/sh\necho '{BLOCK_MESSAGE}' >&2\nexit 97\n")
    os.chmod(posix, os.stat(posix).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {
        "DOCKER_HOST": DEAD_DOCKER_HOST,
        "PATH": shim_dir + os.pathsep + os.environ.get("PATH", ""),
    }


# ---------------------------------------------------------------------------
# Python-boundary guard
# ---------------------------------------------------------------------------
# The PATH shim is not enough on Windows: CreateProcess resolves a bare
# "docker" to docker.exe only (it never tries .cmd), so a list-form
# subprocess.run(["docker", ...]) skips the shim and reaches the real CLI.
# The guard wraps subprocess.Popen._execute_child, the lowest layer every
# Popen goes through (run/check_output/call, and subclasses such as asyncio's
# windows_utils.Popen behind create_subprocess_exec/shell, which a replaced
# subprocess.Popen class would miss), and refuses to start anything whose
# executable is docker / docker.exe.
# The fake_docker fixture replaces subprocess.Popen/run/check_output wholesale
# for the test, so its calls never reach this guard.

import shlex
import subprocess


class RealDockerBlocked(RuntimeError):
    """A test or script tried to start the real docker CLI."""


def _program_of(args):
    """First token of a Popen `args` value (list/tuple or command string)."""
    if isinstance(args, (str, bytes, os.PathLike)):
        text = os.fsdecode(args)
        try:
            tokens = shlex.split(text, posix=False)
        except ValueError:
            tokens = text.split()
        return tokens[0].strip("\"'") if tokens else ""
    try:
        first = args[0]
    except (TypeError, IndexError, KeyError):
        return ""
    return os.fsdecode(first).strip("\"'") if isinstance(first, (str, bytes, os.PathLike)) else ""


def is_docker_program(args) -> bool:
    prog = _program_of(args).replace("\\", "/")
    return os.path.basename(prog).lower() in ("docker", "docker.exe")


class DockerGuard:
    """Installs the Popen guard; `hits` records every blocked attempt."""

    def __init__(self):
        self.hits = []
        self._orig = None

    def install(self):
        guard, orig = self, subprocess.Popen._execute_child

        def guarded_execute_child(popen_self, args, *a, **k):
            executable = k.get("executable", a[0] if a else None)
            if is_docker_program(args) or (executable is not None and is_docker_program([executable])):
                guard.hits.append(args)
                raise RealDockerBlocked(f"{BLOCK_MESSAGE}: {args!r}")
            return orig(popen_self, args, *a, **k)

        self._orig = orig
        subprocess.Popen._execute_child = guarded_execute_child
        return self

    def uninstall(self):
        if self._orig is not None:
            subprocess.Popen._execute_child = self._orig
            self._orig = None

    def expect_hits(self, n):
        """Context manager for tests that block docker on purpose: asserts the
        guard fired exactly n times inside the block, then forgets those hits
        so the session-end 'no real docker' check still passes."""
        import contextlib

        @contextlib.contextmanager
        def _cm():
            before = len(self.hits)
            yield
            fresh = self.hits[before:]
            del self.hits[before:]
            assert len(fresh) == n, f"expected {n} guard hits, got {fresh}"

        return _cm()

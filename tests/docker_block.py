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

"""The Python-boundary real-docker guard (tests/docker_block.py).

On Windows the PATH shim is bypassed (CreateProcess resolves a bare "docker"
to docker.exe), so subprocess.Popen itself must refuse docker."""

import asyncio
import subprocess
import sys

import pytest

from tests.docker_block import RealDockerBlocked, is_docker_program


def test_bare_name_list_form_run_is_blocked(docker_guard):
    with docker_guard.expect_hits(1):
        with pytest.raises(RealDockerBlocked):
            subprocess.run(["docker", "info"], capture_output=True)


@pytest.mark.parametrize("call", [
    lambda: subprocess.check_output(["docker", "ps"]),
    lambda: subprocess.call(["docker", "ps"]),
    lambda: subprocess.Popen(["docker.exe", "ps"]),
    lambda: subprocess.run(r'"C:\Program Files\Docker\Docker\resources\bin\docker.exe" ps', shell=True),
    lambda: subprocess.run("docker compose up -d", shell=True),
    lambda: subprocess.run(['"C:/Program Files/Docker/docker.exe"', "ps"]),
])
def test_other_spellings_are_blocked(docker_guard, call):
    with docker_guard.expect_hits(1):
        with pytest.raises(RealDockerBlocked):
            call()


def test_asyncio_create_subprocess_exec_is_blocked(docker_guard):
    # asyncio's Popen subclasses the original subprocess.Popen, so a class
    # swap on subprocess.Popen would miss it; the guard sits in _execute_child.
    with docker_guard.expect_hits(1):
        with pytest.raises(RealDockerBlocked):
            asyncio.run(asyncio.create_subprocess_exec("docker", "info"))


def test_asyncio_create_subprocess_shell_is_blocked(docker_guard):
    with docker_guard.expect_hits(1):
        with pytest.raises(RealDockerBlocked):
            asyncio.run(asyncio.create_subprocess_shell("docker info"))


def test_non_docker_programs_are_not_blocked(docker_guard):
    out = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
    assert out.stdout.strip() == "ok"
    assert not is_docker_program([sys.executable, "-c", "docker"])
    assert not is_docker_program(["mydocker", "x"])


def test_fake_docker_fixture_is_not_affected_by_the_guard(docker_guard, fake_docker):
    r = subprocess.run(["docker", "info"], capture_output=True, text=True)
    assert r.returncode == 0
    assert fake_docker.commands("info")

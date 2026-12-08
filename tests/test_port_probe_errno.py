"""fix/rerun-safety: the bind probe in deploy_preflight._port_in_use.

On Linux it must not report TIME_WAIT ports (SO_REUSEADDR not set) or
privileged ports probed as non-root (EACCES) as busy: headless mode would then
shift NPM off 80/443. Only EADDRINUSE counts as busy there. The socket module
is faked, so these run on any OS and bind nothing.
"""
import errno
import socket as real_socket
from types import SimpleNamespace

import pytest

from src.modules import deploy_preflight

SO_REUSEADDR = real_socket.SO_REUSEADDR


def _fake_socket_module(bind_errno=None, windows=False, record=None):
    """socket stand-in: connect is refused; bind raises OSError(bind_errno)
    unless SO_REUSEADDR was set on a non-Windows host and the failure is the
    TIME_WAIT one (EADDRINUSE with reuse unset)."""
    record = record if record is not None else {}

    class FakeSock:
        def __init__(self, *a, **k):
            self.opts = []

        def settimeout(self, t):
            pass

        def connect(self, addr):
            raise ConnectionRefusedError(errno.ECONNREFUSED, "refused")

        def setsockopt(self, level, opt, val):
            self.opts.append((level, opt, val))
            record.setdefault("opts", []).append((level, opt, val))

        def bind(self, addr):
            if bind_errno == "time_wait":
                if any(o[1] == SO_REUSEADDR for o in self.opts):
                    return
                raise OSError(errno.EADDRINUSE, "in use (TIME_WAIT)")
            if bind_errno is not None:
                raise OSError(bind_errno, "bind failed")

        def close(self):
            pass

    ns = SimpleNamespace(
        socket=FakeSock, AF_INET=real_socket.AF_INET, SOCK_STREAM=real_socket.SOCK_STREAM,
        SOL_SOCKET=real_socket.SOL_SOCKET, SO_REUSEADDR=SO_REUSEADDR,
    )
    if windows:
        ns.SO_EXCLUSIVEADDRUSE = -5
    return ns


def _probe(monkeypatch, **kw):
    record = {}
    monkeypatch.setattr(deploy_preflight, "socket", _fake_socket_module(record=record, **kw))
    return deploy_preflight._port_in_use(8080), record


def test_time_wait_port_is_not_busy_on_linux(monkeypatch):
    busy, record = _probe(monkeypatch, bind_errno="time_wait")
    assert busy is False
    assert (real_socket.SOL_SOCKET, SO_REUSEADDR, 1) in record["opts"]


def test_privileged_port_eacces_is_not_busy_on_linux(monkeypatch):
    busy, _ = _probe(monkeypatch, bind_errno=errno.EACCES)
    assert busy is False


def test_real_listener_eaddrinuse_is_busy_on_linux(monkeypatch):
    busy, _ = _probe(monkeypatch, bind_errno=errno.EADDRINUSE)
    assert busy is True


def test_windows_keeps_exclusive_bind_and_any_bind_error_is_busy(monkeypatch):
    busy, record = _probe(monkeypatch, bind_errno=errno.EACCES, windows=True)
    assert busy is True
    assert (real_socket.SOL_SOCKET, -5, 1) in record["opts"]
    assert not any(o[1] == SO_REUSEADDR for o in record["opts"])


def test_windows_free_port_is_not_busy(monkeypatch):
    busy, _ = _probe(monkeypatch, windows=True)
    assert busy is False

"""QC fix 2: PUID/PGID when the setup runs as root without a sudo invoker, numeric
SUDO_* validation, and the passwd primary group of SUDO_UID beating SUDO_GID."""
import os
import sys
from types import SimpleNamespace

import pytest

from src.modules import env_wizard
from tests.test_detect_defaults import FakePwd


@pytest.fixture
def box(monkeypatch):
    """Linux; uid 4242 until a test makes it root. Returns the captured log lines."""
    monkeypatch.setattr(env_wizard, "platform", SimpleNamespace(system=lambda: "Linux"))
    monkeypatch.setattr(os, "getuid", lambda: 4242, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 4343, raising=False)
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({4242: 4343, 0: 0}))
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)
    logged = []
    monkeypatch.setattr(env_wizard, "write_log", lambda msg, level="INFO": logged.append((level, msg)))
    return logged


def _root(monkeypatch, owner=None):
    monkeypatch.setattr(os, "getuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 0, raising=False)
    if owner is not None:
        monkeypatch.setattr(os, "stat", lambda p: SimpleNamespace(st_uid=owner[0], st_gid=owner[1]))


def test_root_without_sudo_uses_the_deploy_dir_owner(box, monkeypatch):
    _root(monkeypatch, owner=(1500, 1600))
    assert env_wizard.detect_puid_pgid("/opt/docker") == ("1500", "1600")
    assert any(level == "WARN" for level, _ in box)


def test_root_without_sudo_and_root_owned_dir_falls_back_to_1000_with_warning(box, monkeypatch):
    _root(monkeypatch, owner=(0, 0))
    assert env_wizard.detect_puid_pgid("/opt/docker") == ("1000", "1000")
    assert any(level == "WARN" and "1000:1000" in msg for level, msg in box)


def test_root_without_sudo_and_missing_dir_falls_back_to_1000(box, monkeypatch):
    _root(monkeypatch)
    assert env_wizard.detect_puid_pgid("/definitely/not/here") == ("1000", "1000")
    assert box


def test_root_keeps_existing_env_values_without_a_warning(box, monkeypatch):
    _root(monkeypatch, owner=(1500, 1600))
    assert env_wizard.detect_puid_pgid("/opt/docker", {"PUID": "77", "PGID": "88"}) == ("77", "88")
    assert not box


def test_non_numeric_sudo_uid_is_ignored(box, monkeypatch):
    monkeypatch.setenv("SUDO_UID", "abc")
    monkeypatch.setenv("SUDO_GID", "1002")
    assert env_wizard.detect_puid_pgid() == ("4242", "4343")


def test_non_numeric_sudo_uid_as_root_takes_the_root_fallback(box, monkeypatch):
    _root(monkeypatch, owner=(0, 0))
    monkeypatch.setenv("SUDO_UID", "$(id)")
    assert env_wizard.detect_puid_pgid("/opt/docker") == ("1000", "1000")


def test_sudo_uses_the_passwd_primary_group_not_sudo_gid(box, monkeypatch):
    _root(monkeypatch)
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({1001: 1005}))
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setenv("SUDO_GID", "999")
    assert env_wizard.detect_puid_pgid() == ("1001", "1005")


def test_sudo_gid_is_only_the_fallback_when_passwd_has_no_entry(box, monkeypatch):
    _root(monkeypatch)
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({}))
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setenv("SUDO_GID", "999")
    assert env_wizard.detect_puid_pgid() == ("1001", "999")


def test_sudo_uid_zero_is_root_without_sudo(box, monkeypatch):
    """`sudo` run from a root shell sets SUDO_UID=0: there is no regular user to learn from, so the
    root fallback applies (deploy dir owner) instead of PUID=0 / the root group."""
    _root(monkeypatch, owner=(1500, 1600))
    monkeypatch.setenv("SUDO_UID", "0")
    monkeypatch.setenv("SUDO_GID", "0")
    assert env_wizard.detect_puid_pgid("/opt/docker") == ("1500", "1600")
    assert any(level == "WARN" for level, _ in box)


def test_sudo_uid_zero_with_root_owned_dir_falls_back_to_1000(box, monkeypatch):
    _root(monkeypatch, owner=(0, 0))
    monkeypatch.setenv("SUDO_UID", "0")
    assert env_wizard.detect_puid_pgid("/opt/docker") == ("1000", "1000")


# ---- platform-independent pins for "SUDO_UID is read before the no-getuid/Windows shortcut"
# (c9fc7db). They fake the platform and delete os.getuid, so they run the same on Windows and Linux.

def test_numeric_sudo_uid_is_honoured_where_os_has_no_getuid(box, monkeypatch):
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({1001: 1005}))
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setenv("SUDO_GID", "999")
    assert env_wizard.detect_puid_pgid() == ("1001", "1005")


def test_no_getuid_without_sudo_uid_still_defaults_to_1000(box, monkeypatch):
    monkeypatch.delattr(os, "getuid", raising=False)
    assert env_wizard.detect_puid_pgid() == ("1000", "1000")


def test_numeric_sudo_uid_is_honoured_on_windows_without_a_passwd_lookup(box, monkeypatch):
    monkeypatch.setattr(env_wizard, "platform", SimpleNamespace(system=lambda: "Windows"))
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setenv("SUDO_GID", "1002")
    assert env_wizard.detect_puid_pgid() == ("1001", "1002")


def test_root_fallback_ignores_non_numeric_env_values_and_names_the_key(box, monkeypatch):
    _root(monkeypatch, owner=(1500, 1600))
    assert env_wizard.detect_puid_pgid("/opt/docker", {"PUID": "abc", "PGID": "$(id)"}) == ("1500", "1600")
    warned = [msg for level, msg in box if level == "WARN"]
    assert any("PUID" in m for m in warned) and any("PGID" in m for m in warned)
    assert not any("abc" in m or "$(id)" in m for m in warned)  # the bad value is not echoed


def test_root_fallback_ends_at_1000_when_env_is_bad_and_the_dir_is_root_owned(box, monkeypatch):
    _root(monkeypatch, owner=(0, 0))
    assert env_wizard.detect_puid_pgid("/opt/docker", {"PUID": "abc", "PGID": "77"}) == ("1000", "77")
    assert any("PUID" in msg for level, msg in box if level == "WARN")


@pytest.mark.parametrize("bad", ["\u0663\u0664", "\u00b2", "12.5", "-1", " 12", "12\n"])
def test_non_ascii_digit_ids_are_not_ids(box, monkeypatch, bad):
    """str.isdigit() accepts Arabic-Indic digits and superscripts; int() of those is
    wrong or raises, and they are not uids."""
    _root(monkeypatch, owner=(1500, 1600))
    assert env_wizard.detect_puid_pgid("/opt/docker", {"PUID": bad, "PGID": bad}) == ("1500", "1600")
    monkeypatch.setenv("SUDO_UID", bad)
    monkeypatch.setenv("SUDO_GID", bad)
    assert env_wizard.detect_puid_pgid("/opt/docker") == ("1500", "1600")

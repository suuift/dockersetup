"""Unit tests for src/utils/validation.py (shared GUI/CLI field validators)."""

import pytest

from src.utils import validation as v


# ---------------------------------------------------------------------------
# is_secret_field
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "HTTP_PASSWORD", "VPN_PASS", "TS_AUTHKEY", "CF_API_TOKEN",
    "WIREGUARD_PRIVATE_KEY", "newt_secret_key", "MyToken",
])
def test_is_secret_field_by_name(name):
    assert v.is_secret_field(name) is True


@pytest.mark.parametrize("name", ["PUID", "TZ", "DATADRIVE", "BASE_DOMAIN", "VPN_TYPE", "newt_id"])
def test_is_secret_field_plain_names(name):
    assert v.is_secret_field(name) is False


def test_is_secret_field_explicit_flag_wins_over_name():
    assert v.is_secret_field("CF_ZONE_ID", {"is_secret": True}) is True
    assert v.is_secret_field("CF_ZONE_ID", {"is_secret": False}) is False


def test_is_secret_field_handles_none_inputs():
    assert v.is_secret_field(None) is False
    assert v.is_secret_field("", None) is False


# ---------------------------------------------------------------------------
# is_valid_numeric_id
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["0", "1000", " 1000 ", 1000, "007"])
def test_numeric_id_accepts_whole_numbers(value):
    assert v.is_valid_numeric_id(value) is True


@pytest.mark.parametrize("value", [None, "", "   ", "-1", "1.5", "abc", "10a", "1 000", "+5"])
def test_numeric_id_rejects_everything_else(value):
    assert v.is_valid_numeric_id(value) is False


# ---------------------------------------------------------------------------
# is_plausible_directory_path
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", [
    "D:/Media", "D:\\Media", "c:/", "\\\\nas\\share", "//nas/share",
    "/mnt/media", "/", "media/tv", "media\\tv", "./media", "D:", "  /mnt/x  ",
])
def test_plausible_path_accepts(value):
    assert v.is_plausible_directory_path(value) is True


@pytest.mark.parametrize("value", [None, "", "   ", "media", "D", "DD:", "Media Folder"])
def test_plausible_path_rejects(value):
    assert v.is_plausible_directory_path(value) is False


# ---------------------------------------------------------------------------
# is_non_empty / passwords_match
# ---------------------------------------------------------------------------

def test_is_non_empty():
    assert v.is_non_empty("x") is True
    assert v.is_non_empty(" x ") is True
    assert v.is_non_empty(0) is True
    assert v.is_non_empty("") is False
    assert v.is_non_empty("   ") is False
    assert v.is_non_empty(None) is False


def test_passwords_match():
    assert v.passwords_match("abc", "abc") is True
    assert v.passwords_match("abc", "abd") is False
    # Comparison is exact: whitespace is significant in a password.
    assert v.passwords_match("abc", "abc ") is False
    # None is treated as empty on either side.
    assert v.passwords_match(None, "") is True
    assert v.passwords_match("", None) is True
    assert v.passwords_match(None, "x") is False


# ---------------------------------------------------------------------------
# Drive / mount detection (filesystem probing mocked via os.path)
# ---------------------------------------------------------------------------

def test_detect_windows_drives_excludes_system_and_missing(monkeypatch):
    present = {"C:\\", "D:\\", "E:\\", "A:\\"}
    monkeypatch.setattr(v.os.path, "exists", lambda p: p in present)
    assert v.detect_available_windows_drives() == ["D", "E"]


def test_detect_windows_drives_custom_exclude(monkeypatch):
    present = {"C:\\", "D:\\", "E:\\"}
    monkeypatch.setattr(v.os.path, "exists", lambda p: p in present)
    assert v.detect_available_windows_drives(exclude=("D",)) == ["C", "E"]


def test_detect_linux_mount_points_only_real_mounts(monkeypatch):
    listing = {"/mnt": ["disk1", "folder"], "/media": ["usb"]}
    monkeypatch.setattr(v.os.path, "exists", lambda p: p in listing)
    monkeypatch.setattr(v.os, "listdir", lambda p: listing[p])
    monkeypatch.setattr(v.os.path, "ismount", lambda p: p in {"/mnt/disk1", "/media/usb"})
    assert v.detect_linux_mount_points() == ["/mnt/disk1", "/media/usb"]


def test_detect_linux_mount_points_survives_listdir_error(monkeypatch):
    monkeypatch.setattr(v.os.path, "exists", lambda p: True)

    def boom(_p):
        raise PermissionError("denied")

    monkeypatch.setattr(v.os, "listdir", boom)
    assert v.detect_linux_mount_points() == []


def test_detect_linux_mount_points_no_bases(monkeypatch):
    monkeypatch.setattr(v.os.path, "exists", lambda p: False)
    assert v.detect_linux_mount_points() == []

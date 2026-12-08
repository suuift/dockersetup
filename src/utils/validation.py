"""Shared validation helpers for GUI/CLI input fields.

Kept dependency-free (no tkinter/customtkinter imports) so it can be used
from both the CLI wizard (src/modules/env_wizard.py) and the GUI
(src/gui/env_frame.py) without pulling in UI toolkits.
"""

import os
import re


# Name tokens (the name split on "_" and camelCase) that mark a secret.
SECRET_NAME_TOKENS = frozenset({
    "PASS", "PASSWORD", "PASSWD", "PWD", "PASSPHRASE", "KEY", "APIKEY", "TOKEN", "SECRET", "PSK",
    "AUTHKEY", "CREDENTIALS", "SALT",
})


def has_secret_name_token(field_name: str) -> bool:
    """True when a whole token of the name is a secret word, so
    JELLYFIN_KEY / TS_AUTHKEY / MyToken match but OLD_MONKEY_SETTING does not."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", field_name or "")
    return any(tok in SECRET_NAME_TOKENS for tok in name.upper().split("_"))


def is_secret_field(field_name: str, extra: dict = None) -> bool:
    """Decides whether a config field should be masked / treated as a secret:
    the explicit `is_secret` schema flag, or a secret word as a whole token of
    the name (PASS, PASSWORD, PASSWD, PWD, PASSPHRASE, KEY, APIKEY, TOKEN, SECRET,
    PSK, AUTHKEY, CREDENTIALS, SALT).
    Substrings do not count: OLD_MONKEY_SETTING is not secret."""
    extra = extra or {}
    return bool(extra.get("is_secret", False)) or has_secret_name_token(field_name)


def is_valid_numeric_id(value: str) -> bool:
    """PUID/PGID must be a non-negative integer."""
    if value is None:
        return False
    value = str(value).strip()
    if not value:
        return False
    return value.isdigit()


def is_plausible_directory_path(value: str) -> bool:
    """Loose plausibility check for a directory/path field.

    Not a full filesystem validation (the path may not exist yet, e.g. a
    media drive to be created) - just rejects obviously-invalid input:
    empty strings, and strings that don't look like a path at all.
    """
    if value is None:
        return False
    value = str(value).strip()
    if not value:
        return False

    # Windows drive-letter path, e.g. D:/Media or D:\Media
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return True
    # UNC path
    if value.startswith("\\\\") or value.startswith("//"):
        return True
    # POSIX absolute path
    if value.startswith("/"):
        return True
    # Relative path containing at least one separator or a drive letter alone
    if "\\" in value or "/" in value:
        return True
    # Bare drive letter like "D:"
    if re.match(r"^[A-Za-z]:$", value):
        return True

    return False


def is_non_empty(value: str) -> bool:
    return value is not None and str(value).strip() != ""


def passwords_match(password: str, confirm: str) -> bool:
    return (password or "") == (confirm or "")


def detect_available_windows_drives(exclude=("C", "A", "B")):
    """Return a list of available Windows drive letters (excluding system/floppy)."""
    import string
    drives = []
    for letter in string.ascii_uppercase:
        if letter in exclude:
            continue
        if os.path.exists(f"{letter}:\\"):
            drives.append(letter)
    return drives


def detect_linux_mount_points():
    """Return a list of mounted paths under /mnt and /media."""
    mounts = []
    for base in ["/mnt", "/media"]:
        if os.path.exists(base):
            try:
                for d in os.listdir(base):
                    full_p = os.path.join(base, d).replace("\\", "/")
                    if os.path.ismount(full_p):
                        mounts.append(full_p)
            except Exception:
                pass
    return mounts

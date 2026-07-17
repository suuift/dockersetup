"""Shared validation helpers for GUI/CLI input fields.

Kept dependency-free (no tkinter/customtkinter imports) so it can be used
from both the CLI wizard (src/modules/env_wizard.py) and the GUI
(src/gui/env_frame.py) without pulling in UI toolkits.
"""

import os
import re


def is_secret_field(field_name: str, extra: dict = None) -> bool:
    """Heuristic used to decide whether a config field should be masked.

    Mirrors the logic previously duplicated in env_frame.py and
    env_wizard.py: explicit `is_secret` schema flag OR a name containing
    "pass", "key", or "token".
    """
    extra = extra or {}
    name = (field_name or "").lower()
    return bool(extra.get("is_secret", False)) or "pass" in name or "key" in name or "token" in name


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

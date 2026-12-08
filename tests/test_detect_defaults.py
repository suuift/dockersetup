"""D1 (feat/fewer-questions): detect instead of ask.

PUID/PGID come from the invoking user (one helper shared by CLI, GUI and the
sample answer file), the timezone is accepted without a confirm in headless and
answer-file mode, and no prompt is needed for any of them. No docker, no prompts.
"""
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.modules import env_wizard


class FakePwd:
    """Stand-in for the pwd module: {uid: primary gid}."""
    def __init__(self, table):
        self.table = table

    def getpwuid(self, uid):
        if uid not in self.table:
            raise KeyError(uid)
        return SimpleNamespace(pw_gid=self.table[uid])


@pytest.fixture(autouse=True)
def headless(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("DS_HEADLESS", "true")


@pytest.fixture
def linux_user(monkeypatch):
    """Pretend to be uid 4242 / gid 4343 on Linux, without sudo."""
    monkeypatch.setattr(env_wizard, "platform", SimpleNamespace(system=lambda: "Linux"))
    monkeypatch.setattr(os, "getuid", lambda: 4242, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 4343, raising=False)
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({4242: 4343}))
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)


def test_detect_puid_pgid_uses_current_user_on_linux(linux_user):
    assert env_wizard.detect_puid_pgid() == ("4242", "4343")


def test_pgid_is_the_primary_group_not_the_effective_one_under_sg_docker(linux_user, monkeypatch):
    """`sg docker ...` makes os.getgid() the docker group (999); the user's own
    primary group (4343, from passwd) is what files should be owned by."""
    monkeypatch.setattr(os, "getgid", lambda: 999, raising=False)
    assert env_wizard.detect_puid_pgid() == ("4242", "4343")


def test_pgid_falls_back_to_getgid_when_passwd_has_no_entry(linux_user, monkeypatch):
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({}))
    monkeypatch.setattr(os, "getgid", lambda: 999, raising=False)
    assert env_wizard.detect_puid_pgid() == ("4242", "999")


def test_sudo_uid_without_sudo_gid_uses_that_users_primary_group(linux_user, monkeypatch):
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setitem(sys.modules, "pwd", FakePwd({1001: 1005, 4242: 4343}))
    assert env_wizard.detect_puid_pgid() == ("1001", "1005")


def test_detect_puid_pgid_prefers_sudo_invoker(linux_user, monkeypatch):
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setenv("SUDO_GID", "1002")
    assert env_wizard.detect_puid_pgid() == ("1001", "1002")


def test_detect_puid_pgid_windows_falls_back_to_1000(monkeypatch):
    monkeypatch.setattr(env_wizard, "platform", SimpleNamespace(system=lambda: "Windows"))
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.delenv("SUDO_GID", raising=False)
    assert env_wizard.detect_puid_pgid() == ("1000", "1000")


def _no_prompts():
    boom = AssertionError("a prompt was shown")
    return (
        patch("src.modules.env_wizard.safe_confirm", side_effect=boom),
        patch("src.modules.env_wizard.questionary", **{"select.side_effect": boom, "text.side_effect": boom,
                                                      "password.side_effect": boom}),
    )


def test_timezone_is_accepted_without_a_prompt_in_headless_mode(monkeypatch):
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.delenv("ANSWER_FILE_MODE", raising=False)
    p1, p2 = _no_prompts()
    with p1, p2:
        assert env_wizard.select_timezone_interactive("Europe/Paris") == "Europe/Paris"


def test_timezone_in_answer_file_mode_uses_the_answer_or_the_detected_zone(monkeypatch):
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setenv("ANSWER_FILE_MODE", "true")
    p1, p2 = _no_prompts()
    with p1, p2:
        assert env_wizard.select_timezone_interactive("Europe/Paris") == "Europe/Paris"
        monkeypatch.setenv("ANSWER_ENV_TZ", "Asia/Tokyo")
        assert env_wizard.select_timezone_interactive("Europe/Paris") == "Asia/Tokyo"


def test_headless_wizard_uses_detected_ids_and_never_prompts(linux_user, monkeypatch, tmp_path):
    from src.utils.state import clear_metadata_cache, get_metadata, set_metadata
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.delenv("ANSWER_FILE_MODE", raising=False)
    clear_metadata_cache()
    md = get_metadata()
    md["selected_services"] = ["sonarr"]
    set_metadata(md)
    p1, p2 = _no_prompts()
    with p1, p2, patch.object(env_wizard, "detect_timezone", return_value="Europe/Paris"):
        assert env_wizard.configure_environment() is True
    values = env_wizard.read_env_file(str(tmp_path / ".env"))
    assert (values["PUID"], values["PGID"], values["TZ"]) == ("4242", "4343", "Europe/Paris")
    assert values["HTTP_PASSWORD"]

"""fix/rerun-safety QC follow-up: which .env keys count as secrets.

A secret is an app-schema is_secret field or a name with a whole token in
PASS/PASSWORD/KEY/APIKEY/TOKEN/SECRET/PSK/AUTHKEY (not a substring match).
"""
import pytest

from src.gui import write_env_file
from src.modules.env_wizard import is_secret_name, read_env_file, secrets_missing_from
from src.utils.validation import is_secret_field


@pytest.mark.parametrize("name", [
    "HTTP_PASSWORD", "DB_PASS", "JELLYFIN_KEY", "SONARR_API_KEY", "TS_AUTHKEY", "SOME_APIKEY",
    "CF_API_TOKEN", "JELLYSTAT_JWT_SECRET", "NEWT_SECRET", "WG_PSK", "MyToken", "newt_secret_key",
])
def test_secret_names(name):
    assert is_secret_field(name) is True
    assert is_secret_name(name) is True


@pytest.mark.parametrize("name", [
    "OLD_MONKEY_SETTING", "KEYBOARD_LAYOUT", "PASSTHROUGH_MODE", "TOKENIZER_URL", "SECRETARY_NAME",
    "PUID", "TZ", "NPM_ADMIN_EMAIL",
])
def test_non_secret_names(name):
    assert is_secret_field(name) is False
    assert is_secret_name(name) is False


def test_schema_flag_makes_any_name_secret():
    assert is_secret_field("CF_ZONE_ID", {"is_secret": True}) is True


def test_schema_flagged_field_is_secret_even_without_a_secret_word(monkeypatch):
    from src.modules import env_wizard
    monkeypatch.setattr(env_wizard, "_schema_secret_names", {"ODD_FIELD"})
    assert is_secret_name("ODD_FIELD") is True


def test_secrets_missing_from_keeps_npm_email_with_its_password():
    existing = {"NPM_ADMIN_EMAIL": "me@real.org", "NPM_ADMIN_PASSWORD": "p1", "OLD_MONKEY_SETTING": "x"}
    assert secrets_missing_from({}, existing) == {"NPM_ADMIN_EMAIL": "me@real.org", "NPM_ADMIN_PASSWORD": "p1"}
    assert secrets_missing_from({"NPM_ADMIN_EMAIL": "typed@x.org"}, existing) == {"NPM_ADMIN_PASSWORD": "p1"}


def test_gui_rewrite_carries_exactly_the_secrets(tmp_path):
    """QC reproducer: NPM_ADMIN_EMAIL, *_SECRET and AUTHKEY were dropped on a GUI re-deploy."""
    p = str(tmp_path / ".env")
    with open(p, "w", encoding="utf-8") as f:
        f.write("NPM_ADMIN_EMAIL=me@real.org\nNPM_ADMIN_PASSWORD=p1\nJELLYSTAT_JWT_SECRET=jwt\n"
                "NEWT_SECRET=ns\nOLD_MONKEY_SETTING=x\nTS_AUTHKEY=tskey-old\n")
    write_env_file(p, {"HTTP_PASSWORD": "h"})
    env = read_env_file(p)
    assert env["NPM_ADMIN_EMAIL"] == "me@real.org"
    assert env["NPM_ADMIN_PASSWORD"] == "p1"
    assert env["JELLYSTAT_JWT_SECRET"] == "jwt"
    assert env["NEWT_SECRET"] == "ns"
    assert env["TS_AUTHKEY"] == "tskey-old"
    assert env["OLD_MONKEY_SETTING"] == "x"  # not a secret, but not a form field either: kept

"""fix/rerun-safety: more secret name words, and no cached empty schema set.

PASSWD, PWD, PASSPHRASE, CREDENTIALS and SALT count as secret name tokens.
schema_secret_names must not cache an empty set when load_apps raised, or every
schema-flagged secret would be treated as a plain value for the rest of the run.
"""
from types import SimpleNamespace

import pytest

from src.modules import env_wizard
from src.modules.env_wizard import is_secret_name, schema_secret_names
from src.utils.validation import is_secret_field


@pytest.mark.parametrize("name", [
    "DB_PASSWD", "MYSQL_PWD", "PWD", "SSH_PASSPHRASE", "KOPIA_PASSPHRASE",
    "GOOGLE_CREDENTIALS", "app_credentials", "PASSWORD_SALT", "SALT", "MySalt",
])
def test_new_secret_words(name):
    assert is_secret_field(name) is True
    assert is_secret_name(name) is True


@pytest.mark.parametrize("name", ["OLDPWD", "SALTY_DOG_NAME", "SALTINE", "PASSPHRASES_X", "CREDENTIALSET"])
def test_similar_names_that_are_not_whole_tokens(name):
    assert is_secret_field(name) is False


def _fake_app(**fields):
    info = {n: SimpleNamespace(json_schema_extra={"is_secret": True}) for n in fields}
    return SimpleNamespace(config_model=SimpleNamespace(model_fields=info))


def test_schema_secret_names_does_not_cache_an_empty_set_when_load_apps_raises(monkeypatch):
    import src.apps.loader as loader
    monkeypatch.setattr(env_wizard, "_schema_secret_names", None)

    def boom():
        raise RuntimeError("registry not ready")
    monkeypatch.setattr(loader, "load_apps", boom)
    assert schema_secret_names() == set()
    assert env_wizard._schema_secret_names is None

    monkeypatch.setattr(loader, "load_apps", lambda: {"x": _fake_app(ODD_FIELD=1)})
    assert schema_secret_names() == {"ODD_FIELD"}
    assert env_wizard._schema_secret_names == {"ODD_FIELD"}


def test_schema_secret_names_is_cached_after_a_good_load(monkeypatch):
    import src.apps.loader as loader
    monkeypatch.setattr(env_wizard, "_schema_secret_names", None)
    calls = []

    def ok():
        calls.append(1)
        return {"x": _fake_app(ODD_FIELD=1)}
    monkeypatch.setattr(loader, "load_apps", ok)
    schema_secret_names()
    schema_secret_names()
    assert len(calls) == 1

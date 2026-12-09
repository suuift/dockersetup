"""Interaction of three branches: a GUI deploy keeps hand-set .env keys
(including secret-named ones), metadata keeps no secrets, and the setup file
records no secrets. A kept key must never reach .metadata.json or
dockersetup.yml through the .env it was kept in."""

from src.gui import write_env_file
from src.modules.answer_file import build_setup_file_text
from src.modules.env_wizard import read_env_file, split_secret_env

SECRETS = {
    "SONARR_API_KEY": "sonarr-kept-secret",
    "MY_SERVICE_TOKEN": "token-kept-secret",
    "HTTP_PASSWORD": "form-secret-password",
}


def _deploy(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "WATCHTOWER_MONITOR_ONLY=true\n"
        "WATCHTOWER_SCHEDULE=0 30 2 * * *\n"
        "SONARR_API_KEY=sonarr-kept-secret\n"
        "MY_SERVICE_TOKEN=token-kept-secret\n",
        encoding="utf-8",
    )
    write_env_file(str(path), {"TZ": "UTC", "PUID": "1000", "HTTP_PASSWORD": "form-secret-password"})
    return read_env_file(str(path))


def test_kept_env_keys_never_reach_the_metadata_env_vars(tmp_path):
    env = _deploy(tmp_path)
    assert env["WATCHTOWER_MONITOR_ONLY"] == "true"
    assert env["SONARR_API_KEY"] == "sonarr-kept-secret"
    plain, secret = split_secret_env(env)
    for key, value in SECRETS.items():
        assert key not in plain and value not in plain.values()
        assert secret[key] == value
    assert plain["WATCHTOWER_MONITOR_ONLY"] == "true"


def test_kept_env_keys_never_reach_the_setup_file(tmp_path):
    env = _deploy(tmp_path)
    text = build_setup_file_text(str(tmp_path), {"selected_services": ["sonarr", "watchtower"]}, env)
    assert text is not None
    for key, value in SECRETS.items():
        assert value not in text, f"{key} leaked into the setup file"
        assert key not in text

"""The docker-logs tail attached to FAIL rows is redacted before it is stored
in .metadata.json or printed: logs routinely contain passwords, tokens and API
keys (qBittorrent prints a temporary WebUI password on first boot)."""

import os

import pytest

from src.modules import verify_deploy as vd
from tests.gui.fake_docker import FakeDocker

SECRET_LINES = [
    "WebUI administrator username: admin",
    "A temporary password is provided for this session: Xy7kQ2pLmN",
    "db connect DB_PASSWORD=hunter2hunter2 failed",
    'config {"password": "s3cretValue99", "user": "x"}',
    "GET /api/v3/system/status?apikey=0123456789abcdef0123456789abcdef 200",
    "Authorization: Bearer eyJhbGciOi.payload.sig",
    "connecting to postgres://app:dbPassw0rd@db:5432/app",
    "plex token: AbCdEf123456",
    "client_secret = topSecretValue",
    "sonarr api_key=deadbeefdeadbeefdeadbeefdeadbeef ready",
]
SECRET_VALUES = [
    "Xy7kQ2pLmN", "hunter2hunter2", "s3cretValue99", "0123456789abcdef0123456789abcdef",
    "eyJhbGciOi.payload.sig", "dbPassw0rd", "AbCdEf123456", "topSecretValue",
    "deadbeefdeadbeefdeadbeefdeadbeef",
]


@pytest.fixture(autouse=True)
def isolated_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(tmp_path))
    monkeypatch.setenv("SETUP_LOG_DIR", str(tmp_path / "_logs"))
    for k in list(os.environ):
        if k.endswith("_PORT"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(vd, "_container_name", lambda svc: svc)


@pytest.fixture
def docker(monkeypatch):
    fake = FakeDocker().install(monkeypatch)
    yield fake
    assert not fake.unexpected, f"unexpected subprocess calls: {fake.unexpected}"


def _failing_service(docker):
    docker.inspect_states["qbittorrent"] = [False]
    docker.container_logs["qbittorrent"] = "starting qbittorrent\n" + "\n".join(SECRET_LINES) + "\nlistening on 8080\n"


def test_redact_secrets_masks_every_secret_pattern():
    out = vd.redact_secrets("\n".join(SECRET_LINES))
    for value in SECRET_VALUES:
        assert value not in out, f"{value} leaked: {out}"
    assert "WebUI administrator username: admin" in out  # usernames are not secrets
    assert "[REDACTED]" in out


def test_redact_secrets_keeps_ordinary_log_lines():
    line = "2026-12-08 12:00:01 INFO listening on 0.0.0.0:8080 (workers=4)"
    assert vd.redact_secrets(line) == line


def test_redact_secrets_masks_secret_looking_environment_values(monkeypatch):
    monkeypatch.setenv("HTTP_PASSWORD", "zZ-plain-value-77")
    assert "zZ-plain-value-77" not in vd.redact_secrets("login with zZ-plain-value-77 rejected")


def test_log_tail_on_the_fail_row_is_redacted(docker):
    _failing_service(docker)

    row = vd.verify_service("qbittorrent", "8080", {})

    assert row["status"] == vd.STATUS_FAIL
    for value in SECRET_VALUES:
        assert value not in row["logs_tail"]
    assert "starting qbittorrent" in row["logs_tail"]  # still useful


def test_stored_metadata_and_printed_report_contain_no_secrets(docker, tmp_path, capsys):
    _failing_service(docker)

    vd.run_verification(selected_services=["qbittorrent"], print_report=True)

    printed = capsys.readouterr().out
    stored = "".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in tmp_path.rglob(".metadata.json"))
    assert "starting qbittorrent" in printed and "starting qbittorrent" in stored
    for value in SECRET_VALUES:
        assert value not in printed
        assert value not in stored


@pytest.mark.parametrize("line, leaked", [
    ("Cookie: SID=abcdefSECRETcookie; path=/", "SECRETcookie"),
    ("Set-Cookie: session=SECRETSESSION123; HttpOnly", "SECRETSESSION123"),
    ('{"name": "apiKey", "value": "SECRETFIELD"}', "SECRETFIELD"),
    ('{"value": "SECRETFIELD2", "name": "password"}', "SECRETFIELD2"),
    ('{"apiKey": "SECRET VAL WITH SPACES"}', "SPACES"),
    ('{"password":"p@ss w0rd"}', "w0rd"),
    ("password='two words'", "words"),
    ("jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcSIG", "eyJzdWIi"),
    ("apikey Secret12345Value", "Secret12345Value"),
])
def test_redact_secrets_masks_forms_that_used_to_leak(line, leaked):
    assert leaked not in vd.redact_secrets(line)


def test_redact_secrets_masks_plex_claim_and_schema_secret_env_values(monkeypatch):
    monkeypatch.setenv("PLEX_CLAIM", "claim-SECRETCLAIM")
    monkeypatch.setenv("TS_AUTHKEY", "tskey-auth-Value123")  # is_secret in the schema, name matches no pattern
    monkeypatch.setenv("VPN_PASS", "vpnPw-4567")
    out = vd.redact_secrets("claim-SECRETCLAIM tskey-auth-Value123 vpnPw-4567")
    assert "SECRETCLAIM" not in out and "tskey-auth-Value123" not in out and "vpnPw-4567" not in out


@pytest.mark.parametrize("line", [
    "Token validation failed: expired",
    "Authentication failed for user admin",
    "password authentication failed for user \"postgres\"",
    "secret rotation skipped: nothing to do",
    "Container id 3f4e5d6c7b8a9f0e1d2c3b4a5f6e7d8c9b0a1f2e3d4c5b6a7f8e9d0c1b2a3f4e5 exited",
    "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08 mismatch",
    "apikey rejected by server",
])
def test_redact_secrets_keeps_ordinary_prose_and_digests(line):
    assert vd.redact_secrets(line) == line


def test_redact_secrets_still_masks_arr_keys_and_temporary_password_prose():
    out = vd.redact_secrets("key 0123456789abcdef0123456789abcdef\n"
                            "A temporary password is provided for this session: SECRETQBT")
    assert "0123456789abcdef0123456789abcdef" not in out and "SECRETQBT" not in out

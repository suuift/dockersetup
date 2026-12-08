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

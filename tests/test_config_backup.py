"""--backup-config / --restore-config: a timestamped zip of .env, compose
files and .metadata.json (never appdata) and a confirmed restore."""

import json
import os
import zipfile
from datetime import datetime

import pytest

from src.modules import config_backup as cb
from src.utils.state import get_metadata


@pytest.fixture
def deploy(tmp_path):
    d = tmp_path / "deploy"
    (d / "stacks" / "media").mkdir(parents=True)
    (d / "stacks" / "maintenance").mkdir(parents=True)
    (d / "appdata" / "sonarr" / "config").mkdir(parents=True)
    (d / ".env").write_text("HTTP_PASSWORD=s3cret\n", encoding="utf-8")
    (d / ".metadata.json").write_text(json.dumps({"selected_services": ["sonarr"]}), encoding="utf-8")
    (d / "stacks" / "media" / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (d / "stacks" / "media" / ".env").write_text("TZ=UTC\n", encoding="utf-8")
    (d / "stacks" / "maintenance" / "docker-compose.yml").write_text("services: {a: {}}\n", encoding="utf-8")
    (d / "appdata" / "sonarr" / "config" / "config.xml").write_text("<Config/>", encoding="utf-8")
    return d


@pytest.fixture(autouse=True)
def _env(deploy, monkeypatch):
    monkeypatch.setenv("DEPLOY_DIR", str(deploy))
    monkeypatch.setenv("DS_HEADLESS", "true")


def _names(zip_path):
    with zipfile.ZipFile(zip_path) as zf:
        return sorted(zf.namelist())


def _cli(args, deploy, headless=True, confirm=None):
    lines = []
    code = cb.run_config_cli(args + ["--deploy-dir", str(deploy)], "unused", headless,
                             confirm=confirm, out=lines.append)
    return code, "\n".join(lines)


def test_backup_holds_config_files_and_no_appdata(deploy):
    path = cb.backup_config(str(deploy), now=datetime(2026, 12, 8, 13, 4, 5))

    assert path.endswith("backups/dockersetup-config-20261208-130405.zip")
    assert _names(path) == sorted([
        ".env", ".metadata.json", "stacks/maintenance/docker-compose.yml",
        "stacks/media/.env", "stacks/media/docker-compose.yml"])


def test_backup_zip_is_restricted_to_the_owner(deploy, monkeypatch):
    """The zip holds secrets: restrict_file_permissions must be applied to it
    (to the finished file, which exists by then)."""
    seen = []

    def record(path):
        seen.append((os.path.normcase(os.path.abspath(path)), os.path.isfile(path)))

    monkeypatch.setattr(cb, "restrict_file_permissions", record)

    path = cb.backup_config(str(deploy), now=datetime(2026, 12, 8, 13, 4, 5))

    assert (os.path.normcase(os.path.abspath(path)), True) in seen


def test_two_backups_in_one_second_do_not_overwrite(deploy):
    when = datetime(2026, 12, 8, 13, 4, 5)
    first = cb.backup_config(str(deploy), now=when)
    second = cb.backup_config(str(deploy), now=when)

    assert first != second and os.path.exists(first) and os.path.exists(second)


def test_backup_cli_warns_about_secrets(deploy):
    code, output = _cli(["--backup-config"], deploy)

    assert code == 0
    assert "contains secrets" in output and "appdata" in output
    assert len(os.listdir(deploy / "backups")) == 1


def test_backup_without_a_deployment_fails_cleanly(tmp_path):
    code, output = _cli(["--backup-config"], tmp_path / "empty")

    assert code == 1 and "No .env" in output


def _backup_then_change(deploy):
    zip_path = cb.backup_config(str(deploy))
    (deploy / ".env").write_text("HTTP_PASSWORD=changed\n", encoding="utf-8")
    (deploy / "stacks" / "media" / "docker-compose.yml").write_text("services: {b: {}}\n", encoding="utf-8")
    return zip_path


def test_headless_restore_needs_the_explicit_flag(deploy):
    zip_path = _backup_then_change(deploy)

    code, output = _cli(["--restore-config", zip_path], deploy, headless=True)

    assert code == 1 and "--yes" in output
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=changed\n"


def test_restore_with_yes_restores_and_keeps_a_pre_restore_copy(deploy):
    zip_path = _backup_then_change(deploy)

    code, _ = _cli(["--restore-config", zip_path, "--yes"], deploy, headless=True)

    assert code == 0
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=s3cret\n"
    assert (deploy / "stacks" / "media" / "docker-compose.yml").read_text(encoding="utf-8") == "services: {}\n"
    assert get_metadata()["selected_services"] == ["sonarr"]
    pre = [n for n in os.listdir(deploy / "backups") if n.startswith("dockersetup-pre-restore-")]
    assert len(pre) == 1
    with zipfile.ZipFile(deploy / "backups" / pre[0]) as zf:
        assert zf.read(".env").decode().strip() == "HTTP_PASSWORD=changed"


def test_interactive_restore_follows_the_answer(deploy):
    zip_path = _backup_then_change(deploy)

    code, output = _cli(["--restore-config", zip_path], deploy, headless=False, confirm=lambda m: False)
    assert code == 1 and "cancelled" in output
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=changed\n"

    code, _ = _cli(["--restore-config", zip_path], deploy, headless=False, confirm=lambda m: True)
    assert code == 0
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=s3cret\n"


@pytest.mark.parametrize("bad_name", ["../evil.txt", "appdata/x/config.xml", "stacks/a/../../.env", "/abs/.env", "stacks/a/b/.env"])
def test_restore_rejects_zips_with_other_entries(deploy, tmp_path, bad_name):
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr(".env", "A=1\n")
        zf.writestr(bad_name, "x")

    code, output = _cli(["--restore-config", str(evil), "--yes"], deploy)

    assert code == 1 and "Not a DockerSetup config backup" in output
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=s3cret\n"
    assert not (tmp_path / "evil.txt").exists()


def test_restore_rejects_missing_and_non_zip_files(deploy, tmp_path):
    junk = tmp_path / "junk.zip"
    junk.write_text("not a zip", encoding="utf-8")

    assert _cli(["--restore-config", str(tmp_path / "none.zip"), "--yes"], deploy)[0] == 1
    assert _cli(["--restore-config", str(junk), "--yes"], deploy)[0] == 1
    assert _cli(["--restore-config"], deploy)[0] == 1


def test_main_routes_the_flags_without_running_the_wizard(deploy, monkeypatch):
    import dockersetup

    seen = {}

    def fake(argv, default_dir, headless, confirm=None, out=print):
        seen.update(argv=argv, headless=headless)
        return 0

    monkeypatch.setattr(cb, "run_config_cli", fake)
    monkeypatch.setattr("sys.argv", ["dockersetup.py", "--backup-config"])

    with pytest.raises(SystemExit) as exit_info:
        dockersetup.main()

    assert exit_info.value.code == 0 and "--backup-config" in seen["argv"]
    assert seen["headless"] is True

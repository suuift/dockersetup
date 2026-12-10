"""--backup-config / --restore-config: a timestamped zip of .env, compose
files and .metadata.json (never appdata) and a confirmed restore."""

import json
import os
import stat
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


@pytest.mark.parametrize("bad_name", [
    "../evil.txt", "appdata/x/config.xml", "stacks/a/../../.env", "/abs/.env", "stacks/a/b/.env",
    # "." and ".." as a stack name, and a name ending in a newline ("$" used to accept it)
    "stacks/../docker-compose.yml", "stacks/./.env", "stacks/.../.env", ".metadata.json\n", "stacks/a\n/.env",
])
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


def _tree(root):
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, files in os.walk(root) for f in files)


def test_restore_writes_through_private_temp_files_then_replaces(deploy, monkeypatch):
    """Every restored secrets file (.env, .metadata.json) is written to a temp
    file that is made owner-only while still empty (before the secrets are
    written to it), then replaced over its target; the compose files are not
    restricted; no temp file is left behind."""
    zip_path = _backup_then_change(deploy)
    calls = []
    real = cb.restrict_file_permissions

    def record(path):
        calls.append((os.path.basename(path), os.path.getsize(path)))
        real(path)

    monkeypatch.setattr(cb, "restrict_file_permissions", record)

    cb.restore_config(zip_path, str(deploy))

    temps = [c for c in calls if c[0].startswith(".restore-")]
    assert len(temps) == 3, f"only .env (x2) and .metadata.json are restricted: {calls}"
    assert all(size == 0 for _, size in temps), "restricted before the data is written"
    assert not [f for f in _tree(deploy) if ".restore-" in f]
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=s3cret\n"


def test_a_failure_while_staging_leaves_the_deployment_unchanged(deploy, monkeypatch):
    zip_path = _backup_then_change(deploy)
    before = {f: (deploy / f).read_bytes() for f in _tree(deploy) if not f.startswith("backups")}
    real = cb.tempfile.mkstemp
    count = {"n": 0}

    def flaky(*args, **kwargs):
        count["n"] += 1
        if count["n"] == 3:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(cb.tempfile, "mkstemp", flaky)

    with pytest.raises(OSError):
        cb.restore_config(zip_path, str(deploy))

    after = {f: (deploy / f).read_bytes() for f in _tree(deploy) if not f.startswith("backups")}
    assert after == before, "no file may be replaced when staging fails"
    assert not [f for f in _tree(deploy) if ".restore-" in f]


def test_backups_folder_is_restricted_on_posix(deploy, monkeypatch):
    modes = []
    monkeypatch.setattr(cb.platform, "system", lambda: "Linux")
    monkeypatch.setattr(cb.os, "chmod", lambda path, mode: modes.append((os.path.basename(path), mode)))

    cb.backup_config(str(deploy))

    assert ("backups", 0o700) in modes


def test_backups_folder_is_restricted_on_windows(deploy, monkeypatch):
    runs = []

    class Done:
        returncode = 0
        stdout = stderr = ""

    monkeypatch.setattr(cb.platform, "system", lambda: "Windows")
    monkeypatch.setattr(cb.subprocess, "run", lambda cmd, **kw: runs.append(cmd) or Done())

    cb.backup_config(str(deploy))

    folder = [c for c in runs if os.path.basename(c[1]) == "backups"]
    assert len(folder) == 1
    assert "/inheritance:r" in folder[0]
    assert all(("(OI)(CI)F" in g) for g in folder[0] if g.endswith(":(OI)(CI)F") or g.endswith("-544:(OI)(CI)F"))
    assert sum("(OI)(CI)F" in g for g in folder[0]) == 2, "new backups inherit the owner-only access"


def _fail_replace_on(monkeypatch, nth):
    """os.replace fails on its nth call (1-based) with PermissionError."""
    real = cb.os.replace
    count = {"n": 0}

    def flaky(src, dst):
        count["n"] += 1
        if count["n"] == nth:
            raise PermissionError("target in use")
        return real(src, dst)

    monkeypatch.setattr(cb.os, "replace", flaky)


def test_a_failed_replace_rolls_back_and_names_the_pre_restore_backup(deploy, monkeypatch):
    zip_path = _backup_then_change(deploy)
    before = {f: (deploy / f).read_bytes() for f in _tree(deploy) if not f.startswith("backups")}
    _fail_replace_on(monkeypatch, 3)

    code, output = _cli(["--restore-config", zip_path, "--yes"], deploy, headless=True)

    assert code == 1
    assert "Traceback" not in output
    pre = [n for n in os.listdir(deploy / "backups") if n.startswith("dockersetup-pre-restore-")]
    assert len(pre) == 1 and pre[0] in output, output
    after = {f: (deploy / f).read_bytes() for f in _tree(deploy) if not f.startswith("backups")}
    assert after == before, "files replaced before the failure must be put back"
    assert not [f for f in _tree(deploy) if ".restore-" in f]


def test_a_failed_replace_on_a_fresh_folder_removes_what_the_restore_created(deploy, tmp_path, monkeypatch):
    zip_path = cb.backup_config(str(deploy))
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _fail_replace_on(monkeypatch, 3)

    with pytest.raises(cb.RestoreFailed) as excinfo:
        cb.restore_config(zip_path, str(fresh))

    assert "no pre-restore backup" in str(excinfo.value)
    assert os.listdir(fresh) == [], "restored files, temp files and stack folders are all removed"


def test_a_failed_replace_keeps_folders_that_existed_before(deploy, monkeypatch):
    zip_path = _backup_then_change(deploy)
    (deploy / "stacks" / "extra").mkdir()
    _fail_replace_on(monkeypatch, 1)

    with pytest.raises(cb.RestoreFailed):
        cb.restore_config(zip_path, str(deploy))

    assert (deploy / "stacks" / "extra").is_dir() and (deploy / "stacks" / "media").is_dir()


def test_restored_compose_files_keep_normal_permissions_and_only_secrets_are_private(deploy, monkeypatch):
    """A compose file gets the mode of the file it replaces, else 0644; .env
    and .metadata.json stay owner-only (0600)."""
    zip_path = _backup_then_change(deploy)
    media_compose = deploy / "stacks" / "media" / "docker-compose.yml"
    os.chmod(media_compose, 0o664)
    expected_existing = stat.S_IMODE(os.stat(media_compose).st_mode)
    (deploy / "stacks" / "maintenance" / "docker-compose.yml").unlink()  # restored as a new file

    monkeypatch.setattr(cb.platform, "system", lambda: "Linux")  # chmod path, also on a Windows host
    modes = {}
    real_chmod, real_replace = os.chmod, os.replace

    def chmod(path, mode):
        modes[path] = mode
        real_chmod(path, mode)

    final = {}

    def replace(src, dst):
        final[os.path.relpath(dst, deploy).replace(os.sep, "/")] = modes.get(src)
        real_replace(src, dst)

    monkeypatch.setattr(cb.os, "chmod", chmod)
    monkeypatch.setattr(cb.os, "replace", replace)

    cb.restore_config(zip_path, str(deploy))

    assert final[".env"] == 0o600 and final[".metadata.json"] == 0o600
    assert final["stacks/media/.env"] == 0o600
    assert final["stacks/media/docker-compose.yml"] == expected_existing
    assert final["stacks/maintenance/docker-compose.yml"] == 0o644


def test_the_setup_file_is_backed_up_and_restored(deploy, tmp_path):
    """Build-order step 2 of the apply design: dockersetup.yml travels with the backup."""
    setup = deploy / "dockersetup.yml"
    setup.write_text("version: 1\ndeploy_dir: x\nselected_services: [sonarr]\n", encoding="utf-8")
    path = cb.backup_config(str(deploy))
    assert "dockersetup.yml" in _names(path)

    setup.write_text("edited after the backup\n", encoding="utf-8")
    restored = cb.restore_config(path, str(deploy))
    assert "dockersetup.yml" in restored
    assert setup.read_text(encoding="utf-8").startswith("version: 1")

    fresh = tmp_path / "fresh"
    cb.restore_config(path, str(fresh))
    assert (fresh / "dockersetup.yml").read_text(encoding="utf-8").startswith("version: 1")


def test_a_backup_without_a_setup_file_still_works(deploy):
    assert "dockersetup.yml" not in _names(cb.backup_config(str(deploy)))


def test_restore_refuses_while_another_run_holds_the_lock(deploy):
    """A restore rewrites .env, .metadata.json and the compose files: not under a run that applies there."""
    zip_path = _backup_then_change(deploy)
    lock = deploy / ".dockersetup.lock"
    lock.write_text(json.dumps({"pid": os.getppid(), "started": "2026-12-09T10:00:00"}), encoding="utf-8")

    code, output = _cli(["--restore-config", zip_path, "--yes"], deploy, headless=True)

    assert code == 1 and str(os.getppid()) in output and "Nothing was restored" in output
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=changed\n"
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == os.getppid()  # the other run keeps it


def test_restore_holds_the_lock_while_it_writes_and_frees_it_after(deploy, monkeypatch):
    zip_path = _backup_then_change(deploy)
    seen = []
    real = cb.restore_config

    def spy(zp, dd):
        seen.append(json.loads((deploy / ".dockersetup.lock").read_text(encoding="utf-8"))["pid"])
        return real(zp, dd)

    monkeypatch.setattr(cb, "restore_config", spy)
    code, _ = _cli(["--restore-config", zip_path, "--yes"], deploy, headless=True)

    assert code == 0 and seen == [os.getpid()]
    assert not (deploy / ".dockersetup.lock").exists()


def test_backup_does_not_need_the_lock(deploy):
    (deploy / ".dockersetup.lock").write_text(
        json.dumps({"pid": os.getppid(), "started": "2026-12-09T10:00:00"}), encoding="utf-8")
    code, _ = _cli(["--backup-config"], deploy, headless=True)
    assert code == 0


def test_restore_whose_lock_folder_stays_unwritable_stops_with_a_message(deploy, monkeypatch):
    from src.utils import run_lock
    zip_path = _backup_then_change(deploy)
    real_open = os.open

    def deny_lock(path, *args, **kwargs):
        if str(path).endswith(run_lock.LOCK_NAME):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_lock)
    monkeypatch.setattr(run_lock.time, "sleep", lambda _s: None)
    code, output = _cli(["--restore-config", zip_path, "--yes"], deploy, headless=True)
    assert code == 1 and "access to it was denied" in output and "Nothing was restored" in output
    assert (deploy / ".env").read_text(encoding="utf-8") == "HTTP_PASSWORD=changed\n"

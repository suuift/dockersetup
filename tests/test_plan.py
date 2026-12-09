"""Build-order step 4 of the apply design: make_plan() and `--plan` (exit 0 = nothing
to change, 2 = changes pending, 1 = error). Table-driven on a tmp deploy folder.
`--plan` is read-only: the folder is byte-identical afterwards and the scripted
docker records only the read-only `docker ps` (none with --fast).
"""
import json
import os
import sys

import pytest

import dockersetup
from src.modules.answer_file import AnswerFile, build_setup_file_text
from src.modules.current_state import snapshot
from src.modules.plan import (ADD_SERVICE, CHANGE_SETTING, REMOVE_SERVICE, UPDATE_TEMPLATES, format_plan,
                              make_plan)
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker, records every call)

ENV_FILE = ("TZ=Europe/Berlin\nPUID=1000\nPGID=1000\nDATADRIVE=D:/Media\nHTTP_USERNAME=admin\n"
            "HTTP_PASSWORD=pw-secret\nMYSQL_ROOT_PASSWORD=db-secret\n")


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    from src.apps.loader import get_templates_fingerprint
    d = tmp_path / "deploy"
    d.mkdir()
    monkeypatch.setenv("DEPLOY_DIR", str(d))
    monkeypatch.setenv("DS_HEADLESS", "true")
    metadata = {"selected_services": ["sonarr", "radarr"], "template_hash": get_templates_fingerprint(),
                "seed_opt_in": True, "managed_by": "dockersetup"}
    (d / ".metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    (d / ".env").write_text(ENV_FILE, encoding="utf-8")
    from src.modules.env_wizard import read_env_file
    (d / "dockersetup.yml").write_text(
        build_setup_file_text(str(d), metadata, read_env_file(str(d / ".env"))), encoding="utf-8")
    return d


def _answer(deploy, services=("sonarr", "radarr"), **env):
    return AnswerFile.model_validate({"deploy_dir": str(deploy), "selected_services": list(services), "env": env})


def _kinds(plan):
    return sorted((c.kind, c.target) for c in plan.changes)


def test_the_file_written_after_a_run_plans_nothing(deploy):
    from src.modules.answer_file import load_answer_file
    plan = make_plan(load_answer_file(str(deploy / "dockersetup.yml")), snapshot(str(deploy)))
    assert plan.changes == [] and plan.problems == []
    assert format_plan(plan) == ["Nothing to change."]


@pytest.mark.parametrize("services,expected", [
    (("sonarr", "radarr", "bazarr"), [(ADD_SERVICE, "bazarr")]),
    (("sonarr",), [(REMOVE_SERVICE, "radarr")]),
    (("sonarr", "bazarr"), [(ADD_SERVICE, "bazarr"), (REMOVE_SERVICE, "radarr")]),
])
def test_added_and_removed_services(deploy, services, expected):
    plan = make_plan(_answer(deploy, services), snapshot(str(deploy)))
    assert _kinds(plan) == sorted(expected)
    for change in plan.of_kind(REMOVE_SERVICE):
        assert change.destructive and "data folder is kept" in change.detail
    assert not any(c.destructive for c in plan.of_kind(ADD_SERVICE))


def test_a_required_database_is_not_a_removal(deploy):
    """A run adds the database an app needs; a file without it must not plan its removal."""
    from src.apps.loader import load_apps
    needs_db = next(k for k, a in load_apps().items() if a.required_database_type == "postgres")
    from src.utils.dependency_resolver import POSTGRES_KEY
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = [needs_db, POSTGRES_KEY]
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    plan = make_plan(_answer(deploy, (needs_db,)), snapshot(str(deploy)))
    assert plan.changes == []


def test_a_hand_edited_setting_is_shown_as_changing_back(deploy):
    plan = make_plan(_answer(deploy, tz="Europe/Paris"), snapshot(str(deploy)))
    assert [(c.kind, c.detail) for c in plan.changes] == [
        (CHANGE_SETTING, "change TZ from Europe/Berlin to Europe/Paris")]


def test_a_new_setting_and_an_unchanged_one(deploy):
    plan = make_plan(_answer(deploy, tz="Europe/Berlin", puid="1000", SONARR_PORT="18989"), snapshot(str(deploy)))
    assert [c.detail for c in plan.changes] == ["set SONARR_PORT to 18989"]


def test_secrets_never_appear_in_the_plan(deploy):
    state = snapshot(str(deploy))
    same = make_plan(_answer(deploy, http_password="pw-secret"), state)
    assert same.changes == []
    new = make_plan(_answer(deploy, http_password="brand-new-secret", NOTIFIARR_API_KEY="fresh-key"), state)
    assert sorted(c.target for c in new.changes) == ["HTTP_PASSWORD", "NOTIFIARR_API_KEY"]
    shown = "\n".join(format_plan(new))
    for secret in ("brand-new-secret", "fresh-key", "pw-secret", "db-secret"):
        assert secret not in shown
    assert make_plan(_answer(deploy, http_password="generate"), state).changes == []


def test_a_template_change_is_planned(deploy):
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["template_hash"] = "OLD"
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    plan = make_plan(_answer(deploy), snapshot(str(deploy)))
    assert _kinds(plan) == [(UPDATE_TEMPLATES, "templates")]


def test_a_first_deployment_is_all_additions(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    plan = make_plan(_answer(empty, ("sonarr", "radarr"), tz="UTC"), snapshot(str(empty)))
    assert _kinds(plan) == [(ADD_SERVICE, "radarr"), (ADD_SERVICE, "sonarr")]


def test_format_groups_the_changes(deploy):
    plan = make_plan(_answer(deploy, ("sonarr", "bazarr"), tz="Europe/Paris"), snapshot(str(deploy)))
    lines = format_plan(plan)
    assert lines.index("Will add:") < lines.index("Will remove:") < lines.index("Will change:")
    assert "  - add bazarr" in lines


# --- the --plan command -----------------------------------------------------------------------

def _tree(root):
    out = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(base, name)
            with open(p, "rb") as f:
                out.append((p, f.read(), os.stat(p).st_mtime_ns))
    return out


def _only_reads(docker):
    """True when the only docker calls were the read-only container listing."""
    return all(c.argv[1:3] == ["ps", "-a"] and "--filter" in c.argv for c in docker.calls)


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", *args])
    return dockersetup.run_plan(".")


def test_plan_exit_0_when_nothing_changes(deploy, monkeypatch, docker, capsys):
    before = _tree(deploy)
    assert _run(monkeypatch, "--plan") == 0
    assert "Nothing to change." in capsys.readouterr().out
    assert _tree(deploy) == before and _only_reads(docker)


def test_plan_exit_2_when_changes_are_pending_and_nothing_is_written(deploy, monkeypatch, docker, capsys):
    text = (deploy / "dockersetup.yml").read_text(encoding="utf-8")
    (deploy / "dockersetup.yml").write_text(text.replace("- radarr", "- bazarr"), encoding="utf-8")
    before = _tree(deploy)
    assert _run(monkeypatch, "--plan") == 2
    out = capsys.readouterr().out
    assert "add bazarr" in out and "remove radarr" in out
    assert _tree(deploy) == before and _only_reads(docker)


def test_plan_with_config_file_and_deploy_dir(deploy, tmp_path, monkeypatch, docker, capsys):
    cfg = tmp_path / "wanted.yml"
    cfg.write_text(f"deploy_dir: {deploy.as_posix()}\nselected_services: [sonarr, radarr]\nenv:\n  tz: Asia/Tokyo\n",
                   encoding="utf-8")
    assert _run(monkeypatch, "--plan", "--config", str(cfg)) == 2
    assert "change TZ from Europe/Berlin to Asia/Tokyo" in capsys.readouterr().out
    assert _run(monkeypatch, "--plan", "--deploy-dir", str(deploy)) == 0


@pytest.mark.parametrize("bad", ["missing", "not yaml: [", "unknown service"])
def test_plan_exit_1_on_errors(deploy, monkeypatch, docker, capsys, bad):
    target = deploy / "dockersetup.yml"
    if bad == "missing":
        target.unlink()
    elif bad == "unknown service":
        target.write_text(f"deploy_dir: {deploy.as_posix()}\nselected_services: [no-such-app]\n", encoding="utf-8")
    else:
        target.write_text(bad, encoding="utf-8")
    assert _run(monkeypatch, "--plan") == 1
    assert "[!]" in capsys.readouterr().out
    assert _only_reads(docker)


def test_main_routes_the_plan_flag_before_anything_else(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")  # no UAC prompt, no update check, whatever the routing does
    monkeypatch.setenv("DS_HEADLESS", "true")
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--plan"])
    # A dispatcher that ignored the flag would fall into the headless menu; make that a no-op.
    monkeypatch.setattr(dockersetup, "get_deployment_dir_interactive", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(dockersetup, "run_plan", lambda root: calls.append(root) or 2)
    with pytest.raises(SystemExit) as exc:
        dockersetup.main()
    assert exc.value.code == 2 and len(calls) == 1


# --- QC fixes: path values, removal wording, corrupt state, flag precedence --------------------

@pytest.mark.parametrize("env_value,file_value,changes", [
    ("D:/Media", "D:\\Media", 0),       # the GUI keeps backslashes as typed
    ("D:\\Media", "D:/Media", 0),       # a hand-edited .env
    ("D:/Media/", "D:/Media", 0),
    ("D:/Media", "D:/Media/", 0),
    ("D:/Media", "E:/Media", 1),
])
def test_datadrive_paths_compare_in_normalised_form(deploy, monkeypatch, docker, capsys, env_value, file_value, changes):
    env = (deploy / ".env").read_text(encoding="utf-8").replace("DATADRIVE=D:/Media", f"DATADRIVE={env_value}")
    (deploy / ".env").write_text(env, encoding="utf-8")
    cfg = deploy / "wanted.yml"
    cfg.write_text(f"deploy_dir: {deploy.as_posix()}\nselected_services: [sonarr, radarr]\n"
                   f"env:\n  datadrive: {json.dumps(file_value)}\n", encoding="utf-8")
    assert _run(monkeypatch, "--plan", "--config", str(cfg)) == (2 if changes else 0)


def test_removal_in_a_stack_that_stays_says_the_container_is_removed_on_restart(deploy):
    plan = make_plan(_answer(deploy, ("sonarr",)), snapshot(str(deploy)))
    (change,) = plan.of_kind(REMOVE_SERVICE)
    assert change.target == "radarr"
    assert "removed when stack 'media-pvr' is started again" in change.detail
    assert "data folder is kept" in change.detail
    assert "stops its container" not in change.detail


def test_removing_the_last_app_of_a_stack_says_the_run_retires_the_stack(deploy):
    md = json.loads((deploy / ".metadata.json").read_text(encoding="utf-8"))
    md["selected_services"] = ["sonarr", "radarr", "qbittorrent"]
    (deploy / ".metadata.json").write_text(json.dumps(md), encoding="utf-8")
    plan = make_plan(_answer(deploy, ("sonarr", "radarr")), snapshot(str(deploy)))
    (change,) = plan.of_kind(REMOVE_SERVICE)
    assert change.target == "qbittorrent"
    assert "stack 'downloaders' is then empty: the run stops it" in change.detail
    assert "stacks/.removed" in change.detail
    assert "does not stop the container" not in change.detail
    assert "data folder is kept" in change.detail


@pytest.mark.parametrize("content", ["{not json", "[1, 2]"])
def test_plan_exit_1_when_the_metadata_cannot_be_read(deploy, monkeypatch, docker, capsys, content):
    (deploy / ".metadata.json").write_text(content, encoding="utf-8")
    before = _tree(deploy)
    assert _run(monkeypatch, "--plan") == 1
    out = capsys.readouterr().out
    assert ".metadata.json could not be read" in out and "add sonarr" not in out
    assert _tree(deploy) == before


def test_account_names_are_private_in_the_plan(deploy):
    cfg = _answer(deploy, OPENVPN_USER="vpn-account-name", VPN_USER="other-account")
    plan = make_plan(cfg, snapshot(str(deploy)))
    shown = "\n".join(format_plan(plan))
    assert sorted(c.target for c in plan.changes) == ["OPENVPN_USER", "VPN_USER"]
    assert "vpn-account-name" not in shown and "other-account" not in shown
    assert all("(private; the value is not shown)" in c.detail for c in plan.changes)
    assert "secret" not in shown


def test_secret_names_are_labelled_secret_in_the_plan(deploy):
    plan = make_plan(_answer(deploy, http_password="brand-new-secret"), snapshot(str(deploy)))
    assert [c.detail for c in plan.changes] == ["change HTTP_PASSWORD (secret; the value is not shown)"]


def test_plan_wins_over_generate_config_and_writes_nothing(deploy, tmp_path, monkeypatch, docker):
    target = tmp_path / "sample.yml"
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--generate-config", str(target), "--plan"])
    monkeypatch.setattr(dockersetup, "run_generate_config",
                        lambda root: pytest.fail("--generate-config must not run together with --plan"))
    monkeypatch.setenv("TEST_MODE", "true")
    before = _tree(deploy)
    with pytest.raises(SystemExit) as exc:
        dockersetup.main()
    assert exc.value.code == 0
    assert not target.exists() and _tree(deploy) == before

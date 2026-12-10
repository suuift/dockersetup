"""Build-order step 11 of the apply design: `--purge` deletes the data of removed apps.

A removal keeps the data; only `--purge` deletes it: the app's appdata folder(s), found from its
compose template, and its named docker volumes. Never in a plan without the flag, its own
confirmation in the menu, `--yes` for an unattended run, and never outside <deploy>/appdata.
Tests use tmp folders and the scripted fake docker; nothing real is touched.
"""
import os
import sys

import pytest

import dockersetup
from src.modules.current_state import snapshot
from src.modules.plan import PURGE_DATA, REMOVE_SERVICE, format_plan, make_plan
from src.modules.purge import is_inside, purge_removed, purge_service, purge_targets
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker, records every call)
from tests.test_plan import _answer, _run, _tree, deploy  # noqa: F401  (deploy: fixture)


class FakeApp:
    def __init__(self, key, stack="media-pvr", template=None):
        self.key = key
        self.stack_group = stack
        self.template = template if template is not None else (
            f"  {key}:\n    image: x\n    volumes:\n      - $DOCKERDIR/appdata/{key}/config:/config\n")

    def get_compose_template(self):
        return self.template


DB_TEMPLATE = """  mydb:
    image: x
    volumes:
      - $DOCKERDIR/appdata/mydb-files:/files
      - mydb-data:/var/lib/data
      - shared-cache:/cache
    ports:
      - 1:1
"""
OTHER_TEMPLATE = """  other:
    image: x
    volumes:
      - $DOCKERDIR/appdata/other:/config
      - shared-cache:/cache
"""


@pytest.fixture
def populated(deploy):  # noqa: F811
    for name in ("sonarr", "radarr", "mydb-files"):
        folder = deploy / "appdata" / name / "config"
        folder.mkdir(parents=True)
        (folder / "app.db").write_text("data", encoding="utf-8")
    return deploy


def _volume_rms(docker):  # noqa: F811
    return [c.argv[3:] for c in docker.calls if c.argv[1:3] == ["volume", "rm"]]


# --- what belongs to an app --------------------------------------------------------------

def test_the_folder_comes_from_the_template_not_the_key():
    from src.apps.loader import load_apps
    apps = load_apps()
    assert purge_targets("sonarr", apps).dirs == ["sonarr"]
    assert purge_targets("qbittorrent", apps).dirs == ["qbit"]  # the app keeps its data in appdata/qbit
    assert purge_targets("sonarr", apps).stack == "media-pvr"


def test_a_folder_an_app_that_stays_also_uses_is_left_out():
    from src.apps.loader import load_apps
    apps = load_apps()
    npm = "npm plus (+goaccess)"
    # crowdsec only reads npm's log folder (a :ro mount), so it never targets appdata/npm
    assert purge_targets("crowdsec", apps).dirs == ["crowdsec"]
    assert purge_targets("crowdsec", apps, keep=[npm]).dirs == ["crowdsec"]
    # a rw folder two apps share is still left out when the other one stays
    both = "  {k}:\n    volumes:\n      - $DOCKERDIR/appdata/both:/x\n"
    shared = {k: FakeApp(k, template=both.format(k=k)) for k in ("a", "b")}
    assert purge_targets("a", shared, keep=["b"]).dirs == []


def test_crowdsec_purge_never_targets_npm_even_with_npm_unselected(populated, docker):
    from src.apps.loader import load_apps
    apps = load_apps()
    for folder in ("crowdsec", "npm"):
        (populated / "appdata" / folder / "logs").mkdir(parents=True)
    targets = purge_targets("crowdsec", apps, keep=[])  # npm is not selected, so not in keep either
    assert "npm" not in targets.dirs
    purge_service(str(populated), targets)
    assert (populated / "appdata" / "npm" / "logs").is_dir()
    assert not (populated / "appdata" / "crowdsec").exists()


def test_a_read_only_mount_is_not_owned_but_a_rw_one_is():
    template = ("  x:\n    volumes:\n      - $DOCKERDIR/appdata/other/logs:/l:ro\n"
                "      - ${DOCKERDIR}/appdata/mine:/m\n")
    assert purge_targets("x", {"x": FakeApp("x", template=template)}).dirs == ["mine"]


def test_a_folder_another_catalog_app_owns_is_never_targeted_even_when_unselected():
    theirs = "  other:\n    volumes:\n      - $DOCKERDIR/appdata/theirs:/c\n"
    mine = "  mine:\n    volumes:\n      - $DOCKERDIR/appdata/theirs:/c\n      - $DOCKERDIR/appdata/mine:/m\n"
    apps = {"mine": FakeApp("mine", template=mine), "other": FakeApp("other", template=theirs)}
    assert purge_targets("mine", apps, keep=[]).dirs == ["mine"]


def test_named_volumes_are_project_prefixed_and_shared_ones_stay():
    apps = {"mydb": FakeApp("mydb", "core", DB_TEMPLATE), "other": FakeApp("other", "core", OTHER_TEMPLATE)}
    alone = purge_targets("mydb", apps)
    assert alone.dirs == ["mydb-files"]
    assert alone.volumes == ["core_mydb-data", "core_shared-cache"]
    assert alone.services == ["mydb"]
    assert purge_targets("mydb", apps, keep=["other"]).volumes == ["core_mydb-data"]
    # another stack does not share the volume: compose prefixes it with its own project
    apps["other"].stack_group = "utilities"
    assert purge_targets("mydb", apps, keep=["other"]).volumes == ["core_mydb-data", "core_shared-cache"]


def test_an_app_without_an_appdata_reference_falls_back_to_its_key():
    apps = {"plain": FakeApp("plain", template="  plain:\n    image: x\n")}
    assert purge_targets("plain", apps).dirs == ["plain"]


# --- deleting ----------------------------------------------------------------------------

def test_purge_deletes_only_that_apps_data(populated, docker):
    apps = {"radarr": FakeApp("radarr")}
    purged, failed = purge_removed(str(populated), ["radarr"], apps=apps, keep=["sonarr"])
    assert (purged, failed) == (["radarr"], [])
    assert not (populated / "appdata" / "radarr").exists()
    assert (populated / "appdata" / "sonarr" / "config" / "app.db").read_text() == "data"
    assert (populated / ".env").is_file() and (populated / ".metadata.json").is_file()
    assert (populated / "appdata").is_dir()


def test_purge_removes_its_named_volumes_through_docker_volume_rm_only(populated, docker):
    apps = {"mydb": FakeApp("mydb", "core", DB_TEMPLATE)}
    purged, _ = purge_removed(str(populated), ["mydb"], apps=apps)
    assert purged == ["mydb"]
    assert not (populated / "appdata" / "mydb-files").exists()
    assert _volume_rms(docker) == [["core_mydb-data"], ["core_shared-cache"]]
    # nothing else mutating: no compose call at all, so never a `down -v`
    assert [c.argv[1] for c in docker.calls if c.argv[1] != "volume"] == ["ps"]


def test_purge_without_data_deletes_nothing_and_succeeds(populated, docker):
    purged, failed = purge_removed(str(populated), ["bazarr"], apps={"bazarr": FakeApp("bazarr")})
    assert (purged, failed) == (["bazarr"], [])
    assert (populated / "appdata" / "sonarr").is_dir() and (populated / "appdata" / "radarr").is_dir()


def test_nothing_is_deleted_while_the_container_still_runs(populated, docker):
    docker.containers = [("media-pvr", "radarr", "running", "radarr")]
    lines = []
    purged, failed = purge_removed(str(populated), ["radarr"], apps={"radarr": FakeApp("radarr")},
                                   progress_cb=lines.append)
    assert (purged, failed) == ([], ["radarr"])
    assert (populated / "appdata" / "radarr" / "config" / "app.db").is_file()
    assert any("still running" in line for line in lines) and _volume_rms(docker) == []


def test_nothing_is_deleted_when_docker_cannot_be_asked(populated, docker):
    docker.daemon_down()
    purged, failed = purge_removed(str(populated), ["radarr"], apps={"radarr": FakeApp("radarr")})
    assert (purged, failed) == ([], ["radarr"])
    assert (populated / "appdata" / "radarr" / "config" / "app.db").is_file()


def test_an_app_that_is_still_selected_is_never_purged(populated, docker):
    lines = []
    purged, failed = purge_removed(str(populated), ["sonarr"], apps={"sonarr": FakeApp("sonarr")},
                                   keep=["sonarr"], progress_cb=lines.append)
    assert (purged, failed) == ([], ["sonarr"])
    assert (populated / "appdata" / "sonarr" / "config" / "app.db").is_file()


# --- staying inside the deploy folder ---------------------------------------------------

def test_is_inside_is_strict_and_resolves_dots(tmp_path):
    root = tmp_path / "appdata"
    (root / "a").mkdir(parents=True)
    assert is_inside(str(root), str(root / "a"))
    assert not is_inside(str(root), str(root))                     # the root itself is never deleted
    assert not is_inside(str(root), str(root / ".." / "elsewhere"))
    assert not is_inside(str(root), str(tmp_path))


def test_a_name_that_leaves_appdata_is_refused(populated, docker):
    outside = populated.parent / "keepme"
    outside.mkdir()
    (outside / "f.txt").write_text("precious", encoding="utf-8")
    from src.modules.purge import PurgeTargets
    for bad in ("../../keepme", "..", ".", "/", "a/../../..", str(outside)):
        lines = []
        assert purge_service(str(populated), PurgeTargets("x", "media-pvr", dirs=[bad]), lines.append) in (True, False)
    assert (outside / "f.txt").read_text() == "precious"
    assert (populated / "appdata" / "sonarr").is_dir() and (populated / "appdata" / "radarr").is_dir()


def test_a_folder_that_is_a_link_to_outside_is_refused(populated, docker):
    outside = populated.parent / "linked-target"
    outside.mkdir()
    (outside / "f.txt").write_text("precious", encoding="utf-8")
    link = populated / "appdata" / "linked"
    try:
        os.symlink(str(outside), str(link), target_is_directory=True)
    except (OSError, NotImplementedError):
        try:  # a Windows junction needs no privilege (and no process)
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        except (ImportError, OSError, AttributeError):
            pytest.skip("this account cannot create links")
    from src.modules.purge import PurgeTargets
    lines = []
    assert purge_service(str(populated), PurgeTargets("linked", "media-pvr", dirs=["linked"]), lines.append) is False
    assert (outside / "f.txt").read_text() == "precious"
    assert any("refused to delete" in line for line in lines)


# --- the plan ---------------------------------------------------------------------------

def test_a_plan_without_the_flag_never_mentions_deleting_data(populated):
    plan = make_plan(_answer(populated, ("sonarr",)), snapshot(str(populated)))
    assert [c.kind for c in plan.changes] == [REMOVE_SERVICE]
    assert plan.of_kind(PURGE_DATA) == []
    assert "purge" not in "\n".join(format_plan(plan)).lower() and "delete" not in "\n".join(format_plan(plan)).lower()


def test_a_plan_with_the_flag_lists_the_data_of_each_removed_app(populated):
    plan = make_plan(_answer(populated, ("sonarr",)), snapshot(str(populated)), purge=True)
    (change,) = plan.of_kind(PURGE_DATA)
    assert change.target == "radarr" and change.destructive
    assert change.detail == "delete the data of radarr: appdata/radarr"
    shown = format_plan(plan)
    assert "Will delete (--purge):" in shown and "  - delete the data of radarr: appdata/radarr" in shown
    assert not any("data folder is kept" in line for line in shown)
    # nothing removed, nothing to purge
    assert make_plan(_answer(populated), snapshot(str(populated)), purge=True).changes == []


def test_plan_command_with_the_flag_deletes_nothing(populated, monkeypatch, docker, capsys):
    text = (populated / "dockersetup.yml").read_text(encoding="utf-8")
    (populated / "dockersetup.yml").write_text(text.replace("  - radarr\n", ""), encoding="utf-8")
    before = _tree(populated)
    assert _run(monkeypatch, "--plan", "--purge") == 2
    assert "delete the data of radarr: appdata/radarr" in capsys.readouterr().out
    assert _tree(populated) == before and _volume_rms(docker) == []
    assert _run(monkeypatch, "--plan") == 2
    assert "delete the data" not in capsys.readouterr().out


# --- unattended and menu ----------------------------------------------------------------

def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", *args])


def test_purge_allowed_does_nothing_without_the_flag(populated, monkeypatch):
    _argv(monkeypatch, "--config", "x.yml")
    assert dockersetup.purge_allowed(_answer(populated, ("sonarr",)), assume_yes=False) == (True, [])


def test_a_headless_purge_without_yes_is_refused_and_names_the_apps(populated, monkeypatch):
    _argv(monkeypatch, "--config", "x.yml", "--purge")
    lines = []
    assert dockersetup.purge_allowed(_answer(populated, ("sonarr",)), assume_yes=False, out=lines.append) == (False, [])
    text = "\n".join(lines)
    assert "radarr" in text and "--yes" in text and "permanently delete" in text


def test_a_headless_purge_with_yes_returns_the_removed_apps(populated, monkeypatch):
    _argv(monkeypatch, "--config", "x.yml", "--purge", "--yes")
    assert dockersetup.purge_allowed(_answer(populated, ("sonarr",)), assume_yes=True) == (True, ["radarr"])


def test_the_flag_with_nothing_removed_needs_no_yes(populated, monkeypatch):
    _argv(monkeypatch, "--config", "x.yml", "--purge")
    assert dockersetup.purge_allowed(_answer(populated), assume_yes=False) == (True, [])


def test_the_flag_fails_closed_when_the_state_cannot_be_read(populated, monkeypatch):
    (populated / ".metadata.json").write_text("{not json", encoding="utf-8")
    _argv(monkeypatch, "--config", "x.yml", "--purge", "--yes")
    lines = []
    assert dockersetup.purge_allowed(_answer(populated, ("sonarr",)), assume_yes=True, out=lines.append) == (False, [])
    assert "could not determine" in "\n".join(lines)


@pytest.fixture
def applied(monkeypatch):
    calls = []
    monkeypatch.setattr(dockersetup, "_run_answer", lambda answer, **k: calls.append(k) or 0)
    return calls


def _config(deploy, services):
    path = deploy / "wanted.yml"
    path.write_text(f"deploy_dir: {deploy.as_posix()}\nselected_services: [{', '.join(services)}]\n", encoding="utf-8")
    return str(path)


def test_config_without_yes_applies_nothing_for_a_purge(populated, monkeypatch, applied):
    _argv(monkeypatch, "--config", "x.yml", "--purge")
    assert dockersetup.run_unattended(_config(populated, ["sonarr"]), ".") == 1
    assert applied == []


def test_config_with_purge_and_yes_hands_the_removed_apps_to_the_run(populated, monkeypatch, applied):
    _argv(monkeypatch, "--config", "x.yml", "--purge", "--yes")
    assert dockersetup.run_unattended(_config(populated, ["sonarr"]), ".") == 0
    assert applied == [{"purge": ["radarr"]}]


def test_config_with_yes_but_no_purge_flag_purges_nothing(populated, monkeypatch, applied):
    _argv(monkeypatch, "--config", "x.yml", "--yes")
    assert dockersetup.run_unattended(_config(populated, ["sonarr"]), ".") == 0
    assert applied == [{"purge": []}]


def test_the_menu_asks_for_the_purge_separately_and_defaults_to_keeping_the_data():
    asked, lines = [], []
    assert dockersetup.confirm_purge(["radarr"], confirm=lambda m: asked.append(m) or False, out=lines.append) == []
    assert len(asked) == 1 and any("permanently deletes" in line and "radarr" in line for line in lines)
    assert dockersetup.confirm_purge(["radarr", "bazarr"], confirm=lambda m: True, out=lines.append) == ["radarr", "bazarr"]
    asked.clear()
    assert dockersetup.confirm_purge([], confirm=lambda m: asked.append(m) or True, out=lines.append) == []
    assert asked == []  # nothing dropped, nothing to ask


def test_the_run_deletes_the_data_after_the_stacks_are_applied(populated, monkeypatch, docker):
    """_run_answer with the host phases replaced: the data is still there while the stacks are
    applied and gone afterwards, and the other app's data is untouched."""
    order = []
    radarr = populated / "appdata" / "radarr"
    for module, attr, result in (("preflight", "run_system_preflight", True), ("deploy_preflight", "run_deploy_preflight", True),
                                 ("env_wizard", "configure_environment", True), ("directories", "setup_directories", True),
                                 ("network", "setup_networks", True), ("compose_build", "build_compose_stacks", True),
                                 ("answer_file", "write_setup_file", True), ("auto_configure", "auto_stitch_services", True),
                                 ("verify_deploy", "run_verification", {"summary": "PASS"})):
        monkeypatch.setattr(f"src.modules.{module}.{attr}", lambda *a, _r=result, **k: _r)

    def deploy_stacks():
        order.append(("deploy", radarr.exists()))
        return True
    monkeypatch.setattr("src.modules.deploy_start.deploy_stacks", deploy_stacks)
    assert dockersetup._run_answer(_answer(populated, ("sonarr",)), purge=["radarr"]) == 0
    assert order == [("deploy", True)]
    assert not radarr.exists()
    assert (populated / "appdata" / "sonarr" / "config" / "app.db").is_file()


def test_a_run_without_purge_keeps_the_data(populated, monkeypatch, docker):
    for module, attr, result in (("preflight", "run_system_preflight", True), ("deploy_preflight", "run_deploy_preflight", True),
                                 ("env_wizard", "configure_environment", True), ("directories", "setup_directories", True),
                                 ("network", "setup_networks", True), ("compose_build", "build_compose_stacks", True),
                                 ("answer_file", "write_setup_file", True), ("auto_configure", "auto_stitch_services", True),
                                 ("verify_deploy", "run_verification", {"summary": "PASS"}),
                                 ("deploy_start", "deploy_stacks", True)):
        monkeypatch.setattr(f"src.modules.{module}.{attr}", lambda *a, _r=result, **k: _r)
    assert dockersetup._run_answer(_answer(populated, ("sonarr",))) == 0
    assert (populated / "appdata" / "radarr" / "config" / "app.db").is_file()


def test_a_purge_that_fails_makes_the_run_exit_1(populated, monkeypatch, docker):
    docker.containers = [("media-pvr", "radarr", "running", "radarr")]  # the removal did not stop it
    for module, attr, result in (("preflight", "run_system_preflight", True), ("deploy_preflight", "run_deploy_preflight", True),
                                 ("env_wizard", "configure_environment", True), ("directories", "setup_directories", True),
                                 ("network", "setup_networks", True), ("compose_build", "build_compose_stacks", True),
                                 ("answer_file", "write_setup_file", True), ("auto_configure", "auto_stitch_services", True),
                                 ("verify_deploy", "run_verification", {"summary": "PASS"}),
                                 ("deploy_start", "deploy_stacks", True)):
        monkeypatch.setattr(f"src.modules.{module}.{attr}", lambda *a, _r=result, **k: _r)
    assert dockersetup._run_answer(_answer(populated, ("sonarr",)), purge=["radarr"]) == 1
    assert (populated / "appdata" / "radarr" / "config" / "app.db").is_file()

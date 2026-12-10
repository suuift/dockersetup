"""Interactive menu [1] with --purge: the wiring of the two confirmations and the purge step.

Closes the step-11 gap: `confirm_purge` and `_purge_removed_data` were tested alone, not as the
menu calls them. Drives main() --cli --purge over a deployment with scripted prompts, the pipeline
phases replaced by recorders and the real purge step on a tmp folder with the fake docker.
The purge must come after the stacks are applied (deploy_stacks), only for apps the user confirmed,
and never without --purge.
"""
import os
import sys

import pytest

import dockersetup
from tests.scripted_docker import docker  # noqa: F401  (fixture: no real docker, records every call)
from tests.test_menu_confirm import _Ans, _main, menu  # noqa: F401  (fixtures and driver)
from tests.test_plan import deploy  # noqa: F401  (fixture)


@pytest.fixture
def run(menu, monkeypatch, docker):  # noqa: F811
    """The menu run with every phase a recorder; `order` is the sequence of calls."""
    monkeypatch.delenv("DS_HEADLESS", raising=False)
    deploy_dir = menu["deploy"]
    data = deploy_dir / "appdata" / "jellyfin" / "config"  # jellyfin is dropped by the Minimal tier
    data.mkdir(parents=True)
    (data / "jellyfin.db").write_text("watch history", encoding="utf-8")
    order = []

    def phase(name, result=True):
        monkeypatch.setattr(f"src.modules.{name[0]}.{name[1]}", lambda *a, **k: order.append(name[1]) or result)

    monkeypatch.setattr("src.modules.deploy_preflight.run_deploy_preflight", lambda *a, **k: order.append("preflight") or True)
    for name in (("env_wizard", "configure_environment"), ("directories", "setup_directories"),
                 ("network", "setup_networks"), ("compose_build", "build_compose_stacks"),
                 ("deploy_start", "deploy_stacks"), ("auto_configure", "auto_stitch_services"),
                 ("verify_deploy", "run_verification")):
        phase(name, result={"summary": "PASS"} if name[1] == "run_verification" else True)
    real_purge = dockersetup._purge_removed_data

    def purge(d_dir, keys):
        order.append(("purge", list(keys)))
        return real_purge(d_dir, keys)

    monkeypatch.setattr(dockersetup, "_purge_removed_data", purge)
    menu.update(order=order, data=data, answers=[])

    def answer(message, default=True):
        menu["asked"].append(message)
        return menu["answers"].pop(0) if menu["answers"] else False

    monkeypatch.setattr(dockersetup, "safe_confirm", answer)
    import questionary
    monkeypatch.setattr(questionary, "password", lambda *a, **k: _Ans(""))  # the post-run Seerr key prompt: skip
    return menu


def test_a_confirmed_purge_runs_after_the_stacks_are_applied_and_deletes_the_data(run, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--purge"])
    run["answers"] = [True, True]  # remove the dropped app, then delete its data too
    _main()
    assert [m for m in run["asked"] if "Apply this plan" in m] and [m for m in run["asked"] if "Delete the data" in m]
    order = run["order"]
    assert ("purge", ["jellyfin"]) in order
    assert order.index("deploy_stacks") < order.index(("purge", ["jellyfin"])) < order.index("auto_stitch_services")
    assert not run["data"].exists()  # the real purge step ran on the tmp folder


def test_declining_the_purge_keeps_the_data_and_never_calls_the_purge_step(run, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--purge"])
    run["answers"] = [True, False]  # remove the app, keep its data
    _main()
    assert "deploy_stacks" in run["order"]
    assert not [o for o in run["order"] if isinstance(o, tuple)]
    assert (run["data"] / "jellyfin.db").read_text(encoding="utf-8") == "watch history"


def test_declining_the_removal_never_asks_about_the_purge(run, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli", "--purge"])
    run["answers"] = [False]
    _main()
    assert not [m for m in run["asked"] if "Delete the data" in m]
    assert "deploy_stacks" not in run["order"]
    assert (run["data"] / "jellyfin.db").exists()


def test_without_the_flag_the_menu_does_not_ask_and_does_not_purge(run, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli"])
    run["answers"] = [True, True]
    _main()
    assert not [m for m in run["asked"] if "Delete the data" in m]
    assert not [o for o in run["order"] if isinstance(o, tuple)]
    assert (run["data"] / "jellyfin.db").exists()


def test_the_menu_stamps_the_run_start_before_the_first_step(run, monkeypatch):
    """Without the stamp, "written during this run" is judged against the process start."""
    monkeypatch.setattr(sys, "argv", ["dockersetup.py", "--cli"])
    monkeypatch.setattr("src.modules.auto_configure.mark_run_start", lambda: run["order"].append("mark_run_start"))
    monkeypatch.setattr("src.modules.preflight.run_system_preflight", lambda *a, **k: run["order"].append("system_preflight"))
    run["answers"] = [True]
    _main()
    order = run["order"]
    assert order.count("mark_run_start") == 1
    assert order.index("mark_run_start") < order.index("system_preflight") < order.index("deploy_stacks")

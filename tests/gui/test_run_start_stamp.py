"""GUI: every deploy stamps its own start (the window stays open across deploys, so the process
start would make a file edited between two deploys look like it was written during the second)."""
import src.gui as gui
from tests.gui.test_manual_checklist import Entry, deploy


def test_each_deploy_stamps_the_run_start_before_the_first_step(tk_root, make_controller, guarded_tk, monkeypatch):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")}, selected=("sonarr",))
    monkeypatch.setattr(gui, "mark_run_start", lambda: ctl.phases_run.append("mark_run_start"))

    deploy(tk_root, ctl)
    deploy(tk_root, ctl)

    assert ctl.phases_run.count("mark_run_start") == 2
    assert ctl.phases_run[0] == "mark_run_start"
    assert ctl.phases_run.index("mark_run_start") < ctl.phases_run.index("run_system_preflight")

"""The GUI deploy detects the GPU itself (it never runs the CLI's deploy preflight),
without a prompt, before the compose files are built."""
import src.gui as gui
from tests.gui.test_manual_checklist import Entry, deploy


def test_gui_deploy_runs_gpu_detection_non_interactively_before_the_compose_build(
        tk_root, make_controller, guarded_tk, monkeypatch):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    calls = []
    monkeypatch.setattr(gui, "configure_hw_transcoding",
                        lambda services, **kw: calls.append((list(services), kw)) or "")
    monkeypatch.setattr(gui, "build_compose_stacks", lambda *a, **k: calls.append("compose") or True)
    deploy(tk_root, ctl)
    assert [c for c in calls if c == "compose"] and calls[-1] == "compose"
    assert calls[0][1] == {"interactive": False}
    guarded_tk.assert_clean()

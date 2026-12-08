"""Summary page: the "Export Config" button (SummaryFrame.export_config) and
the Service Status tab's "Re-run Verification" button
(SummaryFrame.rerun_verification).

The real SummaryFrame is built on the withdrawn Tk root with the main-thread
guard installed, so a Tk call made from the verification worker thread fails
the test. Docker is the scripted fake; the save dialog and message boxes are
patched. Nothing is shown and nothing reaches real docker.
"""

import gc
import os
import threading
from tkinter import filedialog
from types import SimpleNamespace
from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from tests.gui.helpers import FakeController, walk
from tests.gui.main_thread_guard import run_loop_until


@pytest.fixture
def summary(tk_root, guarded_tk, fake_docker):
    from src.gui.summary_frame import SummaryFrame
    from src.utils.state import set_metadata

    set_metadata({"selected_services": ["sonarr", "radarr"]})
    ctrl = FakeController(tk_root, [])
    ctrl.destroy = MagicMock()  # the "Done & Exit" command; never close the shared root
    frame = SummaryFrame(tk_root, ctrl)
    frame.build_status_tab(frame.tab_status)  # "Export Config" sits in the Service Status tab's button bar
    yield frame
    frame.destroy()


def _button(root, text):
    return next(w for w in walk(root) if isinstance(w, ctk.CTkButton) and w.cget("text") == text)


# ---------------------------------------------------------------------------
# Export Config
# ---------------------------------------------------------------------------


def test_export_config_button_writes_answer_file_from_state_and_env(
        summary, guarded_tk, isolated_deploy, monkeypatch, tmp_path):
    (isolated_deploy / ".env").write_text("# comment\nTZ=Europe/Paris\nPUID=1234\n", encoding="utf-8")
    out = tmp_path / "exported" / "answers.yml"
    out.parent.mkdir()
    asked = {}

    def fake_dialog(**kwargs):
        asked.update(kwargs)
        return str(out)
    monkeypatch.setattr(filedialog, "asksaveasfilename", fake_dialog)

    _button(summary, "Export Config").invoke()

    text = out.read_text(encoding="utf-8")
    assert "selected_services:" in text and "  - sonarr" in text and "  - radarr" in text
    assert "tz: Europe/Paris" in text
    assert 'puid: "1234"' in text
    assert asked["initialfile"] == "dockersetup-config.yml"
    assert os.path.normpath(asked["initialdir"]) == os.path.normpath(str(isolated_deploy))
    kind, title, message = guarded_tk.messages[-1]
    assert (kind, title) == ("showinfo", "Config Exported")
    assert out.name in message and "secrets" in message
    guarded_tk.assert_clean()


def test_export_config_without_env_file_uses_defaults(summary, guarded_tk, monkeypatch, tmp_path):
    out = tmp_path / "answers.yml"
    from src.modules import env_wizard
    monkeypatch.setattr(env_wizard, "detect_timezone", lambda: "Pacific/Auckland")
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **k: str(out))
    summary.export_config()
    text = out.read_text(encoding="utf-8")
    # no deployment: the recommended preset and the zone detected on this machine
    assert "  - sonarr" in text and "tz: Pacific/Auckland" in text
    assert [m[0] for m in guarded_tk.messages] == ["showinfo"]


def test_export_config_cancelled_dialog_writes_nothing(summary, guarded_tk, isolated_deploy, monkeypatch):
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **k: "")
    summary.export_config()
    assert guarded_tk.messages == []
    assert not (isolated_deploy / "dockersetup-config.yml").exists()


def test_export_config_failure_shows_error_box(summary, guarded_tk, monkeypatch, tmp_path):
    from src.modules import answer_file

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **k: str(tmp_path / "x.yml"))
    monkeypatch.setattr(answer_file, "generate_sample_config", boom)
    summary.export_config()
    kind, title, message = guarded_tk.messages[-1]
    assert (kind, title) == ("showerror", "Export Failed")
    assert "disk full" in message


# ---------------------------------------------------------------------------
# Re-run Verification
# ---------------------------------------------------------------------------


def test_rerun_verification_runs_verify_and_rebuilds_the_status_tab(
        tk_root, summary, guarded_tk, monkeypatch):
    from src.modules import verify_deploy
    from src.utils.state import get_metadata, set_metadata

    set_metadata({"selected_services": []})  # nothing to probe: no network, no docker
    calls = []
    real = verify_deploy.run_verification

    def spy(*a, **k):
        calls.append((a, k))
        return real(*a, **k)
    monkeypatch.setattr(verify_deploy, "run_verification", spy)

    summary.build_status_tab(summary.tab_status)
    old = summary.btn_rerun_verify
    assert old.cget("text") == "Re-run Verification"
    assert "last_verification" not in get_metadata()

    old.invoke()
    assert old.cget("text") == "Verifying..." and old.cget("state") == "disabled"
    run_loop_until(tk_root, lambda: summary.btn_rerun_verify is not old, timeout=10)

    assert calls == [((), {"print_report": False})]
    assert get_metadata()["last_verification"]["summary"] == "FAIL"  # zero services is never a PASS
    new = summary.btn_rerun_verify
    assert new.cget("text") == "Re-run Verification" and new.cget("state") == "normal"
    assert [m for m in guarded_tk.messages if m[0] == "showerror"] == []
    guarded_tk.assert_clean()


def test_rerun_verification_failure_reports_error_and_restores_button(
        tk_root, summary, guarded_tk, monkeypatch):
    from src.modules import verify_deploy

    def boom(*a, **k):
        raise RuntimeError("probe exploded")
    monkeypatch.setattr(verify_deploy, "run_verification", boom)

    summary.build_status_tab(summary.tab_status)
    old = summary.btn_rerun_verify
    old.invoke()
    run_loop_until(tk_root, lambda: summary.btn_rerun_verify is not old, timeout=10)

    errors = [m for m in guarded_tk.messages if m[0] == "showerror"]
    assert len(errors) == 1
    assert errors[0][1] == "Verification Failed"
    assert "probe exploded" in errors[0][2]
    assert summary.btn_rerun_verify.cget("state") == "normal"
    guarded_tk.assert_clean()


def test_rerun_verification_collects_garbage_on_the_main_thread_before_the_worker_starts(
        tk_root, summary, guarded_tk, monkeypatch):
    """Fonts of widgets destroyed by earlier tab rebuilds are finalised by the
    cyclic GC, and CTkFont.__del__ calls Tk. Whether that lands on the worker
    thread depends on allocation timing, so assert the cause instead: a
    gc.collect() on the main thread before the worker thread is started."""
    from src.gui import summary_frame
    from src.modules import verify_deploy
    from src.utils.state import set_metadata

    set_metadata({"selected_services": []})  # nothing to probe: no network, no docker
    events = []
    real_collect = gc.collect

    def spy_collect(*a, **k):
        events.append(("gc.collect", threading.current_thread()))
        return real_collect(*a, **k)

    class SpyThread(threading.Thread):
        def start(self):
            events.append(("thread.start", threading.current_thread()))
            super().start()

    monkeypatch.setattr(gc, "collect", spy_collect)
    monkeypatch.setattr(summary_frame, "threading", SimpleNamespace(Thread=SpyThread))
    monkeypatch.setattr(verify_deploy, "run_verification", lambda *a, **k: None)

    old = summary.btn_rerun_verify
    old.invoke()
    run_loop_until(tk_root, lambda: summary.btn_rerun_verify is not old, timeout=10)

    kinds = [kind for kind, _ in events]
    assert "thread.start" in kinds
    before_start = events[:kinds.index("thread.start")]
    assert before_start, "gc.collect() must run before the worker thread is started"
    assert all(kind == "gc.collect" and thread is threading.main_thread() for kind, thread in before_start)
    guarded_tk.assert_clean()


def test_export_config_button_is_not_in_the_bottom_bar_with_done_and_exit(summary):
    """The bottom bar (topology / force update / uninstall + Done & Exit) has no
    room for a fourth button at the default window width: Export Config shares
    the Service Status tab's button bar with Re-run Verification instead."""
    bottom_bar = summary.btn_diagram.master
    assert summary.btn_export_config not in list(walk(bottom_bar))
    assert summary.btn_export_config.master is summary.btn_rerun_verify.master
    assert summary.btn_export_config.pack_info()["side"] == "left"

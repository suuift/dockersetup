"""Full Reset when the wipe itself raises: the worker's except handler must
hand the error text to the Tk-thread callback it schedules with after().
The callback runs after the handler has exited, when Python has already
deleted the `except ... as e` name, so a lambda that closes over `e` dies with
NameError and the user never sees the "Reset Failed" box (and the progress
dialog stays up)."""

import tkinter as tk

from tests.gui.main_thread_guard import run_loop_until


def test_reset_failure_dialog_shows_the_error_and_closes_progress(
        tk_root, make_controller, guarded_tk, fake_docker, isolated_deploy, monkeypatch):
    import src.gui as gui

    def boom(d_dir, log=None):
        raise RuntimeError("disk exploded")

    monkeypatch.setattr(gui, "wipe_deployment", boom)
    callback_errors = []
    monkeypatch.setattr(tk_root, "report_callback_exception",
                        lambda exc, val, tb: callback_errors.append(val), raising=False)

    def own_errors():
        # CTkToplevel's own deferred Windows titlebar callback
        # (_revert_withdraw_after_windows_set_titlebar_color) raises TclError
        # "bad window path name" when the dialog is destroyed within a few ms
        # of being created, as it is here because the wipe fails instantly.
        # That is a customtkinter timing quirk (it flaked this test about one
        # run in ten in random order), not what is under test: only look at
        # what the reset callback itself raises.
        return [e for e in callback_errors if not isinstance(e, tk.TclError)]

    ctl = make_controller()
    ctl.run_full_reset(str(isolated_deploy))
    run_loop_until(
        tk_root,
        lambda: own_errors() or any(k == "showerror" for k, _, _ in guarded_tk.messages[1:]),
        timeout=10.0)

    assert own_errors() == []
    kind, title, message = guarded_tk.messages[-1]
    assert (kind, title) == ("showerror", "Reset Failed")
    assert "disk exploded" in message
    assert ctl.open_dialogs() == []  # progress dialog closed
    guarded_tk.assert_clean()

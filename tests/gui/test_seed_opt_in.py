"""GUI seed opt-in: the Environment page's "Seed recommended free indexers &
auto-download lists" checkbox, its persistence in state, and its hand-off to
src.apps.stitch_helpers.get_seed_opt_in().

The GUI always runs with DS_HEADLESS=true, so without the hand-off
get_seed_opt_in() would answer True for every GUI deploy and the user could
never opt out. Frames are real on a withdrawn Tk root; docker is the scripted
fake and the deploy phases are recorders (see tests/gui/conftest.py).
"""

import os

import customtkinter as ctk
import pytest

from src.apps import stitch_helpers
from src.gui import env_frame as ef
from src.utils import state
from tests.gui.helpers import FakeController, walk
from tests.gui.test_manual_checklist import Entry, deploy

SEED_TEXT = "Seed recommended free indexers & auto-download lists"


@pytest.fixture
def make_env_frame(tk_root, monkeypatch):
    created = []
    monkeypatch.setattr(ef, "load_apps", lambda: {})
    monkeypatch.setattr(ef, "detect_timezone", lambda: "Europe/Paris")

    def _make(saved_metadata=None):
        if saved_metadata is not None:
            state.set_metadata(saved_metadata)
        frame = ef.EnvFrame(tk_root, FakeController(tk_root, [], ()))
        created.append(frame)
        frame.build_dynamic_env_fields()
        return frame

    yield _make
    for f in created:
        f.destroy()


def _seed_checkbox(frame):
    return next(w for w in walk(frame.env_scroll)
                if isinstance(w, ctk.CTkCheckBox) and w.cget("text") == SEED_TEXT)


@pytest.fixture
def clean_seed_env(monkeypatch):
    monkeypatch.delenv("DS_SEED_OPT_IN", raising=False)
    monkeypatch.setenv("DS_HEADLESS", "true")  # what DockerSetupGUI sets at startup


# ---------------------------------------------------------------------------
# what a GUI deploy does without the hand-off (the reason it exists)
# ---------------------------------------------------------------------------


def test_headless_get_seed_opt_in_ignores_env_so_the_gui_must_set_it_explicitly(clean_seed_env, monkeypatch):
    monkeypatch.setenv("DS_SEED_OPT_IN", "false")
    assert stitch_helpers.get_seed_opt_in() is True  # headless wins over the env var
    stitch_helpers._seed_opt_in_cache = None
    stitch_helpers.set_seed_opt_in(False)
    assert stitch_helpers.get_seed_opt_in() is False
    assert os.environ["DS_SEED_OPT_IN"] == "false"
    stitch_helpers.set_seed_opt_in(True)
    assert stitch_helpers.get_seed_opt_in() is True
    assert os.environ["DS_SEED_OPT_IN"] == "true"


# ---------------------------------------------------------------------------
# the checkbox
# ---------------------------------------------------------------------------


def test_checkbox_defaults_to_on(make_env_frame):
    frame = make_env_frame()
    assert frame.var_seed_opt_in.get() is True
    assert _seed_checkbox(frame).get() == 1


def test_checkbox_restores_a_saved_opt_out(make_env_frame):
    frame = make_env_frame({"seed_opt_in": False})
    assert frame.var_seed_opt_in.get() is False
    assert _seed_checkbox(frame).get() == 0


# ---------------------------------------------------------------------------
# persistence and hand-off to the deploy pipeline
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ticked", [True, False])
def test_deploy_hands_the_checkbox_value_to_the_stitching_helpers(
        tk_root, make_controller, guarded_tk, clean_seed_env, ticked):
    import tkinter as tk

    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    ctl.env_frame.var_seed_opt_in = tk.BooleanVar(master=ctl, value=ticked)
    deploy(tk_root, ctl)
    assert state.get_metadata()["seed_opt_in"] is ticked
    assert os.environ["DS_SEED_OPT_IN"] == ("true" if ticked else "false")
    assert stitch_helpers.get_seed_opt_in() is ticked
    guarded_tk.assert_clean()


def test_deploy_without_the_checkbox_keeps_seeding_on(
        tk_root, make_controller, guarded_tk, clean_seed_env):
    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    assert not hasattr(ctl.env_frame, "var_seed_opt_in")
    deploy(tk_root, ctl)
    assert state.get_metadata()["seed_opt_in"] is True
    assert stitch_helpers.get_seed_opt_in() is True


def test_second_deploy_in_one_session_picks_up_the_changed_choice(
        tk_root, make_controller, guarded_tk, clean_seed_env):
    import tkinter as tk

    ctl = make_controller({"HTTP_PASSWORD": Entry("pw")})
    var = ctl.env_frame.var_seed_opt_in = tk.BooleanVar(master=ctl, value=True)
    deploy(tk_root, ctl)
    assert stitch_helpers.get_seed_opt_in() is True  # now cached
    var.set(False)
    deploy(tk_root, ctl)
    assert stitch_helpers.get_seed_opt_in() is False

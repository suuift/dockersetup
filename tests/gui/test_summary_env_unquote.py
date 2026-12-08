"""fix/rerun-safety: the Summary page's manual-token fields show the .env value
as read_env_file reads it (quotes and inline comments removed), not the raw line."""
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    d = tmp_path / "deploy"
    d.mkdir()
    monkeypatch.setenv("DEPLOY_DIR", str(d))
    return d


def test_summary_manual_token_field_shows_the_unquoted_token(deploy, monkeypatch, tk_root, guarded_tk, fake_docker):
    import customtkinter as ctk
    from src.gui.summary_frame import SummaryFrame
    from tests.gui.helpers import FakeController, walk

    (deploy / ".env").write_text('PLEX_TOKEN="tok #1"\nJELLYFIN_KEY=abc # note\n', encoding="utf-8")
    monkeypatch.setattr("src.gui.summary_frame.get_metadata", lambda: {"selected_services": ["plex", "jellyfin"]})
    ctrl = FakeController(tk_root, [])
    ctrl.destroy = MagicMock()  # the "Done & Exit" command; never close the shared root
    frame = SummaryFrame(tk_root, ctrl)
    tab = ctk.CTkFrame(tk_root)
    try:
        frame.build_widgets_tab(tab)
        shown = sorted(w.get() for w in walk(tab) if isinstance(w, ctk.CTkEntry))
        assert shown == ["abc", "tok #1"]
    finally:
        tab.destroy()
        frame.destroy()

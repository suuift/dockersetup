"""Summary page, Service Status tab: how the last-verification section, the
Action Needed panel and the per-service table stack in the scroll area, and
the proxy links in the table.

The real SummaryFrame is built on the withdrawn Tk root with the main-thread
guard installed; docker is the scripted fake. Nothing is shown.
"""

from unittest.mock import MagicMock

import customtkinter as ctk
import pytest

from tests.gui.helpers import FakeController, walk

VERIFICATION = {
    "summary": "PARTIAL",
    "counts": {"ok": 1, "warn": 1, "fail": 0, "info": 0, "total": 2},
    "services": [
        {"service": "sonarr", "status": "ok", "reason": "HTTP 200"},
        {"service": "radarr", "status": "warn", "reason": "slow"},
    ],
}


@pytest.fixture
def summary(tk_root, guarded_tk, fake_docker):
    from src.gui.summary_frame import SummaryFrame

    ctrl = FakeController(tk_root, [])
    ctrl.destroy = MagicMock()  # the "Done & Exit" command; never close the shared root
    frame = SummaryFrame(tk_root, ctrl)
    yield frame
    frame.destroy()


@pytest.fixture
def scroll(tk_root):
    frame = ctk.CTkScrollableFrame(tk_root)
    yield frame
    frame.destroy()


def _label(root, text):
    return next(w for w in walk(root) if isinstance(w, ctk.CTkLabel) and w.cget("text") == text)


def _row(widget):
    return int(widget.grid_info()["row"])


def _section_rows(scroll):
    """Grid rows of the direct children of `scroll` that are frames (sections)."""
    return sorted(_row(w) for w in scroll.winfo_children()
                  if isinstance(w, ctk.CTkFrame) and w.grid_info())


# ---------------------------------------------------------------------------
# build_last_verification_section(start_row)
# ---------------------------------------------------------------------------


def test_last_verification_section_is_placed_at_start_row_and_returns_the_next_row(summary, scroll):
    next_row = summary.build_last_verification_section(scroll, {"last_verification": VERIFICATION}, 3)
    assert next_row == 4
    assert summary._has_last_verification is True
    assert _section_rows(scroll) == [3]


@pytest.mark.parametrize("metadata", [
    {},
    {"last_verification": "garbage"},
    {"last_verification": {"summary": "PASS", "services": []}},
    {"last_verification": {"summary": "PASS", "services": ["not-a-dict", {"no_service_key": 1}]}},
])
def test_absent_or_malformed_last_verification_leaves_the_row_free(summary, scroll, metadata):
    assert summary.build_last_verification_section(scroll, metadata, 3) == 3
    assert summary._has_last_verification is False
    assert _section_rows(scroll) == []


def test_start_row_defaults_to_zero(summary, scroll):
    assert summary.build_last_verification_section(scroll, {"last_verification": VERIFICATION}) == 1
    assert _section_rows(scroll) == [0]


# ---------------------------------------------------------------------------
# build_status_tab: the service table starts below whatever sections rendered
# ---------------------------------------------------------------------------


def _status_header_row(summary, metadata):
    from src.utils.state import set_metadata

    set_metadata(dict({"selected_services": []}, **metadata))
    summary.build_status_tab(summary.tab_status)
    return _row(_label(summary.tab_status, "Service Name"))


def test_service_table_header_sits_below_the_verification_section(summary):
    assert _status_header_row(summary, {"last_verification": VERIFICATION}) == 1


def test_service_table_header_is_first_without_a_verification_section(summary):
    assert _status_header_row(summary, {}) == 0

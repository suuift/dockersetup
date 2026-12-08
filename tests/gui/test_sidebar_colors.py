"""Sidebar step labels (Welcome, Services, ...) must be readable in both
appearance modes. The buttons are transparent when not selected, so their text
sits directly on the sidebar frame; the theme's default white text was nearly
invisible on the light grey sidebar. Colours are [light, dark] pairs, resolved
here to RGB and checked with the WCAG contrast ratio.
"""

import customtkinter as ctk
import pytest

from tests.gui.helpers import ScenarioController

MODES = {"light": 0, "dark": 1}
BUTTONS = ("btn_welcome", "btn_services", "btn_env", "btn_deploy", "btn_summary", "btn_logs")


def _luminance(root, color):
    r, g, b = (c / 65535 for c in root.winfo_rgb(color))
    lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(root, fg, bg):
    a, b = sorted((_luminance(root, fg), _luminance(root, bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def _mode_color(value, idx):
    return value[idx] if isinstance(value, (list, tuple)) else value


@pytest.fixture
def nav(tk_root, tmp_path):
    ctl = ScenarioController(tk_root, tmp_path, real_navigation=True)
    # the real __init__ styles the buttons at creation; the scenario stubs are plain buttons
    ctl.select_sidebar_button(ctl.btn_services)
    yield ctl
    ctl.destroy()


def _sidebar_bg(idx):
    return _mode_color(ctk.ThemeManager.theme["CTkFrame"]["fg_color"], idx)


@pytest.mark.parametrize("mode", MODES)
def test_unselected_label_contrasts_with_sidebar(nav, tk_root, mode):
    idx = MODES[mode]
    for name in BUTTONS:
        btn = getattr(nav, name)
        if btn is nav.btn_services:
            continue
        assert btn.cget("fg_color") == "transparent"
        ratio = contrast(tk_root, _mode_color(btn.cget("text_color"), idx), _sidebar_bg(idx))
        assert ratio >= 4.5, f"{name} label {mode}: contrast {ratio:.2f}"


@pytest.mark.parametrize("mode", MODES)
def test_disabled_label_is_still_legible(nav, tk_root, mode):
    idx = MODES[mode]
    for name in BUTTONS:
        btn = getattr(nav, name)
        if btn is nav.btn_services:
            continue
        ratio = contrast(tk_root, _mode_color(btn.cget("text_color_disabled"), idx), _sidebar_bg(idx))
        assert ratio >= 4.5, f"{name} disabled label {mode}: contrast {ratio:.2f}"


@pytest.mark.parametrize("mode", MODES)
def test_hovered_label_contrasts_with_hover_fill(nav, tk_root, mode):
    idx = MODES[mode]
    btn = nav.btn_welcome
    ratio = contrast(tk_root, _mode_color(btn.cget("text_color"), idx), _mode_color(btn.cget("hover_color"), idx))
    assert ratio >= 4.5, f"hover {mode}: contrast {ratio:.2f}"


@pytest.mark.parametrize("mode", MODES)
def test_selected_label_contrasts_with_its_fill(nav, tk_root, mode):
    idx = MODES[mode]
    btn = nav.btn_services
    fill = _mode_color(btn.cget("fg_color"), idx)
    assert contrast(tk_root, _mode_color(btn.cget("text_color"), idx), fill) >= 3.0
    assert contrast(tk_root, _mode_color(btn.cget("text_color_disabled"), idx), fill) >= 3.0
    assert contrast(tk_root, _mode_color(btn.cget("text_color"), idx), _mode_color(btn.cget("hover_color"), idx)) >= 4.5


def test_selection_follows_the_clicked_button(nav):
    nav.select_sidebar_button(nav.btn_env)
    assert nav.btn_env.cget("fg_color") != "transparent"
    assert nav.btn_services.cget("fg_color") == "transparent"

"""apply_dynamic_resize_scale must not feed back into itself.

customtkinter keeps a window's logical size across a rescale, so its physical
size is logical * OS DPI factor * applied scale. The app derived its scale from
the physical width, so every rescale grew the window, which triggered the next
rescale: at 150% DPI the window went 1500 -> 2250 -> 2700 px wide on its own
(the 1.8 cap was the only thing that stopped it). The window below models that
contract with no Tk involved, so the test is exact and shows nothing.
"""

import sys

import pytest

from src.gui import DockerSetupGUI

MIN_LOGICAL_W, MIN_LOGICAL_H = 900, 600


class ModelWindow:
    """Just enough of DockerSetupGUI for apply_dynamic_resize_scale."""

    apply_dynamic_resize_scale = DockerSetupGUI.apply_dynamic_resize_scale

    def __init__(self, os_dpi, base_scale, logical_w=1000, logical_h=650):
        self.os_dpi = os_dpi            # win32: OS display scaling applied by customtkinter
        self.base_scale = base_scale    # linux: scale the app sets itself at startup
        self.baseline_width = int(1000 * base_scale)
        self.last_scaled_width = self.baseline_width
        self.current_scale = base_scale
        self.logical = (logical_w, logical_h)
        self.rescales = 0

    def get_linux_dpi_scale(self):
        return self.base_scale

    def _factor(self):
        return self.os_dpi * self.current_scale

    def winfo_width(self):
        return round(self.logical[0] * self._factor())

    def winfo_height(self):
        return round(self.logical[1] * self._factor())

    def geometry(self, spec=None):
        if spec is None:
            return f"{self.logical[0]}x{self.logical[1]}+0+0"
        w, h = (int(v) for v in spec.split("+")[0].split("x"))
        self.logical = (max(MIN_LOGICAL_W, w), max(MIN_LOGICAL_H, h))

    def apply_scaling_factor(self, scale):
        self.rescales += 1
        self.current_scale = scale  # the logical size is untouched, the physical one follows

    def user_drags_to(self, physical_w, physical_h):
        """The user resizes the window: customtkinter stores the new logical size."""
        self.logical = (round(physical_w / self._factor()), round(physical_h / self._factor()))


def _settle(win, cycles=8):
    """Run the Configure -> after(500) -> rescale loop until the window stops changing."""
    sizes = [(win.winfo_width(), win.winfo_height())]
    for _ in range(cycles):
        win.apply_dynamic_resize_scale()
        sizes.append((win.winfo_width(), win.winfo_height()))
    return sizes


@pytest.mark.parametrize("platform, os_dpi, base_scale", [
    ("win32", 1.0, 1.0), ("win32", 1.5, 1.0), ("win32", 2.0, 1.0), ("linux", 1.0, 1.25),
])
def test_start_size_is_a_fixed_point(monkeypatch, platform, os_dpi, base_scale):
    monkeypatch.setattr(sys, "platform", platform)
    win = ModelWindow(os_dpi, base_scale)
    start = (win.winfo_width(), win.winfo_height())
    sizes = _settle(win)
    assert set(sizes) == {start}, f"window changed size by itself: {sizes}"


@pytest.mark.parametrize("platform, os_dpi, base_scale", [
    ("win32", 1.0, 1.0), ("win32", 1.5, 1.0), ("win32", 2.0, 1.0), ("linux", 1.0, 1.25),
])
def test_user_resize_keeps_the_size_and_settles_in_one_rescale(monkeypatch, platform, os_dpi, base_scale):
    monkeypatch.setattr(sys, "platform", platform)
    win = ModelWindow(os_dpi, base_scale)
    start_w = win.winfo_width()
    target_w, target_h = round(start_w * 1.3), round(win.winfo_height() * 1.3)
    win.user_drags_to(target_w, target_h)
    sizes = _settle(win)
    assert abs(sizes[-1][0] - target_w) <= 2 and abs(sizes[-1][1] - target_h) <= 2, (
        f"window was resized to {sizes[-1]} after the user set {(target_w, target_h)}: {sizes}")
    assert len(set(sizes[1:])) == 1, f"window kept changing: {sizes}"
    assert win.rescales == 1, f"expected a single rescale, got {win.rescales}"
    assert win.current_scale == pytest.approx(base_scale * 1.3, abs=0.02)


@pytest.mark.parametrize("platform, os_dpi, base_scale", [
    ("win32", 1.0, 1.0), ("win32", 1.5, 1.0), ("win32", 2.0, 1.0), ("linux", 1.0, 1.25),
])
def test_widening_the_window_keeps_its_height(monkeypatch, platform, os_dpi, base_scale):
    """Only the width changes: the logical height cannot go below the minimum at a larger scale, which
    used to grow the window (1000x650 -> 1300x780 at DPI 1.0)."""
    monkeypatch.setattr(sys, "platform", platform)
    win = ModelWindow(os_dpi, base_scale)
    start_h = win.winfo_height()
    target_w = round(win.winfo_width() * 1.3)
    win.user_drags_to(target_w, start_h)
    sizes = _settle(win)
    assert abs(sizes[-1][0] - target_w) <= 2, f"width changed: {sizes}"
    assert abs(sizes[-1][1] - start_h) <= 2, f"height changed from {start_h}: {sizes}"
    assert len(set(sizes[1:])) == 1, f"window kept changing: {sizes}"

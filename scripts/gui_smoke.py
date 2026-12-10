"""GUI smoke run: launch the real app on a HIDDEN Win32 desktop, walk the
wizard, save a screenshot per page.

    <venv>/Scripts/python.exe scripts/gui_smoke_hidden.py [--out DIR] [--services a,b]

Do not run this file directly: it refuses unless gui_smoke_hidden.py started
it on its private desktop ("dockersetup-smoke"), so no window can appear on
the owner's screen. Screenshots use PrintWindow(PW_RENDERFULLCONTENT) on the
app window (not a screen grab) and are written as PNG without Pillow.

Walks Welcome -> Select Services -> Credentials -> Deploy -> the summary
page (Service Status incl. table, Widget Setup, Next Steps tabs), then back to Welcome for the
"Existing Deployment Found" dialog, Change setup (services and credentials prefilled, a removal,
the Review Plan page with its confirm box) and Update (Review Plan), nothing applied, by invoking
the real buttons from `after()` callbacks, and writes one PNG per page plus summary.txt into
C:/dev/scratch/gui-smoke/<timestamp>/. Exit code is non-zero on any exception
(Tk callback or worker thread), unexpected subprocess call, failed step, or a
timeout.

Safety: TEST_MODE=true, DEPLOY_DIR (and the media drive) live under the run
folder, every docker command goes to the fake docker (tests/gui/fake_docker.py),
the real docker is blocked (DOCKER_HOST dead, PATH shim exiting 97), sockets
cannot connect, and message boxes are auto-answered so nothing blocks.
"""

import argparse
import ctypes
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import traceback
import zlib
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

DEFAULT_ROOT = r"C:\dev\scratch\gui-smoke"
DEFAULT_SERVICES = ("filebrowser", "dockge")
STEP_TIMEOUT_S = 8
DEPLOY_TIMEOUT_S = 180
# every one of these must be captured from a visible page, or the run fails
REQUIRED_SHOTS = ("welcome", "select_services", "select_services_checked", "credentials", "credentials_bottom",
                  "deploy_ready", "deploy_running", "deploy_finished", "next_steps", "summary_status",
                  "summary_status_table", "summary_widget_setup", "summary_next_steps_tab",
                  "existing_deployment", "change_setup_services", "change_setup_credentials",
                  "review_plan_change", "review_plan_change_confirmed", "review_plan_update")


class _Patcher:
    """monkeypatch.setattr look-alike for the fake docker installer."""

    def setattr(self, target, name, value):
        setattr(target, name, value)


# --------------------------------------------------------------------------
# Hidden desktop guard + screenshots (PrintWindow, never the visible screen)
# --------------------------------------------------------------------------

HIDDEN_DESKTOP = "dockersetup-smoke"


def _thread_desktop_name():
    user32 = ctypes.windll.user32
    user32.GetThreadDesktop.restype = ctypes.c_void_p
    handle = user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
    buf = ctypes.create_unicode_buffer(256)
    needed = ctypes.c_ulong()
    user32.GetUserObjectInformationW(ctypes.c_void_p(handle), 2, buf, ctypes.sizeof(buf), ctypes.byref(needed))
    return buf.value


def require_hidden_desktop():
    """Refuse to run anywhere but the private desktop made by gui_smoke_hidden.py."""
    problems = []
    if sys.platform != "win32":
        problems.append(f"platform is {sys.platform}, not win32")
    else:
        if os.environ.get("GUI_SMOKE_HIDDEN") != "1":
            problems.append("GUI_SMOKE_HIDDEN=1 is not set (only gui_smoke_hidden.py sets it)")
        try:
            name = _thread_desktop_name()
        except Exception as e:  # noqa: BLE001
            name = f"unknown ({e})"
        if name != HIDDEN_DESKTOP:
            problems.append(f"current desktop is {name!r}, not {HIDDEN_DESKTOP!r}")
    if problems:
        sys.exit("gui_smoke.py refuses to open a window on the user's desktop: " + "; ".join(problems)
                 + ". Run scripts/gui_smoke_hidden.py instead.")


def _write_png(path, width, height, rgb):
    raw = b"".join(b"\x00" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 6)))
        f.write(chunk(b"IEND", b""))


def _print_window(hwnd, width, height):
    """Render a window (even off-screen/hidden-desktop) into a bitmap with
    PrintWindow(PW_RENDERFULLCONTENT); returns RGB bytes."""
    from ctypes import wintypes
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    P = ctypes.c_void_p
    user32.GetDC.restype, user32.GetDC.argtypes = P, [P]
    user32.ReleaseDC.argtypes = [P, P]
    user32.PrintWindow.argtypes = [P, P, wintypes.UINT]
    gdi32.CreateCompatibleDC.restype, gdi32.CreateCompatibleDC.argtypes = P, [P]
    gdi32.CreateCompatibleBitmap.restype = P
    gdi32.CreateCompatibleBitmap.argtypes = [P, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype, gdi32.SelectObject.argtypes = P, [P, P]
    gdi32.GetDIBits.argtypes = [P, P, wintypes.UINT, wintypes.UINT, P, P, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [P]
    gdi32.DeleteDC.argtypes = [P]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    hdc = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(mem, bmp)
    try:
        if not user32.PrintWindow(hwnd, mem, 2):  # PW_RENDERFULLCONTENT
            raise OSError("PrintWindow failed")
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(width * height * 4)
        if gdi32.GetDIBits(mem, bmp, 0, height, buf, ctypes.byref(bmi), 0) != height:
            raise OSError("GetDIBits failed")
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, hdc)
    bgra = buf.raw
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    return bytes(rgb)


def grab_window(app, path):
    """Save the app window as PNG via PrintWindow. Returns (width, height)."""
    from ctypes import wintypes
    app.update_idletasks()
    app.update()
    time.sleep(0.2)
    app.update()
    user32 = ctypes.windll.user32
    user32.GetAncestor.restype = ctypes.c_void_p
    user32.GetAncestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
    hwnd = user32.GetAncestor(app.winfo_id(), 2)  # GA_ROOT: the top-level frame
    rect = wintypes.RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    rgb = _print_window(ctypes.c_void_p(hwnd), width, height)
    if not any(rgb[:: max(1, len(rgb) // 997)]):  # all black: nothing was rendered
        raise OSError("PrintWindow produced a blank bitmap")
    _write_png(path, width, height, rgb)
    return width, height


# --------------------------------------------------------------------------
# Widget helpers
# --------------------------------------------------------------------------

def walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from walk(child)


def find_button(root, text):
    import customtkinter as ctk
    for w in walk(root):
        if isinstance(w, ctk.CTkButton) and w.winfo_exists() and w.cget("text") == text:
            return w
    raise LookupError(f"button {text!r} not found")


def _text(widget):
    try:
        return widget.cget("text")
    except Exception:
        return None


def scroll_into_view(app, scroll, widget):
    """Scroll a CTkScrollableFrame so `widget` (a direct child laid out in it)
    sits near the top of the visible area, so a screenshot shows it."""
    app.update_idletasks()
    total = max(scroll.winfo_height(), 1)
    scroll._parent_canvas.yview_moveto(max(0.0, min(1.0, (widget.winfo_y() - 30) / total)))
    app.update_idletasks()


# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", help="run folder (default: C:\\dev\\scratch\\gui-smoke\\<timestamp>)")
    ap.add_argument("--services", default=",".join(DEFAULT_SERVICES), help="comma separated app keys to select")
    args = ap.parse_args(argv)
    require_hidden_desktop()

    # the pipeline prints check marks; a piped cp1252 stdout would raise in the worker
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    run_dir = os.path.abspath(args.out or os.path.join(DEFAULT_ROOT, datetime.now().strftime("%Y%m%d-%H%M%S")))
    deploy_dir = os.path.join(run_dir, "deploy")
    os.makedirs(deploy_dir, exist_ok=True)

    os.environ["TEST_MODE"] = "true"
    os.environ["DEPLOY_DIR"] = deploy_dir
    os.environ["SETUP_LOG_DIR"] = os.path.join(deploy_dir, "logs")
    # the process must never reach a real network
    def _no_net(*a, **k):
        raise OSError("network disabled by gui_smoke.py")
    socket.socket.connect = _no_net
    socket.socket.connect_ex = _no_net
    socket.create_connection = _no_net

    # import everything that subclasses subprocess.Popen (asyncio via
    # questionary) before the fake replaces it
    from src.gui import DockerSetupGUI
    from tests.docker_block import block_real_docker
    from tests.gui.fake_docker import FakeDocker
    os.environ.update(block_real_docker(tempfile.mkdtemp(prefix="gui-smoke-shim-")))
    fake = FakeDocker().healthy().install(_Patcher())

    from tkinter import messagebox
    messages = []

    def make_box(kind):
        def box(title=None, message=None, *a, **k):
            messages.append((kind, title, str(message)[:200]))
            return True if kind.startswith("ask") else "ok"
        return box
    for kind in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel", "askquestion"):
        setattr(messagebox, kind, make_box(kind))

    errors, shots, notes = [], [], []

    def record_error(label, exc_text):
        errors.append(f"{label}: {exc_text.strip()}")
        print(f"[ERROR] {label}: {exc_text.strip().splitlines()[-1]}", file=sys.stderr)

    threading.excepthook = lambda a: record_error(f"thread {a.thread.name}", "".join(
        traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))

    import customtkinter as ctk
    app = DockerSetupGUI()
    # The app re-scales itself when its width changes (apply_dynamic_resize_scale), which on a
    # scaled display grows the window again; keep it at the size set here for stable captures.
    app.apply_dynamic_resize_scale = lambda: None
    app.geometry("1000x650+0+0")
    app.report_callback_exception = lambda t, v, tb: record_error(
        "tk callback", "".join(traceback.format_exception(t, v, tb)))

    shot_names = []

    def page_frame():
        return {1: app.welcome_frame, 2: app.services_frame, 3: app.env_frame,
                4: app.deploy_frame, 5: app.summary_view_frame}[app.current_page]

    def app_frames():
        return [app.welcome_frame, app.services_frame, app.env_frame, app.deploy_frame,
                app.logs_view_frame, app.summary_view_frame, app.plan_frame]

    def shot(name, frame=None, window=None):
        """Screenshot the window. `frame` (default: the frame of the current
        page) must actually be on screen: a page whose build crashed leaves
        the previous page showing, and that must fail the run instead of
        producing a plausible-looking but wrong PNG."""
        path = os.path.join(run_dir, f"{len(shots) + 1:02d}_{name}.png")
        try:
            app.update_idletasks()
            frame = frame or page_frame()
            if not frame.winfo_ismapped():
                raise RuntimeError(f"{type(frame).__name__} for page {app.current_page} is not on screen")
            size = grab_window(window or app, path)  # `window`: a dialog (its own top-level window)
            notes.append(f"layout {name}: app={app.winfo_width()}x{app.winfo_height()} "
                         f"container={app.main_container.winfo_width()}x{app.main_container.winfo_height()} "
                         f"frame={frame.winfo_width()}x{frame.winfo_height()} at x={frame.winfo_x()} "
                         f"mapped_frames={[type(f).__name__ for f in app_frames() if f.winfo_ismapped()]}")
            shots.append(path)
            shot_names.append(name)
            notes.append(f"screenshot {os.path.basename(path)} {size[0]}x{size[1]} page={app.current_page}")
        except Exception:
            record_error(f"screenshot {name}", traceback.format_exc())

    def wait_for(cond, what, timeout=STEP_TIMEOUT_S):
        """Generator helper: yields 100 ms ticks until cond() or timeout."""
        t0 = time.monotonic()
        while not cond():
            if time.monotonic() - t0 > timeout:
                raise TimeoutError(f"timed out waiting for {what}")
            yield 100

    def script():
        yield 600  # let the window map and the preflight labels render
        shot("welcome")
        find_button(app.welcome_frame, "Next: Select Services").invoke()
        yield from wait_for(lambda: app.current_page == 2, "services page")
        yield 400
        shot("select_services")

        keys = [k for k in args.services.split(",") if k]
        missing = [k for k in keys if k not in app.chk_vars]
        if missing:
            raise LookupError(f"unknown service key(s): {missing}")
        # picking non-minimal services is an Advanced Custom Setup action
        app.var_advanced_mode.set(True)
        app.services_frame.on_advanced_switch_toggle()
        yield 400
        for k in keys:
            app.chk_vars[k].set(True)
        app.services_frame.on_checkbox_toggle()
        # the selection is usually below the fold: scroll to the first one so
        # the screenshot actually shows a checked box
        sf = app.services_frame
        first = next((k for k in keys if k in getattr(sf, "chk_frames", {})), None)
        if first is None:
            raise LookupError(f"no checklist row for {keys}; cannot scroll to the selection")
        scroll_into_view(app, sf.services_scroll, sf.chk_frames[first])
        notes.append(f"scrolled service list to {first!r}")
        yield 300
        shot("select_services_checked")
        find_button(app.services_frame, "Next: Configure Credentials").invoke()
        yield 300
        try:  # Advanced mode may offer companion services in a dialog on the hidden desktop
            find_button(app, "Skip All").invoke()
            notes.append("companion-services dialog: Skip All")
        except LookupError:
            pass
        yield from wait_for(lambda: app.current_page == 3, "credentials page")
        yield 500

        entries = app.env_frame.env_entries
        media = entries["DATADRIVE"]
        media.delete(0, "end")
        media.insert(0, os.path.join(deploy_dir, "media"))  # never the D:/Media default
        find_button(app.env_frame, "Random").invoke()
        yield 300
        shot("credentials")
        app.env_frame.env_scroll._parent_canvas.yview_moveto(1.0)
        yield 500
        shot("credentials_bottom")
        find_button(app.env_frame, "Next: Deploy Stack").invoke()
        yield from wait_for(lambda: app.current_page == 4, "deploy page")
        yield 400
        shot("deploy_ready")

        find_button(app.deploy_frame, "Deploy Stack Now").invoke()
        yield from wait_for(lambda: app.deployment_active, "deployment to start", timeout=5)
        yield 300
        shot("deploy_running")
        yield from wait_for(lambda: not app.deployment_active, "deployment to finish", timeout=DEPLOY_TIMEOUT_S)
        yield 300
        shot("deploy_finished")
        yield from wait_for(lambda: app.current_page == 5, "jump to Next Steps", timeout=5)
        yield 800
        # current_page flips to 5 before the summary is built; a crash while
        # building it leaves the Deploy page on screen, so check the frame.
        if not app.summary_view_frame.winfo_ismapped():
            raise RuntimeError("summary page is not on screen after the deploy (build crashed?)")
        shot("next_steps")

        # Re-render the summary with every section populated: a verification
        # report, action-needed items, and a reverse proxy so the table gets
        # "Open (Proxy)" links with the fallback label.
        from src.utils.state import get_metadata, set_metadata
        md = get_metadata()
        md["last_verification"] = {
            "summary": "PARTIAL", "counts": {"ok": 1, "warn": 1, "fail": 0, "info": 0, "total": 2},
            "services": [{"service": "sonarr", "status": "ok", "reason": "HTTP 200"},
                         {"service": "radarr", "status": "warn", "reason": "slow"}]}
        md["auto_config_failures"] = [
            "kopia: repository initialization needs one manual step - run `docker exec -it kopia sh /app/config/kopia-setup.sh` once.",
            "sonarr: live service rejected its API key"]
        md["selected_services"] = list(md["selected_services"]) + ["caddy"]
        set_metadata(md)
        os.environ["HOME_DOMAIN"] = "media.lan"
        app.show_post_deploy_summary(from_next=True)
        yield 1500
        sv = app.summary_view_frame
        shot("summary_status")
        status_rows = [w for w in walk(sv.tab_status) if getattr(w, "cget", None) and _text(w) == "Service Name"]
        if not status_rows:
            raise RuntimeError("Service Status tab has no table header ('Service Name')")
        row_texts = {_text(w) for w in walk(sv.tab_status)}
        absent = [k for k in keys if k not in row_texts]
        if absent:
            raise RuntimeError(f"Service Status table has no row for {absent}")
        sc = [w for w in walk(sv.tab_status) if isinstance(w, ctk.CTkScrollableFrame)][0]
        sc._parent_canvas.yview_moveto(1.0)
        yield 600
        shot("summary_status_table")
        sv.tabview.set("Widget Setup")
        yield 500
        shot("summary_widget_setup")
        sv.tabview.set("Next Steps")
        yield 500
        shot("summary_next_steps_tab")

        # ---- Existing deployment: Change setup -> Review Plan, Update -> Review Plan (nothing applied)
        def existing_dialog():
            dialogs = [w for w in app.winfo_children() if isinstance(w, ctk.CTkToplevel) and w.winfo_exists()]
            if len(dialogs) != 1:
                raise RuntimeError(f"expected one Existing Deployment dialog, found {len(dialogs)}")
            return dialogs[0]

        def find_button_starting(root, prefix):
            for w in walk(root):
                if isinstance(w, ctk.CTkButton) and w.winfo_exists() and str(w.cget("text")).startswith(prefix):
                    return w
            raise LookupError(f"no button starting with {prefix!r}")

        def plan_page_ready():
            return app.plan_frame.winfo_ismapped() and (
                app.plan_frame.plan is not None or app.plan_frame.lbl_status.cget("text") == "The plan could not be made.")

        # Back to what the deploy left: the summary check above added a proxy app to the metadata, and
        # the fake docker reports no containers, so say every app of the stacks on disk is running.
        md = get_metadata()
        md["selected_services"] = [k for k in md["selected_services"] if k != "caddy"]
        set_metadata(md)
        from src.modules.current_state import snapshot
        fake.containers = [(st.name, svc, "running", svc) for st in snapshot(deploy_dir).stacks for svc in st.services]

        app.show_welcome_frame()
        yield from wait_for(lambda: app.current_page == 1, "welcome page")
        yield 400
        find_button(app.welcome_frame, "Next: Select Services").invoke()
        yield 600
        dialog = existing_dialog()
        shot("existing_deployment", frame=dialog, window=dialog)
        find_button_starting(dialog, "Change setup").invoke()
        yield from wait_for(lambda: app.current_page == 2 and app.services_frame.winfo_ismapped(), "Change setup services page")
        yield 600
        for k in keys:
            if not app.chk_vars[k].get():
                raise RuntimeError(f"Change setup did not prefill {k!r} from the setup file")
        removed = keys[-1]
        app.chk_vars[removed].set(False)  # a removal, so the plan needs the confirm box
        app.services_frame.on_checkbox_toggle()
        scroll_into_view(app, app.services_frame.services_scroll, app.services_frame.chk_frames[keys[0]])
        yield 400
        shot("change_setup_services")
        find_button(app.services_frame, "Next: Configure Credentials").invoke()
        yield 300
        try:
            find_button(app, "Skip All").invoke()
        except LookupError:
            pass
        yield from wait_for(lambda: app.current_page == 3, "Change setup credentials page")
        yield 500
        if app.env_frame.btn_next.cget("text") != "Next: Review Plan":
            raise RuntimeError("the Credentials page does not lead to Review Plan in Change setup")
        shot("change_setup_credentials")
        find_button(app.env_frame, "Next: Review Plan").invoke()
        yield from wait_for(plan_page_ready, "Review Plan (Change setup)", timeout=30)
        yield 400
        if app.plan_frame.plan is None or not app.plan_frame.has_removals:
            raise RuntimeError(f"Review Plan shows no removal: {app.plan_frame.plan_lines()}")
        if app.plan_frame.btn_apply.cget("state") != "disabled":
            raise RuntimeError("Apply is enabled before the removal is confirmed")
        notes.append("review plan (change): " + " | ".join(app.plan_frame.plan_lines()))
        shot("review_plan_change", frame=app.plan_frame)
        app.plan_frame.chk_confirm_removals.select()
        app.plan_frame._refresh_apply_state()
        yield 300
        if app.plan_frame.btn_apply.cget("state") != "normal":
            raise RuntimeError("Apply stays disabled after the removal was confirmed")
        shot("review_plan_change_confirmed", frame=app.plan_frame)

        app.show_welcome_frame()
        yield from wait_for(lambda: app.current_page == 1, "welcome page (Update)")
        yield 400
        find_button(app.welcome_frame, "Next: Select Services").invoke()
        yield 600
        find_button_starting(existing_dialog(), "Update").invoke()
        yield from wait_for(plan_page_ready, "Review Plan (Update)", timeout=30)
        yield 400
        notes.append("review plan (update): " + " | ".join(app.plan_frame.plan_lines()))
        shot("review_plan_update", frame=app.plan_frame)

    state = {}

    def collect():
        """Snapshot widget state while the window is still alive."""
        steps, failed = [], []
        for key, label in app.deploy_frame.step_indicators.items():
            text = label.cget("text")
            steps.append(f"  {key:<10} {text}")
            if "Completed" not in text:
                failed.append(key)
        state["steps"], state["failed_steps"] = steps, failed
        state["log_tail"] = app.deploy_frame.log_text.get("1.0", "end").strip().splitlines()[-25:]
        env_path = os.path.join(deploy_dir, ".env")
        if os.path.exists(env_path):
            with open(env_path, encoding="utf-8") as f:
                state["env_keys"] = sorted(l.split("=", 1)[0] for l in f if "=" in l)

    def finish():
        try:
            collect()
        except Exception:
            record_error("collect", traceback.format_exc())
        app.after(100, app.quit)

    gen = script()

    def advance():
        try:
            delay = next(gen)
        except StopIteration:
            finish()
            return
        except Exception:
            record_error("walkthrough", traceback.format_exc())
            finish()
            return
        app.after(delay, advance)

    app.after(300, advance)
    app.mainloop()

    # ---- summary ---------------------------------------------------------
    step_lines, failed_steps = state.get("steps", []), state.get("failed_steps", [])
    log_tail, env_keys = state.get("log_tail", []), state.get("env_keys", [])
    try:
        app.destroy()
    except Exception:
        pass

    if failed_steps:
        errors.append(f"steps not Completed: {failed_steps}")
    if fake.unexpected:
        errors.append(f"unexpected subprocess calls: {fake.unexpected}")
    missing_shots = [n for n in REQUIRED_SHOTS if n not in shot_names]
    if missing_shots:
        errors.append(f"required screenshots missing: {missing_shots}")

    lines = [
        f"gui_smoke {datetime.now().isoformat(timespec='seconds')}",
        f"result: {'FAIL' if errors else 'OK'}",
        f"run folder: {run_dir}",
        f"deploy dir: {deploy_dir}",
        "", "deploy steps:", *step_lines,
        "", f"screenshots ({len(shots)}):", *[f"  {p}" for p in shots],
        "", "notes:", *[f"  {n}" for n in notes],
        "", f"message boxes ({len(messages)}):", *[f"  {m}" for m in messages],
        "", f".env keys ({len(env_keys)}): {', '.join(env_keys)}",
        "", f"fake docker calls ({len(fake.calls)}; no containers started):",
        *[f"  {' '.join(c.argv)}" + (f"   [cwd={c.stack}]" if c.cwd else "") for c in fake.calls[:60]],
        *(["  ..."] if len(fake.calls) > 60 else []),
        "", "deploy log tail:", *[f"  {l}" for l in log_tail],
        "", f"errors ({len(errors)}):", *[f"  {e}" for e in errors],
    ]
    with open(os.path.join(run_dir, "summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines[:4]))
    print(f"summary: {os.path.join(run_dir, 'summary.txt')}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

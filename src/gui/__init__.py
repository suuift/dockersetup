import os
import sys
import threading
import queue
import time
import socket
import platform
import subprocess
import shutil
import re
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk
import tkinter.ttk as ttk

# Prevent darkdetect from executing blocking subprocess calls on Linux
if sys.platform.startswith("linux"):
    try:
        import darkdetect
        darkdetect.theme = lambda: "Dark"
    except Exception:
        pass

# Monkey-patch CTkScrollableFrame.check_if_master_is_canvas
try:
    original_check = ctk.CTkScrollableFrame.check_if_master_is_canvas
    def patched_check(self, widget):
        if isinstance(widget, str):
            try:
                widget = self.nametowidget(widget)
            except Exception:
                return False
        try:
            return original_check(self, widget)
        except Exception:
            return False
    ctk.CTkScrollableFrame.check_if_master_is_canvas = patched_check
except Exception:
    pass

from src.utils.paths import get_project_root, get_deploy_dir, get_resource_path, get_clean_env
from src.utils.logger import set_log_path, write_log
from src.utils.state import get_metadata, set_metadata, save_env_vars
from src.utils.yaml_parser import get_yaml_content, get_registry_list
from src.utils.updater import VERSION

# Core module imports
from src.modules.preflight import run_system_preflight
from src.modules.deploy_preflight import get_port_owner
from src.modules.directories import setup_directories
from src.modules.network import setup_networks
from src.modules.compose_build import build_compose_stacks
from src.modules.answer_file import write_setup_file
from src.utils.gpu import configure_hw_transcoding
from src.modules.deploy_start import deploy_stacks
from src.modules.auto_configure import auto_stitch_services, mark_run_start
from src.modules.env_wizard import (
    COMMON_ZONES, detect_timezone, new_random_password, read_env_file, existing_secret,
    secrets_missing_from, quote_env_value, split_secret_env, session_secrets, remember_session_secrets,
)

# Import modular frames
from src.gui.welcome_frame import WelcomeFrame
from src.gui.services_frame import ServicesFrame
from src.gui.env_frame import EnvFrame
from src.gui.deploy_frame import DeployFrame
from src.gui.logs_frame import LogsFrame
from src.gui.summary_frame import SummaryFrame
from src.gui.plan_frame import PlanFrame
from src.gui.base_frame import bind_escape_to_close
from src.utils.stack_ops import get_rmtree_opts

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")

# Sidebar step buttons: [light, dark] pairs on the sidebar frame's
# ["gray86", "gray17"]. Unselected buttons are transparent, so the theme's
# white button text (made for blue fills) was near-invisible on light grey.
MIN_WINDOW_SIZE = (900, 600)  # logical pixels; customtkinter scales it with the window scaling
NAV_BTN_TEXT = ["gray10", "gray90"]
NAV_BTN_TEXT_DISABLED = ["gray35", "gray60"]
NAV_BTN_HOVER = ["gray75", "gray28"]
NAV_BTN_SELECTED_FG = ["#3B8ED0", "#1F6AA5"]
NAV_BTN_SELECTED_TEXT = "#FFFFFF"
NAV_BTN_SELECTED_HOVER = ["#36719F", "#144870"]


def format_env_line(key, value) -> str:
    """Returns a single safe `KEY=value` .env line (with trailing newline).

    Rejects (ValueError) keys that are not plain identifiers and values with
    newlines / carriage returns / NUL, which would inject extra .env entries.
    Values that a dotenv parser would misread when unquoted (leading quote,
    surrounding whitespace, ` #` comment marker) are wrapped in double quotes
    with backslashes and double quotes escaped.
    """
    key = str(key)
    if not _ENV_KEY_RE.match(key):
        raise ValueError(f"Invalid .env variable name: {key!r}")
    value = "" if value is None else str(value)
    if any(c in value for c in ("\n", "\r", "\x00")):
        raise ValueError(f"Value for {key} contains a newline or control character and cannot be written to .env")
    value = quote_env_value(value)
    return f"{key}={value}\n"


def _read_env_raw(env_path: str) -> dict:
    """{key: raw right-hand side} of an existing .env (last occurrence wins),
    exactly as written, so a hand-set value can be written back unchanged."""
    raw = {}
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                match = re.match(r"^([^=#\s][^=]*)=(.*?)\r?\n?$", line)
                if match:
                    raw[match.group(1).strip()] = match.group(2)
    except OSError:
        return {}
    return raw


def _without_inline_comment(raw: str) -> str:
    """The right-hand side without its trailing ` # comment` (and without
    surrounding whitespace), spelled as before: quotes and `$` references are
    kept, so compose reads the same value."""
    quoted = re.fullmatch(r'("(?:[^"\\]|\\.)*"|\'[^\']*\')(?:\s+#.*)?', raw)
    if quoted:
        return quoted.group(1)
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def write_env_file(env_path: str, env_vars: dict) -> None:
    """Writes env_vars as the complete .env at env_path via the shared
    state.save_env_vars (atomic write + owner-only permissions).

    Every pair is validated/quoted with format_env_line first, so a bad key or
    a newline/CR/NUL value raises ValueError before the file is touched.
    Every key already in the file that env_vars does not carry is kept (secrets
    written by stitching, e.g. NPM_ADMIN_PASSWORD or <SVC>_API_KEY, and settings
    added by hand such as WATCHTOWER_MONITOR_ONLY or WATCHTOWER_SCHEDULE); a value
    in env_vars (the form) always wins, including a blank one. Kept keys whose
    name is not a plain identifier (`export FOO=1`, `MY KEY=1`) are skipped with a
    warning instead of failing the deploy. Kept settings are written back as they
    were spelled (a `${BASE}/a` reference still expands in compose); only a
    trailing inline comment is dropped.
    """
    env_vars = dict(env_vars)
    existing = read_env_file(env_path)
    carried = secrets_missing_from(env_vars, existing)
    env_vars.update({k: v for k, v in carried.items() if _ENV_KEY_RE.match(k)})
    kept = {}
    for key, raw in _read_env_raw(env_path).items():
        if key in env_vars:
            continue
        if not _ENV_KEY_RE.match(key):
            write_log(f"Skipping .env line {key!r}: not a valid variable name", level="WARN")
            continue
        kept[key] = _without_inline_comment(raw)
    formatted = {}
    for k, v in env_vars.items():
        line = format_env_line(k, v)
        key, _, value = line[:-1].partition("=")
        formatted[key] = value
    formatted.update(kept)
    os.makedirs(os.path.dirname(env_path), exist_ok=True)
    save_env_vars(formatted, file_path=env_path, replace=True)


def wipe_deployment(d_dir: str, log=None) -> list:
    """Tears down every stack under d_dir and removes stacks/appdata and the
    .metadata.json / .env files (backed up to *.bak first).

    Returns a list of human-readable failure strings; empty means a clean
    wipe. If any `docker compose down` fails, directories are left in place
    (so the stacks can still be torn down later) and the failures are returned.
    """
    log = log or (lambda msg: None)
    failures = []
    stacks_dir = os.path.join(d_dir, "stacks")
    if os.path.exists(stacks_dir):
        for stack in sorted(os.listdir(stacks_dir)):
            full_path = os.path.join(stacks_dir, stack)
            if not (os.path.isdir(full_path) and os.path.exists(os.path.join(full_path, "docker-compose.yml"))):
                continue
            log(f"[INFO] Tearing down stack: {stack}...")
            try:
                result = subprocess.run(["docker", "compose", "down", "-v", "--remove-orphans"], cwd=full_path, capture_output=True, env=get_clean_env())
                if result.returncode != 0:
                    failures.append(f"docker compose down failed for stack '{stack}'")
            except Exception as e:
                failures.append(f"docker compose down failed for stack '{stack}': {e}")
    if failures:
        for f in failures:
            log(f"[ERROR] {f}")
        log("[ERROR] Skipping file removal so the stacks can still be torn down. Fix Docker and retry.")
        return failures

    log("[INFO] Removing stack and configuration directories...")
    for path in (stacks_dir, os.path.join(d_dir, "appdata")):
        if not os.path.exists(path):
            continue
        try:
            shutil.rmtree(path, **get_rmtree_opts())
        except Exception as e:
            failures.append(f"Could not remove {path}: {e}")
            continue
        if os.path.exists(path):
            failures.append(f"Could not fully remove {path} (files may be locked or owned by root)")

    for file in [".metadata.json", ".env"]:
        file_p = os.path.join(d_dir, file)
        if os.path.exists(file_p):
            try:
                shutil.copy2(file_p, file_p + ".bak")
                log(f"[INFO] Created backup: {file}.bak")
                os.remove(file_p)
            except Exception as e:
                failures.append(f"Could not back up/remove {file_p}: {e}")
    for f in failures:
        log(f"[ERROR] {f}")
    return failures


class DockerSetupGUI(ctk.CTk):
    def get_linux_dpi_scale(self) -> float:
        try:
            tk_scale = self.tk.call('tk', 'scaling')
            detected = tk_scale / 1.33333333
            return max(detected, 1.25)
        except Exception:
            return 1.25

    def on_window_resize_event(self, event):
        if event.widget != self:
            return
        if self.resize_timer:
            self.after_cancel(self.resize_timer)
        self.resize_timer = self.after(500, self.apply_dynamic_resize_scale)

    def apply_dynamic_resize_scale(self):
        current_width = self.winfo_width()
        if abs(self.last_scaled_width - current_width) < 15:
            return
        self.last_scaled_width = current_width
        # customtkinter resizes the window in physical pixels whenever its scaling changes, and on
        # a scaled display winfo_width() already includes the OS DPI factor. Deriving the scale
        # from the physical width therefore fed every rescale back into the next one (1500 ->
        # 2250 -> 2700 px at 150% DPI). Use the logical width times the applied scale instead: it is the
        # physical width without the OS DPI factor, and it stays put when the window is rescaled.
        match = re.match(r"(\d+)x(\d+)", self.geometry())
        logical_w, logical_h = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        if not logical_w:
            return
        old_scale = self.current_scale
        base_scale = self.get_linux_dpi_scale() if sys.platform.startswith("linux") else 1.0
        width_ratio = logical_w * old_scale / self.baseline_width
        # The window may not be smaller than MIN_WINDOW_SIZE at the new scale (customtkinter scales the
        # minimum too). A scale whose minimum is taller than the window the user chose would make the
        # window grow on its own (1000x650 widened to 1300 became 1300x780 at 1.3), so the scale is
        # capped to the one at which the user's width and height still hold the minimum.
        fit_scale = min(logical_w * old_scale / MIN_WINDOW_SIZE[0], logical_h * old_scale / MIN_WINDOW_SIZE[1])
        new_scale = max(base_scale, min(base_scale * width_ratio, 1.8, fit_scale))
        if abs(new_scale - old_scale) < 0.005:
            return
        self.current_scale = new_scale
        # Keep the window the size the user gave it. customtkinter holds the logical size across a
        # rescale (physical = logical * scale), so set the logical size the new scale needs first;
        # doing it after is raced by customtkinter's own deferred resize.
        try:
            self.geometry(f"{round(logical_w * old_scale / new_scale)}x{round(logical_h * old_scale / new_scale)}")
        except Exception:
            pass
        self.apply_scaling_factor(new_scale)

    def __init__(self):
        super().__init__()

        # Hide terminal console window at startup on Windows only if we own the console process
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = ctypes.windll.kernel32.GetConsoleWindow()
                if hwnd != 0:
                    pid = ctypes.wintypes.DWORD()
                    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value == os.getpid() or pid.value == os.getppid():
                        ctypes.windll.user32.ShowWindow(hwnd, 0) # SW_HIDE = 0
            except Exception:
                pass

        # 1. Main Window Settings
        self.title(f"DockerSetup v{VERSION} - Graphical Setup Suite")
        self.geometry("1000x650")
        self.minsize(*MIN_WINDOW_SIZE)
        
        # Scaling variables
        self.resize_timer = None
        self.baseline_width = 1000
        self.last_scaled_width = 1000
        self.current_scale = 1.0
        
        # Determine theme based on system setting
        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")
        
        # Detect and apply platform DPI auto-scaling for Linux
        if sys.platform.startswith("linux"):
            try:
                scale = self.get_linux_dpi_scale()
                ctk.set_widget_scaling(scale)
                ctk.set_window_scaling(scale)
                self.last_scaled_width = int(1000 * scale)
                self.baseline_width = int(1000 * scale)
                self.current_scale = scale
            except Exception:
                pass

        self.bind("<Configure>", self.on_window_resize_event)

        # Force Headless execution mode for background modules to bypass interactive questionary prompts
        os.environ["DS_HEADLESS"] = "true"
        
        # State & Logger
        self.log_queue = queue.Queue()
        from src.utils.logger import set_gui_log_callback
        set_gui_log_callback(self.log_message)
        
        self.registry = []
        self.selected_services = set()
        self.env_vars = {}
        self.chk_vars = {}
        self.var_advanced_mode = tk.BooleanVar(value=False)
        # Review Plan flow: None (the classic wizard), "change" (Change setup) or "update".
        self.plan_mode = None
        self.setup_file_env = {}  # .env key -> value from dockersetup.yml, prefilled on the Credentials page
        
        # Navigation Locks State
        self.max_completed_step = 1
        self.current_page = 1
        self.deployment_active = False
        self.deployment_cancel_requested = False
        # Single source of truth for the verbose/debug log filter, shared by
        # the deploy tab and the logs tab.
        self.verbose_logging_var = tk.BooleanVar(value=False)

        # Load service registry
        self.load_services_registry()
        
        # 2. Main Layout Grid (Sidebar + Main View Frame)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        
        # Sidebar Frame
        self.sidebar_frame = ctk.CTkFrame(self, width=200, corner_radius=0)
        self.sidebar_frame.grid(row=0, column=0, sticky="nsew")
        self.sidebar_frame.grid_rowconfigure(6, weight=1)
        
        # Sidebar Logo / Header
        self.logo_label = ctk.CTkLabel(self.sidebar_frame, text="DockerSetup", font=ctk.CTkFont(size=22, weight="bold"))
        self.logo_label.grid(row=0, column=0, padx=20, pady=(20, 10))
        self.sub_logo = ctk.CTkLabel(self.sidebar_frame, text=f"Version {VERSION}", font=ctk.CTkFont(size=12, slant="italic"))
        self.sub_logo.grid(row=1, column=0, padx=20, pady=(0, 20))
        
        # Navigation Buttons
        self.btn_welcome = ctk.CTkButton(self.sidebar_frame, text="1. Welcome", anchor="w", command=self.show_welcome_frame)
        self.btn_welcome.grid(row=2, column=0, padx=20, pady=10, sticky="ew")
        
        self.btn_services = ctk.CTkButton(self.sidebar_frame, text="2. Services", anchor="w", command=self.show_services_frame)
        self.btn_services.grid(row=3, column=0, padx=20, pady=10, sticky="ew")
        
        self.btn_env = ctk.CTkButton(self.sidebar_frame, text="3. Credentials", anchor="w", command=self.show_env_frame)
        self.btn_env.grid(row=4, column=0, padx=20, pady=10, sticky="ew")
        
        self.btn_deploy = ctk.CTkButton(self.sidebar_frame, text="4. Deploy", anchor="w", command=self.show_deploy_frame)
        self.btn_deploy.grid(row=5, column=0, padx=20, pady=10, sticky="new")
        
        self.btn_summary = ctk.CTkButton(self.sidebar_frame, text="5. Next Steps", anchor="w", command=self.show_post_deploy_summary)
        self.btn_summary.grid(row=6, column=0, padx=20, pady=10, sticky="new")
        
        self.btn_logs = ctk.CTkButton(self.sidebar_frame, text="View Logs", anchor="w", command=self.show_logs_frame)
        self.btn_logs.grid(row=7, column=0, padx=20, pady=10, sticky="new")
        for nav_btn in (self.btn_welcome, self.btn_services, self.btn_env, self.btn_deploy, self.btn_summary, self.btn_logs):
            nav_btn.configure(text_color=NAV_BTN_TEXT, text_color_disabled=NAV_BTN_TEXT_DISABLED, hover_color=NAV_BTN_HOVER)
        
        # Appearance Mode Selector in Sidebar bottom
        self.appearance_mode_label = ctk.CTkLabel(self.sidebar_frame, text="Theme:", anchor="w")
        self.appearance_mode_label.grid(row=8, column=0, padx=20, pady=(10, 0), sticky="w")
        self.appearance_mode_optionemenu = ctk.CTkOptionMenu(self.sidebar_frame, values=["System", "Dark", "Light"], command=self.change_appearance_mode)
        self.appearance_mode_optionemenu.grid(row=9, column=0, padx=20, pady=(5, 5), sticky="ew")
        
        # UI Scaling Control
        self.scaling_label = ctk.CTkLabel(self.sidebar_frame, text="UI Scaling", anchor="w")
        self.scaling_label.grid(row=10, column=0, padx=20, pady=(5, 0), sticky="w")
        
        scaling_buttons_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        scaling_buttons_frame.grid(row=11, column=0, padx=20, pady=(5, 20), sticky="ew")
        scaling_buttons_frame.grid_columnconfigure(0, weight=1)
        scaling_buttons_frame.grid_columnconfigure(1, weight=1)
        
        self.btn_scale_down = ctk.CTkButton(scaling_buttons_frame, text="➖", width=40, height=30, command=self.zoom_out)
        self.btn_scale_down.grid(row=0, column=0, padx=(0, 5), sticky="ew")
        
        self.btn_scale_up = ctk.CTkButton(scaling_buttons_frame, text="➕", width=40, height=30, command=self.zoom_in)
        self.btn_scale_up.grid(row=0, column=1, padx=(5, 0), sticky="ew")
        
        try:
            self.scaling_label.configure(text="UI Scaling")
        except Exception:
            self.scaling_label.configure(text="UI Scaling")
        
        # 3. Main Display Area
        self.main_container = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self.main_container.grid(row=0, column=1, sticky="nsew", padx=20, pady=20)
        self.main_container.grid_rowconfigure(0, weight=1)
        self.main_container.grid_columnconfigure(0, weight=1)
        
        # Create Frame Views
        self.welcome_frame = WelcomeFrame(self.main_container, self)
        self.services_frame = ServicesFrame(self.main_container, self)
        self.env_frame = EnvFrame(self.main_container, self)
        self.deploy_frame = DeployFrame(self.main_container, self)
        self.logs_view_frame = LogsFrame(self.main_container, self)
        self.summary_view_frame = SummaryFrame(self.main_container, self)
        self.plan_frame = PlanFrame(self.main_container, self)
        
        # Initialize default log path on startup
        initial_deploy = get_deploy_dir()
        log_dir = os.path.join(initial_deploy, "logs")
        set_log_path(log_dir)
        
        # Rotate setup.log on startup if it's > 0 bytes
        log_path = os.path.join(log_dir, "setup.log")
        old_log_path = os.path.join(log_dir, "setup.old.log")
        if os.path.exists(log_path) and os.path.getsize(log_path) > 0:
            try:
                if os.path.exists(old_log_path):
                    os.remove(old_log_path)
                os.rename(log_path, old_log_path)
            except Exception:
                pass
        
        try:
            os.makedirs(log_dir, exist_ok=True)
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("")
        except Exception:
            pass
        
        # Initialize Sidebar button states
        self.update_navigation_buttons()
        
        # Launch Welcome Frame first
        self.show_welcome_frame()
        self.run_preflight_checks()
        
        # Start background queue reader for logs
        self.after(100, self.read_log_queue)
        
        # Bind clean up handler on window close
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def on_close(self):
        if getattr(sys, "frozen", False):
            for suffix in [".old", ".new"]:
                path = sys.executable + suffix
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        self.destroy()

    def change_appearance_mode(self, new_mode: str):
        ctk.set_appearance_mode(new_mode)

    def zoom_in(self):
        self.current_scale = min(self.current_scale + 0.1, 2.0)
        self.apply_scaling_factor(self.current_scale)

    def zoom_out(self):
        self.current_scale = max(self.current_scale - 0.1, 0.8)
        self.apply_scaling_factor(self.current_scale)

    def apply_scaling_factor(self, scale_val: float):
        try:
            ctk.set_widget_scaling(scale_val)
            ctk.set_window_scaling(scale_val)
            self.scaling_label.configure(text="UI Scaling")
            self.update_idletasks()
        except Exception:
            pass

    def update_navigation_buttons(self):
        if getattr(self, "deployment_active", False):
            self.btn_welcome.configure(state="disabled")
            self.btn_services.configure(state="disabled")
            self.btn_env.configure(state="disabled")
            self.btn_deploy.configure(state="normal")
            if hasattr(self, "btn_summary"):
                self.btn_summary.configure(state="disabled")
            if hasattr(self, "btn_logs"):
                self.btn_logs.configure(state="normal")
        else:
            self.btn_welcome.configure(state="normal")
            self.btn_services.configure(state="normal" if self.max_completed_step >= 2 else "disabled")
            self.btn_env.configure(state="normal" if self.max_completed_step >= 3 else "disabled")
            self.btn_deploy.configure(state="normal" if self.max_completed_step >= 4 else "disabled")
            if hasattr(self, "btn_summary"):
                self.btn_summary.configure(state="normal" if self.max_completed_step >= 5 else "disabled")
            if hasattr(self, "btn_logs"):
                self.btn_logs.configure(state="normal")

    def center_over_parent(self, dialog, width: int, height: int):
        self.update_idletasks()
        parent_width = self.winfo_width()
        parent_height = self.winfo_height()
        parent_x = self.winfo_x()
        parent_y = self.winfo_y()
        
        x = parent_x + (parent_width // 2) - (width // 2)
        y = parent_y + (parent_height // 2) - (height // 2)
        dialog.transient(self)
        dialog.geometry(f"{width}x{height}+{x}+{y}")
        
        dialog.deiconify()
        dialog.update_idletasks()
        try:
            dialog.grab_set()
        except Exception:
            pass

    def load_services_registry(self):
        try:
            from src.apps.loader import get_apps_list
            self.registry = get_apps_list()
            self.master_registry = {}
        except Exception as e:
            write_log(f"GUI failed to load dynamic registry: {str(e)}", level="ERROR")
            self.registry = []
            self.master_registry = {}

    def confirm_page_change(self, target_page: int) -> bool:
        if getattr(self, "deployment_active", False):
            return False
        if target_page < self.current_page:
            confirm = messagebox.askyesno(
                "Confirm Progress Reset",
                "Going back to a previous setup step will reset your subsequent progress.\n"
                "You will need to reconfirm your credentials and settings to proceed.\n\n"
                "Do you want to continue?"
            )
            if confirm:
                self.max_completed_step = target_page
                self.update_navigation_buttons()
                return True
            else:
                buttons = {
                    1: self.btn_welcome,
                    2: self.btn_services,
                    3: self.btn_env,
                    4: self.btn_deploy,
                    5: getattr(self, "btn_summary", None)
                }
                if self.current_page in buttons and buttons[self.current_page]:
                    self.select_sidebar_button(buttons[self.current_page])
                return False
        return True

    def select_sidebar_button(self, selected_btn):
        for btn in [self.btn_welcome, self.btn_services, self.btn_env, self.btn_deploy, getattr(self, "btn_summary", None), getattr(self, "btn_logs", None)]:
            if btn:
                if btn == selected_btn:
                    btn.configure(fg_color=NAV_BTN_SELECTED_FG, text_color=NAV_BTN_SELECTED_TEXT,
                                  text_color_disabled=NAV_BTN_SELECTED_TEXT, hover_color=NAV_BTN_SELECTED_HOVER)
                else:
                    btn.configure(fg_color="transparent", text_color=NAV_BTN_TEXT,
                                  text_color_disabled=NAV_BTN_TEXT_DISABLED, hover_color=NAV_BTN_HOVER)

    def show_welcome_frame(self):
        if not self.confirm_page_change(1):
            return
        self.current_page = 1
        self.select_sidebar_button(self.btn_welcome)
        self.hide_all_frames()
        self.welcome_frame.grid(row=0, column=0, sticky="nsew")

    def show_services_frame(self, from_next=False):
        if from_next:
            self.max_completed_step = max(self.max_completed_step, 2)
            self.current_page = 2
        else:
            if not self.confirm_page_change(2):
                return
            self.current_page = 2
        if self.max_completed_step < 2:
            return
        self.update_navigation_buttons()
        self.select_sidebar_button(self.btn_services)
        self.hide_all_frames()
        self.build_services_checkboxes()
        self.services_frame.grid(row=0, column=0, sticky="nsew")

    def show_env_frame(self, from_next=False):
        if from_next:
            self.max_completed_step = max(self.max_completed_step, 3)
            self.current_page = 3
        else:
            if not self.confirm_page_change(3):
                return
            self.current_page = 3
        if self.max_completed_step < 3:
            return
        self.update_navigation_buttons()
        self.select_sidebar_button(self.btn_env)
        self.hide_all_frames()
        self.build_dynamic_env_fields()
        self.env_frame.grid(row=0, column=0, sticky="nsew")

    def show_deploy_frame(self, from_next=False, reviewed=False):
        """`reviewed`: the Review Plan page already saved the selections; do not read the pages again."""
        if getattr(self, "plan_mode", None) and not reviewed:
            # Change setup / Update: nothing is deployed before the plan was shown and confirmed.
            self.show_plan_frame(from_next=from_next)
            return
        if from_next:
            self.max_completed_step = max(self.max_completed_step, 4)
            self.current_page = 4
        else:
            if not self.confirm_page_change(4):
                return
            self.current_page = 4
        if self.max_completed_step < 4:
            return
        self.update_navigation_buttons()
        self.select_sidebar_button(self.btn_deploy)
        self.hide_all_frames()
        if not reviewed:
            self.save_current_selections()
        self.update_deploy_summary()
        self.deploy_frame.grid(row=0, column=0, sticky="nsew")

    def show_logs_frame(self, from_next=False):
        self.update_navigation_buttons()
        self.select_sidebar_button(self.btn_logs)
        self.hide_all_frames()
        self.logs_view_frame.update_logs_view_content()
        self.logs_view_frame.grid(row=0, column=0, sticky="nsew")

    def _open_summary_after_deploy(self):
        """UI thread, 500 ms after a successful deploy: open the summary page, but
        only if the user is still looking at the Deploy page (not View Logs or
        another page, which they navigated to on purpose). Either way the deploy is
        complete, so the sidebar's summary button is enabled."""
        if not hasattr(self, "deploy_frame") or self.deploy_frame.winfo_manager() != "grid":
            # Not on the Deploy page: leave them where they are, but do not leave the
            # summary unreachable. A user who went back to an earlier step in the
            # meantime has reset their progress below 4; do not undo that.
            if self.max_completed_step >= 4:
                self.max_completed_step = max(self.max_completed_step, 5)
                self.update_navigation_buttons()
            return
        self.show_post_deploy_summary(from_next=True)

    def show_post_deploy_summary(self, from_next=False):
        if from_next:
            self.max_completed_step = max(self.max_completed_step, 5)
            self.current_page = 5
        else:
            if not self.confirm_page_change(5):
                return
            self.current_page = 5
        if self.max_completed_step < 5:
            return
        self.update_navigation_buttons()
        self.select_sidebar_button(self.btn_summary)
        self.hide_all_frames()
        self.summary_view_frame.load_tabs_data()
        self.summary_view_frame.grid(row=0, column=0, sticky="nsew")

    def hide_all_frames(self):
        for frame in [self.welcome_frame, self.services_frame, self.env_frame, self.deploy_frame, self.logs_view_frame, self.summary_view_frame, getattr(self, "plan_frame", None)]:
            if frame:
                frame.grid_forget()

    def run_preflight_checks(self):
        if hasattr(self, "welcome_frame"):
            self.welcome_frame.run_preflight_checks()

    def browse_deployment_directory(self):
        if hasattr(self, "welcome_frame"):
            selected_dir = filedialog.askdirectory(initialdir=self.welcome_frame.entry_deploy_path.get())
            if selected_dir:
                normalized = os.path.normpath(selected_dir)
                self.welcome_frame.entry_deploy_path.delete(0, tk.END)
                self.welcome_frame.entry_deploy_path.insert(0, normalized)
                os.environ["DEPLOY_DIR"] = normalized
                set_log_path(os.path.join(normalized, "logs"))

    def build_services_checkboxes(self):
        if hasattr(self, "services_frame"):
            self.services_frame.build_services_checkboxes()

    def build_dynamic_env_fields(self):
        if hasattr(self, "env_frame"):
            self.env_frame.build_dynamic_env_fields()

    def save_current_selections(self, keep_existing=False, persist=True, adopt=None):
        """Captures the wizard state into metadata (selected_services, env_vars).

        keep_existing=True (Update) takes the saved service selection and
        the deployment's current .env as they are instead of reading the
        Services/Env pages, which were never opened in that flow and would
        read as "nothing selected, no settings".

        persist=False (Review Plan) saves nothing: the metadata stays what the
        deployment holds, so the plan can compare against it, and the method
        returns (selected_services, plain env, seed_opt_in) as they would be saved.
        adopt=<AnswerFile> (Update) lets the setup file's selection, non-secret
        settings and seed flag win over the saved ones."""
        deploy_path = self.welcome_frame.entry_deploy_path.get().strip()
        os.environ["DEPLOY_DIR"] = deploy_path
        existing_env = read_env_file(os.path.join(deploy_path, ".env"))
        saved = get_metadata()
        saved_selection = saved.get("selected_services") if keep_existing else None
        if saved_selection:
            self.selected_services = set(saved_selection)
        else:
            self.selected_services = {key for key, var in self.chk_vars.items() if var.get()}
        session_env = session_secrets(self, deploy_path)  # this folder's only
        env_dict = {}
        if keep_existing:
            env_dict = dict(existing_env or {**saved.get("env_vars", {}), **session_env})
        elif hasattr(self, "env_frame") and hasattr(self.env_frame, "env_entries"):
            for key, entry in list(self.env_frame.env_entries.items()):
                try:
                    if hasattr(entry, "winfo_exists"):
                        if not entry.winfo_exists():
                            continue
                    if hasattr(entry, "get"):
                        val = entry.get()
                        if isinstance(val, bool):
                            env_dict[key] = "true" if val else "false"
                        else:
                            env_dict[key] = str(val).strip()
                except Exception:
                    pass
            
        if adopt is not None:
            from src.modules.plan import desired_env_values
            self.selected_services = set(adopt.selected_services)
            env_dict.update(desired_env_values(adopt))

        # Secrets already in the deployment's .env win over generated ones and
        # over stale metadata (the user may have edited .env, or metadata may
        # be lost); a value typed in the form still wins over both (a secret
        # field the user blanked is a deliberate clear and stays blank).

        if not env_dict.get("HTTP_PASSWORD"):
            env_dict["HTTP_PASSWORD"] = existing_secret(existing_env, "HTTP_PASSWORD") or new_random_password()
        
        env_dict["DOCKERDIR"] = deploy_path
        env_dict["USERDIR"] = deploy_path
        
        # Secrets this session already generated or saw (kept in memory, never
        # in metadata) and, for an old deployment, those still in its metadata.
        remembered = {**saved.get("env_vars", {}), **session_env}
        for key in ["MYSQL_ROOT_PASSWORD", "MYSQL_USER", "MYSQL_PASSWORD", "DB_PASS", "MONGO_PASS", "KOPIA_PASSWORD", "CROWDSEC_API_KEY"]:
            saved_env = remembered
            if key not in env_dict or not env_dict[key]:
                if existing_secret(existing_env, key):
                    env_dict[key] = existing_secret(existing_env, key)
                elif saved_env.get(key):
                    env_dict[key] = saved_env.get(key)
                elif key == "MYSQL_USER":
                    env_dict[key] = "mediauser"
                elif key == "CROWDSEC_API_KEY":
                    env_dict[key] = new_random_password() if "crowdsec" in self.selected_services else ""
                else:
                    env_dict[key] = new_random_password()
                    
        env_dict["CROWDSEC_ENABLED"] = "true" if "crowdsec" in self.selected_services else "false"
        
        seed_opt_in = saved.get("seed_opt_in", True) if keep_existing else True
        if not keep_existing and hasattr(self, "env_frame") and hasattr(self.env_frame, "var_seed_opt_in"):
            try:
                seed_opt_in = bool(self.env_frame.var_seed_opt_in.get())
            except Exception:
                pass

        if adopt is not None and adopt.flags.seed_opt_in is not None:
            seed_opt_in = bool(adopt.flags.seed_opt_in)

        if not persist:
            plain_env, secret_env = split_secret_env(env_dict)
            remember_session_secrets(self, deploy_path, secret_env)
            return set(self.selected_services), plain_env, seed_opt_in

        metadata = get_metadata()
        metadata["selected_services"] = list(self.selected_services)
        # Metadata keeps the non-secret values only (and drops secrets an older
        # version saved there). The secrets stay in memory until the deploy step
        # writes them to .env, the one place they are stored.
        plain_env, secret_env = split_secret_env(env_dict)
        remember_session_secrets(self, deploy_path, secret_env)
        metadata["env_vars"] = plain_env
        metadata["seed_opt_in"] = seed_opt_in
        set_metadata(metadata)

    def update_deploy_summary(self):
        if hasattr(self, "deploy_frame"):
            self.deploy_frame.update_deploy_summary()

    # ------------------------------------------------------------------
    # Change setup / Update: the Review Plan flow (apply design, step 12)
    # ------------------------------------------------------------------

    def run_change_setup(self, d_dir):
        """"Change setup" on an existing deployment: the Services and Credentials pages
        come up filled in from <deploy>/dockersetup.yml (else the saved metadata), and the
        Credentials page leads to Review Plan instead of straight to Deploy."""
        from src.modules.answer_file import load_desired_answer
        from src.modules.plan import desired_env_values
        from src.modules.tier_select import MINIMAL_KEYS

        self.plan_mode = "change"
        self.setup_file_env = {}
        self.build_services_checkboxes()
        try:
            desired, _note = load_desired_answer(d_dir)
        except Exception as e:  # the pages still open, filled in from the metadata
            write_log(f"Change setup: could not read the setup file: {str(e)}", level="WARN")
            desired = None
        if desired is not None:
            wanted = set(desired.selected_services)
            for key, var in self.chk_vars.items():
                var.set(key in wanted)
            self.selected_services = {key for key in wanted if key in self.chk_vars}
            if any(key not in MINIMAL_KEYS for key in wanted):
                self.var_advanced_mode.set(True)
            self.setup_file_env = desired_env_values(desired)
        self.show_services_frame(from_next=True)

    def run_update(self, d_dir):
        """"Update": straight to Review Plan for what <deploy>/dockersetup.yml says.
        A deployment with nothing selected shows its error there and cannot be applied."""
        self.plan_mode = "update"
        self.setup_file_env = {}
        self.show_plan_frame(from_next=True)

    def show_plan_frame(self, from_next=False):
        if from_next:
            self.max_completed_step = max(self.max_completed_step, 4)
            self.current_page = 4
        else:
            if not self.confirm_page_change(4):
                return
            self.current_page = 4
        if self.max_completed_step < 4:
            return
        deploy_dir = os.path.normpath(self.welcome_frame.entry_deploy_path.get().strip())
        os.environ["DEPLOY_DIR"] = deploy_dir
        self.update_navigation_buttons()
        self.select_sidebar_button(self.btn_deploy)
        self.hide_all_frames()
        self.plan_frame.grid(row=0, column=0, sticky="nsew")
        self.plan_frame.show_pending()
        # The wanted state is read here, on the UI thread (the form widgets); only the
        # snapshot and the diff run in the background. Nothing is saved yet.
        try:
            if self.plan_mode == "change":
                from src.modules.answer_file import build_desired_answer
                selected, plain_env, seed_opt_in = self.save_current_selections(persist=False)
                desired, note = build_desired_answer(deploy_dir, sorted(selected), plain_env, seed_opt_in), ""
            else:
                from src.modules.answer_file import load_desired_answer
                desired, note = load_desired_answer(deploy_dir)
                note = note or ""
        except Exception as e:
            self.plan_frame.show_error(str(e))
            return
        self.plan_frame.start(desired, deploy_dir, note)

    def plan_back(self):
        """Back from Review Plan: the Credentials page (Change setup) or the Welcome page (Update)."""
        if self.plan_mode == "change":
            self.show_env_frame()
        else:
            self.show_welcome_frame()

    def apply_reviewed_plan(self):
        """Apply and Deploy on the Review Plan page: refused unless the plan is on show and
        its removals are confirmed. Then the selections are saved (Change setup: from the
        pages; Update: the setup file wins) and the usual pipeline runs."""
        frame = self.plan_frame
        if getattr(self, "deployment_active", False) or not frame.can_apply():
            return
        if self.plan_mode == "update":
            self.save_current_selections(keep_existing=True, adopt=frame.desired)
        else:
            self.save_current_selections()
        self.show_deploy_frame(from_next=True, reviewed=True)
        if hasattr(self, "deploy_frame"):
            self.deploy_frame.log_text.delete("1.0", tk.END)
            self.log_message("[INFO] Applying the reviewed plan...")
            self.trigger_deployment_pipeline()

    def run_full_reset(self, d_dir):
        confirm = messagebox.askyesno(
            "Permanent Wipe Warning", 
            "Are you sure you want to permanently wipe all containers, volumes, and configurations in this directory?\n\nThis action cannot be undone."
        )
        if not confirm:
            return

        # A reset takes the run lock like a deploy: it must not wipe a folder another run is applying to.
        from src.utils.run_lock import RunLockedError, acquire_run_lock, release_run_lock
        lock_dir = os.path.normpath(d_dir)
        try:
            acquire_run_lock(lock_dir)
        except RunLockedError as e:
            messagebox.showerror("Another Run Is Active", str(e))
            return
        try:
            self._start_full_reset(d_dir, lock_dir)
        except BaseException:
            release_run_lock(lock_dir)  # the worker frees it when it ends; it never started
            raise

    def _start_full_reset(self, d_dir, lock_dir):
        dialog = ctk.CTkToplevel(self)
        dialog.title("Resetting System")
        dialog.resizable(False, False)
        self.center_over_parent(dialog, 400, 150)
        
        lbl_msg = ctk.CTkLabel(dialog, text="Wiping all configurations and volumes...", font=ctk.CTkFont(size=13))
        lbl_msg.pack(pady=(20, 10))
        
        prog_bar = ctk.CTkProgressBar(dialog, width=300)
        prog_bar.pack(pady=10)
        prog_bar.configure(mode="indefinite")
        prog_bar.start()
        
        def reset_worker():
            try:
                write_log("[INFO] Commencing full system reset...")
                failures = wipe_deployment(d_dir, log=write_log)

                import src.utils.state as state
                state._metadata_cache = {}

                if failures:
                    detail = "\n".join(f"- {f}" for f in failures)
                    write_log("[ERROR] Reset incomplete; see messages above.")
                    self.after(0, lambda: [
                        dialog.destroy(),
                        messagebox.showerror("Reset Incomplete", f"The reset did not complete cleanly:\n\n{detail}")
                    ])
                    return

                write_log("[SUCCESS] Reset complete. All containers and settings have been wiped!")
                self.after(0, lambda: [
                    dialog.destroy(),
                    messagebox.showinfo("Reset Complete", "All configurations, volumes, and containers have been wiped cleanly."),
                    self.show_welcome_frame()
                ])
            except Exception as e:
                write_log(f"[ERROR] Reset failed: {str(e)}")
                self.after(0, lambda msg=str(e): [
                    dialog.destroy(),
                    messagebox.showerror("Reset Failed", f"An error occurred during reset: {msg}")
                ])
            finally:
                from src.utils.run_lock import release_run_lock
                release_run_lock(lock_dir)

        t = threading.Thread(target=reset_worker)
        t.daemon = True
        t.start()

    def log_message(self, message: str):
        self.log_queue.put(message)

    def read_log_queue(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                
                show_verbose = self.verbose_logging_var.get()
                is_debug = "[DEBUG]" in msg or "[TRACE]" in msg or msg.startswith("[DEBUG]") or msg.startswith("[TRACE]")
                
                if (show_verbose or not is_debug) and hasattr(self, "deploy_frame"):
                    self.deploy_frame.log_text.insert(tk.END, msg + "\n")
                    self.deploy_frame.log_text.see(tk.END)
                
                if hasattr(self, "logs_view_frame") and hasattr(self.logs_view_frame, "append_log_message"):
                    self.logs_view_frame.append_log_message(msg, is_debug)
                            
                self.log_queue.task_done()
        except queue.Empty:
            pass
        self.after(100, self.read_log_queue)

    def trigger_deployment_pipeline(self):
        try:
            subprocess.run(
                ["docker", "info"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=4,
                env=get_clean_env()
            )
        except Exception:
            messagebox.showerror(
                "Docker Daemon Offline",
                "Docker daemon is not running. Please start Docker Desktop/Daemon and try again."
            )
            return

        # One apply at a time per deployment folder (a command-line run may hold the lock).
        from src.utils.run_lock import RunLockedError, acquire_run_lock
        try:
            acquire_run_lock(os.path.normpath(get_deploy_dir()))
        except RunLockedError as e:
            messagebox.showerror("Another Run Is Active", str(e))
            return

        # The worker frees the lock when it ends. Until it has started, anything that raises here
        # would leave the lock behind and lock the next deploy out, so it is released on the way out.
        try:
            from src.apps.stitch_helpers import set_seed_opt_in
            set_seed_opt_in(get_metadata().get("seed_opt_in", True))

            if hasattr(self, "deploy_frame"):
                self.deploy_frame.btn_start_deploy.configure(state="disabled", text="Deploying...")
                self.deploy_frame.log_text.delete("1.0", tk.END)
                self.deploy_frame.show_cancel_button(True)

            self.deployment_active = True
            self.deployment_cancel_requested = False
            # Read Tk variables on the UI thread; the worker must not touch Tk.
            self._deploy_verbose = bool(self.verbose_logging_var.get())
            self.update_navigation_buttons()

            t = threading.Thread(target=self.deployment_worker)
            t.daemon = True
            t.start()
        except BaseException:
            self.deployment_active = False
            from src.utils.run_lock import release_run_lock
            release_run_lock(os.path.normpath(get_deploy_dir()))
            raise

    def request_deployment_cancel(self):
        """Called from the UI thread (Cancel button). Sets a flag the worker
        thread polls between pipeline steps; the worker stops cleanly after
        finishing whatever step is currently in flight."""
        if not self.deployment_active:
            return
        self.deployment_cancel_requested = True
        if hasattr(self, "deploy_frame"):
            self.deploy_frame.btn_cancel_deploy.configure(state="disabled", text="Cancelling...")

    def _set_step_status(self, step_key, status_text, color="white"):
        if hasattr(self, "deploy_frame"):
            self.after(0, lambda: self.deploy_frame.update_step_status(step_key, status_text, color))

    def _set_progress(self, val):
        if hasattr(self, "deploy_frame"):
            self.after(0, lambda: self.deploy_frame.update_progress_bar(val))

    def _mark_remaining_cancelled(self, remaining_keys):
        for k in remaining_keys:
            self._set_step_status(k, "Cancelled", "#888888")

    def _mark_running_steps_failed(self, step_keys):
        """UI-thread only: flips any step still showing as running to Failed."""
        if not hasattr(self, "deploy_frame"):
            return
        for k in step_keys:
            txt = self.deploy_frame.step_indicators[k].cget("text")
            if "⚙" in txt or "Running" in txt:
                self.deploy_frame.update_step_status(k, "Failed", "red")

    def deployment_worker(self):
        deploy_dir = get_deploy_dir()
        all_steps = ["Preflight", "Dirs", "Network", "Compose", "Containers", "Stitch"]

        if hasattr(self, "deploy_frame"):
            for key in self.deploy_frame.step_indicators:
                self._set_step_status(key, "Ready", ["#000000", "#FFFFFF"])
            self._set_progress(0.0)

            if getattr(self, "_deploy_verbose", False):
                os.environ["DEBUG_LOGGING"] = "true"
            else:
                os.environ["DEBUG_LOGGING"] = "false"

        def cancelled_now(after_step_key, remaining):
            """Returns True (and marks remaining steps Cancelled) if the user
            requested cancellation. Stops cleanly after the just-completed
            step rather than mid-step."""
            if self.deployment_cancel_requested:
                self.log_message(f"[WARN] Deployment cancelled after step: {after_step_key}.")
                self._mark_remaining_cancelled(remaining)
                return True
            return False

        try:
            # 1. Preflight
            self._set_step_status("Preflight", "Running", "#FFCC00")
            self._set_progress(0.05)
            self.log_message("[INFO] Starting preflight system validation checks...")
            set_log_path(os.path.join(deploy_dir, "logs"))
            mark_run_start()
            run_system_preflight()
            self._set_step_status("Preflight", "Completed", "green")
            if cancelled_now("Preflight", ["Dirs", "Network", "Compose", "Containers", "Stitch"]):
                return

            # 2. Directories
            self._set_step_status("Dirs", "Running", "#FFCC00")
            self._set_progress(0.12)
            self.log_message("[INFO] Constructing deployment folder structures...")

            metadata = get_metadata()
            env_vars = {**metadata.get("env_vars", {}), **session_secrets(self, deploy_dir)}
            env_path = os.path.normpath(os.path.join(deploy_dir, ".env"))
            write_env_file(env_path, env_vars)  # ValueError -> generic handler marks the deploy failed

            setup_directories()
            self._set_step_status("Dirs", "Completed", "green")
            if cancelled_now("Dirs", ["Network", "Compose", "Containers", "Stitch"]):
                return

            # 3. Environment Secrets and Networks
            self._set_step_status("Network", "Running", "#FFCC00")
            self._set_progress(0.2)
            self.log_message("[INFO] Constructing secure Docker networks...")
            setup_networks()
            self._set_step_status("Network", "Completed", "green")
            if cancelled_now("Network", ["Compose", "Containers", "Stitch"]):
                return

            # 4. Compose build
            self._set_step_status("Compose", "Running", "#FFCC00")
            self._set_progress(0.3)
            self.log_message("[INFO] Generating Docker Compose stacks config files...")
            # GPU detection for Plex/Jellyfin hardware transcoding, without a prompt (/dev/dri
            # is enabled when found, NVIDIA only for a deployment that already used it).
            configure_hw_transcoding(get_metadata().get("selected_services", []), interactive=False)
            build_compose_stacks()
            write_setup_file()  # the record of this run, kept even if a later step fails
            self._set_step_status("Compose", "Completed", "green")
            if cancelled_now("Compose", ["Containers", "Stitch"]):
                return

            # 5. Launch containers - this is by far the longest step (image pulls),
            # so it gets the largest slice of the progress bar.
            self._set_step_status("Containers", "Running", "#FFCC00")
            self._set_progress(0.35)
            self.log_message("[INFO] Executing compose pulls and starting container stacks in parallel...")
            deploy_stacks()

            stacks_dir = os.path.join(deploy_dir, "stacks")
            if os.path.exists(stacks_dir):
                for name in os.listdir(stacks_dir):
                    fpath = os.path.join(stacks_dir, name)
                    if os.path.isdir(fpath) and not name.startswith("."):  # not .removed
                        try:
                            shutil.copy(env_path, os.path.join(fpath, ".env"))
                        except Exception:
                            pass
            self._set_step_status("Containers", "Completed", "green")
            self._set_progress(0.9)
            if cancelled_now("Containers", ["Stitch"]):
                return

            # 6. Auto config
            self._set_step_status("Stitch", "Running", "#FFCC00")
            self.log_message("[INFO] Commencing automated API token alignment and dashboard stitching...")
            # Cancel also ends the stitching retry wait (the worker polls the flag).
            auto_stitch_services(should_cancel=lambda: self.deployment_cancel_requested)
            self._set_step_status("Stitch", "Completed", "green")
            self._set_progress(1.0)
            # Cancel pressed during the last step: nothing is left to skip, but the
            # user asked to stop, so no success message and no jump to the summary
            # (the "Deployment Cancelled" warning is shown from the finally block).
            if cancelled_now("Stitch", []):
                return
            self.log_message("[SUCCESS] Setup successfully deployed!")

            self.after(500, self._open_summary_after_deploy)

        except Exception as e:
            if hasattr(self, "deploy_frame"):
                # Tk widget reads must happen on the UI thread; queued after
                # the pending "Running" updates so they are visible by then.
                self.after(0, lambda: self._mark_running_steps_failed(all_steps))
            self.log_message(f"[ERROR] Setup failed: {str(e)}")
            import traceback
            write_log(traceback.format_exc(), level="ERROR")
            err_msg = f"An error occurred during deployment:\n\n{str(e)}\n\nPlease check the logs for detailed information."
            self.after(0, lambda: self.show_deployment_failure_dialog(err_msg))
        finally:
            from src.utils.run_lock import release_run_lock
            release_run_lock(os.path.normpath(deploy_dir))
            self.deployment_active = False
            cancel_was_requested = self.deployment_cancel_requested
            self.deployment_cancel_requested = False
            self.after(0, self.update_navigation_buttons)
            if hasattr(self, "deploy_frame"):
                self.after(0, lambda: self.deploy_frame.btn_start_deploy.configure(state="normal", text="Deploy Stack Now"))
                self.after(0, lambda: self.deploy_frame.show_cancel_button(False))
            if cancel_was_requested:
                self.after(0, lambda: messagebox.showwarning(
                    "Deployment Cancelled",
                    "Deployment was cancelled after completing the current step.\n\n"
                    "Some containers or Docker stacks may have already been created and left running. "
                    "Re-running the deployment is safe — the setup process is idempotent and will "
                    "reconcile any partially-created state."
                ))

    def show_deployment_failure_dialog(self, err_msg: str):
        dialog = ctk.CTkToplevel(self)
        dialog.title("Deployment Failed")
        dialog.resizable(False, False)
        self.center_over_parent(dialog, 460, 220)

        lbl_icon = ctk.CTkLabel(dialog, text="⚠ Deployment Failed", font=ctk.CTkFont(size=17, weight="bold"), text_color="red")
        lbl_icon.pack(pady=(20, 10))

        lbl_msg = ctk.CTkLabel(dialog, text=err_msg, wraplength=400, justify="left", font=ctk.CTkFont(size=12))
        lbl_msg.pack(pady=(0, 15), padx=20)

        btn_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        btn_frame.pack(pady=(0, 20))

        def on_view_logs():
            dialog.destroy()
            self.show_logs_frame()

        def on_retry():
            dialog.destroy()
            self.trigger_deployment_pipeline()

        btn_logs = ctk.CTkButton(btn_frame, text="View Logs", width=120, command=on_view_logs)
        btn_logs.pack(side="left", padx=(0, 10))

        btn_retry = ctk.CTkButton(btn_frame, text="Retry", width=120, fg_color="green", hover_color="#006400", command=on_retry)
        btn_retry.pack(side="left", padx=(10, 0))

        btn_close = ctk.CTkButton(dialog, text="Close", width=100, fg_color="transparent", border_width=1, command=dialog.destroy)
        btn_close.pack(pady=(0, 15))

        bind_escape_to_close(dialog)

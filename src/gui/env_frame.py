import os
import sys
import tkinter as tk
import customtkinter as ctk
import tkinter.ttk as ttk
from tkinter import filedialog
import webbrowser
from src.gui.base_frame import BaseFrame
from src.utils.state import get_metadata
from src.utils.paths import get_deploy_dir
from src.utils.validation import (
    is_secret_field,
    is_valid_numeric_id,
    is_plausible_directory_path,
    is_non_empty,
    passwords_match,
    detect_available_windows_drives,
    detect_linux_mount_points,
)
from src.modules.env_wizard import COMMON_ZONES, detect_timezone, detect_puid_pgid, new_random_password, read_env_file, is_secret_name, session_secrets
from src.apps.loader import load_apps

ERROR_COLOR = "#E03131"
ACCENT_COLOR = ["#1F6AA5", "#3B8ED0"]


class EnvFrame(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        self.env_entries = {}
        # field_key -> error CTkLabel (created lazily, only shown when invalid)
        self.error_labels = {}
        # field_key -> bool, current validity
        self.field_validity = {}
        self.extra_mount_vars = {}

        lbl_title = ctk.CTkLabel(self, text="Configure Environment Credentials", font=ctk.CTkFont(size=24, weight="bold"))
        lbl_title.grid(row=0, column=0, pady=(10, 5), sticky="w")

        lbl_desc = ctk.CTkLabel(self, text="Provide configuration settings and API keys for the selected services. Defaults will be used if left blank.", font=ctk.CTkFont(size=13))
        lbl_desc.grid(row=1, column=0, pady=(0, 10), sticky="w")

        self.env_scroll = ctk.CTkScrollableFrame(self, corner_radius=8)
        self.env_scroll.grid(row=2, column=0, sticky="nsew", pady=10)
        self.env_scroll.grid_columnconfigure(1, weight=1)

        # Navigation
        nav_buttons = ctk.CTkFrame(self, fg_color="transparent")
        nav_buttons.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        nav_buttons.grid_columnconfigure(0, weight=1)

        btn_back = ctk.CTkButton(nav_buttons, text="Back", width=100, corner_radius=8, command=self.controller.show_services_frame)
        btn_back.grid(row=0, column=0, sticky="w")

        self.btn_next = ctk.CTkButton(nav_buttons, text="Next: Deploy Stack", width=180, corner_radius=8, command=lambda: self.controller.show_deploy_frame(from_next=True))
        self.btn_next.grid(row=0, column=1, sticky="e")

    # ------------------------------------------------------------------
    # Inline validation helpers
    # ------------------------------------------------------------------

    def _get_error_label(self, key, row, column=1):
        if key not in self.error_labels:
            lbl = ctk.CTkLabel(self.env_scroll, text="", font=ctk.CTkFont(size=10), text_color=ERROR_COLOR)
            self.error_labels[key] = lbl
        return self.error_labels[key]

    def _set_field_error(self, widget, err_label, row, message, grid_kwargs=None):
        if message:
            try:
                widget.configure(border_color=ERROR_COLOR, border_width=2)
            except Exception:
                pass
            err_label.configure(text=message)
            gk = dict(grid_kwargs or {})
            gk.setdefault("row", row)
            gk.setdefault("column", 1)
            gk.setdefault("padx", 10)
            gk.setdefault("pady", (0, 2))
            gk.setdefault("sticky", "w")
            err_label.grid(**gk)
        else:
            try:
                widget.configure(border_color=["#979DA2", "#565B5E"], border_width=1)
            except Exception:
                pass
            err_label.grid_forget()

    def _update_next_button_state(self):
        valid = all(self.field_validity.values())
        self.btn_next.configure(state="normal" if valid else "disabled")

    def build_dynamic_env_fields(self):
        for widget in self.env_scroll.winfo_children():
            widget.destroy()

        self.env_entries = {}
        self.error_labels = {}
        self.field_validity = {}
        self.extra_mount_vars = {}

        metadata = get_metadata()
        saved_env = dict(metadata.get("env_vars", {}))
        # Secrets are not kept in metadata; the controller holds this session's.
        saved_env.update(session_secrets(self.controller, get_deploy_dir()))
        # Secrets in the deployment's .env (possibly hand-edited, or newer than
        # metadata) are what the stack really uses: show those, not stale copies.
        deploy_dir = get_deploy_dir()
        if deploy_dir:
            on_disk = read_env_file(os.path.join(deploy_dir, ".env"))
            saved_env.update({k: v for k, v in on_disk.items() if v and is_secret_name(k)})
        # Change setup: what dockersetup.yml states (non-secret values only) wins over the
        # saved copies, so a hand edit of the file shows here and in the plan.
        saved_env.update(getattr(self.controller, "setup_file_env", None) or {})
        self.btn_next.configure(text="Next: Review Plan" if getattr(self.controller, "plan_mode", None) == "change"
                                else "Next: Deploy Stack")

        import platform
        detected_tz = detect_timezone()
        default_tz = saved_env.get("TZ", detected_tz)
        tz_was_auto_detected = "TZ" not in saved_env
        detected_puid, detected_pgid = detect_puid_pgid(deploy_dir, saved_env)
        default_puid = saved_env.get("PUID", detected_puid)
        default_pgid = saved_env.get("PGID", detected_pgid)
        default_media = saved_env.get("DATADRIVE", "D:/Media" if platform.system() == "Windows" else os.path.expanduser("~/media"))

        row_idx = 0

        def add_standard_row(key, description, default_val):
            nonlocal row_idx
            lbl = ctk.CTkLabel(self.env_scroll, text=f"{key}:", font=ctk.CTkFont(size=12, weight="bold"))
            lbl.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")

            val = saved_env.get(key, default_val)
            entry = ctk.CTkEntry(self.env_scroll, placeholder_text=description, width=400, corner_radius=6)
            entry.insert(0, val)
            entry.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")

            self.env_entries[key] = entry
            row_idx += 1
            return entry

        # ---- Timezone Combobox (auto-detected) ----
        tz_label_frame = ctk.CTkFrame(self.env_scroll, fg_color="transparent")
        tz_label_frame.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")
        lbl_tz = ctk.CTkLabel(tz_label_frame, text="TZ (Timezone):", font=ctk.CTkFont(size=12, weight="bold"))
        lbl_tz.pack(side="left")

        tz_row = row_idx
        cb_tz = ttk.Combobox(self.env_scroll, values=COMMON_ZONES, width=37, state="readonly")
        cb_tz.set(default_tz)
        cb_tz.grid(row=row_idx, column=1, padx=10, pady=(5, 0), sticky="w")
        self.env_entries["TZ"] = cb_tz
        row_idx += 1

        if tz_was_auto_detected:
            lbl_tz_hint = ctk.CTkLabel(
                self.env_scroll,
                text=f"detected automatically from your system ({detected_tz})",
                font=ctk.CTkFont(size=10, slant="italic"),
                text_color=["#6B7280", "#9CA3AF"]
            )
            lbl_tz_hint.grid(row=row_idx, column=1, padx=10, pady=(0, 5), sticky="w")
            row_idx += 1

        # ---- PUID & PGID with numeric validation ----
        entry_puid = add_standard_row("PUID", "Local User PID (Default: 1000)", default_puid)
        entry_pgid = add_standard_row("PGID", "Local Group GID (Default: 1000)", default_pgid)

        def make_numeric_validator(entry, key, row):
            err_label = self._get_error_label(key, row)

            def validate(event=None):
                val = entry.get().strip()
                ok = is_valid_numeric_id(val)
                self.field_validity[key] = ok
                self._set_field_error(entry, err_label, row, "" if ok else "Must be a whole number (e.g. 1000).")
                self._update_next_button_state()
            return validate

        val_puid = make_numeric_validator(entry_puid, "PUID", row_idx - 2)
        val_pgid = make_numeric_validator(entry_pgid, "PGID", row_idx - 1)
        entry_puid.bind("<KeyRelease>", val_puid)
        entry_pgid.bind("<KeyRelease>", val_pgid)
        val_puid()
        val_pgid()

        # ---- HTTP_USERNAME ----
        add_standard_row("HTTP_USERNAME", "Management Username (Default: admin)", "admin")

        # ---- HTTP_PASSWORD + confirm ----
        # No saved password: pre-fill a generated one (and its confirmation) so
        # the user has nothing to type; they can still replace it.
        initial_password = saved_env.get("HTTP_PASSWORD") or new_random_password()
        lbl_pass = ctk.CTkLabel(self.env_scroll, text="HTTP_PASSWORD:", font=ctk.CTkFont(size=12, weight="bold"))
        lbl_pass.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")

        pass_frame = ctk.CTkFrame(self.env_scroll, fg_color="transparent")
        pass_frame.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")

        entry_pass = ctk.CTkEntry(pass_frame, placeholder_text="Management Password (leave blank to generate)", show="*", width=250, corner_radius=6)
        entry_pass.insert(0, initial_password)
        entry_pass.grid(row=0, column=0, sticky="ew")

        def toggle_pass():
            if entry_pass.cget("show") == "*":
                entry_pass.configure(show="")
                entry_confirm.configure(show="")
                btn_toggle.configure(text="Hide")
            else:
                entry_pass.configure(show="*")
                entry_confirm.configure(show="*")
                btn_toggle.configure(text="Show")

        btn_toggle = ctk.CTkButton(pass_frame, text="Show", width=60, corner_radius=6, command=toggle_pass)
        btn_toggle.grid(row=0, column=1, padx=(10, 0))

        pass_row = row_idx
        row_idx += 1

        # Confirm password row (skipped/auto-filled when using Random)
        lbl_confirm = ctk.CTkLabel(self.env_scroll, text="Confirm Password:", font=ctk.CTkFont(size=12))
        lbl_confirm.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")

        confirm_frame = ctk.CTkFrame(self.env_scroll, fg_color="transparent")
        confirm_frame.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")

        entry_confirm = ctk.CTkEntry(confirm_frame, placeholder_text="Re-enter password to confirm", show="*", width=250, corner_radius=6)
        entry_confirm.insert(0, initial_password)
        entry_confirm.grid(row=0, column=0, sticky="ew")

        def generate_rand():
            new_pass = new_random_password()
            entry_pass.delete(0, tk.END)
            entry_pass.insert(0, new_pass)
            # Auto-fill/skip the confirm field when using the generator - the
            # user didn't type it, so there's nothing ambiguous to confirm.
            entry_confirm.delete(0, tk.END)
            entry_confirm.insert(0, new_pass)
            validate_password()

        btn_random = ctk.CTkButton(pass_frame, text="Random", width=70, corner_radius=6, command=generate_rand)
        btn_random.grid(row=0, column=2, padx=(10, 0))

        confirm_row = row_idx
        row_idx += 1

        err_pass_label = self._get_error_label("HTTP_PASSWORD_CONFIRM", confirm_row)

        def validate_password(event=None):
            pw = entry_pass.get()
            cf = entry_confirm.get()
            ok = passwords_match(pw, cf)
            self.field_validity["HTTP_PASSWORD_CONFIRM"] = ok
            self._set_field_error(
                entry_confirm, err_pass_label, confirm_row,
                "" if ok else "Passwords do not match."
            )
            self._update_next_button_state()

        entry_pass.bind("<KeyRelease>", validate_password)
        entry_confirm.bind("<KeyRelease>", validate_password)
        validate_password()

        self.env_entries["HTTP_PASSWORD"] = entry_pass

        # ---- DATADRIVE (Media folder directory) with Browse button ----
        lbl_media = ctk.CTkLabel(self.env_scroll, text="DATADRIVE (Media Folder):", font=ctk.CTkFont(size=12, weight="bold"))
        lbl_media.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")

        media_frame = ctk.CTkFrame(self.env_scroll, fg_color="transparent")
        media_frame.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")

        entry_media = ctk.CTkEntry(media_frame, placeholder_text="Media folder directory path", width=330, corner_radius=6)
        entry_media.insert(0, default_media)
        entry_media.grid(row=0, column=0, sticky="ew")

        def browse_media():
            folder = filedialog.askdirectory(initialdir=entry_media.get())
            if folder:
                entry_media.delete(0, tk.END)
                entry_media.insert(0, os.path.normpath(folder))
                validate_media()

        btn_browse = ctk.CTkButton(media_frame, text="Browse...", width=60, corner_radius=6, command=browse_media)
        btn_browse.grid(row=0, column=1, padx=(10, 0))

        self.env_entries["DATADRIVE"] = entry_media
        media_row = row_idx
        row_idx += 1

        err_media_label = self._get_error_label("DATADRIVE", media_row)

        def validate_media(event=None):
            val = entry_media.get().strip()
            ok = is_non_empty(val) and is_plausible_directory_path(val)
            self.field_validity["DATADRIVE"] = ok
            self._set_field_error(
                entry_media, err_media_label, media_row,
                "" if ok else "Enter a valid directory path (e.g. D:/Media or /mnt/media)."
            )
            self._update_next_button_state()

        entry_media.bind("<KeyRelease>", validate_media)
        validate_media()

        # ---- EXTRA_MOUNTS: additional drive mounts for FileBrowser/CloudCmd ----
        if "filebrowser" in self.controller.selected_services or "cloudcmd" in self.controller.selected_services:
            row_idx = self._build_extra_mounts_section(row_idx, saved_env)

        # ---- Dynamic settings fields from Pydantic config models in selected apps ----
        apps_dict = load_apps()
        for svc in sorted(self.controller.selected_services):
            if svc in apps_dict:
                app = apps_dict[svc]
                if app.config_model:
                    # Category section title
                    lbl_sect = ctk.CTkLabel(self.env_scroll, text=f"{app.name} Settings", font=ctk.CTkFont(size=14, weight="bold"), text_color=ACCENT_COLOR)
                    lbl_sect.grid(row=row_idx, column=0, columnspan=2, pady=(18, 6), sticky="w")
                    row_idx += 1
                    sep = ctk.CTkFrame(self.env_scroll, height=1, fg_color=["#D0D0D0", "#3A3A3A"])
                    sep.grid(row=row_idx, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 8))
                    row_idx += 1

                    for field_name, field_info in app.config_model.model_fields.items():
                        # Label
                        description = field_info.description or field_name
                        lbl_field = ctk.CTkLabel(self.env_scroll, text=f"{field_name}:", font=ctk.CTkFont(size=12, weight="bold"))
                        lbl_field.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")

                        extra = field_info.json_schema_extra or {}
                        is_secret = is_secret_field(field_name, extra)
                        default_val = field_info.default if field_info.default is not None else ""
                        val = saved_env.get(field_name, default_val)

                        # Input widget based on field type
                        field_type = field_info.annotation

                        input_frame = ctk.CTkFrame(self.env_scroll, fg_color="transparent")
                        input_frame.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")

                        if field_type is bool:
                            var = tk.BooleanVar(value=(str(val).lower() == "true" or val is True or val == 1))
                            chk = ctk.CTkSwitch(input_frame, text=description, variable=var)
                            chk.pack(side="left", anchor="w")
                            # We store the variable in the entries dict so we can retrieve its value
                            self.env_entries[field_name] = var
                        elif field_name == "ROUTED_SERVICES" and app.key == "gluetun":
                            # Custom checkboxes widget for Gluetun
                            all_apps = load_apps()

                            checkbox_frame = ctk.CTkScrollableFrame(input_frame, height=100)
                            checkbox_frame.pack(side="left", fill="x", expand=True)

                            # Build a list of selected apps excluding gluetun and core apps
                            routeable_svcs = [s for s in sorted(self.controller.selected_services) if s != "gluetun" and all_apps.get(s, None) and all_apps[s].stack_group not in ["core", "maintenance"]]

                            chk_vars = {}
                            saved_list = [v.strip() for v in str(val).split(",")] if val else []
                            for idx, r_svc in enumerate(routeable_svcs):
                                var = tk.StringVar(value=r_svc if r_svc in saved_list else "")
                                chk = ctk.CTkCheckBox(checkbox_frame, text=all_apps[r_svc].name, variable=var, onvalue=r_svc, offvalue="")
                                chk.pack(anchor="w", pady=2)
                                chk_vars[r_svc] = var

                            class ProxyVar:
                                def __init__(self, cv):
                                    self.cv = cv
                                def get(self):
                                    return ",".join([v.get() for v in self.cv.values() if v.get()])
                            self.env_entries[field_name] = ProxyVar(chk_vars)
                        elif is_secret:
                            entry_sec = ctk.CTkEntry(input_frame, placeholder_text=description, show="*", width=250, corner_radius=6)
                            entry_sec.insert(0, str(val))
                            entry_sec.pack(side="left", fill="x", expand=True)

                            def make_toggle_sec(ent=entry_sec):
                                return lambda: ent.configure(show="" if ent.cget("show") == "*" else "*")

                            btn_t = ctk.CTkButton(input_frame, text="👁", width=35, corner_radius=6, command=make_toggle_sec(entry_sec))
                            btn_t.pack(side="left", padx=(5, 0))

                            self.env_entries[field_name] = entry_sec
                        else:
                            entry_std = ctk.CTkEntry(input_frame, placeholder_text=description, width=330, corner_radius=6)
                            entry_std.insert(0, str(val))
                            entry_std.pack(side="left", fill="x", expand=True)

                            self.env_entries[field_name] = entry_std

                        # Help link URL button if specified in the schema
                        help_url = extra.get("help_url")
                        if help_url:
                            btn_help = ctk.CTkLabel(
                                input_frame,
                                text="❓",
                                font=ctk.CTkFont(size=12),
                                text_color=ACCENT_COLOR,
                                cursor="hand2"
                            )
                            btn_help.pack(side="left", padx=(8, 0))
                            btn_help.bind("<Button-1>", lambda event, u=help_url: webbrowser.open(u))

                        row_idx += 1

        # ---- Seeded-defaults opt-in (GUI parity with the CLI's
        # get_seed_opt_in() safe_confirm prompt in stitch_helpers.py) ----
        sep_seed = ctk.CTkFrame(self.env_scroll, height=1, fg_color=["#D0D0D0", "#3A3A3A"])
        sep_seed.grid(row=row_idx, column=0, columnspan=2, sticky="ew", padx=10, pady=(18, 8))
        row_idx += 1

        saved_seed_opt_in = metadata.get("seed_opt_in", True)
        self.var_seed_opt_in = tk.BooleanVar(value=bool(saved_seed_opt_in))
        chk_seed = ctk.CTkCheckBox(
            self.env_scroll,
            text="Seed recommended free indexers & auto-download lists",
            variable=self.var_seed_opt_in,
            corner_radius=6,
        )
        chk_seed.grid(row=row_idx, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="w")
        row_idx += 1

        self._update_next_button_state()
        self._bind_enter_key_navigation()

    def _bind_enter_key_navigation(self):
        """Keyboard-navigation parity: pressing Enter in any text-entry field
        moves focus to the next field (in the same top-to-bottom order the
        fields were built in), and pressing it in the last field submits
        the page (same as clicking Next), provided the form currently
        validates."""
        focusable_widgets = [
            w for w in self.env_entries.values()
            if hasattr(w, "bind") and hasattr(w, "focus_set")
        ]

        def make_advance(index):
            def _advance(event=None):
                if index + 1 < len(focusable_widgets):
                    focusable_widgets[index + 1].focus_set()
                else:
                    if all(self.field_validity.values()):
                        self.controller.show_deploy_frame(from_next=True)
                return "break"
            return _advance

        for i, widget in enumerate(focusable_widgets):
            try:
                widget.bind("<Return>", make_advance(i))
            except Exception:
                pass

    def _build_extra_mounts_section(self, row_idx, saved_env):
        """FileBrowser/CloudCmd GUI parity with the CLI wizard's EXTRA_MOUNTS
        prompt (see src/modules/env_wizard.py:411-450 for the reference
        format this must match: a comma-separated list of mount paths)."""
        lbl_sect = ctk.CTkLabel(self.env_scroll, text="Additional Drive Mounts", font=ctk.CTkFont(size=14, weight="bold"), text_color=ACCENT_COLOR)
        lbl_sect.grid(row=row_idx, column=0, columnspan=2, pady=(18, 4), sticky="w")
        row_idx += 1

        lbl_hint = ctk.CTkLabel(
            self.env_scroll,
            text="FileBrowser/CloudCmd detected. Select extra drives to expose for web file access.",
            font=ctk.CTkFont(size=11, slant="italic"),
            text_color=["#6B7280", "#9CA3AF"]
        )
        lbl_hint.grid(row=row_idx, column=0, columnspan=2, padx=10, pady=(0, 6), sticky="w")
        row_idx += 1

        saved_mounts = [v.strip() for v in str(saved_env.get("EXTRA_MOUNTS", "")).split(",") if v.strip()]

        mounts_frame = ctk.CTkFrame(self.env_scroll, corner_radius=8)
        mounts_frame.grid(row=row_idx, column=0, columnspan=2, padx=10, pady=5, sticky="ew")
        row_idx += 1

        import platform
        self.extra_mount_vars = {}
        mount_row = 0

        if platform.system() == "Windows":
            drives = detect_available_windows_drives()
            for drive in drives:
                mount_path = f"{drive}:/"
                var = tk.BooleanVar(value=mount_path in saved_mounts)
                chk = ctk.CTkCheckBox(mounts_frame, text=f"Drive {drive}:\\", variable=var)
                chk.grid(row=mount_row, column=0, padx=15, pady=6, sticky="w")
                self.extra_mount_vars[mount_path] = var
                mount_row += 1
            if not drives:
                lbl_none = ctk.CTkLabel(mounts_frame, text="No additional drives detected.", font=ctk.CTkFont(size=11, slant="italic"))
                lbl_none.grid(row=0, column=0, padx=15, pady=8, sticky="w")
        else:
            mount_points = detect_linux_mount_points()
            for mp in mount_points:
                var = tk.BooleanVar(value=mp in saved_mounts)
                chk = ctk.CTkCheckBox(mounts_frame, text=mp, variable=var)
                chk.grid(row=mount_row, column=0, padx=15, pady=6, sticky="w")
                self.extra_mount_vars[mp] = var
                mount_row += 1
            if not mount_points:
                lbl_none = ctk.CTkLabel(mounts_frame, text="No additional mount points detected under /mnt or /media.", font=ctk.CTkFont(size=11, slant="italic"))
                lbl_none.grid(row=0, column=0, padx=15, pady=8, sticky="w")

        class ExtraMountsVar:
            """Duck-types the same .get() interface as a tk entry/var so
            save_current_selections() in the controller can treat it
            uniformly with all other env_entries."""
            def __init__(self, mount_vars):
                self.mount_vars = mount_vars

            def get(self):
                return ",".join([path for path, v in self.mount_vars.items() if v.get()])

        self.env_entries["EXTRA_MOUNTS"] = ExtraMountsVar(self.extra_mount_vars)

        return row_idx

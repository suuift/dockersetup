import gc
import os
import sys
import json
import re
import shlex
import shutil
import subprocess
import threading
import tkinter as tk
import customtkinter as ctk
from tkinter import filedialog, messagebox
from src.gui.base_frame import BaseFrame, bind_escape_to_close
from src.utils.paths import get_deploy_dir, get_clean_env
from src.utils.state import get_metadata, set_metadata
from src.utils.clipboard import copy_to_clipboard
from src.gui import actions as gui_actions
from src.modules.verify_deploy import _is_action_needed

_PTS_ARGS = ["docker", "compose", "run", "--rm", "plextraktsync"]


_HOMEPAGE_FILES = ("services.yaml", "widgets.yaml", "bookmarks.yaml", "docker.yaml")


def homepage_untracked_files(deploy_dir, metadata=None) -> list:
    """Names of the Homepage dashboard files that exist in appdata/homepage/config with no digest
    recorded in generated_configs: written by a DockerSetup from before digests were kept (or put
    there by hand). Setup leaves those as they are. A fresh deployment has none: every file setup
    writes is tracked."""
    if not deploy_dir:
        return []
    if metadata is None:
        metadata = get_metadata()
    tracked = (metadata.get("generated_configs") or {}).get("homepage") or {}
    return [name for name in _HOMEPAGE_FILES
            if f"appdata/homepage/config/{name}" not in tracked
            and os.path.isfile(os.path.join(deploy_dir, "appdata", "homepage", "config", name))]


def next_steps_checklist(selected, deploy_dir=None) -> list:
    """(metadata key, text) of the Next Steps checklist for the selected services. `deploy_dir`
    lets it look for state that only some deployments have (Homepage files from an older version)."""
    items = [
        ("dockge_verified", "Access Dockge to confirm all compose stacks have successfully initialized and run."),
        ("indexers_configured", "Open Prowlarr and configure your Torrent/Usenet indexers (they will sync to Sonarr/Radarr automatically)."),
        ("download_clients_linked", "Verify download clients (SABnzbd or qBittorrent) are correctly linked to your PVR tools (Sonarr, Radarr, etc.)."),
        ("library_folders_mapped", "Map your library folders in Sonarr and Radarr, ensuring they match the mounted media path (/tv, /movies)."),
        ("homepage_reviewed", "Open Homepage Dashboard to view live health status widgets for all services."),
    ]
    if "notifiarr" in selected:
        items.append(("notifiarr_account_key", "Notifiarr: paste your notifiarr.com account API key "
                      "(https://notifiarr.com/panel/account) into NOTIFIARR_API_KEY in .env and run DockerSetup again. "
                      "Your local Sonarr/Radarr/Lidarr/Prowlarr are already linked."))
    if "homarr" in selected:
        items.append(("homarr_integrations", "Homarr: create your admin account on first open, then add your apps under "
                      "Management > Integrations (Homarr has no setting or API setup can fill in before an account exists). "
                      "Use the container names as hosts, e.g. http://sonarr:8989 with the API keys from the Sonarr/Radarr "
                      "settings (they are also in .env as SONARR_API_KEY etc.)."))
    older = homepage_untracked_files(deploy_dir) if "homepage" in selected else []
    if older:
        items.append(("homepage_older_files", f"Homepage: {', '.join(older)} in appdata/homepage/config "
                      "was written by an older DockerSetup and is kept as it is, so it does not follow a changed app "
                      "selection. To rebuild it, delete it and run DockerSetup again; from then on it is updated "
                      "until you edit it."))
    return items


def applescript_quote(text: str) -> str:
    """Escapes text for embedding inside an AppleScript double-quoted string."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def build_terminal_launch(platform: str, work_dir: str, which=shutil.which):
    """Builds (argv, popen_kwargs) to open an interactive terminal running the
    PlexTraktSync auth in work_dir. Never uses a shell string: arguments are
    list-form, and anything handed to a shell (sh -c / osascript) is quoted.

    Returns None when no supported terminal emulator is found (Linux only).
    """
    if platform == "win32":
        # cwd= replaces `cd /d <dir> &&`, so cmd.exe never parses the path.
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        return ["cmd.exe", "/k"] + _PTS_ARGS, {"cwd": work_dir, "creationflags": flags}
    shell_cmd = f"cd {shlex.quote(work_dir)} && {shlex.join(_PTS_ARGS)}"
    if platform == "darwin":
        script = f'tell application "Terminal" to do script "{applescript_quote(shell_cmd)}"'
        return ["osascript", "-e", script], {}
    for term in ["x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal", "alacritty", "kitty", "xterm"]:
        if not which(term):
            continue
        if term == "gnome-terminal":
            return ["gnome-terminal", "--working-directory", work_dir, "--"] + _PTS_ARGS, {}
        if term == "xfce4-terminal":
            return ["xfce4-terminal", "--working-directory", work_dir, "-e", shlex.join(_PTS_ARGS)], {}
        return [term, "-e", "sh", "-c", shell_cmd], {}
    return None


class SummaryFrame(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        
        self.lbl_title = ctk.CTkLabel(self, text="Setup Summary Dashboard", font=ctk.CTkFont(size=24, weight="bold"))
        self.lbl_title.grid(row=0, column=0, pady=(10, 5), sticky="w")
        
        self.lbl_desc = ctk.CTkLabel(self, text="Your Media and Home Server stack is successfully deployed. Use this dashboard to manage your credentials and links.", font=ctk.CTkFont(size=13))
        self.lbl_desc.grid(row=1, column=0, pady=(0, 10), sticky="w")
        
        # Tabview layout
        self.tabview = ctk.CTkTabview(self)
        self.tabview.grid(row=2, column=0, sticky="nsew", pady=10)
        
        self.tab_status = self.tabview.add("Service Status")
        self.tab_widgets = self.tabview.add("Widget Setup")
        self.tab_guide = self.tabview.add("Next Steps")
        
        left_actions = ctk.CTkFrame(self, fg_color="transparent")
        left_actions.grid(row=3, column=0, pady=(10, 0), sticky="w")

        self.btn_diagram = ctk.CTkButton(left_actions, text="View Interactive Topology Map", height=35, corner_radius=8, command=self.show_topology)
        self.btn_diagram.pack(side="left")

        self.btn_force_update = ctk.CTkButton(left_actions, text="Force Update All Containers", height=35, corner_radius=8, fg_color="gray", hover_color="dimgray", command=self.confirm_force_update)
        self.btn_force_update.pack(side="left", padx=(10, 0))

        self.btn_uninstall = ctk.CTkButton(left_actions, text="Uninstall Stack", height=35, corner_radius=8, fg_color="#B33A3A", hover_color="#8B2A2A", command=self.confirm_uninstall)
        self.btn_uninstall.pack(side="left", padx=(10, 0))

        self.btn_exit = ctk.CTkButton(self, text="Done & Exit", width=150, height=35, corner_radius=8, command=self.controller.destroy)
        self.btn_exit.grid(row=3, column=0, pady=(10, 0), sticky="e")

    # ------------------------------------------------------------------
    # Force Update / Uninstall - GUI-native equivalents of the CLI's
    # "Force Update All Containers" and "Uninstall Stack" menu actions.
    # See src/gui/actions.py for why these shell docker compose directly
    # instead of importing dockersetup.py/uninstall.py.
    # ------------------------------------------------------------------

    def _make_progress_dialog(self, title, message):
        dialog = ctk.CTkToplevel(self.controller)
        dialog.title(title)
        dialog.resizable(False, False)
        self.controller.center_over_parent(dialog, 420, 150)

        lbl_msg = ctk.CTkLabel(dialog, text=message, font=ctk.CTkFont(size=13), wraplength=380)
        lbl_msg.pack(pady=(20, 10))

        prog_bar = ctk.CTkProgressBar(dialog, width=320)
        prog_bar.pack(pady=10)
        prog_bar.configure(mode="indefinite")
        prog_bar.start()
        return dialog

    def confirm_force_update(self):
        deploy_dir = get_deploy_dir()
        if not messagebox.askyesno(
            "Force Update All Containers",
            f"This will pull the latest images and recreate all containers in:\n{deploy_dir}\n\nContinue?"
        ):
            return

        dialog = self._make_progress_dialog("Force Updating", "Pulling latest images and recreating containers...")
        bind_escape_to_close(dialog)

        def worker():
            ok, failed = gui_actions.force_update_all(deploy_dir, log=lambda m: None)
            def finish():
                dialog.destroy()
                if ok:
                    messagebox.showinfo("Force Update Complete", "All stacks were updated and recreated successfully.")
                else:
                    messagebox.showwarning(
                        "Force Update Finished With Errors",
                        f"The following stacks failed to update: {', '.join(failed)}\n\nSee logs for details."
                    )
            self.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def confirm_uninstall(self):
        deploy_dir = get_deploy_dir()
        if not messagebox.askyesno(
            "Uninstall Stack",
            f"This will stop and remove all containers and delete stack configuration for:\n{deploy_dir}\n\n"
            "This action cannot be undone (a .env backup will be kept). Continue?",
            icon="warning"
        ):
            return

        remove_volumes = messagebox.askyesno(
            "Remove Docker Volumes?",
            "Also permanently delete Docker named volumes?\n\n"
            "This destroys any database/application state that was not saved to a host mount folder.",
            icon="warning"
        )

        dialog = self._make_progress_dialog("Uninstalling", "Stopping containers and removing configuration...")
        bind_escape_to_close(dialog)

        def worker():
            ok, msg = gui_actions.uninstall_all(deploy_dir, remove_volumes, log=lambda m: None)
            def finish():
                dialog.destroy()
                if ok:
                    messagebox.showinfo("Uninstall Complete", msg)
                    self.controller.show_welcome_frame()
                else:
                    messagebox.showerror("Uninstall Failed", msg)
            self.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def export_config(self):
        """GUI equivalent of the CLI's `--generate-config` flag (see
        run_generate_config() in dockersetup.py for the reference call
        pattern): dumps a commented sample answer-file YAML capturing the
        current deployment's metadata/env so it can be reused for an
        unattended re-install."""
        from src.modules.answer_file import generate_sample_config

        deploy_dir = get_deploy_dir()

        output_path = filedialog.asksaveasfilename(
            title="Export Deployment Config",
            initialdir=deploy_dir,
            initialfile="dockersetup-config.yml",
            defaultextension=".yml",
            filetypes=[("YAML files", "*.yml *.yaml"), ("All files", "*.*")],
        )
        if not output_path:
            return

        metadata = get_metadata()
        env_vars = {}
        env_path = os.path.join(deploy_dir, ".env")
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    match = re.match(r"^([^#=]+)=(.*)$", line.strip())
                    if match:
                        env_vars[match.group(1).strip()] = match.group(2).strip()

        try:
            written = generate_sample_config(output_path, metadata=metadata, env_vars=env_vars)
            messagebox.showinfo(
                "Config Exported",
                f"Sample answer file written to:\n{written}\n\n"
                "This file may contain secrets (passwords, API keys). Do not commit it to version "
                "control or share it publicly."
            )
        except Exception as e:
            messagebox.showerror("Export Failed", f"Could not export configuration: {str(e)}")

    def rerun_verification(self):
        """Re-runs the smoke-test verification (src.modules.verify_deploy)
        in a background thread and refreshes the Service Status tab's
        verification section in place."""
        self.btn_rerun_verify.configure(state="disabled", text="Verifying...")
        # Fonts of widgets destroyed by earlier tab rebuilds are freed by the cyclic GC; if that
        # happens on the worker thread, CTkFont.__del__ calls Tk off the main thread. Collect now,
        # on the UI thread, so the worker starts with nothing left to finalise.
        gc.collect()

        def worker():
            try:
                from src.modules.verify_deploy import run_verification
                run_verification(print_report=False)
            except Exception as e:
                self.after(0, lambda msg=str(e): messagebox.showerror("Verification Failed", f"Could not run verification: {msg}"))
            finally:
                def finish():
                    self.btn_rerun_verify.configure(state="normal", text="Re-run Verification")
                    self.build_status_tab(self.tab_status)
                self.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def show_topology(self):
        from src.utils.diagram_generator import generate_and_show_diagram
        from src.utils.state import get_metadata
        from src.utils.paths import get_deploy_dir
        metadata = get_metadata()
        selected = metadata.get("selected_services", [])
        deploy_dir = get_deploy_dir()
        generate_and_show_diagram(selected, deploy_dir)

    def load_tabs_data(self):
        # Dynamically refresh all tabs when screen is shown
        self.build_status_tab(self.tab_status)
        self.build_widgets_tab(self.tab_widgets)
        self.build_guide_tab(self.tab_guide)

    def build_status_tab(self, tab):
        for w in tab.winfo_children():
            w.destroy()
            
        tab.grid_columnconfigure(0, weight=1)

        controls = ctk.CTkFrame(tab, fg_color="transparent")
        controls.pack(fill="x", padx=5, pady=(5, 0))

        self.btn_rerun_verify = ctk.CTkButton(controls, text="Re-run Verification", height=30, corner_radius=6, command=self.rerun_verification)
        self.btn_rerun_verify.pack(side="left")

        # Lives here, not in the bottom bar: with the three action buttons and
        # "Done & Exit" there is no room for a fourth at the default window width.
        self.btn_export_config = ctk.CTkButton(controls, text="Export Config", height=30, corner_radius=6, fg_color="gray", hover_color="dimgray", command=self.export_config)
        self.btn_export_config.pack(side="left", padx=(10, 0))

        scroll = ctk.CTkScrollableFrame(tab)
        scroll.pack(fill="both", expand=True, padx=5, pady=5)
        scroll.grid_columnconfigure(0, weight=2)
        scroll.grid_columnconfigure(1, weight=1)
        scroll.grid_columnconfigure(2, weight=2)

        from src.modules.auto_configure import test_port
        metadata = get_metadata()
        selected = metadata.get("selected_services", [])

        next_row = self.build_last_verification_section(scroll, metadata, 0)
        next_row = self.build_action_needed_section(scroll, metadata, next_row)

        # Hostnames the reverse proxy / local DNS plugins actually create
        # (sonarr.<HOME_DOMAIN>, same slugify + exclusions as their stitching).
        proxied_keys = set()
        home_domain = ""
        try:
            from src.apps.infra_helpers import is_reverse_proxy_selected, get_home_domain, get_web_service_targets
            if is_reverse_proxy_selected():
                home_domain = get_home_domain()
                proxied_keys = {t["key"] for t in get_web_service_targets()}
        except Exception:
            proxied_keys = set()
        
        container_name_mapping = {
            "npm plus (+goaccess)": "nginx-proxy-manager-plus",
            "mariadb (+adminer)": "mariadb",
            "postgresql (+cloudbeaver)": "postgresql",
            "mongodb (+mongo-express)": "mongodb",
            "qbittorrent": "qbit",
            "qbittorrent-vpn": "qbit-vpn",
        }
        
        def get_container_info(cname: str, default_p: int) -> tuple[bool, int]:
            try:
                proc = subprocess.run(
                    ["docker", "inspect", cname],
                    capture_output=True,
                    text=True,
                    env=get_clean_env()
                )
                if proc.returncode != 0:
                    return False, default_p
                data = json.loads(proc.stdout)
                if not data or not isinstance(data, list):
                    return False, default_p
                state = data[0].get("State", {})
                is_running = state.get("Running", False)
                
                host_port = default_p
                network_settings = data[0].get("NetworkSettings", {})
                ports = network_settings.get("Ports", {})
                if ports:
                    for container_port_proto, bindings in ports.items():
                        if bindings:
                            for binding in bindings:
                                binding_port = binding.get("HostPort")
                                if binding_port and binding_port.isdigit():
                                    host_port = int(binding_port)
                                    break
                            if host_port != default_p:
                                break
                return is_running, host_port
            except Exception:
                return False, default_p
                
        header_row = next_row

        lbl_header_svc = ctk.CTkLabel(scroll, text="Service Name", font=ctk.CTkFont(size=12, weight="bold"))
        lbl_header_svc.grid(row=header_row, column=0, padx=10, pady=5, sticky="w")

        lbl_header_status = ctk.CTkLabel(scroll, text="Status", font=ctk.CTkFont(size=12, weight="bold"))
        lbl_header_status.grid(row=header_row, column=1, padx=10, pady=5, sticky="w")

        lbl_header_action = ctk.CTkLabel(scroll, text="Actions", font=ctk.CTkFont(size=12, weight="bold"))
        lbl_header_action.grid(row=header_row, column=2, padx=10, pady=5, sticky="w")

        row_idx = header_row + 1
        for entry in self.controller.registry:
            if entry.key in selected:
                default_port = int(entry.port) if str(entry.port or "").isdigit() else 0
                cname = container_name_mapping.get(entry.key, entry.key)
                
                is_running, port = get_container_info(cname, default_port)
                
                is_non_ui = (getattr(entry, "type", "") in ["none", "db", "postgres", "mongo", "redis"]) or (entry.key in {"flaresolverr", "hkserver", "mariadb", "postgresql", "mongodb", "redis", "db", "watchtower", "docker-prune", "crowdsec", "cloudflare-ddns", "plextraktsync", "recyclarr"})
                
                is_online = False
                if port > 0 and not is_non_ui:
                    is_online = test_port("127.0.0.1", port)
                else:
                    is_online = is_running
                    
                status_text = "ONLINE" if is_online else "OFFLINE"
                status_color = "green" if is_online else "red"
                
                lbl_name = ctk.CTkLabel(scroll, text=entry.key)
                lbl_name.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")
                
                lbl_stat = ctk.CTkLabel(scroll, text=status_text, text_color=status_color, font=ctk.CTkFont(weight="bold"))
                lbl_stat.grid(row=row_idx, column=1, padx=10, pady=5, sticky="w")
                
                url = f"http://localhost:{port}" if port > 0 and not is_non_ui else ""
                if entry.key == "portainer" and url:
                    url = f"https://localhost:{port}"
                elif entry.key == "plex" and url:
                    url = f"http://localhost:{port}/web"

                proxy_url = ""
                if url and entry.key in proxied_keys:
                    from src.apps.infra_helpers import slugify
                    proxy_url = f"http://{slugify(entry.key)}.{home_domain}"
                
                if url:
                    action_frame = ctk.CTkFrame(scroll, fg_color="transparent")
                    action_frame.grid(row=row_idx, column=2, padx=10, pady=5, sticky="w")

                    display_url = proxy_url or url
                    link_text = "Open (Proxy)" if proxy_url else "Open Web UI"
                    
                    def open_link(u=display_url):
                        import webbrowser
                        webbrowser.open(u)
                        
                    def copy_link(u=display_url):
                        if copy_to_clipboard(u):
                            messagebox.showinfo("Clipboard", f"Copied to clipboard: {u}")
                    
                    btn_link = ctk.CTkButton(action_frame, text=link_text, width=110 if proxy_url else 100, command=open_link)
                    btn_link.pack(side="left", padx=(0, 5))
                    
                    btn_copy = ctk.CTkButton(action_frame, text="Copy Link", width=80, fg_color="gray", hover_color="dimgray", command=copy_link)
                    btn_copy.pack(side="left")

                    if proxy_url:
                        # trailing space: the italic overhang of ")" is clipped at the label's right edge otherwise
                        lbl_fallback = ctk.CTkLabel(action_frame, text=f"(fallback: localhost:{port}) ", font=ctk.CTkFont(size=10, slant="italic"), text_color=["#6B7280", "#9CA3AF"])
                        lbl_fallback.pack(side="left", padx=(8, 0))
                else:
                    lbl_nolink = ctk.CTkLabel(scroll, text="No Web Interface", font=ctk.CTkFont(slant="italic"))
                    lbl_nolink.grid(row=row_idx, column=2, padx=10, pady=5, sticky="w")
                    
                row_idx += 1

    def build_last_verification_section(self, scroll, metadata, start_row=0):
        """Renders metadata["last_verification"] - the structured smoke-test
        report written by src.modules.verify_deploy.run_verification(), shaped
        as {"summary": "PASS"/"PARTIAL"/"FAIL", "counts": {...}, "services":
        [{"service", "status", "reason", ...}, ...]} - as a status table at
        the top of the Service Status tab. Absent/malformed data is handled
        gracefully - the section is simply skipped, and the normal
        per-service status table below still renders.

        Returns the next free grid row in `scroll`."""
        self._has_last_verification = False

        last_verification = metadata.get("last_verification")
        if not last_verification or not isinstance(last_verification, dict):
            return start_row

        raw_services = last_verification.get("services")
        entries = []
        try:
            if isinstance(raw_services, list):
                for item in raw_services:
                    if isinstance(item, dict) and item.get("service"):
                        entries.append({
                            "service": item.get("service"),
                            "status": item.get("status", "unknown"),
                            "reason": item.get("reason", ""),
                        })
        except Exception:
            entries = []

        if not entries:
            return start_row

        self._has_last_verification = True

        summary = str(last_verification.get("summary") or "").upper()
        counts = last_verification.get("counts") if isinstance(last_verification.get("counts"), dict) else {}

        section = ctk.CTkFrame(scroll, fg_color=["#F2F2F2", "#2B2B2B"], corner_radius=8)
        section.grid(row=start_row, column=0, columnspan=3, padx=5, pady=(0, 15), sticky="ew")
        section.grid_columnconfigure(0, weight=2)
        section.grid_columnconfigure(1, weight=1)
        section.grid_columnconfigure(2, weight=3)

        summary_colors = {"PASS": "green", "PARTIAL": "yellow", "FAIL": "red"}
        summary_color = summary_colors.get(summary, "gray")

        counts_text = ""
        if counts:
            parts = []
            for label in ("ok", "warn", "info", "fail"):
                if label in counts:
                    parts.append(f"{counts[label]} {label}")
            if parts:
                counts_text = " (" + ", ".join(parts) + ")"

        lbl_title = ctk.CTkLabel(
            section,
            text=f"Last Smoke-Test Verification: {summary or 'UNKNOWN'}{counts_text}",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=summary_color,
        )
        lbl_title.grid(row=0, column=0, columnspan=3, padx=15, pady=(12, 8), sticky="w")

        lbl_svc = ctk.CTkLabel(section, text="Service", font=ctk.CTkFont(size=11, weight="bold"))
        lbl_svc.grid(row=1, column=0, padx=15, pady=2, sticky="w")
        lbl_stat = ctk.CTkLabel(section, text="Result", font=ctk.CTkFont(size=11, weight="bold"))
        lbl_stat.grid(row=1, column=1, padx=15, pady=2, sticky="w")
        lbl_reason = ctk.CTkLabel(section, text="Reason", font=ctk.CTkFont(size=11, weight="bold"))
        lbl_reason.grid(row=1, column=2, padx=15, pady=2, sticky="w")

        status_colors = {
            "ok": "green", "pass": "green", "passed": "green", "success": "green", "online": "green", "healthy": "green",
            "warn": "orange", "warning": "orange",
            "info": "#3B8ED0",
            "fail": "red", "failed": "red", "error": "red",
        }

        r = 2
        for entry in entries:
            status_val = str(entry.get("status", "unknown"))
            color = status_colors.get(status_val.strip().lower(), "red")

            lbl_s = ctk.CTkLabel(section, text=str(entry.get("service", "")))
            lbl_s.grid(row=r, column=0, padx=15, pady=3, sticky="w")

            lbl_st = ctk.CTkLabel(section, text=status_val.upper(), text_color=color, font=ctk.CTkFont(weight="bold"))
            lbl_st.grid(row=r, column=1, padx=15, pady=3, sticky="w")

            lbl_rs = ctk.CTkLabel(section, text=str(entry.get("reason", "") or "-"), wraplength=320, justify="left")
            lbl_rs.grid(row=r, column=2, padx=15, pady=3, sticky="w")

            r += 1

        # Bottom padding row inside the section
        pad = ctk.CTkLabel(section, text="")
        pad.grid(row=r, column=0, pady=(0, 6))

        return start_row + 1

    def build_action_needed_section(self, scroll, metadata, start_row=0):
        """Renders metadata["auto_config_failures"] (written by
        src.modules.auto_configure.auto_stitch_services()) split into two
        groups:

        - Entries matching src.modules.verify_deploy's _ACTION_NEEDED_MARKERS
          - documented, expected one-time manual steps (e.g. the Kopia
          repository init) - rendered as a highlighted "Action Needed" panel
          with the full message and, for the Kopia entry, a copyable
          `docker exec` command.
        - Everything else - real stitch failures - rendered as a red
          "Partially failed automations" list.

        Returns the next free grid row in `scroll`."""
        self._has_action_needed = False

        failures = metadata.get("auto_config_failures", []) or []
        if not isinstance(failures, list) or not failures:
            return start_row

        action_needed = [str(f) for f in failures if isinstance(f, str) and _is_action_needed(f)]
        other_failures = [str(f) for f in failures if isinstance(f, str) and not _is_action_needed(f)]

        if not action_needed and not other_failures:
            return start_row

        self._has_action_needed = True

        section = ctk.CTkFrame(scroll, fg_color=["#FFF6E0", "#3A2F12"], corner_radius=8, border_width=1, border_color=["#E0C46A", "#6B5A1E"])
        section.grid(row=start_row, column=0, columnspan=3, padx=5, pady=(0, 15), sticky="ew")
        section.grid_columnconfigure(0, weight=1)

        r = 0
        if action_needed:
            lbl_title = ctk.CTkLabel(
                section,
                text="Action Needed",
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color=["#8A6D00", "#F5C518"],
            )
            lbl_title.grid(row=r, column=0, padx=15, pady=(12, 6), sticky="w")
            r += 1

            for msg in action_needed:
                lbl_msg = ctk.CTkLabel(section, text=msg, justify="left", wraplength=760, font=ctk.CTkFont(size=12))
                lbl_msg.grid(row=r, column=0, padx=15, pady=(0, 4), sticky="w")
                r += 1

                if "kopia" in msg.lower() and "docker exec" in msg:
                    cmd_match = re.search(r"`([^`]*docker exec[^`]*)`", msg)
                    cmd = cmd_match.group(1) if cmd_match else "docker exec -it kopia sh /app/config/kopia-setup.sh"

                    cmd_frame = ctk.CTkFrame(section, fg_color="transparent")
                    cmd_frame.grid(row=r, column=0, padx=15, pady=(0, 10), sticky="ew")
                    cmd_frame.grid_columnconfigure(0, weight=1)

                    entry_cmd = ctk.CTkEntry(cmd_frame, corner_radius=6)
                    entry_cmd.insert(0, cmd)
                    entry_cmd.configure(state="readonly")
                    entry_cmd.grid(row=0, column=0, sticky="ew", padx=(0, 10))

                    def copy_cmd(c=cmd):
                        if copy_to_clipboard(c):
                            messagebox.showinfo("Clipboard", f"Copied to clipboard: {c}")

                    btn_copy_cmd = ctk.CTkButton(cmd_frame, text="Copy", width=70, corner_radius=6, command=copy_cmd)
                    btn_copy_cmd.grid(row=0, column=1)
                    r += 1

            pad_top = ctk.CTkLabel(section, text="")
            pad_top.grid(row=r, column=0, pady=(0, 2))
            r += 1

        if other_failures:
            lbl_fail_title = ctk.CTkLabel(
                section,
                text="Partially Failed Automations",
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color="red",
            )
            lbl_fail_title.grid(row=r, column=0, padx=15, pady=(4, 6), sticky="w")
            r += 1

            for msg in other_failures:
                lbl_fail = ctk.CTkLabel(section, text=f"- {msg}", justify="left", wraplength=760, text_color="red", font=ctk.CTkFont(size=12))
                lbl_fail.grid(row=r, column=0, padx=15, pady=(0, 4), sticky="w")
                r += 1

        pad = ctk.CTkLabel(section, text="")
        pad.grid(row=r, column=0, pady=(0, 6))

        return start_row + 1

    def build_widgets_tab(self, tab):
        for w in tab.winfo_children():
            w.destroy()
            
        tab.grid_columnconfigure(0, weight=1)
        scroll = ctk.CTkScrollableFrame(tab)
        scroll.pack(fill="both", expand=True, padx=5, pady=5)
        scroll.grid_columnconfigure(1, weight=1)
        
        metadata = get_metadata()
        selected = metadata.get("selected_services", [])
        
        manual_services = []
        if "plex" in selected:
            manual_services.append(("PLEX_TOKEN", "Plex API Token", "Open Plex -> Settings -> Web Client (General) -> 'Show Advanced' -> Scroll for Token."))
        if "jellyfin" in selected:
            manual_services.append(("JELLYFIN_KEY", "Jellyfin API Key", "Auto-provisioned during deployment. Fallback only: Open Jellyfin -> Dashboard -> API Keys -> Create key named 'Homepage'."))
        if "portainer" in selected:
            manual_services.append(("PORTAINER_KEY", "Portainer API Token", "Auto-provisioned during deployment. Fallback only: Open Portainer -> User Settings -> Access Tokens -> Create token."))

        if not manual_services:
            lbl_no = ctk.CTkLabel(scroll, text="No services require manual API tokens for widget setup.", font=ctk.CTkFont(size=14, slant="italic"))
            lbl_no.pack(pady=50)
            return

        lbl_info = ctk.CTkLabel(
            scroll,
            text=(
                "Jellyfin, Portainer, and Tautulli API tokens are now auto-provisioned during deployment "
                "whenever possible. The fields below only need to be filled in manually if automatic "
                "linking failed (e.g. the setup wizard wasn't complete, or the token creation window "
                "expired) - use them to display rich container widgets in your Homepage dashboard."
            ),
            justify="left", wraplength=420, font=ctk.CTkFont(size=12)
        )
        lbl_info.grid(row=0, column=0, columnspan=2, padx=10, pady=(5, 15), sticky="w")
        
        row_idx = 1
        entries_dict = {}
        deploy_dir = get_deploy_dir()
        env_path = os.path.join(deploy_dir, ".env")
        
        # Unquoted like every other .env reader (read_env_file returns {} when missing).
        from src.modules.env_wizard import read_env_file
        current_vars = read_env_file(env_path)
                        
        for var_name, name, hint in manual_services:
            lbl_name = ctk.CTkLabel(scroll, text=f"{name} ({var_name}):", font=ctk.CTkFont(weight="bold"))
            lbl_name.grid(row=row_idx, column=0, padx=10, pady=5, sticky="w")
            
            if var_name == "PLEX_TOKEN":
                field_frame = ctk.CTkFrame(scroll, fg_color="transparent")
                field_frame.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")
                field_frame.grid_columnconfigure(0, weight=1)
                
                entry = ctk.CTkEntry(field_frame, placeholder_text=hint)
                entry.insert(0, current_vars.get(var_name, ""))
                entry.grid(row=0, column=0, padx=(0, 10), sticky="ew")
                
                def start_plex_link(ent=entry):
                    # Tk widget calls stay on the UI thread; the worker only uses after().
                    btn_auth.configure(state="disabled", text="Linking...")
                    def worker():
                        from src.utils.plex_oauth import request_plex_token
                        token = request_plex_token(is_gui=True, progress_callback=lambda msg: self.after(0, lambda: btn_auth.configure(text=msg[:12] + "...")))
                        if token:
                            self.after(0, lambda: ent.delete(0, tk.END))
                            self.after(0, lambda: ent.insert(0, token))
                            self.after(0, lambda: btn_auth.configure(state="normal", text="Linked!"))
                        else:
                            self.after(0, lambda: btn_auth.configure(state="normal", text="Auto Auth"))
                    t = threading.Thread(target=worker)
                    t.daemon = True
                    t.start()
                    
                btn_auth = ctk.CTkButton(field_frame, text="Auto Auth", width=90, command=start_plex_link)
                btn_auth.grid(row=0, column=1, sticky="e")
                entries_dict[var_name] = entry
            else:
                entry = ctk.CTkEntry(scroll, placeholder_text=hint, width=320)
                entry.insert(0, current_vars.get(var_name, ""))
                entry.grid(row=row_idx, column=1, padx=10, pady=5, sticky="ew")
                entries_dict[var_name] = entry
            row_idx += 1
            
        def save_widget_keys():
            from src.utils.state import set_env_var
            saved_count = 0
            for var_name, entry in entries_dict.items():
                val = entry.get().strip()
                if val:
                    set_env_var(var_name, val, file_path=env_path)
                    saved_count += 1
                    
            if saved_count > 0:
                messagebox.showinfo("Keys Saved", f"Successfully saved {saved_count} API tokens to .env configuration! Reloading dashboard...")
                def reload_hp():
                    error = None
                    try:
                        hp_path = os.path.join(deploy_dir, "stacks", "maintenance")
                        if os.path.exists(hp_path):
                            result = subprocess.run(["docker", "compose", "up", "-d", "--remove-orphans"], cwd=hp_path, capture_output=True, text=True, env=get_clean_env())
                            if result.returncode != 0:
                                error = (result.stderr or result.stdout or "").strip()[-500:] or f"exit code {result.returncode}"
                    except Exception as e:
                        error = str(e)
                    if error:
                        msg = (
                            "Tokens were saved, but reloading the dashboard failed:\n\n"
                            f"{error}\n\nRestart the maintenance stack manually to apply them."
                        )
                        self.after(0, lambda: messagebox.showwarning("Dashboard Reload Failed", msg))
                t = threading.Thread(target=reload_hp)
                t.daemon = True
                t.start()
                
        btn_save = ctk.CTkButton(scroll, text="Save & Sync Tokens", command=save_widget_keys)
        btn_save.grid(row=row_idx, column=0, columnspan=2, padx=10, pady=15)

    def build_guide_tab(self, tab):
        for w in tab.winfo_children():
            w.destroy()
            
        scroll = ctk.CTkScrollableFrame(tab)
        scroll.pack(fill="both", expand=True, padx=10, pady=10)
        scroll.grid_columnconfigure(0, weight=1)
        
        # Header banner
        header_frame = ctk.CTkFrame(scroll, fg_color=["#EAEAEA", "#252525"], corner_radius=8)
        header_frame.pack(fill="x", padx=10, pady=(5, 15))
        
        lbl_congrats = ctk.CTkLabel(
            header_frame, 
            text="🎉 Stack Deployed Successfully!", 
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=["#1F6AA5", "#3B8ED0"]
        )
        lbl_congrats.pack(pady=(15, 5))
        
        lbl_sub = ctk.CTkLabel(
            header_frame, 
            text="Use the links below to access your services and finish setting them up.", 
            font=ctk.CTkFont(size=13)
        )
        lbl_sub.pack(pady=(0, 15))
        
        metadata = get_metadata()
        selected = metadata.get("selected_services", [])
        
        container_name_mapping = {
            "npm plus (+goaccess)": "nginx-proxy-manager-plus",
            "mariadb (+adminer)": "mariadb",
            "postgresql (+cloudbeaver)": "postgresql",
            "mongodb (+mongo-express)": "mongodb",
            "qbittorrent": "qbit",
            "qbittorrent-vpn": "qbit-vpn",
        }
        
        def get_container_info(cname: str, default_p: int) -> tuple[bool, int]:
            try:
                proc = subprocess.run(
                    ["docker", "inspect", cname],
                    capture_output=True,
                    text=True,
                    env=get_clean_env()
                )
                if proc.returncode != 0:
                    return False, default_p
                data = json.loads(proc.stdout)
                if not data or not isinstance(data, list):
                    return False, default_p
                state = data[0].get("State", {})
                is_running = state.get("Running", False)
                
                host_port = default_p
                network_settings = data[0].get("NetworkSettings", {})
                ports = network_settings.get("Ports", {})
                if ports:
                    for container_port_proto, bindings in ports.items():
                        if bindings:
                            for binding in bindings:
                                binding_port = binding.get("HostPort")
                                if binding_port and binding_port.isdigit():
                                    host_port = int(binding_port)
                                    break
                            if host_port != default_p:
                                break
                return is_running, host_port
            except Exception:
                return False, default_p
                
        # Collect UI services
        ui_services = []
        for entry in self.controller.registry:
            if entry.key in selected:
                is_non_ui = (getattr(entry, "type", "") in ["none", "db", "postgres", "mongo", "redis"]) or (entry.key in {"watchtower", "docker-prune", "crowdsec", "cloudflare-ddns", "plextraktsync", "recyclarr", "flaresolverr", "hkserver", "mariadb", "postgresql", "mongodb"})
                if not is_non_ui:
                    default_port = int(entry.port) if str(entry.port or "").isdigit() else 0
                    if default_port > 0:
                        cname = container_name_mapping.get(entry.key, entry.key)
                        _, live_port = get_container_info(cname, default_port)
                        ui_services.append((entry.key, live_port))
                    
        # 1. Primary Dashboards & Tools
        dash_frame = ctk.CTkFrame(scroll, fg_color="transparent")
        dash_frame.pack(fill="x", padx=10, pady=10)
        dash_frame.grid_columnconfigure(0, weight=1)
        dash_frame.grid_columnconfigure(1, weight=1)
        
        # Homepage Card
        has_homepage = "homepage" in selected
        hp_port = 3000
        if has_homepage:
            _, hp_port = get_container_info("homepage", 3000)
            
        hp_card = ctk.CTkFrame(dash_frame, fg_color=["#F2F2F2", "#2B2B2B"], border_width=1, border_color=["#D0D0D0", "#404040"], corner_radius=8)
        hp_card.grid(row=0, column=0, padx=(0, 10), pady=10, sticky="nsew")
        
        hp_title = ctk.CTkLabel(hp_card, text="🏠 Homepage Dashboard", font=ctk.CTkFont(size=15, weight="bold"))
        hp_title.pack(anchor="w", padx=15, pady=(15, 5))
        
        hp_desc = ctk.CTkLabel(
            hp_card, 
            text="Access your customizable landing page showing real-time status of all services.",
            justify="left", 
            wraplength=220,
            font=ctk.CTkFont(size=12)
        )
        hp_desc.pack(anchor="w", padx=15, pady=5)
        
        hp_url = f"http://localhost:{hp_port}"
        def open_hp():
            import webbrowser
            webbrowser.open(hp_url)
            
        def copy_hp():
            if copy_to_clipboard(hp_url):
                messagebox.showinfo("Clipboard", f"Copied to clipboard: {hp_url}")
            
        btn_hp_frame = ctk.CTkFrame(hp_card, fg_color="transparent")
        btn_hp_frame.pack(anchor="w", padx=15, pady=(15, 15))
        
        btn_hp = ctk.CTkButton(btn_hp_frame, text=f"Open Dashboard (Port {hp_port})", command=open_hp, state="normal" if has_homepage else "disabled", width=160)
        btn_hp.pack(side="left", padx=(0, 5))
        
        btn_hp_copy = ctk.CTkButton(btn_hp_frame, text="Copy Link", command=copy_hp, state="normal" if has_homepage else "disabled", width=80, fg_color="gray", hover_color="dimgray")
        btn_hp_copy.pack(side="left")
        
        # Dockge Card
        has_dockge = "dockge" in selected
        dg_port = 5001
        if has_dockge:
            _, dg_port = get_container_info("dockge", 5001)
            
        dg_card = ctk.CTkFrame(dash_frame, fg_color=["#F2F2F2", "#2B2B2B"], border_width=1, border_color=["#D0D0D0", "#404040"], corner_radius=8)
        dg_card.grid(row=0, column=1, padx=(10, 0), pady=10, sticky="nsew")
        
        dg_title = ctk.CTkLabel(dg_card, text="🐋 Dockge Stack Manager", font=ctk.CTkFont(size=15, weight="bold"))
        dg_title.pack(anchor="w", padx=15, pady=(15, 5))
        
        dg_desc = ctk.CTkLabel(
            dg_card, 
            text="Manage Docker Compose stacks, edit configurations, and monitor container logs.",
            justify="left", 
            wraplength=220,
            font=ctk.CTkFont(size=12)
        )
        dg_desc.pack(anchor="w", padx=15, pady=5)
        
        dg_url = f"http://localhost:{dg_port}"
        def open_dg():
            import webbrowser
            webbrowser.open(dg_url)
            
        def copy_dg():
            if copy_to_clipboard(dg_url):
                messagebox.showinfo("Clipboard", f"Copied to clipboard: {dg_url}")
            
        btn_dg_frame = ctk.CTkFrame(dg_card, fg_color="transparent")
        btn_dg_frame.pack(anchor="w", padx=15, pady=(15, 15))
        
        btn_dg = ctk.CTkButton(btn_dg_frame, text=f"Open Dockge (Port {dg_port})", command=open_dg, state="normal" if has_dockge else "disabled", width=160)
        btn_dg.pack(side="left", padx=(0, 5))
        
        btn_dg_copy = ctk.CTkButton(btn_dg_frame, text="Copy Link", command=copy_dg, state="normal" if has_dockge else "disabled", width=80, fg_color="gray", hover_color="dimgray")
        btn_dg_copy.pack(side="left")
        
        # 2. Companion Services
        ui_services_to_show = [s for s in ui_services if s[0] not in ["homepage", "dockge"]]
        if ui_services_to_show:
            comp_lbl = ctk.CTkLabel(scroll, text="Companion Web Interfaces", font=ctk.CTkFont(size=15, weight="bold"))
            comp_lbl.pack(anchor="w", padx=10, pady=(15, 5))
            
            comp_frame = ctk.CTkFrame(scroll, fg_color=["#F8F8F8", "#202020"], corner_radius=8)
            comp_frame.pack(fill="x", padx=10, pady=5)
            
            comp_frame.grid_columnconfigure((0, 1, 2), weight=1)
            
            for index, (svc_key, svc_port) in enumerate(ui_services_to_show):
                r = index // 3
                c = index % 3
                
                svc_card = ctk.CTkFrame(comp_frame, fg_color=["#EEEEEE", "#2A2A2A"], corner_radius=6)
                svc_card.grid(row=r, column=c, padx=8, pady=8, sticky="nsew")
                
                lbl_svc = ctk.CTkLabel(svc_card, text=svc_key, font=ctk.CTkFont(size=13, weight="bold"))
                lbl_svc.pack(pady=(10, 5))
                
                url = f"https://localhost:{svc_port}" if svc_key == "portainer" else f"http://localhost:{svc_port}"
                if svc_key == "plex":
                    url = f"http://localhost:{svc_port}/web"
                    
                def make_open_url(u=url):
                    import webbrowser
                    return lambda: webbrowser.open(u)
                    
                def make_copy_url(u=url):
                    return lambda: copy_to_clipboard(u) and messagebox.showinfo("Clipboard", f"Copied to clipboard: {u}")
                    
                btn_svc_frame = ctk.CTkFrame(svc_card, fg_color="transparent")
                btn_svc_frame.pack(pady=(0, 10), padx=10)
                
                btn_svc = ctk.CTkButton(btn_svc_frame, text=f"Open Port {svc_port}", height=28, command=make_open_url(url), width=110)
                btn_svc.pack(side="left", padx=(0, 5))
                
                btn_svc_copy = ctk.CTkButton(btn_svc_frame, text="Copy", height=28, command=make_copy_url(url), width=50, fg_color="gray", hover_color="dimgray")
                btn_svc_copy.pack(side="left")
                
        # 3. PlexTraktSync OAuth
        if "plextraktsync" in selected:
            pts_frame = ctk.CTkFrame(scroll, fg_color=["#F0F0F0", "#1E1E1E"], corner_radius=8, border_width=1, border_color=["#D0D0D0", "#303030"])
            pts_frame.pack(fill="x", padx=10, pady=15)
            
            pts_title = ctk.CTkLabel(pts_frame, text="🔗 PlexTraktSync OAuth Authorization Guide", font=ctk.CTkFont(size=14, weight="bold"))
            pts_title.pack(anchor="w", padx=15, pady=(12, 5))
            
            pts_desc = (
                "PlexTraktSync requires initial authorization to access your Plex and Trakt.tv accounts.\n"
                "Click the button below to spawn an interactive terminal and complete the configuration."
            )
            pts_lbl = ctk.CTkLabel(pts_frame, text=pts_desc, justify="left", font=ctk.CTkFont(size=12))
            pts_lbl.pack(anchor="w", padx=15, pady=(0, 10))
            
            def authorize_pts():
                deploy_dir = get_deploy_dir()
                media_server_dir = os.path.normpath(os.path.join(deploy_dir, "stacks", "media-server"))
                if not os.path.exists(media_server_dir):
                    messagebox.showerror("Error", f"Media server stack directory not found at {media_server_dir}")
                    return
                
                try:
                    launch = build_terminal_launch(sys.platform, media_server_dir)
                    if launch is None:
                        messagebox.showerror("Error", "Could not find a supported terminal emulator (gnome-terminal, xterm, etc.) to run the auth command.")
                        return
                    argv, kwargs = launch
                    subprocess.Popen(argv, **kwargs)
                except Exception as e:
                    messagebox.showerror("Error", f"Failed to spawn terminal: {str(e)}")
            
            btn_auth = ctk.CTkButton(pts_frame, text="Authorize PlexTraktSync", command=authorize_pts)
            btn_auth.pack(anchor="w", padx=15, pady=(0, 15))
            
        # 4. Next Steps Checklist - real tickable checkboxes, persisted to
        # .metadata.json so progress survives closing/reopening the app.
        checklist_lbl = ctk.CTkLabel(scroll, text="📋 Recommended Next Steps Checklist", font=ctk.CTkFont(size=15, weight="bold"))
        checklist_lbl.pack(anchor="w", padx=10, pady=(15, 5))

        chk_frame = ctk.CTkFrame(scroll, fg_color=["#F2F2F2", "#2B2B2B"], corner_radius=8)
        chk_frame.pack(fill="x", padx=10, pady=5)

        checklist_items = next_steps_checklist(get_metadata().get("selected_services", []), get_deploy_dir())

        metadata = get_metadata()
        checklist_state = metadata.get("next_steps_checklist", {})

        def make_toggle_handler(item_key, var):
            def on_toggle():
                m = get_metadata()
                cl = m.get("next_steps_checklist", {})
                cl[item_key] = bool(var.get())
                m["next_steps_checklist"] = cl
                set_metadata(m)
            return on_toggle

        for item_key, text in checklist_items:
            var = tk.BooleanVar(value=bool(checklist_state.get(item_key, False)))
            chk = ctk.CTkCheckBox(
                chk_frame,
                text=text,
                variable=var,
                font=ctk.CTkFont(size=12),
                corner_radius=6,
                command=make_toggle_handler(item_key, var)
            )
            chk.pack(anchor="w", padx=15, pady=6, fill="x")

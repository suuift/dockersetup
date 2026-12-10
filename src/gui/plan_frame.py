import threading
import tkinter as tk
import customtkinter as ctk
from src.gui.base_frame import BaseFrame
from src.utils.logger import write_log


class PlanFrame(BaseFrame):
    """Review Plan: what a run would change, shown before anything is applied.

    The plan (modules/plan.py: adds, removals that keep data, starts, link problems)
    is worked out in a background thread, because it asks docker and the apps' APIs;
    the page shows "Reading the deployment..." meanwhile. The apply button stays off
    until the plan is shown, and while it lists removals it also needs the confirm box.
    The thread never touches Tk: it hands the result to the main loop with `after`."""

    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        self.plan = None          # the Plan on show; None while reading or after an error
        self.desired = None       # the AnswerFile it was made for
        self._token = 0           # a result from an older request is dropped
        self._note = ""           # shown above the plan (e.g. "no setup file yet")

        ctk.CTkLabel(self, text="Review Plan", font=ctk.CTkFont(size=24, weight="bold")).grid(
            row=0, column=0, pady=(10, 5), sticky="w")
        self.lbl_intro = ctk.CTkLabel(
            self, text="This is what the next run would do. Nothing is changed until you apply it.",
            font=ctk.CTkFont(size=13), justify="left")
        self.lbl_intro.grid(row=1, column=0, pady=(0, 5), sticky="w")
        self.lbl_status = ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=12, weight="bold"), justify="left",
                                       wraplength=640)
        self.lbl_status.grid(row=2, column=0, pady=(0, 5), sticky="w")

        self.plan_text = ctk.CTkTextbox(self, wrap="word", corner_radius=8, font=ctk.CTkFont(family="Courier", size=12))
        self.plan_text.grid(row=3, column=0, sticky="nsew", pady=(5, 10))
        self.plan_text.configure(state="disabled")

        self.var_confirm_removals = tk.BooleanVar(value=False)
        self.chk_confirm_removals = ctk.CTkCheckBox(
            self, text="Yes, remove the apps listed above (their containers are stopped; their data folders are kept)",
            variable=self.var_confirm_removals, command=self._refresh_apply_state, corner_radius=6)
        # gridded only while the plan lists removals
        self.chk_confirm_removals.grid(row=4, column=0, pady=(0, 10), sticky="w")
        self.chk_confirm_removals.grid_remove()

        nav = ctk.CTkFrame(self, fg_color="transparent")
        nav.grid(row=5, column=0, sticky="ew", pady=(5, 0))
        nav.grid_columnconfigure(0, weight=1)
        self.btn_back = ctk.CTkButton(nav, text="Back", width=100, corner_radius=8, command=self.controller.plan_back)
        self.btn_back.grid(row=0, column=0, sticky="w")
        self.btn_apply = ctk.CTkButton(nav, text="Apply and Deploy", width=220, height=40, corner_radius=8,
                                       fg_color="green", hover_color="#006400", state="disabled",
                                       font=ctk.CTkFont(size=14, weight="bold"), command=self.controller.apply_reviewed_plan)
        self.btn_apply.grid(row=0, column=1, sticky="e")

    # ------------------------------------------------------------------ state

    @property
    def has_removals(self) -> bool:
        from src.modules.plan import REMOVE_SERVICE
        return bool(self.plan and self.plan.of_kind(REMOVE_SERVICE))

    def can_apply(self) -> bool:
        """True when the plan is on show and, if it removes apps, the removals are confirmed."""
        if self.plan is None:
            return False
        return not self.has_removals or bool(self.var_confirm_removals.get())

    def _refresh_apply_state(self):
        self.btn_apply.configure(state="normal" if self.can_apply() else "disabled")

    def _set_text(self, lines):
        self.plan_text.configure(state="normal")
        self.plan_text.delete("1.0", tk.END)
        self.plan_text.insert(tk.END, "\n".join(lines))
        self.plan_text.configure(state="disabled")

    def plan_lines(self):
        """The text on show, line by line (for tests and the smoke run)."""
        return self.plan_text.get("1.0", tk.END).rstrip("\n").splitlines()

    # ---------------------------------------------------------------- reading

    def show_pending(self, note: str = ""):
        """Resets the page to "reading" (UI thread). Returns the token of this request."""
        self._token += 1
        self.plan = None
        self.desired = None
        self.var_confirm_removals.set(False)
        self.chk_confirm_removals.grid_remove()
        self.btn_apply.configure(state="disabled", text="Apply and Deploy")
        self.lbl_status.configure(text="Reading the deployment (containers and links)...", text_color=["gray10", "gray90"])
        self._set_text([note] if note else [])
        return self._token

    def show_error(self, message: str):
        self._token += 1
        self.plan = None
        self.desired = None
        self.chk_confirm_removals.grid_remove()
        self.btn_apply.configure(state="disabled", text="Apply and Deploy")
        self.lbl_status.configure(text="The plan could not be made.", text_color="red")
        self._set_text([message])

    def start(self, desired, deploy_dir: str, note: str = ""):
        """Works the plan out for `desired` in a background thread (UI thread call)."""
        token = self.show_pending(note)
        self._note = note

        def work():
            try:
                from src.modules.plan import review_plan
                plan = review_plan(desired, deploy_dir)
                outcome = (plan, None)
            except Exception as e:  # shown on the page; the thread must not die silently
                write_log(f"Review Plan failed: {str(e)}", level="ERROR")
                outcome = (None, str(e))
            try:
                self.controller.after(0, lambda: self._finish(token, desired, *outcome))
            except Exception:
                pass  # the window was closed meanwhile

        threading.Thread(target=work, daemon=True, name="plan-review").start()

    def _finish(self, token, desired, plan, error):
        if token != self._token:
            return  # the page was left or restarted; this result is stale
        if error:
            self.show_error(error)
            return
        from src.modules.plan import format_plan
        self.plan, self.desired = plan, desired
        lines = format_plan(plan)
        if getattr(self, "_note", ""):
            lines = [self._note, ""] + lines
        self._set_text(lines)
        if self.has_removals:
            self.lbl_status.configure(text="This plan removes apps. Tick the box below to confirm.", text_color="#CC7700")
            self.chk_confirm_removals.grid()
        elif plan.has_changes:
            self.lbl_status.configure(text="Changes are pending.", text_color=["gray10", "gray90"])
        else:
            self.lbl_status.configure(text="Nothing to change. Applying runs the checks again and repairs what is missing.",
                                      text_color=["gray10", "gray90"])
        self.btn_apply.configure(text="Apply and Deploy" if plan.has_changes else "Run Anyway")
        self._refresh_apply_state()

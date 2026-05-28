#!/usr/bin/env python3
import configparser
import json
import subprocess
import threading
import queue
import shutil
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path
import datetime as dt
import uuid

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "MikroTech/Config/MikroTech_config.ini"
TOKENS_PATH = ROOT / "mikrotech_ui_tokens.json"
ENGINE = ROOT / "MikroTech.py"
RUNTIME_DIR = ROOT / "MikroTech/Runtime"
QUEUE_STATE = RUNTIME_DIR / "queue_state.json"
UI_STATE = RUNTIME_DIR / "ui_state.json"
UPDATE_PROGRESS = RUNTIME_DIR / "update_tools_last_run.json"
CONTROL_FILE = RUNTIME_DIR / "engine_control.json"

ACCENT = "#18b2b2"
BG = "#eef0f2"
PANEL = "#f6f7f8"
TEXT = "#2b2f33"


class MikroTechDesktop(tk.Tk):
    def __init__(self):
        super().__init__()
        self.tokens = self._load_tokens()
        self.colors = self.tokens.get("colors", {})
        self.layout = self.tokens.get("layout", {})
        self.spacing = self.tokens.get("spacing", {})
        self.typo = self.tokens.get("typography", {})
        self.font_family = self.typo.get("font_family", "Segoe UI")

        self.accent = self.colors.get("accent_teal", ACCENT)
        self.bg_app = self.colors.get("bg_app", BG)
        self.bg_panel = self.colors.get("bg_panel", PANEL)
        self.bg_surface = self.colors.get("bg_surface", "#ffffff")
        self.text_primary = self.colors.get("text_primary", TEXT)
        self.text_light = self.colors.get("text_light", "white")
        self.nav_teal = self.colors.get("nav_teal", "#2f8ea0")

        w = self.layout.get("window_default", {}).get("width", 1320)
        h = self.layout.get("window_default", {}).get("height", 820)
        nav_w = self.layout.get("nav_width", 170)
        right_w = self.layout.get("right_panel_width", 360)
        self._nav_width = nav_w
        self._right_width = right_w

        self.title("MikroTech")
        self.geometry(f"{w}x{h}")
        self.configure(bg=self.bg_app)

        self.tools = []
        self.presets = []
        self.categories = []
        self.current_category = None
        self.current_tool = None
        self.current_mode = tk.StringVar()
        self.procedure_entries = []
        self.preflight_results = []
        self.engine_busy = False
        self.engine_out_q = queue.Queue()
        self._updating_tools = False
        self._queue_running = False
        self._action_buttons = []

        self.tech_var = tk.StringVar(value="")
        self.customer_var = tk.StringVar(value="")
        self.ticket_var = tk.StringVar(value="")

        self._load_config()
        self._portable_startup_check()
        self._build_ui()
        self._refresh_tool_list()
        self.after(1000, self._poll_runtime)
        self.after(250, self._poll_engine_output)
        self.after(500, self._poll_update_progress)

    def _load_tokens(self):
        if TOKENS_PATH.exists():
            return json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
        return {}

    def _fs(self, key, fallback):
        node = self.typo.get(key, {})
        return node.get("size", fallback)

    def _sp(self, key, fallback):
        return self.spacing.get(key, fallback)

    def _style_button(self, btn, primary=True):
        if primary:
            btn.configure(bg=self.accent, fg=self.text_light, bd=0, activebackground=self.colors.get("accent_teal_dark", self.accent), activeforeground=self.text_light)
        else:
            btn.configure(bg=self.bg_surface, fg=self.accent, bd=1, relief="solid", highlightthickness=0)
    def _register_action_button(self, btn):
        self._action_buttons.append(btn)
        return btn

    def _set_button_enabled(self, btn, enabled: bool, primary=True):
        if enabled:
            btn.configure(state="normal")
            self._style_button(btn, primary=primary)
        else:
            btn.configure(state="disabled", bg=self.colors.get("border_mid", "#bec7d0"), fg="#f6f7f8", activebackground=self.colors.get("border_mid", "#bec7d0"))

    def _refresh_control_states(self):
        # Queue controls
        if hasattr(self, "skip_btn"):
            self._set_button_enabled(self.skip_btn, self._queue_running, primary=True)
        if hasattr(self, "stop_btn"):
            self._set_button_enabled(self.stop_btn, self._queue_running, primary=True)
        # Update cancel control
        if hasattr(self, "offline_cancel_btn"):
            self._set_button_enabled(self.offline_cancel_btn, self._updating_tools, primary=False)
        # Trigger controls (run/update) blocked while engine busy
        for btn in self._action_buttons:
            self._set_button_enabled(btn, not self.engine_busy, primary=True)

    def _load_config(self):
        cp = configparser.RawConfigParser()
        cp.read(CONFIG_PATH, encoding="utf-8")
        self.tools = json.loads(cp.get("Tool_List", "tools"))
        self.presets = json.loads(cp.get("Preset_List", "presets"))
        self.categories = json.loads(cp.get("Tool_List", "categories"))
        self.current_category = self.categories[0] if self.categories else None

    def _portable_startup_check(self):
        required_dirs = [
            ROOT / "MikroTech",
            ROOT / "MikroTech/Config",
            ROOT / "MikroTech/Tools",
            ROOT / "MikroTech/Reports",
            ROOT / "MikroTech/Runtime",
        ]
        missing_dirs = [str(p) for p in required_dirs if not p.exists()]
        missing_files = []
        if not CONFIG_PATH.exists():
            missing_files.append(str(CONFIG_PATH))
        if not ENGINE.exists():
            missing_files.append(str(ENGINE))

        if missing_dirs or missing_files:
            msg = "Portable startup check failed.\n\nMissing runtime items:\n"
            for p in missing_dirs + missing_files:
                msg += f"- {p}\n"
            messagebox.showerror("MikroTech Portable Runtime Error", msg)
            raise SystemExit(2)

        # Portable mode heuristic: if running from removable media paths on Windows, good.
        # Otherwise just keep running, but display an informational note once.
        portable_hint = str(ROOT).lower()
        if "usb" in portable_hint or "removable" in portable_hint:
            return
        # non-blocking informational dialog
        messagebox.showinfo(
            "MikroTech Portable Check",
            "Portable runtime structure is valid.\n\nTip: copy the full app root to USB for offline field use.",
        )

    def _build_ui(self):
        top_line = tk.Frame(self, bg=self.accent, height=3)
        top_line.pack(side="top", fill="x")

        nav = tk.Frame(self, bg=self.nav_teal, width=self._nav_width)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)

        for label, cmd in [
            ("Procedures", self.show_procedures),
            ("Tools", self.show_builder),
            ("System", self.show_progress),
            ("Reports", self.show_reports_stub),
            ("Settings", self.show_settings_stub),
        ]:
            icon = {
                "Procedures": "▶",
                "Tools": "🔧",
                "System": "▣",
                "Reports": "📄",
                "Settings": "⚙",
            }.get(label, "•")
            b = tk.Button(nav, text=f"{icon}  {label}", bg=self.nav_teal, fg=self.text_light, bd=0, anchor="w", command=cmd)
            b.pack(fill="x", padx=18, pady=6, ipady=10)

        main = tk.Frame(self, bg=self.bg_app)
        main.pack(side="left", fill="both", expand=True)

        self.header = tk.Label(main, text="MikroTech", fg=self.accent, bg=self.bg_app, font=(self.font_family, 30, "bold"))
        self.header.pack(anchor="w", padx=self._sp("app_padding", 20), pady=(12, 4))

        body = tk.Frame(main, bg=self.bg_app)
        body.pack(fill="both", expand=True, padx=self._sp("app_padding",20), pady=self._sp("control_gap",10))

        self.center = tk.Frame(body, bg=self.bg_panel)
        self.center.pack(side="left", fill="both", expand=True)

        self.right = tk.Frame(body, bg=self.bg_panel, width=self._right_width)
        self.right.pack(side="left", fill="y")
        self.right.pack_propagate(False)

        divider = tk.Frame(body, bg=self.colors.get("border_light", "#d6dce2"), width=1)
        divider.pack(side="left", fill="y")

        self._build_right_panel()
        self.show_procedures()

    def _build_right_panel(self):
        tk.Label(self.right, text="Report Information", fg=self.accent, bg=self.bg_panel, font=(self.font_family, 18, "bold")).pack(anchor="w", padx=18, pady=(20, 6))
        tk.Frame(self.right, bg=self.accent, height=1).pack(fill="x", padx=18, pady=(0, 10))
        for label, var in [("👤 Technician", self.tech_var), ("👤 Customer", self.customer_var), ("🏷 Ticket", self.ticket_var)]:
            row = tk.Frame(self.right, bg=self.bg_panel)
            row.pack(fill="x", padx=18, pady=3)
            tk.Label(row, text=label, bg=self.bg_panel, fg=self.text_primary, width=10, anchor="w").pack(side="left")
            tk.Entry(row, textvariable=var).pack(side="left", fill="x", expand=True)

        tk.Label(self.right, text="Procedure Queue", fg=self.accent, bg=self.bg_panel, font=(self.font_family, 16, "bold")).pack(anchor="w", padx=18, pady=(24, 6))
        tk.Frame(self.right, bg=self.accent, height=1).pack(fill="x", padx=18, pady=(0, 8))
        self.queue_list = tk.Listbox(
            self.right,
            bg=self.bg_surface,
            fg=self.text_primary,
            selectbackground=self.accent,
            selectforeground=self.text_light,
            relief="flat",
            highlightthickness=0,
        )
        self.queue_list.pack(fill="both", expand=True, padx=18, pady=(0, 12))

        btns = tk.Frame(self.right, bg=self.bg_panel)
        btns.pack(side="bottom", fill="x", padx=18, pady=(0, 20))
        self.skip_btn = tk.Button(btns, text="Skip", bg=self.accent, fg=self.text_light, bd=0, command=self._skip_stub)
        self.skip_btn.pack(side="left", expand=True, fill="x", padx=(0, 8), ipady=8)
        self.stop_btn = tk.Button(btns, text="Stop", bg=self.accent, fg=self.text_light, bd=0, command=self._stop_stub)
        self.stop_btn.pack(side="left", expand=True, fill="x", ipady=8)
        self._refresh_control_states()

    def _clear_center(self):
        for w in self.center.winfo_children():
            w.destroy()

    def show_procedures(self):
        self._clear_center()
        tk.Label(self.center, text="Procedures", bg=self.bg_panel, fg=self.accent, font=(self.font_family, self._fs("title_m", 24), "bold")).pack(anchor="w", padx=self._sp("app_padding",20), pady=self._sp("app_padding",20))
        tk.Frame(self.center, bg=self.accent, height=1).pack(fill="x", padx=self._sp("app_padding",20))

        frame = tk.Frame(self.center, bg=self.bg_panel)
        frame.pack(fill="both", expand=True, padx=self._sp("app_padding",20), pady=self._sp("control_gap",10))

        self.preset_list = tk.Listbox(frame, font=(self.font_family, self._fs("body_l", 14)), bg=self.bg_surface, fg=self.text_primary, selectbackground=self.accent, selectforeground=self.text_light)
        self.preset_list.pack(fill="both", expand=True)
        for p in self.presets:
            self.preset_list.insert("end", p.get("Name", "Untitled"))
        self.preset_list.bind("<<ListboxSelect>>", self._draw_list_separators)
        self.after(100, self._draw_list_separators)

        controls = tk.Frame(self.center, bg=self.bg_panel)
        controls.pack(fill="x", padx=self._sp("app_padding",20), pady=self._sp("section_gap",16))
        btn=self._register_action_button(tk.Button(controls, text="Build / Edit", command=self.show_builder)); self._style_button(btn, True); btn.pack(side="left", ipadx=14, ipady=8)
        btn=self._register_action_button(tk.Button(controls, text="Run Queue", command=self.run_queue_from_builder)); self._style_button(btn, True); btn.pack(side="left", padx=self._sp("control_gap",10), ipadx=14, ipady=8)
        btn=self._register_action_button(tk.Button(controls, text="Update Tools", command=self.update_tools)); self._style_button(btn, True); btn.pack(side="left", padx=self._sp("control_gap",10), ipadx=14, ipady=8)
        btn=self._register_action_button(tk.Button(controls, text="Run", command=self.run_selected_preset)); self._style_button(btn, True); btn.pack(side="right", ipadx=24, ipady=8)
        self._refresh_control_states()

    def show_builder(self):
        self._clear_center()
        top = tk.Frame(self.center, bg=self.bg_panel)
        top.pack(fill="x", padx=self._sp("app_padding",20), pady=self._sp("section_gap",16))
        tk.Label(top, text="Build Your Procedure", bg=self.bg_panel, fg=self.accent, font=(self.font_family, self._fs("title_m", 24), "bold")).pack(side="left")
        tk.Frame(self.center, bg=self.accent, height=1).pack(fill="x", padx=self._sp("app_padding",20))

        content = tk.Frame(self.center, bg=self.bg_panel)
        content.pack(fill="both", expand=True, padx=self._sp("app_padding",20), pady=self._sp("control_gap",8))

        left = tk.Frame(content, bg=self.bg_panel)
        left.pack(side="left", fill="y")
        mid = tk.Frame(content, bg=self.bg_panel)
        mid.pack(side="left", fill="both", expand=True, padx=self._sp("app_padding", 20))

        self.cat_list = tk.Listbox(left, width=18, font=(self.font_family, self._fs("body_l", 14)), bg=self.bg_surface, fg=self.text_primary, selectbackground=self.accent, selectforeground=self.text_light)
        self.cat_list.pack(fill="y", expand=True)
        for c in self.categories:
            self.cat_list.insert("end", c)
        self.cat_list.bind("<<ListboxSelect>>", self._on_category_select)

        self.search_var = tk.StringVar()
        search = tk.Entry(mid, textvariable=self.search_var, bg=self.bg_surface, fg=self.text_primary)
        search.pack(fill="x")
        search.bind("<KeyRelease>", lambda _e: self._refresh_tool_list())

        self.tool_list = tk.Listbox(mid, font=(self.font_family, self._fs("body", 13)), bg=self.bg_surface, fg=self.text_primary, selectbackground=self.accent, selectforeground=self.text_light)
        self.tool_list.pack(fill="both", expand=True, pady=10)
        self.tool_list.bind("<<ListboxSelect>>", self._on_tool_select)
        self.tool_list.bind("<<ListboxSelect>>", lambda _e: self._draw_list_separators())

        card = tk.Frame(self.center, bg=self.bg_surface, highlightthickness=1, highlightbackground=self.colors.get("border_mid", "#bec7d0"))
        card.pack(fill="x", padx=self._sp("app_padding",20), pady=self._sp("section_gap",12))
        self.tool_title = tk.Label(card, text="Select a tool", bg=self.bg_surface, fg=self.accent, font=(self.font_family, self._fs("section", 16), "bold"))
        self.tool_title.pack(anchor="w", padx=14, pady=(10, 4))
        self.tool_desc = tk.Label(card, text="", bg=self.bg_surface, fg=self.text_primary, justify="left", wraplength=680)
        self.tool_desc.pack(anchor="w", padx=14, pady=(0, 8))

        mrow = tk.Frame(card, bg=self.bg_surface)
        mrow.pack(fill="x", padx=14, pady=8)
        tk.Label(mrow, text="Mode", bg=self.bg_surface, fg=self.text_primary).pack(side="left")
        self.mode_combo = ttk.Combobox(mrow, textvariable=self.current_mode, state="readonly", width=34)
        self.mode_combo.pack(side="left", padx=10)
        btn=tk.Button(mrow, text="Add to Procedure >", command=self.add_selected_tool); self._style_button(btn, primary=True); btn.pack(side="left", padx=self._sp("control_gap",10), ipadx=12, ipady=6)

        actions = tk.Frame(self.center, bg=self.bg_panel)
        actions.pack(fill="x", padx=self._sp("app_padding",20), pady=(self._sp("row_gap",4), self._sp("section_gap",14)))
        btn=self._register_action_button(tk.Button(actions, text="Preflight", command=self.run_preflight)); self._style_button(btn, primary=True); btn.pack(side="left", ipadx=16, ipady=8)
        btn=self._register_action_button(tk.Button(actions, text="Run Queue", command=self.run_queue_from_builder)); self._style_button(btn, primary=True); btn.pack(side="left", ipadx=16, ipady=8)
        btn=self._register_action_button(tk.Button(actions, text="Update Tools", command=self.update_tools)); self._style_button(btn, primary=True); btn.pack(side="left", padx=self._sp("control_gap",10), ipadx=16, ipady=8)
        self._refresh_control_states()

    def show_progress(self):
        self._clear_center()
        tk.Label(self.center, text="Running Queue", bg=self.bg_panel, fg=self.accent, font=(self.font_family, self._fs("title_m", 24), "bold")).pack(anchor="w", padx=self._sp("app_padding",20), pady=self._sp("app_padding",20))
        self.progress_text = tk.Label(self.center, text="0 / 0", bg=self.bg_panel, fg=self.accent, font=(self.font_family, 62, "bold"))
        self.progress_text.pack(pady=40)
        self.progress_detail = tk.Label(self.center, text="Idle", bg=self.bg_panel, fg=self.text_primary, font=(self.font_family, 20))
        self.progress_detail.pack()

    def show_reports_stub(self):
        self._clear_center()
        tk.Label(self.center, text="Reports screen scaffold", bg=self.bg_panel, fg=self.text_primary, font=(self.font_family, 20)).pack(padx=self._sp("app_padding",20), pady=self._sp("app_padding",20))

    def show_settings_stub(self):
        self._clear_center()
        wrap = tk.Frame(self.center, bg=self.bg_panel)
        wrap.pack(fill="both", expand=True, padx=self._sp("app_padding", 20), pady=self._sp("app_padding", 20))

        tk.Label(wrap, text="⚙ Settings", bg=self.bg_panel, fg=self.accent, font=(self.font_family, self._fs("title_m", 24), "bold")).pack(anchor="w")
        tk.Frame(wrap, bg=self.accent, height=1).pack(fill="x", pady=(6, 12))

        tabs = ttk.Notebook(wrap)
        tabs.pack(fill="both", expand=True)

        tab_general = tk.Frame(tabs, bg=self.bg_panel)
        tab_offline = tk.Frame(tabs, bg=self.bg_panel)
        tab_about = tk.Frame(tabs, bg=self.bg_panel)
        tab_help = tk.Frame(tabs, bg=self.bg_panel)
        tabs.add(tab_general, text="General")
        tabs.add(tab_offline, text="Offline")
        tabs.add(tab_about, text="About")
        tabs.add(tab_help, text="Help")

        tk.Label(tab_general, text="General settings scaffold", bg=self.bg_panel, fg=self.text_primary, font=(self.font_family, self._fs("body_l", 14))).pack(anchor="w", padx=12, pady=12)

        self._build_offline_tab(tab_offline)

        tk.Label(tab_about, text="MikroTech portable repair platform.", bg=self.bg_panel, fg=self.text_primary, font=(self.font_family, self._fs("body_l", 14))).pack(anchor="w", padx=12, pady=12)
        tk.Label(tab_help, text="Help scaffold: add troubleshooting and operator guidance.", bg=self.bg_panel, fg=self.text_primary, font=(self.font_family, self._fs("body_l", 14))).pack(anchor="w", padx=12, pady=12)

    def _build_offline_tab(self, parent):
        container = tk.Frame(parent, bg=self.bg_panel)
        container.pack(fill="both", expand=True, padx=12, pady=12)

        tk.Label(container, text="Offline Mode", bg=self.bg_panel, fg=self.accent, font=(self.font_family, self._fs("section", 16), "bold")).pack(anchor="w")
        tk.Label(
            container,
            text="MikroTech can run from USB with bundled tools and no internet on the scanned machine.",
            bg=self.bg_panel,
            fg=self.text_primary,
            wraplength=900,
            justify="left",
            font=(self.font_family, self._fs("body", 13)),
        ).pack(anchor="w", pady=(6, 18))

        row = tk.Frame(container, bg=self.bg_panel)
        row.pack(fill="x", pady=(0, 8))
        btn = tk.Button(row, text="Download all Tools", command=self.update_tools)
        self._style_button(btn, primary=True)
        btn.pack(side="left", ipadx=14, ipady=8)

        self.offline_cancel_btn = tk.Button(row, text="Cancel", command=self._cancel_download_stub)
        self._style_button(self.offline_cancel_btn, primary=False)
        self.offline_cancel_btn.pack(side="left", padx=10, ipadx=14, ipady=8)
        self._refresh_control_states()

        self.offline_progress_var = tk.IntVar(value=0)
        self.offline_progress = ttk.Progressbar(container, orient="horizontal", mode="determinate", maximum=100, variable=self.offline_progress_var)
        self.offline_progress.pack(fill="x", pady=(8, 6))
        self.offline_progress_label = tk.Label(container, text="0% Downloaded", bg=self.bg_panel, fg=self.text_primary, font=(self.font_family, self._fs("body", 13)))
        self.offline_progress_label.pack(anchor="w")

        details = tk.Frame(container, bg=self.bg_surface, highlightthickness=1, highlightbackground=self.colors.get("border_light", "#d6dce2"))
        details.pack(fill="x", pady=(8, 4))
        self.offline_current_tool_label = tk.Label(
            details,
            text="Current Tool: (idle)",
            bg=self.bg_surface,
            fg=self.text_primary,
            justify="left",
            anchor="w",
            font=(self.font_family, self._fs("body", 13)),
        )
        self.offline_current_tool_label.pack(fill="x", padx=10, pady=(8, 4))
        self.offline_recent_errors_label = tk.Label(
            details,
            text="Recent Errors: none",
            bg=self.bg_surface,
            fg=self.colors.get("status_red", "#c62828"),
            justify="left",
            anchor="w",
            wraplength=880,
            font=(self.font_family, self._fs("caption", 11)),
        )
        self.offline_recent_errors_label.pack(fill="x", padx=10, pady=(0, 8))

        self.offline_note = tk.Label(
            container,
            text="Note: this could take a while. Do not close MikroTech while downloading tools.",
            bg=self.bg_panel,
            fg=self.text_primary,
            wraplength=900,
            justify="left",
            font=(self.font_family, self._fs("caption", 11)),
        )
        self.offline_note.pack(anchor="w", pady=(12, 0))

    def _cancel_download_stub(self):
        self._send_engine_control("cancel_update")
        messagebox.showinfo("Cancel", "Sent cancel request for update-tools.")

    def _on_category_select(self, _evt):
        idxs = self.cat_list.curselection()
        if not idxs:
            return
        self.current_category = self.cat_list.get(idxs[0])
        self._refresh_tool_list()

    def _refresh_tool_list(self):
        if not hasattr(self, "tool_list"):
            return
        q = self.search_var.get().strip().lower() if hasattr(self, "search_var") else ""
        self.tool_list.delete(0, "end")
        self.filtered_tools = []
        for t in self.tools:
            cat = (t.get("category") or "").strip()
            name = t.get("Name", "")
            if self.current_category and cat != self.current_category:
                continue
            if q and q not in name.lower():
                continue
            self.filtered_tools.append(t)
            self.tool_list.insert("end", name)
        self._draw_list_separators()

    def _draw_list_separators(self, _evt=None):
        # Visual row separators by appending subtle divider rows in-place is noisy for selection;
        # instead emulate TechSuite lines using listbox item spacing + border style.
        for lb in [getattr(self, "preset_list", None), getattr(self, "tool_list", None), getattr(self, "queue_list", None)]:
            if lb is None:
                continue
            try:
                lb.configure(selectborderwidth=0, borderwidth=1, relief="solid", highlightthickness=1, highlightbackground=self.colors.get("border_light", "#d6dce2"))
            except Exception:
                pass

    def _on_tool_select(self, _evt):
        idxs = self.tool_list.curselection()
        if not idxs:
            return
        self.current_tool = self.filtered_tools[idxs[0]]
        self.tool_title.config(text=self.current_tool.get("Name", ""))
        self.tool_desc.config(text=self.current_tool.get("description", ""))
        modes = [m.get("name", "") for m in self.current_tool.get("Modes", []) if m.get("name")]
        self.mode_combo["values"] = modes
        if modes:
            self.current_mode.set(modes[0])

    def add_selected_tool(self):
        if not self.current_tool:
            return
        mode = self.current_mode.get().strip()
        if not mode:
            messagebox.showwarning("Mode required", "Select a mode first.")
            return
        entry = {"tool_id": int(self.current_tool.get("tool_id")), "tool_name": self.current_tool.get("Name"), "mode_name": mode}
        self.procedure_entries.append(entry)
        self._render_queue_list()

    def run_selected_preset(self):
        idxs = self.preset_list.curselection()
        if not idxs:
            messagebox.showinfo("Select preset", "Choose a preset first.")
            return
        preset = self.presets[idxs[0]]
        name = preset.get("Name", "")
        self._run_engine(["run-preset", "--preset-name", name])
        self.show_progress()

    def run_queue_from_builder(self):
        if not self.procedure_entries:
            messagebox.showinfo("Queue empty", "Add tools to the procedure queue first.")
            return
        self.run_preflight()
        red_count = sum(1 for r in self.preflight_results if r["status"] == "red")
        if red_count:
            if not messagebox.askyesno("Preflight warnings", f"{red_count} queued step(s) are RED and likely to fail. Continue with non-red steps only?"):
                return
        resolved_ops = []
        for e, pf in zip(self.procedure_entries, self.preflight_results):
            if pf["status"] == "red":
                continue
            try:
                resolved_ops.append(self._resolve_operation_from_entry(e))
            except Exception as exc:
                messagebox.showerror("Queue Build Error", str(exc))
                return
        if not resolved_ops:
            messagebox.showinfo("No runnable steps", "No queue steps are currently runnable.")
            return
        payload = {
            "source": "mikrotech_desktop_ui",
            "operations": resolved_ops,
        }
        queue_path = ROOT / "MikroTech/Runtime/ui_queue.json"
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        queue_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        self._run_engine(["run-queue", "--input", str(queue_path)])
        self.show_progress()

    def run_preflight(self):
        results = []
        for e in self.procedure_entries:
            try:
                op = self._resolve_operation_from_entry(e)
                exe_ok = Path(op["command"]).exists() or op["command"].lower().startswith("c:/windows/system32/")
                if not exe_ok:
                    results.append({"status": "red", "reason": "Executable missing"})
                    continue
                missing_deps = self._missing_required_deps_for_tool(e["tool_id"])
                if missing_deps:
                    results.append({"status": "yellow", "reason": f"Missing deps: {len(missing_deps)}"})
                else:
                    results.append({"status": "green", "reason": "Ready"})
            except Exception as exc:
                results.append({"status": "red", "reason": f"Resolve error: {exc}"})
        self.preflight_results = results
        self._render_queue_list()

    def _missing_required_deps_for_tool(self, tool_id):
        tool = next((t for t in self.tools if int(t.get("tool_id", -1)) == int(tool_id)), None)
        if not tool:
            return ["tool_not_found"]
        tool_dir = ROOT / "MikroTech/Tools" / ("x64_" + tool.get("Name", "").replace("/", "-").strip())
        token_map = {
            "%tool_path%": str(tool_dir),
            "%tools_dir_path%": str(ROOT / "MikroTech/Tools"),
            "%report_path%": str(ROOT / "MikroTech/Reports"),
            "%cmd_output_path%": str(ROOT / "MikroTech/Runtime/cmd_output.txt"),
            "%timestamp%": dt.datetime.now().strftime("%Y%m%d_%H%M%S"),
            "%systemdrive%": "C:",
        }
        def repl(s):
            out = s or ""
            for k, v in token_map.items():
                out = out.replace(k, v)
            return out.replace("\\", "/")
        missing = []
        for d in tool.get("Dependencies", []):
            if not bool(d.get("required", False)):
                continue
            p = repl(d.get("filepath64") or d.get("filepath32") or "")
            if not p:
                continue
            if p.lower().startswith("c:/windows/system32/"):
                continue
            if not Path(p).exists():
                missing.append(p)
        return missing

    def _render_queue_list(self):
        self.queue_list.delete(0, "end")
        for idx, entry in enumerate(self.procedure_entries):
            status = self.preflight_results[idx]["status"] if idx < len(self.preflight_results) else "unknown"
            reason = self.preflight_results[idx]["reason"] if idx < len(self.preflight_results) else "Not checked"
            prefix = {"green": "[GREEN]", "yellow": "[YELLOW]", "red": "[RED]"}.get(status, "[UNCHECKED]")
            line = f"{prefix} {entry['tool_name']} ({entry['mode_name']}) - {reason}"
            self.queue_list.insert("end", line)
            color = {"green": "#1b8f3a", "yellow": "#ad8b00", "red": "#c62828"}.get(status, "#2b2f33")
            try:
                self.queue_list.itemconfig(idx, fg=color)
            except Exception:
                pass

    def _resolve_operation_from_entry(self, entry):
        tool_id = int(entry["tool_id"])
        mode_name = entry["mode_name"]
        tool = next((t for t in self.tools if int(t.get("tool_id", -1)) == tool_id), None)
        if not tool:
            raise ValueError(f"Tool ID {tool_id} not found in config.")
        mode = next((m for m in tool.get("Modes", []) if (m.get("name") or "") == mode_name), None)
        if not mode:
            known = [m.get("name", "") for m in tool.get("Modes", [])]
            raise ValueError(f"Mode '{mode_name}' not found for tool '{tool.get('Name')}'. Known: {known}")

        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        tool_dir = ROOT / "MikroTech/Tools" / ("x64_" + tool.get("Name", "").replace("/", "-").strip())
        token_map = {
            "%tool_path%": str(tool_dir),
            "%tools_dir_path%": str(ROOT / "MikroTech/Tools"),
            "%report_path%": str(ROOT / "MikroTech/Reports"),
            "%cmd_output_path%": str(ROOT / "MikroTech/Runtime/cmd_output.txt"),
            "%raw_report_path%": str(ROOT / f"MikroTech/Runtime/{uuid.uuid4().hex}_raw.txt"),
            "%parsed_report_path%": str(ROOT / f"MikroTech/Runtime/{uuid.uuid4().hex}_parsed.txt"),
            "%timestamp%": ts,
            "%systemdrive%": "C:",
        }

        def repl(s):
            out = s or ""
            for k, v in token_map.items():
                out = out.replace(k, v)
            return out.replace("\\", "/")

        exe = repl(mode.get("filepath64") or mode.get("filepath32") or "")
        args = repl(mode.get("cmd_args") or "")
        if not exe:
            raise ValueError(f"No executable resolved for tool '{tool.get('Name')}' mode '{mode_name}'.")

        return {
            "operation_id": str(uuid.uuid4()),
            "tool_id": tool_id,
            "tool_name": tool.get("Name"),
            "mode": mode_name,
            "command": exe,
            "args": args,
            "working_dir": str(ROOT),
        }

    def update_tools(self):
        self._updating_tools = True
        self.offline_progress_var.set(0) if hasattr(self, "offline_progress_var") else None
        if hasattr(self, "offline_progress_label"):
            self.offline_progress_label.config(text="Starting download/update...")
        self._run_engine(["update-tools"])

    def _run_engine(self, args):
        if self.engine_busy:
            messagebox.showinfo("Engine Busy", "Another MikroTech engine action is already running.")
            return

        def _task():
            try:
                self.engine_busy = True
                self.after(0, self._refresh_control_states)
                proc = subprocess.run(["python3", str(ENGINE), *args], cwd=str(ROOT), check=False, text=True, capture_output=True)
                self.engine_out_q.put({
                    "ok": proc.returncode == 0,
                    "code": proc.returncode,
                    "stdout": proc.stdout or "",
                    "stderr": proc.stderr or "",
                    "args": args,
                })
            except Exception as exc:
                self.engine_out_q.put({"ok": False, "code": 1, "stdout": "", "stderr": str(exc), "args": args})
            finally:
                self.engine_busy = False
                self.after(0, self._refresh_control_states)
        threading.Thread(target=_task, daemon=True).start()

    def _poll_engine_output(self):
        try:
            while True:
                item = self.engine_out_q.get_nowait()
                if item["ok"]:
                    # Keep operator feedback concise.
                    messagebox.showinfo("MikroTech Engine", f"Command completed: {' '.join(item['args'])}")
                else:
                    err = item["stderr"].strip() or item["stdout"].strip() or f"Exit code {item['code']}"
                    messagebox.showerror("MikroTech Engine Error", err[:1200])
                if item.get("args") and item["args"][0] == "update-tools":
                    self._updating_tools = False
                self._refresh_control_states()
        except queue.Empty:
            pass
        self.after(250, self._poll_engine_output)

    def _poll_update_progress(self):
        try:
            if UPDATE_PROGRESS.exists() and hasattr(self, "offline_progress_var"):
                data = json.loads(UPDATE_PROGRESS.read_text(encoding="utf-8"))
                pct = int(data.get("progress_percent", 0))
                self.offline_progress_var.set(max(0, min(100, pct)))
                status = data.get("status", "running")
                self._updating_tools = (status == "running")
                checked = data.get("checked", 0)
                total = data.get("total", 0)
                current_tool = data.get("current_tool") or ""
                if status == "running":
                    self.offline_progress_label.config(text=f"{pct}% Downloaded ({checked}/{total}) {current_tool}".strip())
                else:
                    self.offline_progress_label.config(text=f"{pct}% Complete ({checked}/{total})")

                if hasattr(self, "offline_current_tool_label"):
                    self.offline_current_tool_label.config(text=f"Current Tool: {current_tool or '(idle)'}")

                if hasattr(self, "offline_recent_errors_label"):
                    items = data.get("items", []) if isinstance(data.get("items", []), list) else []
                    errs = [i for i in items if isinstance(i, dict) and (i.get("status") in {"error", "missing_url"})]
                    if errs:
                        tail = errs[-3:]
                        lines = []
                        for e in tail:
                            tool = e.get("tool", "Unknown")
                            target = e.get("target", e.get("path", ""))
                            emsg = e.get("error", e.get("status", "error"))
                            lines.append(f"- {tool}: {emsg} ({target})")
                        self.offline_recent_errors_label.config(text="Recent Errors:\n" + "\n".join(lines))
                    else:
                        self.offline_recent_errors_label.config(text="Recent Errors: none")
                self._refresh_control_states()
        except Exception:
            pass
        self.after(500, self._poll_update_progress)

    def _poll_runtime(self):
        try:
            if UI_STATE.exists():
                state = json.loads(UI_STATE.read_text(encoding="utf-8"))
                self._queue_running = state.get("status") == "running"
                if hasattr(self, "progress_text"):
                    done = state.get("operations_done", 0)
                    total = state.get("operations_total", 0)
                    self.progress_text.config(text=f"{done} / {total}")
                    self.progress_detail.config(text=state.get("status", "idle"))
                self._refresh_control_states()
        except Exception:
            pass
        self.after(1000, self._poll_runtime)

    def _skip_stub(self):
        self._send_engine_control("skip")
        messagebox.showinfo("Skip", "Sent skip request to engine.")

    def _stop_stub(self):
        self._send_engine_control("stop")
        messagebox.showinfo("Stop", "Sent stop request to engine.")

    def _send_engine_control(self, action: str):
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"action": action, "ts": dt.datetime.now().isoformat(timespec="seconds")}
        CONTROL_FILE.write_text(json.dumps(payload), encoding="utf-8")


if __name__ == "__main__":
    app = MikroTechDesktop()
    app.mainloop()

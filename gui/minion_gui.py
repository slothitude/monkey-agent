#!/usr/bin/env python3
"""minion GUI — a Claude-Desktop-style tkinter frontend for the minion-rs engine.

The engine (Rust) runs as a subprocess speaking line-delimited JSON on stdio.
This file only renders: chat column, sidebar, approvals, and the settings
dialog (Providers / MCP servers / Memory).
"""

import json
import os
import queue
import re
import subprocess
import sys
import threading
import traceback
import tkinter as tk
import tkinter.ttk as ttk
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

# ---------------------------------------------------------------- palette ---
BG      = "#262624"   # main surface
SIDEBAR = "#1e1d1b"
BUBBLE  = "#393734"   # user bubble
HOVER   = "#33312e"
INPUT_BG = "#32302e"
CODE_BG = "#1b1a18"
BORDER  = "#403c39"
TEXT    = "#f0eee6"
DIM     = "#a39e96"
FAINT   = "#6f6a63"
ACCENT  = "#d97757"
OK      = "#8ab061"
WARN    = "#d9a441"
HIGH    = "#e06555"
LINK    = "#7fb3d5"

FONT = ("Segoe UI", 10)
FONT_SM = ("Segoe UI", 9)
FONT_TITLE = ("Segoe UI", 18)
MONO = ("Consolas", 9)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.environ.get("MINION_ENGINE") or os.path.join(
    ROOT, "minion-rs", "target", "release", "minion-rs.exe")
ICON = os.path.join(ROOT, "assets", "minion_icon_64.png")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class Pill:
    """Controller for a rounded pill: canvas shape + inset label."""

    def __init__(self, cvs, lbl, r, fill):
        self.cvs, self.lbl, self.r, self.fill = cvs, lbl, r, fill

    def set(self, text):
        self.lbl.config(text=text)
        self.redraw()

    def redraw(self):
        cvs, lbl, r = self.cvs, self.lbl, self.r
        if not cvs.winfo_exists() or not lbl.winfo_exists():
            return
        lbl.update_idletasks()
        w = max(lbl.winfo_reqwidth(), 8)
        h = max(lbl.winfo_reqheight(), 8)
        W, H = w + 2 * r, h + 2 * r
        cvs.configure(width=W, height=H)
        cvs.delete("all")
        rounded(cvs, 0, 0, W - 1, H - 1, r, fill=self.fill, outline=self.fill)
        cvs.create_window(r, r, window=lbl, anchor="nw")


class SlimScrollbar(tk.Canvas):
    """Minimal modern scrollbar: no arrows, thin rounded thumb, drag/track jump."""

    def __init__(self, parent, command, page, width=8):
        super().__init__(parent, width=width, bg=page,
                         highlightthickness=0, bd=0)
        self.command = command
        self.frac = (0.0, 1.0)
        self._grab = None
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag_move)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_grab", None))

    def set(self, a, b):
        self.frac = (max(0.0, float(a)), min(1.0, float(b)))
        self.redraw()

    def _thumb(self):
        a, b = self.frac
        h = max(self.winfo_height(), 1)
        return a * h, b * h

    def redraw(self):
        self.delete("all")
        a, b = self.frac
        if b - a > 0.995:
            return  # nothing to scroll — invisible
        y0, y1 = self._thumb()
        w = max(self.winfo_width(), 4)
        if y1 - y0 < 12:
            mid = (y0 + y1) / 2
            y0, y1 = mid - 6, mid + 6
        rounded(self, 1, y0 + 1, w - 1, y1 - 1, 3,
                fill=BORDER, outline=BORDER)

    def _press(self, e):
        y0, y1 = self._thumb()
        h = max(self.winfo_height(), 1)
        if y0 <= e.y <= y1:
            self._grab = e.y - y0
        else:
            a, b = self.frac
            self._grab = (b - a) * h / 2
            self.command("moveto", max(0.0, min(1 - (b - a), e.y / h - (b - a) / 2)))

    def _drag_move(self, e):
        if self._grab is None:
            return
        h = max(self.winfo_height(), 1)
        a, b = self.frac
        self.command("moveto", max(0.0, min(1 - (b - a), (e.y - self._grab) / h)))


def rounded(canvas, x1, y1, x2, y2, r, **kw):
    """Rounded-rect polygon on a canvas (smooth=True). Y-down screen coords."""
    import math
    pts = []
    for cx, cy, a0 in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0),
                       (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for i in range(0, 91, 15):
            a = math.radians(a0 + i)
            pts.extend((cx + r * math.cos(a), cy + r * math.sin(a)))
    return canvas.create_polygon(*pts, smooth=True, **kw)


BOLD_RE = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\*[^*\s][^*]*\*)")


def insert_inline(widget, s):
    pos = 0
    for m in BOLD_RE.finditer(s):
        widget.insert("end", s[pos:m.start()])
        seg = m.group(0)
        if seg.startswith("**"):
            widget.insert("end", seg[2:-2], "bold")
        elif seg.startswith("`"):
            widget.insert("end", seg[1:-1], "code")
        else:
            widget.insert("end", seg[1:-1], "italic")
        pos = m.end()
    widget.insert("end", s[pos:])


def render_md(widget, text):
    """Markdown-lite: fences, headers, bullets, quotes, bold/italic/code."""
    widget.delete("1.0", "end")
    in_code, buf = False, []
    for line in text.split("\n"):
        if line.strip().startswith("```"):
            if in_code:
                widget.insert("end", "\n".join(buf) + "\n", "pre")
                buf = []
            in_code = not in_code
            continue
        if in_code:
            buf.append(line)
            continue
        stripped = line.lstrip()
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            widget.insert("end", stripped[level:].strip() + "\n", f"h{min(level,3)}")
            continue
        if re.match(r"^\s*[-*] ", line):
            widget.insert("end", line[:len(line) - len(stripped)] + "• ")
            insert_inline(widget, stripped[2:] + "\n")
            widget.tag_add("li", f"insert linestart", "insert lineend")
            continue
        if re.match(r"^\s*\d+\. ", line):
            insert_inline(widget, line + "\n")
            continue
        if stripped.startswith(">"):
            insert_inline(widget, stripped[1:].strip() + "\n")
            widget.tag_add("quote", "insert linestart", "insert lineend")
            continue
        insert_inline(widget, line + "\n")
    if in_code and buf:
        widget.insert("end", "\n".join(buf) + "\n", "pre")


def fit_height(widget, cap=None):
    try:
        lines = int(widget.count("1.0", "end", "displaylines"))
    except Exception:
        lines = int(widget.index("end-1c").split(".")[0])
    if cap:
        lines = min(lines, cap)
    widget.configure(height=max(lines, 1))


class Toast(tk.Toplevel):
    def __init__(self, root, msg, color=TEXT):
        super().__init__(root, bg=color, bd=0, highlightthickness=0)
        self.overrideredirect(True)
        lbl = tk.Label(self, text=msg, bg=SIDEBAR, fg=color, font=FONT_SM,
                       padx=14, pady=8, wraplength=340, justify="left")
        lbl.pack()
        self.update_idletasks()
        x = root.winfo_x() + root.winfo_width() - self.winfo_width() - 24
        y = root.winfo_y() + root.winfo_height() - self.winfo_height() - 40
        self.geometry(f"+{x}+{y}")
        self.after(2600, self.destroy)


class ApprovalDialog(tk.Toplevel):
    def __init__(self, root, ev, on_answer):
        super().__init__(root, bg=BG, bd=0)
        self.title("Permission requested")
        self.resizable(True, True)
        self.minsize(560, 420)
        self.configure(bg=BG, highlightbackground=BORDER, highlightthickness=1)
        self.on_answer = on_answer
        self.protocol("WM_DELETE_WINDOW", lambda: self.answer("cancel"))

        risk = ev.get("risk", "LOW").upper()
        color = {"LOW": OK, "MEDIUM": WARN, "HIGH": HIGH}.get(risk, WARN)
        head = tk.Frame(self, bg=BG, padx=20, pady=10)
        head.pack(fill="x")
        tk.Label(head, text="✳  Permission requested", bg=BG, fg=TEXT,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w")
        sub = tk.Frame(head, bg=BG)
        sub.pack(anchor="w", pady=(6, 0))
        tk.Label(sub, text=ev.get("tool", "?"), bg=BUBBLE, fg=TEXT, font=MONO,
                 padx=8, pady=2).pack(side="left")
        tk.Label(sub, text=f" {risk} risk ", bg=color, fg="#1b1a18",
                 font=("Segoe UI", 8, "bold"), padx=6, pady=2).pack(side="left", padx=(8, 0))
        why = ev.get("rationale") or ""
        if why:
            tk.Label(head, text=why, bg=BG, fg=DIM, font=FONT_SM,
                     wraplength=520, justify="left").pack(anchor="w", pady=(6, 0))

        body = tk.Frame(self, bg=BG, padx=20, pady=10)
        body.pack(fill="both", expand=True)
        args_txt = json.dumps(ev.get("args", {}), indent=2, ensure_ascii=False)
        box = tk.Text(body, bg=CODE_BG, fg=TEXT, font=MONO, relief="flat",
                      padx=12, pady=10, height=min(args_txt.count("\n") + 1, 14),
                      wrap="word", highlightthickness=1,
                      highlightbackground=BORDER)
        box.insert("1.0", args_txt)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True)

        btns = tk.Frame(self, bg=BG, padx=20, pady=16)
        btns.pack(fill="x")
        mk = lambda text, val, bgc, fgc: tk.Button(
            btns, text=text, command=lambda: self.answer(val),
            bg=bgc, fg=fgc, activebackground=bgc, activeforeground=fgc,
            relief="flat", padx=16, pady=6, font=("Segoe UI", 9, "bold"),
            cursor="hand2")
        mk("Cancel turn", "cancel", SIDEBAR, DIM).pack(side="left")
        spacer = tk.Frame(btns, bg=BG)
        spacer.pack(side="left", expand=True)
        mk("Deny", "deny", BUBBLE, TEXT).pack(side="right", padx=(8, 0))
        mk("Allow", "allow", ACCENT, "#1b1a18").pack(side="right")
        self.bind("<Return>", lambda e: self.answer("allow"))
        self.bind("<Escape>", lambda e: self.answer("deny"))
        self.transient(root)
        self.grab_set()
        self.update_idletasks()
        x = root.winfo_x() + (root.winfo_width() - self.winfo_width()) // 2
        y = root.winfo_y() + (root.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{x}+{y}")

    def answer(self, val):
        if not self.winfo_exists():
            return
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        self.on_answer(val)


class SettingsDialog(tk.Toplevel):
    def __init__(self, app, tab="providers"):
        super().__init__(app, bg=BG)
        self.title("Monkey — settings")
        self.geometry("680x540")
        self.minsize(560, 420)
        self.configure(bg=BG, highlightbackground=BORDER, highlightthickness=1)
        self.app = app
        self.proto = app

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", background=SIDEBAR, foreground=DIM,
                        padding=(18, 8), font=FONT_SM, borderwidth=0)
        style.map("TNotebook.Tab",
                  background=[("selected", BUBBLE)],
                  foreground=[("selected", ACCENT)])
        style.configure("TCombobox", fieldbackground=INPUT_BG, background=BUBBLE,
                        foreground=TEXT, arrowcolor=DIM, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER)
        style.configure("TCheckbutton", background=BG, foreground=TEXT, focuscolor=ACCENT)
        style.map("TCheckbutton", background=[("active", BG)])

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=0, pady=0)
        self.providers_tab = self._providers_tab()
        self.mcp_tab = self._mcp_tab()
        self.memory_tab = self._memory_tab()
        self.nb.add(self.providers_tab, text="  Providers  ")
        self.nb.add(self.mcp_tab, text="  MCP servers  ")
        self.nb.add(self.memory_tab, text="  Memory  ")
        bottom = tk.Frame(self, bg=SIDEBAR, padx=14, pady=10)
        bottom.pack(fill="x")
        tk.Label(bottom, text=f"engine: {os.path.basename(ENGINE)}", bg=SIDEBAR,
                 fg=FAINT, font=MONO).pack(side="left")
        tk.Button(bottom, text="Restart engine", command=self._restart,
                  bg=SIDEBAR, fg=DIM, relief="flat", cursor="hand2",
                  font=FONT_SM, padx=10).pack(side="right")
        if tab == "mcp":
            self.nb.select(self.mcp_tab)
        elif tab == "memory":
            self.nb.select(self.memory_tab)

    # -- shared form helpers ------------------------------------------------
    def _row(self, parent, label):
        f = tk.Frame(parent, bg=BG)
        f.pack(fill="x", pady=(8, 0))
        tk.Label(f, text=label, bg=BG, fg=DIM, font=FONT_SM, width=14,
                 anchor="w").pack(side="left")
        return f

    def _entry(self, parent, label, width=44, show=""):
        f = self._row(parent, label)
        e = tk.Entry(f, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                     relief="flat", width=width, show=show, font=FONT_SM,
                     highlightthickness=1, highlightbackground=BORDER,
                     highlightcolor=BORDER)
        e.pack(side="left", ipady=4)
        return e

    def _btn(self, parent, text, cmd, bg=BUBBLE, fg=TEXT):
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                         activebackground=bg, activeforeground=fg, relief="flat",
                         padx=12, pady=5, font=FONT_SM, cursor="hand2", bd=0)

    # -- providers ----------------------------------------------------------
    def _providers_tab(self):
        f = tk.Frame(self.nb, bg=BG, padx=18, pady=14)
        cols = tk.Frame(f, bg=BG)
        cols.pack(fill="both", expand=True)
        left = tk.Frame(cols, bg=BG)
        left.pack(side="left", fill="y", padx=(0, 14))
        tk.Label(left, text="PROVIDERS", bg=BG, fg=FAINT,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.prov_list = tk.Listbox(left, bg=SIDEBAR, fg=TEXT, selectbackground=BUBBLE,
                                    selectforeground=ACCENT, relief="flat",
                                    highlightthickness=1, highlightbackground=BORDER,
                                    width=26, font=FONT_SM, activestyle="none")
        self.prov_list.pack(fill="y", expand=True, pady=(6, 6))
        self.prov_list.bind("<<ListboxSelect>>", self._prov_selected)
        btns = tk.Frame(left, bg=BG)
        btns.pack(fill="x")
        self._btn(btns, "+ new", self._prov_new).pack(side="left")
        self._btn(btns, "delete", self._prov_delete).pack(side="right")

        right = tk.Frame(cols, bg=BG)
        right.pack(side="left", fill="both", expand=True)
        self.p_name = self._entry(right, "name", 24)
        self.p_kind = ttk.Combobox(self._row(right, "kind"),
                                   values=["openai-compatible", "anthropic"],
                                   state="readonly", width=22, font=FONT_SM)
        self.p_kind.current(0)
        self.p_kind.pack(side="left")
        self.p_base = self._entry(right, "base url", 36)
        self.p_key = self._entry(right, "api key", 36, show="•")
        fmodel = self._row(right, "model")
        self.p_model = tk.Entry(fmodel, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                                relief="flat", width=26, font=FONT_SM)
        self.p_model.pack(side="left", ipady=4)
        self._btn(fmodel, "fetch models", lambda: self.app.send(
            {"type": "list_models", "name": self.p_name.get().strip()})).pack(side="left", padx=(8, 0))
        act = tk.Frame(right, bg=BG)
        act.pack(fill="x", pady=(14, 0))
        self._btn(act, "save & activate", self._prov_save, bg=ACCENT,
                  fg="#1b1a18").pack(side="left")
        self._btn(act, "test", self._prov_test).pack(side="left", padx=(8, 0))
        self.p_status = tk.Label(act, text="", bg=BG, fg=DIM, font=FONT_SM)
        self.p_status.pack(side="left", padx=(12, 0))
        hint = tk.Label(right, text="openai-compatible covers OpenAI, llama.cpp, vLLM, Ollama, "
                                    "OpenRouter, Z.ai…   ·   keys are stored in ~/.minion/providers.json",
                        bg=BG, fg=FAINT, font=FONT_SM, wraplength=380, justify="left")
        hint.pack(anchor="w", pady=(18, 0))
        self._prov_refresh()
        return f

    def _prov_refresh(self):
        self.prov_list.delete(0, "end")
        for p in self.app.providers_items:
            model = p.get("model") or "—"
            self.prov_list.insert("end", f"{p['name']}  ·  {p.get('kind','openai')}  ·  {model}")
        active = self.app.providers_active
        for i, p in enumerate(self.app.providers_items):
            if p["name"] == active:
                self.prov_list.itemconfig(i, foreground=ACCENT)

    def _prov_selected(self, _=None):
        sel = self.prov_list.curselection()
        if not sel:
            return
        p = self.app.providers_items[sel[0]]
        self.p_name.delete(0, "end"); self.p_name.insert(0, p.get("name", ""))
        self.p_kind.set("anthropic" if p.get("kind") == "anthropic" else "openai-compatible")
        self.p_base.delete(0, "end"); self.p_base.insert(0, p.get("base_url", ""))
        self.p_key.delete(0, "end"); self.p_key.insert(0, p.get("api_key", ""))
        self.p_model.delete(0, "end"); self.p_model.insert(0, p.get("model") or "")
        self.p_status.config(text="")

    def _prov_new(self):
        for e in (self.p_name, self.p_base, self.p_key, self.p_model):
            e.delete(0, "end")
        self.p_kind.set("openai-compatible")
        self.p_base.insert(0, "http://localhost:8000/v1")

    def _prov_payload(self):
        kind = "anthropic" if self.p_kind.get() == "anthropic" else "openai"
        return {"name": self.p_name.get().strip(), "kind": kind,
                "base_url": self.p_base.get().strip(),
                "api_key": self.p_key.get().strip() or "sk-noop",
                "model": self.p_model.get().strip()}

    def _prov_save(self):
        p = self._prov_payload()
        if not p["name"]:
            self.p_status.config(text="name required", fg=HIGH)
            return
        self.app.send({"type": "save_provider", "provider": p, "set_active": True})
        self.p_status.config(text="saved", fg=OK)
        self.after(600, self._prov_refresh)

    def _prov_delete(self):
        sel = self.prov_list.curselection()
        if sel:
            self.app.send({"type": "delete_provider",
                           "name": self.app.providers_items[sel[0]]["name"]})
            self.after(500, self._prov_refresh)

    def _prov_test(self):
        p = self._prov_payload()
        if not p["name"]:
            self.p_status.config(text="name required", fg=HIGH)
            return
        self.p_status.config(text="testing…", fg=DIM)
        self.app.send({"type": "test_provider", "provider": p})

    # -- MCP ---------------------------------------------------------------
    def _mcp_tab(self):
        f = tk.Frame(self.nb, bg=BG, padx=18, pady=14)
        cols = tk.Frame(f, bg=BG)
        cols.pack(fill="both", expand=True)
        left = tk.Frame(cols, bg=BG)
        left.pack(side="left", fill="y", padx=(0, 14))
        tk.Label(left, text="MCP SERVERS", bg=BG, fg=FAINT,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.mcp_list = tk.Listbox(left, bg=SIDEBAR, fg=TEXT, selectbackground=BUBBLE,
                                   selectforeground=ACCENT, relief="flat",
                                   highlightthickness=1, highlightbackground=BORDER,
                                   width=26, font=FONT_SM, activestyle="none")
        self.mcp_list.pack(fill="y", expand=True, pady=(6, 6))
        self.mcp_list.bind("<<ListboxSelect>>", self._mcp_selected)
        btns = tk.Frame(left, bg=BG)
        btns.pack(fill="x")
        self._btn(btns, "+ new", self._mcp_new).pack(side="left")
        self._btn(btns, "delete", self._mcp_delete).pack(side="right")

        right = tk.Frame(cols, bg=BG)
        right.pack(side="left", fill="both", expand=True)
        self.m_name = self._entry(right, "name", 24)
        tr = self._row(right, "transport")
        self.m_transport = ttk.Combobox(tr, values=["stdio", "http"],
                                        state="readonly", width=12, font=FONT_SM)
        self.m_transport.current(0)
        self.m_transport.pack(side="left")
        self.m_command = self._entry(right, "command", 36)
        self.m_args = self._entry(right, "args", 36)
        self.m_url = self._entry(right, "url (http)", 36)
        en = self._row(right, "enabled")
        self.m_enabled = tk.BooleanVar(value=True)
        ttk.Checkbutton(en, variable=self.m_enabled).pack(side="left")
        act = tk.Frame(right, bg=BG)
        act.pack(fill="x", pady=(12, 0))
        self._btn(act, "save & connect", self._mcp_save, bg=ACCENT,
                  fg="#1b1a18").pack(side="left")
        self._btn(act, "show tools", self._mcp_tools).pack(side="left", padx=(8, 0))
        self.m_status = tk.Label(act, text="", bg=BG, fg=DIM, font=FONT_SM,
                                 wraplength=280, justify="left")
        self.m_status.pack(side="left", padx=(12, 0))
        hint = tk.Label(right, text="stdio: spawn a local server (command + args), e.g. "
                                    "uvx mcp-server-fetch  ·  http: a remote streamable-HTTP MCP endpoint. "
                                    "Tools appear to the model as mcp__<server>__<tool> and ask before running.",
                        bg=BG, fg=FAINT, font=FONT_SM, wraplength=380, justify="left")
        hint.pack(anchor="w", pady=(14, 0))
        self._mcp_refresh()
        return f

    def _mcp_refresh(self):
        self.mcp_list.delete(0, "end")
        for s in self.app.mcp_items:
            dot = "●" if s.get("ok") else "○"
            self.mcp_list.insert("end",
                                 f"{dot} {s['name']}  ·  {s.get('transport','stdio')}  ·  {s.get('tools',0)} tools")
            if s.get("ok"):
                self.mcp_list.itemconfig("end", foreground=OK)
            elif s.get("error") == "disabled":
                self.mcp_list.itemconfig("end", foreground=FAINT)
            else:
                self.mcp_list.itemconfig("end", foreground=HIGH)

    def _mcp_selected(self, _=None):
        sel = self.mcp_list.curselection()
        if not sel:
            return
        s = self.app.mcp_items[sel[0]]
        self.m_name.delete(0, "end"); self.m_name.insert(0, s.get("name", ""))
        self.m_transport.set(s.get("transport", "stdio"))
        self.m_command.delete(0, "end"); self.m_command.insert(0, s.get("command") or "")
        self.m_args.delete(0, "end"); self.m_args.insert(0, " ".join(s.get("args") or []))
        self.m_url.delete(0, "end"); self.m_url.insert(0, s.get("url") or "")
        self.m_enabled.set(bool(s.get("enabled", True)))
        err = s.get("error")
        self.m_status.config(text="" if not err else str(err),
                             fg=OK if s.get("ok") else (FAINT if err == "disabled" else HIGH))

    def _mcp_new(self):
        for e in (self.m_name, self.m_command, self.m_args, self.m_url):
            e.delete(0, "end")
        self.m_transport.set("stdio")
        self.m_enabled.set(True)

    def _mcp_payload(self):
        env = {}
        return {"name": self.m_name.get().strip(),
                "transport": self.m_transport.get(),
                "command": self.m_command.get().strip() or None,
                "args": [a for a in self.m_args.get().split() if a],
                "env": env, "url": self.m_url.get().strip() or None,
                "enabled": bool(self.m_enabled.get())}

    def _mcp_save(self):
        s = self._mcp_payload()
        if not s["name"]:
            self.m_status.config(text="name required", fg=HIGH)
            return
        self.m_status.config(text="connecting…", fg=DIM)
        self.app.send({"type": "save_mcp", "server": s})
        self.after(800, self._mcp_refresh)

    def _mcp_delete(self):
        sel = self.mcp_list.curselection()
        if sel:
            self.app.send({"type": "delete_mcp", "name": self.app.mcp_items[sel[0]]["name"]})
            self.after(500, self._mcp_refresh)

    def _mcp_tools(self):
        sel = self.mcp_list.curselection()
        name = self.app.mcp_items[sel[0]]["name"] if sel else ""
        self.app.send({"type": "mcp_tools", "name": name})
        self.m_status.config(text="tools listed in chat", fg=DIM)

    # -- memory --------------------------------------------------------------
    def _memory_tab(self):
        f = tk.Frame(self.nb, bg=BG, padx=18, pady=14)
        top = tk.Frame(f, bg=BG)
        top.pack(fill="x")
        self.mem_auto = tk.BooleanVar(value=self.app.memory_enabled)
        ttk.Checkbutton(top, text="auto-memory (extract facts after each turn)",
                        variable=self.mem_auto,
                        command=self._mem_toggle).pack(side="left")
        self.mem_stats = tk.Label(top, text="", bg=BG, fg=DIM, font=FONT_SM)
        self.mem_stats.pack(side="right")

        sr = tk.Frame(f, bg=BG)
        sr.pack(fill="x", pady=(12, 0))
        self.mem_query = tk.Entry(sr, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                                  relief="flat", width=44, font=FONT_SM)
        self.mem_query.pack(side="left", ipady=4)
        self.mem_query.bind("<Return>", lambda e: self._mem_search())
        self._btn(sr, "search graph", self._mem_search).pack(side="left", padx=(8, 0))
        self._btn(sr, "add node", self._mem_add).pack(side="left", padx=(8, 0))

        cols = tk.Frame(f, bg=BG)
        cols.pack(fill="both", expand=True, pady=(10, 0))
        left = tk.Frame(cols, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        self.mem_list = tk.Listbox(left, bg=SIDEBAR, fg=TEXT, selectbackground=BUBBLE,
                                   selectforeground=TEXT, relief="flat",
                                   highlightthickness=1, highlightbackground=BORDER,
                                   font=FONT_SM, activestyle="none")
        self.mem_list.pack(fill="both", expand=True, side="top")
        self.mem_list.bind("<<ListboxSelect>>", self._mem_selected)
        delrow = tk.Frame(left, bg=BG)
        delrow.pack(fill="x", pady=(6, 0))
        self._btn(delrow, "delete selected", self._mem_delete).pack(side="left")
        self._btn(delrow, "clear all", self._mem_clear).pack(side="right")

        right = tk.Frame(cols, bg=BG, width=260)
        right.pack(side="left", fill="both", padx=(14, 0))
        right.pack_propagate(False)
        tk.Label(right, text="DETAIL", bg=BG, fg=FAINT,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.mem_detail = tk.Text(right, bg=SIDEBAR, fg=TEXT, font=FONT_SM,
                                  relief="flat", wrap="word", padx=10, pady=10,
                                  highlightthickness=1, highlightbackground=BORDER)
        self.mem_detail.pack(fill="both", expand=True)
        self._mem_refresh()
        return f

    def _mem_refresh(self):
        self.mem_stats.config(
            text=f"{self.app.mem_stats.get('nodes', 0)} nodes · "
                 f"{self.app.mem_stats.get('edges', 0)} edges")
        self.mem_list.delete(0, "end")
        for n in self.app.memory_items:
            self.mem_list.insert("end",
                                 f"{n['label']}  ({n.get('type','fact')})  ×{n.get('connections',0)}")

    def _mem_selected(self, _=None):
        sel = self.mem_list.curselection()
        if not sel:
            return
        n = self.app.memory_items[sel[0]]
        self.mem_detail.delete("1.0", "end")
        self.mem_detail.insert("1.0", f"{n.get('label','')}\n\n{n.get('content','')}")

    def _mem_toggle(self):
        self.app.send({"type": "set_memory", "on": bool(self.mem_auto.get())})

    def _mem_search(self):
        q = self.mem_query.get().strip()
        if q:
            self.app.send({"type": "memory_search", "query": q})

    def _mem_add(self):
        win = tk.Toplevel(self, bg=BG)
        win.title("Add memory node")
        win.transient(self)
        lab = self._entry(win, "label", 32)
        lab.pack(padx=16, anchor="w", pady=(16, 0))
        typ = self._entry(win, "type", 32)
        typ.insert(0, "fact")
        typ.pack(padx=16, anchor="w")
        content = tk.Text(win, bg=INPUT_BG, fg=TEXT, font=FONT_SM, height=4,
                          relief="flat", wrap="word")
        content.pack(padx=16, pady=10, fill="x")
        def save():
            self.app.send({"type": "memory_add", "label": lab.get().strip(),
                           "type": typ.get().strip() or "fact",
                           "content": content.get("1.0", "end").strip()})
            win.destroy()
        self._btn(win, "save", save, bg=ACCENT, fg="#1b1a18").pack(pady=(0, 14))

    def _mem_delete(self):
        sel = self.mem_list.curselection()
        if sel:
            self.app.send({"type": "memory_delete", "id": self.app.memory_items[sel[0]]["id"]})

    def _mem_clear(self):
        if messagebox.askyesno("Clear memory", "Delete every memory node and edge?"):
            self.app.send({"type": "memory_clear"})

    def _restart(self):
        self.app.restart_engine()
        self.destroy()


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Monkey")
        self.root.configure(bg=BG)
        self.root.geometry("1180x780")
        self.root.minsize(880, 560)
        self.q = queue.Queue()
        self.proc = None
        self.streaming = False
        self.pending_approval = None
        self.stream_widget = None
        self.stream_text = ""
        self.stream_tool_rows = {}
        self.thinking_widget = None
        self.providers_items, self.providers_active = [], ""
        self.mcp_items = []
        self.memory_items, self.mem_stats = [], {}
        self.memory_enabled = True
        self.project_dir = os.environ.get("MINION_GUI_CWD") or ROOT
        self.session_rows = []
        self.approval_dialog = None

        self._set_icon()
        self._styles()
        self._build()
        self.spawn_engine()
        # LEGION auto-assimilation (ROADMAP 4.2): MINION_LEGION_URL turns the
        # GUI into a collective member; mail from the collective renders here
        try:
            import legion_connector
            legion_connector.maybe_start(self)
        except Exception:
            pass
        # demo/testing hook: MINION_GUI_DEMO="text" auto-sends once after load
        demo = os.environ.get("MINION_GUI_DEMO")
        if demo:
            self.root.after(2500, lambda: self._submit(demo))
        if os.environ.get("MINION_GUI_DEBUG"):
            self.root.after(2000, self._debug_dump)
        self.root.after(40, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.mainloop()

    # ---------------------------------------------------------------- setup
    def _debug_dump(self):
        for name in ("cwd_pill", "prov_pill"):
            pill = getattr(self, name, None)
            if not pill:
                print(f"debug {name}: MISSING", file=sys.stderr)
                continue
            cvs = pill.cvs
            print(f"debug {name}: items={cvs.find_withtag('all')} "
                  f"types={[cvs.type(i) for i in cvs.find_withtag('all')]} "
                  f"size=({cvs.winfo_width()},{cvs.winfo_height()}) "
                  f"lbl_req=({pill.lbl.winfo_reqwidth()},{pill.lbl.winfo_reqheight()}) "
                  f"lbl_mapped={pill.lbl.winfo_ismapped()} "
                  f"lbl_text={pill.lbl.cget('text')!r}", file=sys.stderr)

    def _set_icon(self):
        try:
            self.icon64 = tk.PhotoImage(file=ICON)
            self.icon32 = self.icon64.subsample(2)
            self.icon48 = self.icon64.subsample(1)
            self.root.iconphoto(True, self.icon64)
        except Exception:
            self.icon64 = None

    def _styles(self):
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        dark = dict(background=HOVER, troughcolor=BG, bordercolor=BG,
                    lightcolor=HOVER, darkcolor=HOVER, arrowcolor=FAINT,
                    gripcount=0)
        s.configure("Vertical.TScrollbar", **dark)
        s.configure("Horizontal.TScrollbar", **dark)
        s.configure("TScrollbar", **dark)

    def spawn_engine(self):
        # MINION_ENGINE overrides the engine with a full command prefix
        # (shlex-split), e.g. a containerized engine:
        #   docker run --rm -i -v C:\proj:/work -v monkey_data:/data monkey
        override = os.environ.get("MINION_ENGINE", "").strip()
        if override:
            try:
                import shlex
                args = shlex.split(override)
            except ValueError:
                args = override.split()
        else:
            if not os.path.exists(ENGINE):
                self.root.after(300, lambda: Toast(self.root,
                    f"engine not found:\n{ENGINE}\nrun: cargo build --release (in minion-rs/)",
                    HIGH))
                return
            args = [ENGINE]
        env = dict(os.environ, MINION_CWD=self.project_dir)
        args += ["--cwd", self.project_dir]
        if os.environ.get("MINION_GUI_YOLO") == "1":
            args.append("--yolo")
        err_dest = None
        try:
            err_path = os.path.join(os.environ.get("MINION_HOME", ""), "engine_stderr.log")
            err_dest = open(err_path, "a", encoding="utf-8") if err_path.strip() else None
        except Exception:
            err_dest = None
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=err_dest or subprocess.DEVNULL, encoding="utf-8", bufsize=1,
            creationflags=CREATE_NO_WINDOW, env=env)
        threading.Thread(target=self._reader, daemon=True).start()

    def restart_engine(self):
        self._kill_engine()
        self.q = queue.Queue()
        self.spawn_engine()

    def _kill_engine(self):
        if self.proc:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None

    def _reader(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            self.q.put(ev)
        self.q.put({"type": "engine_exit"})

    def send(self, obj):
        if self.proc and self.proc.stdin and not self.proc.stdin.closed:
            try:
                self.proc.stdin.write(json.dumps(obj) + "\n")
                self.proc.stdin.flush()
            except Exception:
                Toast(self.root, "engine pipe closed", HIGH)

    def _close(self):
        self._kill_engine()
        self.root.destroy()

    # ------------------------------------------------------------------ UI
    def _build(self):
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)
        self.sidebar = tk.Frame(body, bg=SIDEBAR, width=264)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self.main = tk.Frame(body, bg=BG)
        self.main.pack(side="left", fill="both", expand=True)
        self._build_sidebar()
        self._build_main()
        self.root.after(300, self._recenter_chat)

    def _build_sidebar(self):
        sb = self.sidebar
        head = tk.Frame(sb, bg=SIDEBAR, padx=16, pady=10)
        head.pack(fill="x")
        if self.icon32:
            tk.Label(head, image=self.icon32, bg=SIDEBAR).pack(side="left")
        words = tk.Frame(head, bg=SIDEBAR)
        words.pack(side="left", padx=(10, 0))
        tk.Label(words, text="monkey", bg=SIDEBAR, fg=TEXT,
                 font=("Segoe UI", 14, "bold")).pack(anchor="w")
        tk.Label(words, text="rust engine · claude-style", bg=SIDEBAR, fg=FAINT,
                 font=("Segoe UI", 8)).pack(anchor="w")

        new = tk.Frame(sb, bg=SIDEBAR, padx=14, pady=4)
        new.pack(fill="x")
        pill = tk.Canvas(new, bg=SIDEBAR, height=46, highlightthickness=0,
                         bd=0, cursor="hand2")
        pill.pack(fill="x")
        pill.bind("<Button-1>", lambda e: self.new_chat())

        def draw_new(e):
            c = pill
            c.delete("all")
            rounded(c, 1, 1, e.width - 2, 45, 12, fill=BUBBLE, outline=BUBBLE)
            c.create_text(e.width // 2, 23, text="＋  New chat", fill=TEXT,
                          font=FONT)
        pill.bind("<Configure>", draw_new)

        cap = tk.Frame(sb, bg=SIDEBAR, padx=16, pady=6)
        cap.pack(fill="x")
        tk.Label(cap, text="CHATS", bg=SIDEBAR, fg=FAINT,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w")

        self.sess_canvas = tk.Canvas(sb, bg=SIDEBAR, bd=0, highlightthickness=0)
        sess_scroll = SlimScrollbar(sb, self.sess_canvas.yview, SIDEBAR)
        sess_scroll.pack(side="right", fill="y")
        self.sess_canvas.pack(side="left", fill="both", expand=True)
        self.sess_canvas.configure(yscrollcommand=sess_scroll.set)
        self.sess_inner = tk.Frame(self.sess_canvas, bg=SIDEBAR)
        self.sess_win = self.sess_canvas.create_window((0, 0), window=self.sess_inner,
                                                       anchor="nw")
        self.sess_inner.bind("<Configure>", lambda e: self.sess_canvas.configure(
            scrollregion=self.sess_canvas.bbox("all")))
        self.sess_canvas.bind("<Configure>", lambda e: self.sess_canvas.itemconfigure(
            self.sess_win, width=e.width))
        self.sess_canvas.bind_all("<MouseWheel>", self._wheel)

        foot = tk.Frame(sb, bg=SIDEBAR, padx=14, pady=14)
        foot.pack(fill="x", side="bottom")
        self.prov_chip = tk.Frame(foot, bg=SIDEBAR)
        self.prov_chip.pack(fill="x")
        pc, self.prov_pill = self._pill(self.prov_chip, "no provider", r=11,
                                        fill=BUBBLE, fg=TEXT, page=SIDEBAR,
                                        font=FONT_SM, padx=12, pady=8,
                                        wrap=210, cursor="hand2")
        pc.pack(fill="x")
        pc.bind("<Button-1>", lambda e: SettingsDialog(self, "providers"))
        gearrow = tk.Frame(foot, bg=SIDEBAR)
        gearrow.pack(fill="x", pady=(8, 0))
        gear = tk.Label(gearrow, text="⚙  settings", bg=SIDEBAR, fg=DIM,
                        font=FONT_SM, cursor="hand2")
        gear.pack(side="left")
        gear.bind("<Button-1>", lambda e: SettingsDialog(self))
        mem = tk.Label(gearrow, text="🧠 auto-memory", bg=SIDEBAR, fg=ACCENT,
                       font=FONT_SM, cursor="hand2")
        mem.pack(side="right")
        self.mem_label = mem
        mem.bind("<Button-1>", self._toggle_memory_label)

    def _toggle_memory_label(self, _=None):
        self.send({"type": "set_memory", "on": not self.memory_enabled})

    def _wheel(self, e):
        w = self.root.winfo_containing(e.x_root, e.y_root)
        while w is not None:
            if w is self.chat_canvas:
                self.chat_canvas.yview_scroll(-1 * (e.delta // 120), "units")
                return
            if w is self.sess_canvas:
                self.sess_canvas.yview_scroll(-1 * (e.delta // 120), "units")
                return
            w = getattr(w, "master", None)

    def _build_main(self):
        mn = self.main
        header = tk.Frame(mn, bg=BG, padx=20, pady=12)
        header.pack(fill="x")
        self.title_lbl = tk.Label(header, text="New chat", bg=BG, fg=TEXT,
                                  font=("Segoe UI", 11, "bold"))
        self.title_lbl.pack(side="left")
        self.cwd_chip = tk.Frame(header, bg=BG)
        self.cwd_chip.pack(side="left", padx=(14, 0))
        cw, self.cwd_pill = self._pill(self.cwd_chip,
                                       f"📁 {os.path.basename(self.project_dir)}",
                                       r=9, fill=BUBBLE, fg=DIM, font=FONT_SM,
                                       padx=10, pady=5, cursor="hand2")
        cw.pack()
        cw.bind("<Button-1>", self._pick_dir)
        self.yolo_lbl = tk.Label(header, text="YOLO off", bg=BG, fg=FAINT,
                                 font=FONT_SM, cursor="hand2")
        self.yolo_lbl.pack(side="right")
        self.yolo_lbl.bind("<Button-1>", self._toggle_yolo)
        self.yolo_on = False
        self.status_lbl = tk.Label(header, text="", bg=BG, fg=DIM, font=FONT_SM)
        self.status_lbl.pack(side="right", padx=(0, 18))

        # bottom-first: the input owns the bottom strip, the chat canvas the middle
        self._build_input()

        self.chat_canvas = tk.Canvas(mn, bg=BG, bd=0, highlightthickness=0)
        chat_scroll = SlimScrollbar(mn, self.chat_canvas.yview, BG)
        chat_scroll.pack(side="right", fill="y")
        self.chat_canvas.pack(side="left", fill="both", expand=True)
        self.chat_canvas.configure(yscrollcommand=chat_scroll.set)
        self.chat_inner = tk.Frame(self.chat_canvas, bg=BG)
        self.chat_win = self.chat_canvas.create_window(0, 0, window=self.chat_inner,
                                                       anchor="n")
        self.chat_inner.bind("<Configure>", lambda e: self.chat_canvas.configure(
            scrollregion=self.chat_canvas.bbox("all")))
        self.chat_canvas.bind("<Configure>", self._chat_resize)
        self.chat_col_w = 780

        self._build_empty_state()

    def _chat_resize(self, e):
        self._recenter_chat()

    def _recenter_chat(self):
        w = self.chat_canvas.winfo_width()
        if w <= 50:
            return
        # responsive column: cap at 780, shrink with the window
        self.chat_col_w = min(780, max(w - 24, 320))
        x = max((w - self.chat_col_w) // 2, 0)
        self.chat_canvas.coords(self.chat_win, x, 12)
        self.chat_canvas.itemconfigure(self.chat_win, width=self.chat_col_w)

    def _build_empty_state(self):
        self.empty = tk.Frame(self.chat_inner, bg=BG, padx=20, pady=60)
        self.empty.pack(fill="x", pady=(90, 0))
        if self.icon64:
            tk.Label(self.empty, image=self.icon64, bg=BG).pack(pady=(0, 14))
        tk.Label(self.empty, text="How can I help you today?", bg=BG, fg=TEXT,
                 font=FONT_TITLE).pack()
        tk.Label(self.empty, text="Monkey reads, writes, edits and runs — with approvals.",
                 bg=BG, fg=DIM, font=FONT_SM).pack(pady=(6, 18))
        chips = tk.Frame(self.empty, bg=BG)
        chips.pack()
        for label, prompt in (
            ("Explore this project", "Explore this project and tell me what it does."),
            ("Explain the layout", "Explain the directory layout and the main entry point."),
            ("Find what's broken", "Look for bugs or broken imports in this project."),
        ):
            holder = tk.Frame(chips, bg=BG)
            holder.pack(side="left", padx=6)
            cvs, _ = self._pill(holder, label, r=11, fill=BUBBLE, font=FONT_SM,
                                padx=14, pady=8, cursor="hand2")
            cvs.pack()
            cvs.bind("<Button-1>", lambda e, p=prompt: self._submit(p))

    def _build_input(self):
        wrap = tk.Frame(self.main, bg=BG, padx=20, pady=10)
        wrap.pack(fill="x", side="bottom")
        pill = tk.Canvas(wrap, bg=BG, height=104, highlightthickness=0, bd=0)
        pill.pack(fill="x")
        self.pill = pill
        self.pill.bind("<Configure>", self._draw_pill)
        self.input = tk.Text(pill, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                             relief="flat", wrap="word", font=FONT, width=1, height=3,
                             padx=18, pady=14, highlightthickness=0, bd=0)
        self.input.insert("1.0", "How can I help you today?")
        self.input.tag_add("ph", "1.0", "end")
        self.input.tag_config("ph", foreground=FAINT)
        self.input_win = pill.create_window(10, 6, window=self.input, anchor="nw",
                                            width=960, height=92)
        self.input.bind("<KeyRelease>", self._input_changed)
        self.input.bind("<Return>", self._on_enter)
        self.send_btn = tk.Canvas(pill, width=40, height=40, bg=INPUT_BG,
                                  highlightthickness=0, bd=0)
        self.send_win = pill.create_window(1010, 30, window=self.send_btn, anchor="c")
        self.send_btn.bind("<Button-1>", lambda e: self._stop_or_send())
        self._draw_send_button()
        hint = tk.Label(wrap, text="Enter to send · Shift+Enter for a new line · "
                                   "Monkey can make mistakes — check important info.",
                        bg=BG, fg=FAINT, font=("Segoe UI", 8))
        hint.pack(anchor="center", pady=(4, 0))

    def _draw_pill(self, e):
        c = self.pill
        c.delete("pillbg")
        rounded(c, 2, 2, e.width - 2, e.height - 2, 18, fill=INPUT_BG,
                outline=BORDER, tags=("pillbg",))
        c.coords(self.input_win, 14, 8)
        c.itemconfigure(self.input_win, width=e.width - 74, height=e.height - 16)
        c.coords(self.send_win, e.width - 36, e.height // 2)

    def _draw_send_button(self):
        c = self.send_btn
        c.delete("all")
        color = HIGH if self.streaming else ACCENT
        c.create_oval(4, 4, 36, 36, fill=color, outline="")
        c.create_text(20, 20, text="■" if self.streaming else "↑",
                      fill="#1b1a18", font=("Segoe UI", 13, "bold"))

    def _input_changed(self, _=None):
        txt = self.input.get("1.0", "end").rstrip("\n")
        if txt and self.input.tag_ranges("ph"):
            self.input.delete("1.0", "end")
        elif not txt and not self.input.tag_ranges("ph"):
            self.input.insert("1.0", "How can I help you today?")
            self.input.tag_add("ph", "1.0", "end")
        elif not txt:
            pass

    def _on_enter(self, e):
        if e.state & 0x1:  # shift held
            return None
        self._submit()
        return "break"

    def _stop_or_send(self):
        if self.streaming:
            self.send({"type": "interrupt"})
        else:
            self._submit()

    def _submit(self, override=None):
        if self.streaming:
            return
        if override is not None:
            txt = override.strip()
        else:
            if self.input.tag_ranges("ph"):
                return
            txt = self.input.get("1.0", "end").strip()
        if not txt:
            return
        self._clear_empty_state()
        self._render_user(txt)
        self._begin_assistant()
        self.input.delete("1.0", "end")
        self.streaming = True
        self._draw_send_button()
        self.status_lbl.config(text="working…")
        self.send({"type": "user_msg", "text": txt})

    # ---------------------------------------------------------- chat rows
    def legion_mail(self, sender, text, answer):
        """A collective exchange, rendered as two tinted pills (ROADMAP 4.2)."""
        try:
            row = tk.Frame(self.chat_inner, bg=BG)
            row.pack(fill="x", pady=(10, 2))
            holder = tk.Frame(row, bg=BG)
            holder.pack(anchor="w")
            wrap = max(min(560, self.chat_col_w - 140), 280)
            q = f"⬡ {sender} ▸ {text}"
            cvs, _ = self._pill(holder, q, r=14, fill="#12261c", fg=TEXT, wrap=wrap)
            cvs.pack()
            a = f"⬡ Monkey ▸ {answer}"
            cvs2, _ = self._pill(holder, a, r=14, fill="#0d1f2d", fg=TEXT, wrap=wrap)
            cvs2.pack(pady=(4, 0))
            self._clear_empty_state()
            self._autoscroll()
        except Exception:
            pass

    def _clear_empty_state(self):
        if self.empty.winfo_exists():
            self.empty.destroy()

    def _at_bottom(self):
        try:
            return self.chat_canvas.yview()[1] > 0.985
        except Exception:
            return True

    def _autoscroll(self):
        self.chat_canvas.update_idletasks()
        self.chat_canvas.configure(scrollregion=self.chat_canvas.bbox("all"))
        self.chat_canvas.yview_moveto(1.0)

    def _pill(self, parent, text, r=12, fill=BUBBLE, fg=TEXT, page=None,
              font=FONT, padx=14, pady=9, wrap=None, justify="left",
              cursor=None):
        """A true rounded pill: canvas shape + label inset by the radius.
        The label must be a CHILD of the canvas or the window item won't show."""
        page = page or BG
        cvs = tk.Canvas(parent, bg=page, highlightthickness=0, bd=0,
                        cursor=cursor)
        lbl = tk.Label(cvs, text=text, bg=fill, fg=fg, font=font,
                       justify=justify, padx=padx, pady=pady,
                       wraplength=wrap if wrap else 0, cursor=cursor)
        pill = Pill(cvs, lbl, r, fill)
        pill.redraw()
        return cvs, pill

    def _render_user(self, text):
        row = tk.Frame(self.chat_inner, bg=BG)
        row.pack(fill="x", pady=(10, 2))
        holder = tk.Frame(row, bg=BG)
        holder.pack(anchor="e")
        wrap = max(min(560, self.chat_col_w - 140), 280)
        cvs, _ = self._pill(holder, text, r=14, fill=BUBBLE, wrap=wrap)
        cvs.pack()
        self._autoscroll()

    def _begin_assistant(self):
        row = tk.Frame(self.chat_inner, bg=BG)
        row.pack(fill="x", pady=(8, 2))
        av = tk.Label(row, text="✳", bg=BG, fg=ACCENT, font=("Segoe UI", 14))
        av.pack(side="left", anchor="n", padx=(2, 10))
        col = tk.Frame(row, bg=BG)
        col.pack(side="left", fill="both", expand=True)
        t = tk.Text(col, bg=BG, fg=TEXT, font=FONT, relief="flat", wrap="word",
                    highlightthickness=0, bd=0, padx=0, pady=0, cursor="arrow",
                    takefocus=0)
        t.insert("end", "✻")
        t.tag_config("dim", foreground=FAINT, font=("Segoe UI", 9, "italic"))
        t.tag_add("dim", "1.0", "end")
        t.pack(fill="x")
        self.stream_widget = t
        self.stream_text = ""
        self.stream_row = row
        self.stream_col = col
        self.stream_tool_rows = {}
        self._tag_config(t)
        self._autoscroll()

    def _tag_config(self, t):
        t.tag_config("bold", font=("Segoe UI", 10, "bold"))
        t.tag_config("italic", font=("Segoe UI", 10, "italic"))
        t.tag_config("code", font=MONO, background=CODE_BG, foreground="#e8c39e")
        t.tag_config("pre", font=MONO, background=CODE_BG, foreground=TEXT,
                     lmargin1=14, lmargin2=14, rmargin=14, spacing1=6, spacing3=6)
        t.tag_config("h1", font=("Segoe UI", 14, "bold"), spacing1=10)
        t.tag_config("h2", font=("Segoe UI", 12, "bold"), spacing1=8)
        t.tag_config("h3", font=("Segoe UI", 11, "bold"))
        t.tag_config("li", lmargin1=18, lmargin2=6, spacing1=1)
        t.tag_config("quote", foreground=DIM, font=("Segoe UI", 10, "italic"),
                     lmargin1=14)
        t.tag_config("dim", foreground=FAINT, font=("Segoe UI", 9, "italic"))

    def _ensure_assistant_body(self):
        """Swap the shimmer line for the real streaming text widget."""
        if self.stream_widget and self.stream_widget.winfo_exists():
            first = self.stream_widget.get("1.0", "end").strip()
            if first == "✻":
                self.stream_widget.delete("1.0", "end")

    def _on_assistant_delta(self, txt):
        if not self.stream_widget:
            return
        self._ensure_assistant_body()
        self.at_bottom = self._at_bottom()
        self.stream_text += txt
        w = self.stream_widget
        w.insert("end", txt)
        fit_height(w)
        if self.at_bottom:
            self._autoscroll()

    def _finalize_assistant(self, interrupted=False):
        if not self.stream_widget:
            return
        w = self.stream_widget
        self._ensure_assistant_body()
        w.delete("1.0", "end")
        self._tag_config(w)
        if self.stream_text.strip():
            render_md(w, self.stream_text)
            fit_height(w)
        elif interrupted:
            w.insert("end", "(interrupted — not kept in context)", "dim")
            fit_height(w)
        self.stream_widget = None
        self.stream_text = ""
        self._autoscroll()

    def _on_tool_call(self, ev):
        if not getattr(self, "stream_col", None):
            return
        args = ev.get("args", {})
        brief = args.get("path") or args.get("command") or args.get("label") \
            or json.dumps(args, ensure_ascii=False)[:60]
        rowf = tk.Frame(self.stream_col, bg=BG)
        rowf.pack(fill="x", pady=(6, 0))
        lbl = tk.Label(rowf, text=f"⚙ {ev.get('name')} · {brief}  ⋯",
                       bg=BG, fg=DIM, font=MONO, cursor="hand2", anchor="w")
        lbl.pack(fill="x")
        out = tk.Text(rowf, bg=CODE_BG, fg=TEXT, font=MONO, relief="flat",
                      wrap="word", height=1, padx=10, pady=8,
                      highlightthickness=1, highlightbackground=BORDER)
        self.stream_tool_rows[ev.get("id")] = (lbl, out)
        opened = {"open": False}

        def toggle(_=None):
            opened["open"] = not opened["open"]
            if opened["open"]:
                fit_height(out, cap=12)
                out.pack(fill="x", pady=(3, 0))
            else:
                out.pack_forget()
            self._autoscroll()
        lbl.bind("<Button-1>", toggle)
        self._autoscroll()

    def _on_tool_result(self, ev):
        row = self.stream_tool_rows.pop(ev.get("id"), None)
        if not row:
            return
        lbl, out = row
        ok = ev.get("ok")
        mark = "✓" if ok else "✗"
        color = OK if ok else HIGH
        txt = lbl.cget("text").rsplit("  ⋯", 1)[0]
        lbl.config(text=f"{txt}  {mark}", fg=color)
        output = str(ev.get("output") or ev.get("error") or "")
        if output:
            out.insert("1.0", output)
            out.tag_add("all", "1.0", "end")
        self._autoscroll()

    def _on_thinking_delta(self, txt):
        if not self.stream_col:
            return
        if self.thinking_widget is None or not self.thinking_widget.winfo_exists():
            self.thinking_widget = tk.Text(self.stream_col, bg=BG, fg=FAINT,
                                           font=("Segoe UI", 9, "italic"),
                                           relief="flat", wrap="word",
                                           highlightthickness=0, bd=0, height=1)
            self.thinking_widget.pack(fill="x", pady=(2, 0))
        self.thinking_widget.insert("end", txt)
        fit_height(self.thinking_widget, cap=8)
        self._autoscroll()

    # ------------------------------------------------------------ sessions
    def _render_sessions(self, items):
        for w in self.session_rows:
            if w.winfo_exists():
                w.destroy()
        self.session_rows = []
        for s in items:
            row = tk.Frame(self.sess_inner, bg=SIDEBAR, padx=10, pady=2)
            row.pack(fill="x")
            title = s.get("title") or "(untitled)"
            lbl = tk.Label(row, text=title, bg=SIDEBAR, fg=DIM, font=FONT_SM,
                           anchor="w", cursor="hand2", wraplength=210,
                           justify="left")
            lbl.pack(fill="x", pady=2)
            lbl.bind("<Enter>", lambda e, w2=lbl: w2.config(fg=TEXT))
            lbl.bind("<Leave>", lambda e, w2=lbl: w2.config(fg=DIM))
            lbl.bind("<Button-1>", lambda e, sid=s["id"]: self._load_session(sid))
            self.session_rows.append(row)

    def _load_session(self, sid):
        if self.streaming:
            return
        self.send({"type": "load_session", "target": sid})

    def new_chat(self):
        if self.streaming:
            return
        self.send({"type": "new_session"})

    def _render_history(self, messages):
        for w in self.chat_inner.winfo_children():
            w.destroy()
        self._build_empty_state()
        for m in messages:
            role = m.get("role")
            if role == "system":
                continue
            content = m.get("content")
            if isinstance(content, list):
                content = " ".join(
                    p.get("text", "") if isinstance(p, dict) else str(p)
                    for p in content)
            content = content or ""
            tcs = m.get("tool_calls") or []
            if role == "user" and content:
                self._render_user(content)
            elif role == "assistant" and content:
                self._render_user_done_as_assistant(content)
            for tc in tcs:
                fn = tc.get("function", {})
                self._render_user_done_as_assistant(
                    f"[used tool: {fn.get('name')} {fn.get('arguments','')[:80]}]")
        if any(m.get("role") in ("user", "assistant") for m in messages):
            self._clear_empty_state()
        self._autoscroll()

    def _render_user_done_as_assistant(self, text):
        row = tk.Frame(self.chat_inner, bg=BG)
        row.pack(fill="x", pady=(8, 2))
        tk.Label(row, text="✳", bg=BG, fg=ACCENT,
                 font=("Segoe UI", 14)).pack(side="left", anchor="n", padx=(2, 10))
        t = tk.Text(row, bg=BG, fg=TEXT, font=FONT, relief="flat", wrap="word",
                    highlightthickness=0, bd=0, takefocus=0, cursor="arrow")
        t.pack(side="left", fill="both", expand=True)
        self._tag_config(t)
        render_md(t, text)
        fit_height(t)

    # ------------------------------------------------------------- events
    def _poll(self):
        while True:
            try:
                ev = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._dispatch(ev)
            except Exception:
                # one bad event must never freeze the whole UI loop
                traceback.print_exc()
        self.root.after(40, self._poll)

    def _dispatch(self, ev):
        t = ev.get("type")
        try:
            home = os.environ.get("MINION_HOME") or ""
            if home:
                with open(os.path.join(home, "gui_events.log"), "a",
                          encoding="utf-8") as f:
                    keep = {k: v for k, v in ev.items()
                            if k in ("type", "error", "message", "tool",
                                     "risk", "session_id", "title", "name")}
                    f.write(json.dumps(keep, ensure_ascii=False) + "\n")
        except Exception:
            pass
        if t == "hello":
            self._render_sessions(ev.get("sessions") or [])
            prov = ev.get("providers") or {}
            self.providers_items = prov.get("items") or []
            self.providers_active = prov.get("active", "")
            self._update_provider_chip()
            mem = ev.get("memory") or {}
            self.memory_enabled = bool(mem.get("enabled", True))
            self.mem_stats = mem.get("stats") or {}
            self.memory_items = mem.get("recent") or []
            self._update_memory_label()
            msgs = ev.get("messages") or []
            if len(msgs) > 1:
                self._render_history(msgs)
            p = prov.get("items")
            if not p:
                self.root.after(400, lambda: Toast(self.root,
                    "No providers yet — open ⚙ settings to attach one.", WARN))
        elif t == "assistant_delta":
            self._on_assistant_delta(ev.get("text", ""))
        elif t == "thinking_delta":
            self._on_thinking_delta(ev.get("text", ""))
        elif t == "tool_call":
            self._on_tool_call(ev)
        elif t == "tool_result":
            self._on_tool_result(ev)
        elif t == "approval_request":
            self.approval_dialog = ApprovalDialog(
                self.root, ev,
                lambda decision, aid=ev.get("id"):
                self.send({"type": "approve", "id": aid, "decision": decision}))
        elif t == "turn_done":
            interrupted = bool(ev.get("interrupted"))
            self._finalize_assistant(interrupted)
            self.streaming = False
            self._draw_send_button()
            self.status_lbl.config(text="")
            self.thinking_widget = None
            if ev.get("title"):
                self.title_lbl.config(text=ev["title"])
            self.send({"type": "list_sessions"})
        elif t == "sessions_list":
            self._render_sessions(ev.get("items") or [])
        elif t == "session_loaded":
            self.streaming = False
            self._draw_send_button()
            s = ev.get("session") or {}
            self.title_lbl.config(text=s.get("title") or "Session")
            self._render_history(ev.get("messages") or [])
        elif t == "providers_list":
            self.providers_items = ev.get("items") or []
            self.providers_active = ev.get("active", "")
            self._update_provider_chip()
            for w in self.root.winfo_children():
                if isinstance(w, SettingsDialog):
                    w._prov_refresh()
        elif t == "state":
            if "yolo" in ev:
                self.yolo_on = bool(ev["yolo"])
                self.yolo_lbl.config(
                    text="YOLO on" if self.yolo_on else "YOLO off",
                    fg=WARN if self.yolo_on else FAINT)
            if "memory_enabled" in ev:
                self.memory_enabled = bool(ev["memory_enabled"])
                self._update_memory_label()
            if "provider" in ev:
                self._update_provider_chip()
        elif t == "provider_test":
            ok = ev.get("ok")
            for w in self.root.winfo_children():
                if isinstance(w, SettingsDialog):
                    w.p_status.config(
                        text=ev.get("message", ""), fg=OK if ok else HIGH)
        elif t == "models_list":
            models = ev.get("models") or []
            for w in self.root.winfo_children():
                if isinstance(w, SettingsDialog):
                    w.p_model.delete(0, "end")
                    if models:
                        w.p_model.insert(0, models[0])
                    w.p_model_hint = models
                    Toast(self.root, f"{len(models)} models fetched", OK)
        elif t == "mcp_list" or t == "mcp_status":
            servers = ev.get("servers")
            if servers is None:
                self.send({"type": "list_mcp"})
                return
            self.mcp_items = servers
            for w in self.root.winfo_children():
                if isinstance(w, SettingsDialog):
                    w._mcp_refresh()
        elif t == "memory_list":
            self.memory_items = ev.get("nodes") or []
            self.mem_stats = ev.get("stats") or {}
            self.memory_enabled = bool(ev.get("enabled", True))
            self._update_memory_label()
            for w in self.root.winfo_children():
                if isinstance(w, SettingsDialog):
                    w._mem_refresh()
        elif t == "memory_search":
            nodes = ev.get("nodes") or []
            self.memory_items = [
                {"id": n["id"], "label": n["label"], "type": n.get("type", "fact"),
                 "content": n.get("content", ""), "connections": int(n.get("score", 0) * 10)}
                for n in nodes]
            for w in self.root.winfo_children():
                if isinstance(w, SettingsDialog):
                    w._mem_refresh()
            if not nodes:
                Toast(self.root, "no matching memories", DIM)
        elif t == "memory_note":
            added = ev.get("added") or []
            if added:
                Toast(self.root, f"🧠 memory: +{len(added)} · {', '.join(added[:3])}", ACCENT)
            self.send({"type": "memory_list"})
        elif t == "error":
            Toast(self.root, ev.get("message", "engine error"), HIGH)
        elif t == "engine_exit":
            Toast(self.root, "engine exited — check the build path", HIGH)
            self.streaming = False
            self._draw_send_button()

    def _update_provider_chip(self):
        name = self.providers_active or "no provider"
        model = ""
        for p in self.providers_items:
            if p.get("name") == name:
                model = p.get("model") or ""
                break
        text = f"{name}\n{model}" if model else name
        try:
            self.prov_pill.set(text)
        except Exception:
            pass

    def _update_memory_label(self):
        self.mem_label.config(fg=ACCENT if self.memory_enabled else FAINT,
                              text="🧠 auto-memory" if self.memory_enabled
                                   else "🧠 memory off")

    def _toggle_yolo(self, _=None):
        self.send({"type": "set_yolo", "on": not self.yolo_on})

    def _pick_dir(self, _=None):
        d = filedialog.askdirectory(initialdir=self.project_dir,
                                    title="Choose the project folder minion works in")
        if d:
            self.project_dir = d
            self.cwd_pill.set(f"📁 {os.path.basename(d)}")
            self.send({"type": "set_cwd", "path": d})


if __name__ == "__main__":
    App()

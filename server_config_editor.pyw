"""Server config editor for Word Duel (admin tool). Double-click to start (no console window).

Edits the files used by duel_server.py (server_config.json or any other):
  * host / port, match length, countdown, case sensitivity, leaderboard file
  * the SEQUENCE of levels the server serves, e.g. 1, 1, 1, 2 (three 1-point rounds, then one
    2-point round, repeated)
  * the SETS: pairs of words for every level. Each round the server picks one pair and gives
    one word to each player.
English and Persian can be mixed (files are UTF-8). Optional:  pythonw server_config_editor.pyw [file]
For a correct Persian preview install once:  pip install arabic-reshaper python-bidi
"""
import json
import os
import re
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox

try:
    import arabic_reshaper
    try:
        from bidi import get_display
    except ImportError:
        from bidi.algorithm import get_display
except ImportError:
    arabic_reshaper = get_display = None

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "duel_server.py")
DEFAULT_PATH = os.path.join(HERE, "server_config.json")
DEFAULTS = {"host": "0.0.0.0", "port": 8765, "duration_seconds": 300, "countdown_seconds": 3,
            "case_sensitive": False, "sequence": [1, 1, 1, 2], "leaderboard_file": "matches.json"}
KNOWN = list(DEFAULTS) + ["sets"]

BG, TITLE_BG, PANEL, ENTRY = "#1e1e1e", "#323233", "#252526", "#3c3c3c"
FG, MUTED, ACCENT, SEL, BAD, OK = "#d4d4d4", "#9d9d9d", "#007acc", "#094771", "#f48771", "#89d185"
LEVEL_COLORS = ["#89d185", "#e5c07b", "#c586c0", "#4ec9b0", "#f48771", "#9cdcfe"]
UI = ("Segoe UI", 11)

# keyboard variants of Persian letters -> the Persian ones (Arabic yeh draws two dots at a word's end)
_PERSIAN_LETTERS = str.maketrans({"\u064A": "\u06CC", "\u0649": "\u06CC", "\u0643": "\u06A9"})
_YEH_FIX = str.maketrans({"\uFBFC": "\uFEEF", "\uFBFD": "\uFEF0", "\uFBFE": "\uFEF3", "\uFBFF": "\uFEF4"})


def has_rtl(text):
    return any("\u0590" <= c <= "\u08FF" or "\uFB1D" <= c <= "\uFDFF" or "\uFE70" <= c <= "\uFEFF" for c in text)


def display(text):
    """Logical text -> drawable text (joined letters, visual right-to-left order)."""
    if not (arabic_reshaper and has_rtl(text)):
        return text
    return get_display(arabic_reshaper.reshape(text).translate(_YEH_FIX)).replace("\u200c", "")


def fix_letters(text):
    return text.strip().translate(_PERSIAN_LETTERS)


def parse_sequence(text):
    """'1, 1, 1, 2' -> [1, 1, 1, 2]; None if it isn't a list of positive whole numbers."""
    parts = [p for p in re.split(r"[,\s;\u060c]+", text.strip()) if p]
    try:
        seq = [int(p) for p in parts]
    except ValueError:
        return None
    return seq if seq and all(n >= 1 for n in seq) else None


class Btn(tk.Label):
    def __init__(self, parent, text, command, bg=ENTRY):
        super().__init__(parent, text=text, bg=bg, fg="#ffffff", padx=14, pady=5, cursor="hand2", font=UI)
        self.base, self.command = bg, command
        self.bind("<Button-1>", lambda e: command())
        self.bind("<Enter>", lambda e: self.config(bg="#505050" if bg == ENTRY else "#1a8ad4"))
        self.bind("<Leave>", lambda e: self.config(bg=self.base))


class Editor(tk.Tk):
    def __init__(self, path=None):
        super().__init__()
        self.geometry("1250x800")
        self.minsize(950, 620)
        self.configure(bg=BG)
        fams = set(tkfont.families())
        self.list_font = ("Tahoma" if "Tahoma" in fams else "Segoe UI", 14)
        self.path, self.extra, self.dirty, self.loading, self.proc = None, {}, False, False, None
        self.sets = {}                              # level (int) -> [[wordA, wordB], ...]
        self.edit_idx, self.widgets, self.overlay = {}, {}, None

        self.host, self.port = tk.StringVar(), tk.StringVar()
        self.duration, self.countdown = tk.StringVar(), tk.StringVar()
        self.lbfile, self.seq, self.newlevel = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.case = tk.BooleanVar()
        for v in (self.host, self.port, self.duration, self.countdown, self.lbfile, self.seq, self.case):
            v.trace_add("write", lambda *a: self.mark_dirty())
        self.seq.trace_add("write", lambda *a: self.update_seq_preview())

        self.build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind("<Control-s>", lambda e: self.save())
        if path:
            self.load_file(path)
        elif os.path.exists(DEFAULT_PATH):
            self.load_file(DEFAULT_PATH)
        else:
            self.apply_config(dict(DEFAULTS, sets={}), None)
        self.after(1000, self.watch_server)

    # ---------- UI ----------
    def build_ui(self):
        top = tk.Frame(self, bg=TITLE_BG)
        top.pack(fill="x")
        self.file_lbl = tk.Label(top, bg=TITLE_BG, fg="#ffffff", padx=16, pady=10, font=("Segoe UI", 14, "bold"))
        self.file_lbl.pack(side="left")
        self.server_btn = Btn(top, "\u25B6  Start server", self.toggle_server, ACCENT)
        for text, cmd in (("Save As\u2026", self.save_as), ("Save", self.save), ("Open\u2026", self.open_file),
                          ("New", self.new_file)):
            Btn(top, text, cmd).pack(side="right", padx=4, pady=8)
        self.server_btn.pack(side="right", padx=(4, 12), pady=8)

        status = tk.Frame(self, bg=ACCENT)
        status.pack(side="bottom", fill="x")
        self.status = tk.Label(status, bg=ACCENT, fg="#ffffff", anchor="w", padx=12, pady=3, font=("Segoe UI", 10))
        self.status.pack(fill="x")

        box = tk.Frame(self, bg=PANEL)
        box.pack(fill="x", padx=14, pady=(14, 6))

        def label(text, r, c):
            tk.Label(box, text=text, bg=PANEL, fg=MUTED, font=UI).grid(row=r, column=c, sticky="e", padx=(16, 6), pady=8)

        def entry(var, r, c, width=16, span=1):
            tk.Entry(box, textvariable=var, width=width, font=UI, bg=ENTRY, fg=FG, insertbackground=FG,
                     relief="flat").grid(row=r, column=c, columnspan=span, sticky="w", pady=8, ipady=3)

        def spin(var, lo, hi, r, c):
            tk.Spinbox(box, from_=lo, to=hi, textvariable=var, width=8, font=UI, bg=ENTRY, fg=FG,
                       insertbackground=FG, buttonbackground=ENTRY, relief="flat",
                       highlightthickness=0).grid(row=r, column=c, sticky="w", pady=8)

        label("Host", 0, 0); entry(self.host, 0, 1)
        label("Port", 0, 2); spin(self.port, 1, 65535, 0, 3)
        label("Match length (s)", 0, 4); spin(self.duration, 5, 86400, 0, 5)
        label("Countdown (s)", 0, 6); spin(self.countdown, 0, 60, 0, 7)
        tk.Checkbutton(box, text="Case sensitive (English)", variable=self.case, bg=PANEL, fg=FG,
                       selectcolor=ENTRY, activebackground=PANEL, activeforeground=FG, font=UI,
                       highlightthickness=0).grid(row=1, column=0, columnspan=2, sticky="w", padx=(12, 0), pady=(0, 8))
        label("Leaderboard file", 1, 2); entry(self.lbfile, 1, 3, 18, 2)
        Btn(box, "Clear matches\u2026", self.clear_matches).grid(row=1, column=6, columnspan=2, sticky="w",
                                                                  padx=(16, 0), pady=(0, 8))
        label("Sequence of levels", 2, 0); entry(self.seq, 2, 1, 22, 3)
        self.seq_info = tk.Label(box, bg=PANEL, fg=MUTED, font=UI, anchor="w")
        self.seq_info.grid(row=2, column=4, columnspan=4, sticky="w", padx=(16, 0))
        label("Add a level", 3, 0); entry(self.newlevel, 3, 1, 8)
        Btn(box, "Add level", self.add_level).grid(row=3, column=2, sticky="w", padx=(10, 0), pady=(0, 8))
        tk.Label(box, text="(level = points per round; every level used in the sequence needs word pairs)",
                 bg=PANEL, fg=MUTED, font=UI).grid(row=3, column=3, columnspan=5, sticky="w", padx=(12, 0), pady=(0, 8))

        self.cols = tk.Frame(self, bg=BG)
        self.cols.pack(fill="both", expand=True, padx=14, pady=(6, 14))

    def rebuild_columns(self):
        for w in self.cols.winfo_children():
            w.destroy()
        self.widgets = {}
        levels = sorted(self.sets)
        for i, lv in enumerate(levels):
            self.cols.columnconfigure(i, weight=1, uniform="c")
            self.make_column(lv, i)
        self.cols.rowconfigure(0, weight=1)
        self.refresh_all()

    def make_column(self, lv, col):
        color = LEVEL_COLORS[(lv - 1) % len(LEVEL_COLORS)]
        f = tk.Frame(self.cols, bg=PANEL)
        f.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 8, 0))
        w = self.widgets[lv] = {}
        w["title"] = tk.Label(f, bg=PANEL, fg=color, anchor="w", padx=12, pady=8, font=("Segoe UI", 13, "bold"))
        w["title"].pack(fill="x")
        body = tk.Frame(f, bg=PANEL)
        body.pack(fill="both", expand=True, padx=12)
        sb = tk.Scrollbar(body)
        sb.pack(side="right", fill="y")
        lb = tk.Listbox(body, bg=BG, fg=FG, selectbackground=SEL, selectforeground="#ffffff", font=self.list_font,
                        bd=0, highlightthickness=0, activestyle="none", selectmode="extended",
                        exportselection=False, yscrollcommand=sb.set)
        lb.pack(side="left", fill="both", expand=True)
        sb.config(command=lb.yview)
        lb.bind("<Double-Button-1>", lambda e, l=lv: self.start_edit(l))
        lb.bind("<Delete>", lambda e, l=lv: self.remove(l))
        w["list"] = lb

        row = tk.Frame(f, bg=PANEL)
        row.pack(fill="x", padx=12, pady=(10, 2))
        for side in ("a", "b"):
            e = tk.Entry(row, font=self.list_font, bg=ENTRY, fg=FG, insertbackground=FG, relief="flat", width=10)
            e.pack(side="left", fill="x", expand=True, padx=(0 if side == "a" else 6, 0), ipady=4)
            e.bind("<KeyRelease>", lambda ev, l=lv: self.update_preview(l))
            e.bind("<Escape>", lambda ev, l=lv: self.cancel_edit(l))
            w[side] = e
        w["a"].bind("<Return>", lambda ev, x=w: x["b"].focus_set())
        w["b"].bind("<Return>", lambda ev, l=lv: self.add_pair(l))
        w["preview"] = tk.Label(f, bg=PANEL, fg=MUTED, anchor="w", padx=12, font=self.list_font, height=1)
        w["preview"].pack(fill="x")
        btns = tk.Frame(f, bg=PANEL)
        btns.pack(fill="x", padx=12, pady=(4, 12))
        w["add"] = Btn(btns, "Add pair", lambda l=lv: self.add_pair(l), ACCENT)
        w["add"].pack(side="left")
        Btn(btns, "Remove selected", lambda l=lv: self.remove(l)).pack(side="left", padx=6)
        Btn(btns, "Bulk add\u2026", lambda l=lv: self.bulk_add(l)).pack(side="left")
        w["edit_hint"] = None
        self.edit_idx.setdefault(lv, None)

    # ---------- display ----------
    def refresh_all(self):
        for lv in self.widgets:
            self.refresh_list(lv)
            self.update_preview(lv)
        self.update_seq_preview()

    def refresh_list(self, lv):
        lb = self.widgets[lv]["list"]
        lb.delete(0, "end")
        for a, b in self.sets[lv]:
            lb.insert("end", f"{display(a)}   |   {display(b)}")
        n = len(self.sets[lv])
        self.widgets[lv]["title"].config(text=f"{lv}-point pairs   ({n})")

    def update_preview(self, lv):
        w = self.widgets[lv]
        parts = [display(e.get()) if has_rtl(e.get()) else e.get() for e in (w["a"], w["b"])]
        w["preview"].config(text=("   |   ".join(parts)) if any(has_rtl(e.get()) for e in (w["a"], w["b"])) else "")

    def update_seq_preview(self):
        seq = parse_sequence(self.seq.get())
        if seq is None:
            self.seq_info.config(text="\u26A0 use whole numbers separated by commas, e.g. 1, 1, 1, 2", fg=BAD)
            return
        counts = {}
        for n in seq:
            counts[n] = counts.get(n, 0) + 1
        parts = ", ".join(f"{c} \u00D7 {lv}-point" for lv, c in sorted(counts.items()))
        total = sum(seq)
        missing = [str(lv) for lv in sorted(counts) if not self.sets.get(lv)]
        text = f"one cycle = {len(seq)} rounds ({parts}) = {total} points"
        if missing:
            self.seq_info.config(text=f"\u26A0 no word pairs yet for level {', '.join(missing)}   |   " + text, fg=BAD)
        else:
            self.seq_info.config(text=text, fg=MUTED)

    def set_status(self, msg):
        self.status.config(text=msg)

    def mark_dirty(self):
        if not self.loading:
            self.dirty = True
            self.refresh_title()

    def refresh_title(self):
        name = os.path.basename(self.path) if self.path else "untitled"
        self.file_lbl.config(text=f"Server Config Editor  \u2014  {name}{' \u25CF' if self.dirty else ''}")
        self.title(f"{name}{'*' if self.dirty else ''} - Word Duel Server Config Editor")

    # ---------- pair actions ----------
    def add_pair(self, lv):
        w = self.widgets[lv]
        a, b = fix_letters(w["a"].get()), fix_letters(w["b"].get())
        if not a or not b:
            self.set_status("A pair needs two words: one for each player.")
            return
        lst, idx = self.sets[lv], self.edit_idx[lv]
        same = [p for i, p in enumerate(lst) if i != idx and {p[0], p[1]} == {a, b}]
        if same:
            self.set_status(f"That pair is already in the {lv}-point list.")
            return
        if idx is not None:
            lst[idx] = [a, b]
            self.edit_idx[lv] = None
            w["add"].config(text="Add pair")
        else:
            lst.append([a, b])
        for e in (w["a"], w["b"]):
            e.delete(0, "end")
        w["a"].focus_set()
        self.refresh_list(lv)
        self.update_preview(lv)
        w["list"].see("end")
        self.mark_dirty()
        self.update_seq_preview()
        self.set_status(f"Saved the pair  {a}  |  {b}" + ("   (both players would get the same word)" if a == b else ""))

    def remove(self, lv):
        sel = list(self.widgets[lv]["list"].curselection())
        for i in reversed(sel):
            del self.sets[lv][i]
        if sel:
            self.cancel_edit(lv)
            self.refresh_list(lv)
            self.mark_dirty()
            self.update_seq_preview()
            self.set_status(f"Removed {len(sel)} pair(s).")

    def start_edit(self, lv):
        sel = self.widgets[lv]["list"].curselection()
        if not sel:
            return
        w, pair = self.widgets[lv], self.sets[lv][sel[0]]
        self.edit_idx[lv] = sel[0]
        for e, word in zip((w["a"], w["b"]), pair):
            e.delete(0, "end")
            e.insert(0, word)
        w["a"].focus_set()
        w["add"].config(text="Update pair")
        self.update_preview(lv)
        self.set_status("Editing a pair: change the words, then press Enter in the second box (Esc cancels).")

    def cancel_edit(self, lv):
        if self.edit_idx.get(lv) is not None:
            w = self.widgets[lv]
            self.edit_idx[lv] = None
            for e in (w["a"], w["b"]):
                e.delete(0, "end")
            w["add"].config(text="Add pair")
            self.update_preview(lv)

    def add_level(self):
        try:
            lv = int(self.newlevel.get())
            if lv < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Server Config Editor", "A level is a whole number of points (1 or more).")
            return
        if lv in self.sets:
            self.set_status(f"Level {lv} already exists.")
            return
        self.sets[lv] = []
        self.newlevel.set("")
        self.mark_dirty()
        self.rebuild_columns()
        self.set_status(f"Added level {lv}. Add its word pairs, then use it in the sequence.")

    def bulk_add(self, lv):
        """Paste many pairs at once: one pair per line, the two words separated by , | or a tab."""
        if self.overlay:
            return
        ov = tk.Frame(self, bg=BG, highlightthickness=2, highlightbackground=ACCENT)
        ov.place(relx=0.5, rely=0.5, relwidth=0.7, relheight=0.7, anchor="center")
        tk.Label(ov, text=f"Bulk add to the {lv}-point list", bg=TITLE_BG, fg="#ffffff", anchor="w", padx=14,
                 pady=8, font=("Segoe UI", 14, "bold")).pack(fill="x")
        tk.Label(ov, text="One pair per line, the two words separated by a comma, | or a tab.  "
                          "Example:   cat, dog", bg=BG, fg=MUTED, anchor="w", padx=14, pady=6, font=UI).pack(fill="x")
        txt = tk.Text(ov, bg=PANEL, fg=FG, insertbackground=FG, font=self.list_font, bd=0, highlightthickness=0,
                      padx=10, pady=8, undo=True)
        txt.pack(fill="both", expand=True, padx=14)
        row = tk.Frame(ov, bg=BG)
        row.pack(fill="x", padx=14, pady=12)

        def run():
            added, bad, dup = 0, [], 0
            for n, line in enumerate(txt.get("1.0", "end").splitlines(), 1):
                if not line.strip():
                    continue
                parts = [fix_letters(p) for p in re.split(r"[,|\t\u060c;]", line) if p.strip()]
                if len(parts) != 2:
                    bad.append(n)
                elif any({p[0], p[1]} == set(parts) for p in self.sets[lv]):
                    dup += 1
                else:
                    self.sets[lv].append(parts)
                    added += 1
            self.close_overlay()
            self.refresh_list(lv)
            self.update_seq_preview()
            if added:
                self.mark_dirty()
            msg = f"Bulk add: {added} pair(s) added"
            msg += f", {dup} duplicate(s) skipped" if dup else ""
            msg += f", line(s) {', '.join(map(str, bad[:8]))} skipped (need exactly two words)" if bad else ""
            self.set_status(msg)

        Btn(row, "Add these pairs", run, ACCENT).pack(side="left")
        Btn(row, "Cancel", self.close_overlay).pack(side="left", padx=8)
        txt.bind("<Escape>", lambda e: self.close_overlay())
        txt.focus_set()
        self.overlay = ov

    def close_overlay(self):
        if self.overlay:
            self.overlay.destroy()
            self.overlay = None

    # ---------- files ----------
    def apply_config(self, cfg, path):
        self.loading = True
        self.path = path
        self.extra = {k: v for k, v in cfg.items() if k not in KNOWN}
        g = lambda k: cfg.get(k, DEFAULTS[k])
        self.host.set(str(g("host")))
        self.port.set(str(g("port")))
        self.duration.set(str(g("duration_seconds")))
        self.countdown.set(str(g("countdown_seconds")))
        self.case.set(bool(g("case_sensitive")))
        self.lbfile.set(str(g("leaderboard_file")))
        seq = g("sequence")
        self.seq.set(", ".join(str(n) for n in seq) if isinstance(seq, list) else "1, 1, 1, 2")
        self.sets, self.edit_idx, converted, ignored = {}, {}, 0, 0
        for lv, pairs in (cfg.get("sets") or {}).items():
            try:
                level = int(lv)
            except (TypeError, ValueError):
                ignored += 1
                continue
            good = []
            for p in pairs if isinstance(pairs, list) else []:
                if isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(x, str) and x.strip() for x in p):
                    pair = [fix_letters(p[0]), fix_letters(p[1])]
                    converted += pair != [p[0].strip(), p[1].strip()]
                    if not any({q[0], q[1]} == set(pair) for q in good):
                        good.append(pair)
                else:
                    ignored += 1
            self.sets[level] = good
        for lv in (parse_sequence(self.seq.get()) or []):
            self.sets.setdefault(lv, [])
        self.rebuild_columns()
        self.loading = False
        self.dirty = bool(converted)
        self.fixed, self.ignored = converted, ignored
        self.refresh_title()

    def load_file(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                raise ValueError("the file must contain a JSON object")
        except (OSError, ValueError) as e:
            messagebox.showerror("Server Config Editor", f"Could not open {os.path.basename(path)}:\n{e}")
            return False
        self.apply_config(cfg, path)
        extra = ""
        if self.fixed:
            extra += f"  \u2014  {self.fixed} pair(s) used Arabic \u064A/\u0643 and were converted to Persian \u06CC/\u06A9 (Save to keep)"
        if self.ignored:
            extra += f"  \u2014  {self.ignored} invalid entr{'y' if self.ignored == 1 else 'ies'} ignored"
        self.set_status(f"Opened {path}{extra}")
        return True

    def confirm_discard(self):
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel("Server Config Editor", "Save changes to this config first?")
        if ans is None:
            return False
        return self.save() if ans else True

    def new_file(self):
        if self.confirm_discard():
            self.apply_config(dict(DEFAULTS, sets={1: [], 2: []}), None)
            self.sets = {1: [], 2: []}
            self.rebuild_columns()
            self.set_status("New config. Add word pairs for each level, then Save As.")

    def open_file(self):
        if not self.confirm_discard():
            return
        p = filedialog.askopenfilename(initialdir=HERE, filetypes=[("JSON config", "*.json")])
        if p:
            self.load_file(p)

    def collect(self):
        def whole(var, name, lo, hi):
            try:
                n = int(var.get())
                if not lo <= n <= hi:
                    raise ValueError
                return n
            except ValueError:
                messagebox.showerror("Server Config Editor", f"{name} must be a whole number between {lo} and {hi}.")
                return None
        port = whole(self.port, "Port", 1, 65535)
        if port is None:
            return None
        duration = whole(self.duration, "Match length", 5, 86400)
        if duration is None:
            return None
        countdown = whole(self.countdown, "Countdown", 0, 60)
        if countdown is None:
            return None
        seq = parse_sequence(self.seq.get())
        if seq is None:
            messagebox.showerror("Server Config Editor", "The sequence must be whole numbers separated by commas, e.g. 1, 1, 1, 2.")
            return None
        missing = sorted({lv for lv in seq if not self.sets.get(lv)})
        if missing:
            messagebox.showerror("Server Config Editor", "The sequence uses level(s) "
                                 + ", ".join(map(str, missing)) + " but there are no word pairs for them.\n"
                                 "Add pairs (or change the sequence).")
            return None
        thin = [f"{lv}-point ({len(self.sets[lv])} pair{'s' if len(self.sets[lv]) != 1 else ''})"
                for lv in sorted(set(seq)) if len(self.sets[lv]) < 5]
        if thin and not messagebox.askyesno("Server Config Editor", "These levels have very few word pairs, so the same "
                                            "words will repeat often:\n" + "\n".join(thin) + "\n\nSave anyway?"):
            return None
        cfg = {"host": self.host.get().strip() or DEFAULTS["host"], "port": port, "duration_seconds": duration,
               "countdown_seconds": countdown, "case_sensitive": self.case.get(), "sequence": seq,
               "leaderboard_file": self.lbfile.get().strip() or DEFAULTS["leaderboard_file"],
               "sets": {str(lv): [list(p) for p in self.sets[lv]] for lv in sorted(self.sets) if self.sets[lv]}}
        cfg.update(self.extra)
        return cfg

    def save(self):
        return self.write(self.path) if self.path else self.save_as()

    def save_as(self):
        p = filedialog.asksaveasfilename(initialdir=HERE, defaultextension=".json",
                                         initialfile=os.path.basename(self.path or "server_config.json"),
                                         filetypes=[("JSON config", "*.json")])
        return self.write(p) if p else False

    def write(self, path):
        cfg = self.collect()
        if cfg is None:
            return False
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as e:
            messagebox.showerror("Server Config Editor", f"Could not save:\n{e}")
            return False
        self.path, self.dirty = path, False
        self.refresh_title()
        pairs = sum(len(v) for v in cfg["sets"].values())
        self.set_status(f"Saved {path}  ({pairs} word pairs). Restart the server to use it.")
        return True

    def clear_matches(self):
        path = os.path.join(HERE, self.lbfile.get().strip() or DEFAULTS["leaderboard_file"])
        try:
            with open(path, encoding="utf-8") as f:
                n = len(json.load(f))
        except (OSError, ValueError, TypeError):
            n = 0
        if not n:
            messagebox.showinfo("Server Config Editor", f"There are no saved matches in {os.path.basename(path)}.")
            return
        if not messagebox.askyesno("Server Config Editor", f"Delete all {n} saved match(es) from "
                                   f"{os.path.basename(path)}?\nThis cannot be undone."):
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("[]")
        except OSError as e:
            messagebox.showerror("Server Config Editor", f"Could not clear the file:\n{e}")
            return
        self.set_status(f"Leaderboard cleared ({n} match(es) removed).")

    # ---------- run the server with this config ----------
    def server_running(self):
        return self.proc is not None and self.proc.poll() is None

    def toggle_server(self):
        if self.server_running():
            self.proc.terminate()
            self.proc = None
            self.set_status("Server stopped.")
        else:
            if not os.path.exists(SERVER):
                messagebox.showerror("Server Config Editor", f"duel_server.py not found next to the editor:\n{SERVER}")
                return
            if not self.save():
                return
            py = sys.executable
            if os.name == "nt" and py.lower().endswith("pythonw.exe"):
                py = py[:-len("pythonw.exe")] + "python.exe"       # a console window shows the server log
            kw = {"cwd": HERE}
            if os.name == "nt":
                kw["creationflags"] = subprocess.CREATE_NEW_CONSOLE
            try:
                self.proc = subprocess.Popen([py, SERVER, self.path], **kw)
            except OSError as e:
                messagebox.showerror("Server Config Editor", f"Could not start the server:\n{e}")
                return
            self.set_status(f"Server started on port {self.port.get()} with this config.")
        self.update_server_button()

    def update_server_button(self):
        running = self.server_running()
        self.server_btn.config(text="\u25A0  Stop server" if running else "\u25B6  Start server",
                               bg="#a1260d" if running else ACCENT)
        self.server_btn.base = "#a1260d" if running else ACCENT

    def watch_server(self):
        if self.proc is not None and not self.server_running():
            self.proc = None
            self.set_status("The server has stopped (see its window for the reason).")
        self.update_server_button()
        self.after(1000, self.watch_server)

    def on_close(self):
        if not self.confirm_discard():
            return
        if self.server_running() and messagebox.askyesno("Server Config Editor", "The server started from this editor is "
                                                          "still running. Stop it?"):
            self.proc.terminate()
        self.destroy()


if __name__ == "__main__":
    Editor(os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else None).mainloop()

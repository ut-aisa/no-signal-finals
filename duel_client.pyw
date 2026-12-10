"""Word Duel - client (dark VS Code style). Double-click to start (no console window).

Needs the Word Duel server running (duel_server.py). Settings live in client_config.json:
  host, port       where the server is
  name             default team name (you are asked for it at start-up anyway)
  fullscreen       start full screen (F11 toggles, Esc leaves it)
  font, font_size  code font and size;  persian_font  font for Persian words
  rtl              "reshape" (join + right-to-left Persian ourselves; needs
                   pip install arabic-reshaper python-bidi) or "native"
  junk_code        filler code between the words
  cryptic, cryptic_style ("glitch" | "symbols"), cryptic_glyphs   hidden-word effect
  logo, logo_height   PNG shown next to the buttons (default logo.png, optional)

How a round works: the server shows YOU one word and your opponent another. Type yours
exactly right and press Enter; Enter does nothing until it is 100% correct. The first
player to submit scores the round's points (1 or 2, set by the server) and BOTH players
move on to the next word.
"""
import json
import os
import queue
import random
import re
import socket
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import unicodedata

try:  # optional: right-to-left (Persian) display
    import arabic_reshaper
    try:
        from bidi import get_display
    except ImportError:
        from bidi.algorithm import get_display
except ImportError:
    arabic_reshaper = get_display = None

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, sys.argv[1] if len(sys.argv) > 1 else "client_config.json")
PAD, LOOK, MAX_LEN = 40, 5, 40   # blank lines below the code / prepared prints / max typed length
SHAPE = True

# palette (VS Code Dark+)
BG, TITLE_BG, TAB_BG, STATUS_BG, CARD = "#1e1e1e", "#323233", "#252526", "#007acc", "#252526"
FG, LINE_NUM, LINE_NUM_ON, CUR_LINE = "#d4d4d4", "#858585", "#c6c6c6", "#282828"
COMMENT, FUNC, PAREN, STRING = "#6a9955", "#dcdcaa", "#ffd700", "#ce9178"
KEYWORD, MODULE, OK, BAD = "#c586c0", "#4ec9b0", "#89d185", "#f48771"
VAR, NUM, KW_BLUE = "#9cdcfe", "#b5cea8", "#569cd6"
WORD_FG, WORD_BG, CRYPTIC_COLOR = "#ffffff", "#0e5a96", "#a78bfa"
GLITCH_COLORS = {"cg1": "#22d3ee", "cg2": "#f472b6", "cg3": "#ffffff"}
GLITCH_NOISE, GLITCH_DELAYS = "\u2593\u2592\u2591\u2588", (35, 45, 60, 60, 80, 100, 130, 180, 260, 420)
CRYPTIC_SCALE = 0.7
SYMBOLS = ("\u1511\u14f5\u14b7\u14ed\u1451\u14b2\u1515\u160f\u1614\u158b\u158c\u158d\u14d3\u14d7\u14a3"
           "\u14a5\u142d\u142b\u148d\u148e\u1431\u1433\u1432\u142f\u14aa\u14ab\u14c7\u14c8\u152d\u152e")
LETTERS = "abcdefghijklmnopqrstuvwxyz"
_MARKS = ("\u0300\u0301\u0302\u0303\u0306\u0307\u0308\u030a\u030b\u030c\u030f\u0311\u0312\u0313\u0314"
          "\u033d\u033e\u033f\u0342\u0346\u0350\u0351\u0352\u0357\u0316\u0317\u0318\u0319\u031c\u031d"
          "\u031e\u031f\u0320\u0323\u0324\u0325\u0326\u0329\u032a\u032b\u032c\u032d\u032e\u032f\u0330"
          "\u0331\u0332\u0333\u0334\u0335\u0336\u0337\u0338")

# ---------- filler ("junk") code ----------
JUNK = [
    ["import os", "import sys"], ["from pathlib import Path"],
    ["def load_config(path):", "    with open(path) as f:", "        return json.load(f)"],
    ["for i in range(10):", "    total += i * 2"],
    ["if not data:", '    raise ValueError("empty input")'],
    ["class Player:", "    def __init__(self, name):", "        self.name = name"],
    ["squares = [n ** 2 for n in range(5)]"],
    ["try:", "    result = compute(x)", "except Exception as e:", "    logger.error(e)"],
    ["while queue:", "    node = queue.pop(0)", "    visited.add(node)"],
    ["ranked = sorted(items, key=lambda v: v[1])"], ["# TODO: refactor this later"],
    ["lives = max(0, lives - 1)"], ['config = {"id": 7, "tags": ["a", "b"]}'],
    ['assert len(items) > 0, "no items"'],
    ["@staticmethod", "def helper(a, b):", "    return a + b"],
    ["offset = (width // 2) - len(label)"], ["with lock:", "    cache[key] = value"],
    ["if x > 0 and y < 10:", "    x, y = y, x"], ["names = [u.name for u in users if u.active]"],
    ["def fib(n):", "    return n if n < 2 else fib(n - 1) + fib(n - 2)"],
]
_PURPLE = {"import", "from", "return", "if", "else", "elif", "for", "while", "try", "except",
           "raise", "with", "as", "assert", "in", "not", "and", "or", "is", "pass"}
_BLUE = {"def", "class", "lambda", "None", "True", "False"}
_TOKEN = re.compile(r'(#.*$)|("(?:[^"\\]|\\.)*")|(\b\d+(?:\.\d+)?\b)|([A-Za-z_]\w*)|(\s+|.)')


def code_segments(line):
    """Tiny Python syntax highlighter -> [(text, tag)]."""
    segs, prev = [], ""
    for m in _TOKEN.finditer(line):
        txt = m.group(0)
        if m.group(1):
            tag = "comment"
        elif m.group(2):
            tag = "str"
        elif m.group(3):
            tag = "num"
        elif m.group(4):
            if txt in _PURPLE:
                tag = "kw"
            elif txt in _BLUE:
                tag = "kwb"
            elif prev == "class":
                tag = "module"
            elif prev == "def" or line[m.end():].lstrip().startswith("("):
                tag = "func"
            else:
                tag = "var"
            prev = txt
        else:
            tag = "plain"
        segs.append((txt, tag))
    return segs


# ---------- Persian text ----------
_VARIANTS = str.maketrans({"\u064A": "\u06CC", "\u0649": "\u06CC", "\u0643": "\u06A9",
                           "\u06C0": "\u0647", "\u0623": "\u0627", "\u0625": "\u0627"})
_DIGITS = str.maketrans("\u06F0\u06F1\u06F2\u06F3\u06F4\u06F5\u06F6\u06F7\u06F8\u06F9"
                        "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669", "0123456789" * 2)
_PERSIAN_LETTERS = str.maketrans({"\u064A": "\u06CC", "\u0649": "\u06CC", "\u0643": "\u06A9"})
# the reshaper emits Arabic Presentation Forms-A for yeh, which fonts like Tahoma lack and
# draw with Arabic dots; map them to Forms-B glyphs every font has.
_YEH_FIX = str.maketrans({"\uFBFC": "\uFEEF", "\uFBFD": "\uFEF0", "\uFBFE": "\uFEF3", "\uFBFF": "\uFEF4"})


def normalize(text, case_sensitive=False):
    """Must match the server: unify Persian/Arabic letter forms, drop diacritics, tatweel, half-spaces."""
    text = unicodedata.normalize("NFKC", text).translate(_VARIANTS).translate(_DIGITS)
    text = "".join(c for c in text
                   if unicodedata.category(c) != "Mn" and c not in "\u0640\u200c\u200d\u200e\u200f")
    text = " ".join(text.split())
    return text if case_sensitive else text.lower()


def has_rtl(text):
    return any("\u0590" <= c <= "\u08FF" or "\uFB1D" <= c <= "\uFDFF" or "\uFE70" <= c <= "\uFEFF" for c in text)


def is_rtl_text(text):
    for c in text:
        if c.isalpha():
            return has_rtl(c)
    return False


def display(text):
    """Logical text -> what Tk should draw (joined letters, visual right-to-left order)."""
    if has_rtl(text):
        text = text.translate(_PERSIAN_LETTERS)
    if not (SHAPE and arabic_reshaper and has_rtl(text)):
        return text
    return get_display(arabic_reshaper.reshape(text).translate(_YEH_FIX)).replace("\u200c", "")


# ---------- config ----------
DEFAULTS = {"host": "127.0.0.1", "port": 8765, "name": "", "fullscreen": True, "font": "Consolas",
            "font_size": 30, "persian_font": "Tahoma", "rtl": "reshape", "junk_code": True,
            "cryptic": True, "cryptic_style": "glitch", "cryptic_glyphs": "", "logo": "logo.png",
            "logo_height": 44}


def load_config():
    raw = {}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        pass
    cfg = {k: raw.get(k, v) for k, v in DEFAULTS.items()}
    cfg["port"], cfg["font_size"] = int(cfg["port"]), int(cfg["font_size"])
    cfg["logo_height"] = min(200, max(16, int(cfg["logo_height"])))
    cfg["cryptic_style"] = "symbols" if cfg["cryptic_style"] == "symbols" else "glitch"
    cfg["cryptic_glyphs"] = str(cfg["cryptic_glyphs"] or (SYMBOLS if cfg["cryptic_style"] == "symbols" else LETTERS))
    return cfg


# ---------- network (a thread reads lines, the UI polls a queue) ----------
class Net:
    def __init__(self):
        self.inbox, self.sock, self.lock, self.gen = queue.Queue(), None, threading.Lock(), 0

    def connect(self, host, port, name):
        self.close()
        self.gen += 1
        threading.Thread(target=self._run, args=(host, port, name, self.gen), daemon=True).start()

    def _run(self, host, port, name, gen):
        try:
            s = socket.create_connection((host, port), timeout=6)
            s.settimeout(None)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as e:
            if gen == self.gen:
                self.inbox.put({"t": "_error", "msg": str(e)})
            return
        with self.lock:
            self.sock = s
        self.send({"t": "hello", "name": name})
        buf = b""
        try:
            while True:
                data = s.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        try:
                            msg = json.loads(line.decode("utf-8"))
                        except ValueError:
                            continue
                        if gen == self.gen and isinstance(msg, dict):
                            self.inbox.put(msg)
        except OSError:
            pass
        if gen == self.gen:
            self.inbox.put({"t": "_closed"})

    def send(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self.lock:
            if self.sock:
                try:
                    self.sock.sendall(data)
                except OSError:
                    pass

    def close(self):
        with self.lock:
            s, self.sock = self.sock, None
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


class FlatButton(tk.Label):
    def __init__(self, parent, text, command, color="#ffffff"):
        super().__init__(parent, text=text, bg="#3c3c3c", fg=color, padx=9, pady=5, cursor="hand2",
                         font=("Segoe UI", 15))
        self.command, self.enabled, self.color = command, True, color
        self.bind("<Button-1>", lambda e: self.enabled and self.command())
        self.bind("<Enter>", lambda e: self.enabled and self.config(bg="#505050"))
        self.bind("<Leave>", lambda e: self.config(bg="#3c3c3c"))

    def set_enabled(self, on):
        self.enabled = on
        self.config(fg=self.color if on else "#777777", bg="#3c3c3c", cursor="hand2" if on else "arrow")


class App(tk.Tk):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.title("word_duel.py - Word Duel")
        self.geometry("1100x680")
        self.minsize(700, 460)
        self.configure(bg=BG)
        self.fullscreen = bool(cfg["fullscreen"])
        self.attributes("-fullscreen", self.fullscreen)
        self.code_font, self.code_bold, self.fa_font, self.fa_bold = self.pick_fonts()
        self.cr_font = tkfont.Font(family=self.code_font.actual("family"),
                                   size=max(8, round(cfg["font_size"] * CRYPTIC_SCALE)))

        # --- game state ---
        self.state = "name"      # name > connecting > lobby > countdown > playing > ended | offline
        self.name, self.slot = cfg["name"], None
        self.names, self.ready, self.scores = [None, None], [False, False], [0, 0]
        self.cur = self.blk = None            # current round {"n","word","level"} / its text lines
        self.typed, self.locked = "", False
        self.rules, self.duration, self.deadline = {"case_sensitive": False}, 0, None
        self.typed_by_round, self.queue, self.tail, self.cur_line = {}, [], 1, 3
        self.junk_bag, self.last_rtl, self.overlay, self.anim, self.cryp_id = [], False, None, None, None

        self.build_ui()
        self.net = Net()
        self.net_gen = 0
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(25, self.poll)
        self.after(200, self.tick)
        self.set_page([("# Welcome to Word Duel", "comment")])
        self.refresh_labels()
        self.refresh_buttons()
        self.ask_name(self.connect)

    # ---------- UI ----------
    def pick_fonts(self):
        fams = set(tkfont.families())
        for name in (self.cfg["font"], "Consolas", "Menlo", "DejaVu Sans Mono", "Courier New"):
            if name in fams:
                break
        else:
            name = tkfont.nametofont("TkFixedFont").actual("family")
        size = self.cfg["font_size"]
        fa = self.cfg["persian_font"] if self.cfg["persian_font"] in fams else name
        return (tkfont.Font(family=name, size=size), tkfont.Font(family=name, size=size, weight="bold"),
                tkfont.Font(family=fa, size=size), tkfont.Font(family=fa, size=size, weight="bold"))

    def build_ui(self):
        bar = tk.Frame(self, bg=TITLE_BG)
        bar.pack(fill="x")
        self.timer_lbl = tk.Label(bar, bg=TITLE_BG, fg="#ffffff", padx=18, pady=8, font=("Segoe UI", 26, "bold"))
        self.timer_lbl.pack(side="left")
        sc = tk.Frame(bar, bg=TITLE_BG)               # top right: "You 3 - 2 Opponent"
        sc.pack(side="right", padx=18)
        sfont = ("Segoe UI", 24, "bold")
        self.score_me = tk.Label(sc, bg=TITLE_BG, fg=OK, font=sfont)
        self.score_sep = tk.Label(sc, bg=TITLE_BG, fg="#ffffff", font=sfont, text="\u2013")
        self.score_opp = tk.Label(sc, bg=TITLE_BG, fg=BAD, font=sfont)
        for w in (self.score_me, self.score_sep, self.score_opp):
            w.pack(side="left", padx=6, pady=8)
        mid = tk.Frame(bar, bg=TITLE_BG)
        mid.pack(expand=True)
        self.logo_img = self.load_logo()
        if self.logo_img:
            tk.Label(mid, image=self.logo_img, bg=TITLE_BG).pack(side="left", padx=(0, 18))
        self.start_btn = FlatButton(mid, "\u25B6 Start", self.on_start)
        self.start_btn.pack(side="left", padx=3)
        self.new_btn = FlatButton(mid, "\u21BB New Run", self.on_new_run)
        self.new_btn.pack(side="left", padx=3)
        self.lb_btn = FlatButton(mid, "\u2605 Leaderboard", self.ask_leaderboard)
        self.lb_btn.pack(side="left", padx=3)

        tabs = tk.Frame(self, bg=TAB_BG)
        tabs.pack(fill="x")
        tk.Label(tabs, text="word_duel.py", bg=BG, fg="#ffffff", padx=16, pady=6, font=("Segoe UI", 12)).pack(side="left")

        status = tk.Frame(self, bg=STATUS_BG)
        status.pack(side="bottom", fill="x")
        self.status_l = tk.Label(status, bg=STATUS_BG, fg="#ffffff", padx=10, font=("Segoe UI", 13))
        self.status_l.pack(side="left")
        self.status_m = tk.Label(status, bg=STATUS_BG, fg="#ffffff", padx=10, font=("Segoe UI", 13))
        self.status_m.pack(side="left")
        tk.Label(status, text="UTF-8     Python", bg=STATUS_BG, fg="#ffffff", padx=10,
                 font=("Segoe UI", 13)).pack(side="right")

        self.editor_frame = editor = tk.Frame(self, bg=BG)
        editor.pack(fill="both", expand=True)
        common = dict(bg=BG, font=self.code_font, bd=0, highlightthickness=0, pady=8, wrap="none",
                      spacing1=2, spacing3=2, cursor="arrow")
        self.gutter = tk.Text(editor, width=5, fg=LINE_NUM, padx=10, takefocus=0, state="disabled", **common)
        self.gutter.pack(side="left", fill="y")
        self.gutter.tag_configure("on", foreground=LINE_NUM_ON)
        self.gutter.tag_configure("fahide", foreground=BG, font=self.fa_font)
        self.gutter.tag_configure("crhide", foreground=BG, font=self.code_font)
        for ev in ("<Button-1>", "<B1-Motion>", "<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.gutter.bind(ev, lambda e: "break")
        self.text = tk.Text(editor, fg=FG, padx=12, insertbackground="#aeafad", insertwidth=2,
                            insertofftime=500, insertontime=600,
                            yscrollcommand=lambda a, b: self.gutter.yview_moveto(a), **common)
        self.text.pack(side="left", fill="both", expand=True)
        self.apply_tags(self.text)
        self.text.bind("<Key>", self.on_key)
        for ev in ("<Button-1>", "<Double-Button-1>", "<Triple-Button-1>", "<B1-Motion>"):
            self.text.bind(ev, lambda e: (self.text.focus_set(), "break")[1])

    def apply_tags(self, t):
        for name, fg in (("comment", COMMENT), ("kw", KEYWORD), ("module", MODULE), ("func", FUNC),
                         ("paren", PAREN), ("str", STRING), ("ok", OK), ("bad", BAD), ("var", VAR),
                         ("num", NUM), ("kwb", KW_BLUE), ("plain", FG)):
            t.tag_configure(name, foreground=fg)
        t.tag_configure("curword", foreground=WORD_FG, font=self.code_bold)
        t.tag_configure("curbar", background=WORD_BG)
        t.tag_configure("curline", background=CUR_LINE)
        t.tag_configure("cryptic", foreground=CRYPTIC_COLOR, font=self.cr_font)
        for name, col in GLITCH_COLORS.items():
            t.tag_configure(name, foreground=col, font=self.cr_font)
        for pts, col in ((1, "#89d185"), (2, "#e5c07b"), (3, "#c586c0")):
            t.tag_configure(f"pt{pts}", foreground=col)
        t.tag_configure("flash", background="#5a1d1d")
        t.tag_configure("fa", font=self.fa_font)
        t.tag_configure("fabold", font=self.fa_bold)

    def load_logo(self):
        if not self.cfg["logo"]:
            return None
        path = os.path.join(HERE, self.cfg["logo"])
        if not os.path.isfile(path):
            return None
        h = self.cfg["logo_height"]
        try:
            from PIL import Image, ImageTk
            img = Image.open(path).convert("RGBA")
            return ImageTk.PhotoImage(img.resize((max(1, round(img.width * h / img.height)), h), Image.LANCZOS))
        except ImportError:
            pass
        except Exception:
            return None
        try:
            photo = tk.PhotoImage(file=path)
            if photo.height() > h:
                photo = photo.subsample(-(-photo.height() // h))
            elif photo.height() * 2 <= h:
                photo = photo.zoom(h // photo.height())
            return photo
        except tk.TclError:
            return None

    # ---------- text helpers ----------
    def append_line(self, widget, segments):
        for txt, tag in segments:
            tags = (tag,)
            if has_rtl(txt):
                tags += ("fabold" if tag == "curword" else "fa",)
            widget.insert("end-1c", txt, tags)
        widget.insert("end-1c", "\n")

    def put_segments(self, lineno, segments, current=False):
        t = self.text
        t.delete(f"{lineno}.0", f"{lineno}.end")
        for txt, tag in segments:
            tags = (tag,)
            if has_rtl(txt):
                tags += ("fabold" if tag == "curword" else "fa",)
            t.insert(f"{lineno}.end", txt, tags)
        if current:
            t.tag_add("curline", f"{lineno}.0", f"{lineno}.end+1c")

    @staticmethod
    def print_segments(typed, suffix=None):
        segs = [("print", "func"), ("(", "paren"), ('"', "str"), (display(typed), "str"), ('"', "str"), (")", "paren")]
        return segs + [suffix] if suffix else segs

    def set_page(self, lines):
        """Replace the whole editor with the header and some comment lines (status messages)."""
        t = self.text
        t.delete("1.0", "end")
        self.append_line(t, [("import", "kw"), (" time", "module")])
        self.append_line(t, [])
        for text, tag in lines:
            self.append_line(t, [(text, tag)])
        t.insert("end-1c", "\n" * PAD)
        t.config(insertwidth=0)
        self.queue, self.cur_line, self.cur, self.blk = [], 3, None, None
        self.update_gutter()
        t.yview_moveto(0)

    def update_gutter(self):
        n = int(self.text.index("end-1c").split(".")[0])
        g = self.gutter
        g.config(state="normal")
        g.delete("1.0", "end")
        lines = self.text.get("1.0", "end-1c").split("\n")
        pool = set(self.cfg["cryptic_glyphs"])
        glitch = self.cfg["cryptic_style"] == "glitch"
        for i in range(1, n + 1):
            g.insert("end-1c", f"{i:>3}" + ("\n" if i < n else ""))
            line = lines[i - 1]
            if has_rtl(line):
                g.insert(f"{i}.end", "\u0627", "fahide")
            elif self.cfg["cryptic"] and (any("\u0300" <= c <= "\u036f" for c in line) if glitch
                                          else any(c in pool for c in line)):
                g.insert(f"{i}.end", "a\u0301\u0323\u0336" if glitch else self.cfg["cryptic_glyphs"][0], "crhide")
        g.tag_add("on", f"{self.cur_line}.0", f"{self.cur_line}.3")
        g.config(state="disabled")
        g.yview_moveto(self.text.yview()[0])

    def scroll_to_current(self):
        if self.anim:
            self.after_cancel(self.anim)
        self.update_idletasks()

        def step():
            self.anim = None
            bb = self.text.bbox(f"{self.cur_line - 1}.0")
            target = self.text.winfo_height() * 0.3
            if (bb is not None and bb[1] <= target) or self.text.yview()[1] >= 1.0:
                return
            dist = 40 if bb is None else bb[1] - target
            self.text.yview_scroll(int(max(3, dist // 5)), "pixels")
            self.anim = self.after(12, step)
        step()

    # ---------- code blocks (filler + empty print) ----------
    def next_junk(self):
        lines = []
        for k in range(random.choice([1, 1, 2])):
            if not self.junk_bag:
                self.junk_bag = random.sample(JUNK, len(JUNK))
            if k:
                lines.append("")
            lines += self.junk_bag.pop()
        return lines

    def new_cell(self):
        cell = random.choice(self.cfg["cryptic_glyphs"])
        if self.cfg["cryptic_style"] == "glitch":
            for _ in range(random.choice((0, 1, 1, 1, 2))):
                cell += random.choice(_MARKS)
        return cell

    def generate_block(self):
        """Filler code + an empty print("") with a glitching placeholder where its word will appear."""
        t, L = self.text, self.tail
        junk = self.next_junk() if self.cfg["junk_code"] else []
        t.insert(f"{L}.end", "\n" * (len(junk) + 4))
        for i, line in enumerate(junk):
            self.put_segments(L + 2 + i, code_segments(line))
        c = L + len(junk) + 3
        self.put_segments(c + 1, self.print_segments(""))
        blk = {"c": c, "p": c + 1, "glyphs": [self.new_cell() for _ in range(random.randint(4, 10))]}
        if self.cfg["cryptic"]:
            self.put_segments(c, [("".join(blk["glyphs"]), "cryptic")])
        self.tail = c + 1
        return blk

    def fill_queue(self):
        while len(self.queue) < LOOK:
            self.queue.append(self.generate_block())

    def cryptic_tick(self):
        self.cryp_id = None
        if self.state != "playing" or not self.cfg["cryptic"]:
            return
        for blk in self.queue:
            g = blk["glyphs"]
            roll = random.random()
            if roll < 0.12:
                g[:] = [self.new_cell() for _ in g]
            elif roll >= 0.25:
                for i in random.sample(range(len(g)), random.randint(1, max(1, len(g) // 2))):
                    g[i] = self.new_cell()
            segs = []
            for ch in g:
                r = random.random()
                if r < 0.06:
                    segs.append((random.choice(GLITCH_NOISE), "cryptic"))
                elif r < 0.20:
                    segs.append((ch, random.choice(list(GLITCH_COLORS))))
                else:
                    segs.append((ch, "cryptic"))
            self.put_segments(blk["c"], segs)
        self.cryp_id = self.after(random.choice(GLITCH_DELAYS), self.cryptic_tick)

    def render_current(self):
        L = self.cur_line
        self.put_segments(L, self.print_segments(self.typed), current=True)
        rtl = SHAPE and is_rtl_text(self.typed)
        self.text.mark_set("insert", f"{L}.0+7c" if rtl else f"{L}.end-2c")
        now = has_rtl(self.typed)
        if now != self.last_rtl:
            self.last_rtl = now
            self.update_gutter()

    def reveal(self, blk, word, level):
        """Show the word on a highlighted bar above the print line you must fill in."""
        c = blk["c"]
        self.put_segments(c, [(f"\u25B6 {display(word)}", "curword"),
                              (f"   ({level} pt{'s' if level > 1 else ''})", f"pt{min(level, 3)}")])
        self.text.tag_add("curbar", f"{c}.0", f"{c}.end+1c")
        self.cur_line, self.last_rtl = blk["p"], False
        self.text.config(insertwidth=2)
        self.text.focus_set()
        self.render_current()
        self.update_gutter()
        self.scroll_to_current()

    def finish_line(self, suffix):
        """Close the current print line (keeps what you typed) and drop the highlight."""
        L, t = self.cur_line, self.text
        self.put_segments(L, self.print_segments(self.typed, suffix))
        t.tag_remove("curline", f"{L}.0", f"{L}.end+1c")
        t.tag_remove("curbar", f"{L-1}.0", f"{L-1}.end+1c")
        if self.cur:                              # back to a plain "# word (n pts)" comment
            lvl = self.cur["level"]
            self.put_segments(L - 1, [(f"# {display(self.cur['word'])}", "comment"),
                                      (f"   ({lvl} pt{'s' if lvl > 1 else ''})", f"pt{min(lvl, 3)}")])

    # ---------- overlays (name prompt, leaderboard) ----------
    def close_overlay(self):
        if self.overlay:
            self.overlay.destroy()
            self.overlay = None
        self.text.focus_set()

    def ask_name(self, proceed, cancelable=False):
        """Team-name prompt. `proceed` runs once a name is entered (self.name is updated first)."""
        ov = tk.Frame(self.editor_frame, bg=CARD, highlightthickness=2, highlightbackground=STATUS_BG,
                      padx=48, pady=30)
        ov.place(relx=0.5, rely=0.42, anchor="center")
        big = tkfont.Font(family=self.fa_font.actual("family"), size=24)
        tk.Label(ov, text="Team name", bg=CARD, fg="#ffffff", font=("Segoe UI", 24, "bold")).pack()
        entry = tk.Entry(ov, font=big, width=22, justify="center", bg="#3c3c3c", fg=FG,
                         insertbackground=FG, relief="flat")
        entry.pack(pady=(16, 4), ipady=6)
        entry.insert(0, self.name)
        entry.select_range(0, "end")
        preview = tk.Label(ov, bg=CARD, fg="#9d9d9d", font=big, height=1)
        preview.pack()
        hint = tk.Label(ov, bg=CARD, fg=BAD, font=("Segoe UI", 13), height=1)
        hint.pack()

        def confirm():
            name = entry.get().strip()[:30]
            if not name:
                hint.config(text="Please enter a team name")
                return
            self.name = name
            self.close_overlay()
            proceed()

        def update_preview(_e=None):
            text = entry.get()
            preview.config(text=display(text) if has_rtl(text) else "")
            hint.config(text="")

        row = tk.Frame(ov, bg=CARD)
        row.pack(pady=(10, 0))
        FlatButton(row, "\u25B6  " + ("Start run" if cancelable else "Connect"), confirm).pack(side="left", padx=6)
        if cancelable:
            FlatButton(row, "Cancel", self.close_overlay).pack(side="left", padx=6)
            entry.bind("<Escape>", lambda e: self.close_overlay())
        entry.bind("<Return>", lambda e: confirm())
        entry.bind("<KeyRelease>", update_preview)
        update_preview()
        self.overlay = ov
        entry.focus_force()

    def ask_leaderboard(self):
        if self.state in ("lobby", "ended") and not self.overlay:
            self.net.send({"t": "leaderboard"})

    def show_leaderboard(self, rows):
        if self.overlay or self.state == "playing":
            return
        ov = tk.Frame(self.editor_frame, bg=BG, highlightthickness=2, highlightbackground=STATUS_BG)
        ov.place(relx=0.5, rely=0.5, relwidth=0.88, relheight=0.94, anchor="center")
        head = tk.Frame(ov, bg=TITLE_BG)
        head.pack(fill="x")
        tk.Label(head, text="\u2605  Leaderboard", bg=TITLE_BG, fg="#ffffff", padx=16, pady=8,
                 font=("Segoe UI", 20, "bold")).pack(side="left")
        FlatButton(head, "Close", self.close_overlay).pack(side="right", padx=10, pady=6)
        sb = tk.Scrollbar(ov)
        sb.pack(side="right", fill="y")
        body = tk.Text(ov, bg=BG, fg=FG, font=self.code_font, bd=0, highlightthickness=0, padx=14, pady=8,
                       wrap="none", spacing1=2, spacing3=2, cursor="arrow", yscrollcommand=sb.set)
        body.pack(fill="both", expand=True)
        sb.config(command=body.yview)
        self.apply_tags(body)
        if not rows:
            self.append_line(body, [("# no matches played yet", "comment")])
        else:
            self.append_line(body, [("leaderboard", "var"), (" = [", "plain")])
            for i, r in enumerate(rows, 1):
                self.append_line(body, [("    (", "plain"), (str(i), "num"), (", ", "plain"),
                                        (f'"{display(r["name"])}"', "str"), (", ", "plain"),
                                        (str(r["wins"]), "num"), (", ", "plain"), (str(r["losses"]), "num"),
                                        (", ", "plain"), (str(r["draws"]), "num"), ("),", "plain"),
                                        (f"   # wins, losses, draws  |  {r['points']} points in {r['matches']} matches", "comment")])
            self.append_line(body, [("]", "plain")])
        body.config(state="disabled")
        body.bind("<Escape>", lambda e: (self.close_overlay(), "break")[1])
        body.focus_set()
        self.overlay = ov

    # ---------- connection / buttons / labels ----------
    def connect(self):
        self.state = "connecting"
        self.set_page([(f"# Connecting to {self.cfg['host']}:{self.cfg['port']} ...", "comment")])
        self.refresh_buttons()
        self.refresh_status()
        self.net.connect(self.cfg["host"], self.cfg["port"], self.name)

    def on_start(self):
        if self.state == "offline":
            self.connect()
        elif self.state == "lobby" and self.slot is not None and not self.ready[self.slot]:
            self.ready[self.slot] = True
            self.net.send({"t": "ready"})
            self.show_lobby()

    def on_new_run(self):
        """New Run: ask for the team name again (a new team may be playing), then get ready."""
        if self.state == "ended" and self.slot is not None and not self.ready[self.slot] and not self.overlay:
            self.ask_name(self.new_run_ready, cancelable=True)

    def new_run_ready(self):
        if self.state != "ended" or self.slot is None:
            return
        self.net.send({"t": "rename", "name": self.name})   # the server tells the opponent too
        self.ready[self.slot] = True
        self.net.send({"t": "ready"})
        self.refresh_buttons()
        self.refresh_status()

    def refresh_buttons(self):
        me_ready = self.slot is not None and self.ready[self.slot]
        self.start_btn.set_enabled(self.state == "offline" or (self.state == "lobby" and not me_ready))
        self.new_btn.set_enabled(self.state == "ended" and not me_ready)
        self.lb_btn.set_enabled(self.state in ("lobby", "ended"))

    def refresh_labels(self):
        if self.deadline is not None and self.state == "playing":
            r = max(0, int(self.deadline - time.monotonic() + 0.999))
        elif self.state == "ended":
            r = 0
        else:
            r = self.duration
        self.timer_lbl.config(text=f"\u23F1 {r // 60:02d}:{r % 60:02d}",
                              fg=BAD if self.state == "playing" and r <= 10 else "#ffffff")
        me = self.scores[self.slot] if self.slot is not None else 0
        opp = self.scores[1 - self.slot] if self.slot is not None else 0
        oppname = (self.names[1 - self.slot] if self.slot is not None else None) or "Opponent"
        if len(oppname) > 12:
            oppname = oppname[:11] + "\u2026"
        self.score_me.config(text=f"You  {me}")           # your own score is marked "You"
        self.score_opp.config(text=f"{opp}  {display(oppname)}")

    def refresh_status(self):
        opp = self.names[1 - self.slot] if self.slot is not None else None
        left = {"connecting": "Connecting...", "offline": "Offline", "name": "Ready"}.get(self.state)
        if left is None:
            left = f"{display(self.name)}  vs  {display(opp) if opp else '...'}"
        self.status_l.config(text=left)
        if self.state == "playing" and self.cur:
            self.status_m.config(text=f"Round {self.cur['n']}   |   {self.cur['level']} point"
                                      f"{'s' if self.cur['level'] > 1 else ''}")
        elif self.state == "ended" and self.slot is not None and self.ready[self.slot]:
            self.status_m.config(text="Waiting for your opponent to press New Run")
        else:
            self.status_m.config(text="")

    def tick(self):
        self.refresh_labels()
        self.after(200, self.tick)

    # ---------- server messages ----------
    def poll(self):
        try:
            while True:
                self.on_msg(self.net.inbox.get_nowait())
        except queue.Empty:
            pass
        self.after(25, self.poll)

    def on_msg(self, m):
        kind = m.get("t")
        if kind == "_error":
            self.go_offline(f"Could not connect to {self.cfg['host']}:{self.cfg['port']}  ({m.get('msg')})")
        elif kind == "_closed":
            if self.state != "offline":
                self.go_offline("Connection to the server was lost")
        elif kind == "error":
            self.go_offline(m.get("msg", "Server error"))
        elif kind == "welcome":
            self.slot, self.state = m["slot"], "lobby"
            self.duration, self.rules["case_sensitive"] = m["duration"], m["case_sensitive"]
            self.ready, self.scores = [False, False], [0, 0]
            self.show_lobby()
        elif kind == "lobby":
            self.names, self.ready = m["names"], m["ready"]
            if self.state == "lobby":
                self.show_lobby()
            self.refresh_buttons()
            self.refresh_status()
        elif kind == "countdown":
            self.state = "countdown"
            self.set_page([("# Both players are ready", "comment"), (f"# Starting in {m['n']} ...", "comment")])
            self.refresh_buttons()
        elif kind == "start":
            self.start_match(m)
        elif kind == "round":
            self.on_round(m)
        elif kind == "reject":
            self.locked = False
            self.flash_wrong()
        elif kind == "end":
            self.on_end(m)
        elif kind == "opponent_left":
            self.state, self.deadline, self.scores = "lobby", None, [0, 0]
            self.show_lobby([(f"# {display(m.get('name', 'Your opponent'))} left - the match was cancelled", "bad")])
        elif kind == "leaderboard":
            self.show_leaderboard(m.get("rows", []))

    def go_offline(self, msg):
        self.state, self.slot, self.deadline = "offline", None, None
        self.names, self.ready, self.scores = [None, None], [False, False], [0, 0]
        self.set_page([(f"# {msg}", "bad"), ("# Press Start to try again", "comment")])
        self.refresh_buttons()
        self.refresh_status()
        self.refresh_labels()

    def show_lobby(self, extra=()):
        opp = self.names[1 - self.slot]
        lines = list(extra) + [(f"# Connected as {display(self.name)}", "comment")]
        lines.append((f"# Opponent: {display(opp)}" if opp else "# Waiting for an opponent to join ...", "comment"))
        if opp:
            lines.append(("# You are ready - waiting for the opponent" if self.ready[self.slot]
                          else "# Press Start when you are ready", "comment"))
            if self.ready[1 - self.slot]:
                lines.append(("# Your opponent is ready", "ok"))
        self.set_page(lines)
        self.refresh_buttons()
        self.refresh_status()
        self.refresh_labels()

    def start_match(self, m):
        self.state, self.scores = "playing", [0, 0]
        self.duration = m["duration"]
        self.rules["case_sensitive"] = m["case_sensitive"]
        self.deadline = time.monotonic() + m["duration"]
        self.typed_by_round, self.cur, self.locked = {}, None, False
        t = self.text
        t.delete("1.0", "end")
        self.append_line(t, [("import", "kw"), (" time", "module")])
        t.insert("end-1c", "\n" * PAD)
        self.queue, self.tail = [], 1
        self.fill_queue()                        # filler code + empty prints are visible from the start
        self.refresh_buttons()
        self.refresh_labels()
        if self.cfg["cryptic"]:
            self.cryp_id = self.after(130, self.cryptic_tick)

    def on_round(self, m):
        if self.state != "playing":
            return
        if self.cur:                             # close the previous round's line with its result
            self.typed_by_round[self.cur["n"]] = self.typed
            last = m.get("last") or {}
            if last.get("winner") == self.slot:
                self.finish_line((f"  # \u2713 +{last['points']}", "ok"))
            elif last.get("winner") is not None:
                self.finish_line((f"  # \u2717 {display(self.names[1 - self.slot])} +{last['points']}", "bad"))
            else:
                self.finish_line(("  # -", "comment"))
        self.scores = m["scores"]
        self.cur = {"n": m["n"], "word": m["word"], "level": m["level"]}
        self.typed, self.locked = "", False
        self.fill_queue()
        self.blk = self.queue.pop(0)
        self.reveal(self.blk, m["word"], m["level"])
        self.refresh_labels()
        self.refresh_status()

    def on_end(self, m):
        if self.cur:
            self.typed_by_round[self.cur["n"]] = self.typed
        self.state, self.deadline, self.scores = "ended", None, m["scores"]
        if self.cryp_id:
            self.after_cancel(self.cryp_id)
            self.cryp_id = None
        me, opp = m["scores"][self.slot], m["scores"][1 - self.slot]
        oppname = display(m["names"][1 - self.slot] or "opponent")
        verdict = ("# Draw!", "comment") if m["winner"] is None else (
            ("# You win!", "ok") if m["winner"] == self.slot else (f"# {oppname} wins", "bad"))
        t = self.text
        t.delete("1.0", "end")
        A = lambda segs: self.append_line(t, segs)
        A([("import", "kw"), (" time", "module")])
        A([])
        A([("# Time's up!   " + f"{display(self.name)}  vs  {oppname}", "comment")])
        A([("print", "func"), ("(", "paren"), (f'"Final score: {me} - {opp}"', "curword"), (")", "paren")])
        t.tag_add("curbar", "4.0", "4.end+1c")
        A([verdict])
        A([])
        A([("rounds", "var"), (" = [", "plain")])
        for h in m["history"]:
            mine, theirs = h["words"][self.slot], h["words"][1 - self.slot]
            typed = self.typed_by_round.get(h["n"], "")
            if h["winner"] == self.slot:
                note, tag, who = f"   # +{h['points']} you", "ok", "you"
            elif h["winner"] is None:
                note, tag, who = "   # nobody finished", "comment", "-"
            else:
                note, tag, who = f"   # {oppname} +{h['points']}  (their word: {display(theirs)})", "bad", "opponent"
            A([("    (", "plain"), (str(h["level"]), "num"), (", ", "plain"), (f'"{display(mine)}"', "str"),
               (", ", "plain"), (f'"{display(typed)}"', "str"), (", ", "plain"), (f'"{who}"', "str"),
               ("),", "plain"), (note, tag)])
        A([("]", "plain")])
        t.config(insertwidth=0)
        self.cur_line, self.cur, self.blk = 4, None, None
        self.update_gutter()
        t.yview_moveto(0)
        self.refresh_buttons()
        self.refresh_status()
        self.refresh_labels()

    # ---------- typing ----------
    def flash_wrong(self):
        if not self.cur:
            return
        p = self.cur_line
        self.text.tag_add("flash", f"{p}.0", f"{p}.end+1c")
        self.after(250, lambda: self.text.tag_remove("flash", "1.0", "end"))
        self.status_m.config(text="Not exactly right yet - the word must be 100% correct")
        self.after(2000, self.refresh_status)

    def try_submit(self):
        cs = self.rules["case_sensitive"]
        if self.typed.strip() and normalize(self.typed, cs) == normalize(self.cur["word"], cs):
            self.locked = True                   # wait for the server's verdict / next round
            self.net.send({"t": "submit", "n": self.cur["n"], "text": self.typed})
        else:
            self.flash_wrong()                   # Enter does nothing until it is exactly right

    def on_key(self, e):
        if e.keysym == "F11":
            self.fullscreen = not self.fullscreen
            self.attributes("-fullscreen", self.fullscreen)
        elif e.keysym == "Escape":
            self.fullscreen = False
            self.attributes("-fullscreen", False)
        elif self.state == "playing" and self.cur and not self.locked:
            if e.keysym in ("Return", "KP_Enter"):
                self.try_submit()
            elif e.keysym == "BackSpace":
                self.typed = self.typed[:-1]
                self.render_current()
            elif e.char and e.char.isprintable() and len(self.typed) < MAX_LEN:
                self.typed += e.char
                self.render_current()
        elif self.state != "playing":
            moves = {"Down": ("scroll", 1, "units"), "Up": ("scroll", -1, "units"),
                     "Next": ("scroll", 1, "pages"), "Prior": ("scroll", -1, "pages"),
                     "Home": ("moveto", 0), "End": ("moveto", 1)}
            if e.keysym in moves:
                self.text.yview(*moves[e.keysym])
        return "break"

    def on_close(self):
        self.net.close()
        self.destroy()


if __name__ == "__main__":
    try:
        config = load_config()
    except (OSError, ValueError, TypeError) as err:
        root = tk.Tk()
        root.withdraw()
        from tkinter import messagebox
        messagebox.showerror("Word Duel", f"Could not read {CONFIG_PATH}:\n{err}")
        sys.exit(1)
    SHAPE = config["rtl"] == "reshape"
    App(config).mainloop()

#!/usr/bin/env python3
"""Word Duel - server (1 v 1).

Run:   python duel_server.py [config_file]        (default: server_config.json)

Two clients connect. Each round the server picks one SET of two words, shows one word to
one client and the other word to the other client (assigned at random). A word must be
typed 100% correctly; the first client to submit it correctly scores the round and BOTH
clients move on to the next round. Rounds follow the configured sequence, by default
three 1-point sets, then one 2-point set, repeated. Points = the set's level, never the
word length.

server_config.json
  host, port          where to listen (default 0.0.0.0:8765)
  duration_seconds    length of a match
  countdown_seconds   "3, 2, 1" before a match starts
  case_sensitive      compare English letters case-sensitively
  sequence            levels in the order they are served, repeated: [1, 1, 1, 2]
  sets                {"1": [["cat", "dog"], ...], "2": [["elephant", "giraffe"], ...]}
                      every set is a PAIR of words; the key is the level (= points)
  leaderboard_file    finished matches are stored here (default matches.json)
Files are UTF-8, so English and Persian words can be mixed.
"""
import asyncio
import json
import os
import random
import socket
import sys
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, sys.argv[1] if len(sys.argv) > 1 else "server_config.json")

# ---------- answer comparison (forgiving about keyboard variants of Persian letters) ----------
_VARIANTS = str.maketrans({
    "\u064A": "\u06CC", "\u0649": "\u06CC",   # Arabic yeh / alef maksura -> Persian yeh
    "\u0643": "\u06A9",                        # Arabic kaf -> Persian kaf
    "\u06C0": "\u0647",                        # heh with yeh above -> heh
    "\u0623": "\u0627", "\u0625": "\u0627",  # hamza-alef variants -> alef
})
_DIGITS = str.maketrans("\u06F0\u06F1\u06F2\u06F3\u06F4\u06F5\u06F6\u06F7\u06F8\u06F9"
                        "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669",
                        "0123456789" * 2)


def normalize(text, case_sensitive=False):
    text = unicodedata.normalize("NFKC", text).translate(_VARIANTS).translate(_DIGITS)
    text = "".join(c for c in text
                   if unicodedata.category(c) != "Mn" and c not in "\u0640\u200c\u200d\u200e\u200f")
    text = " ".join(text.split())
    return text if case_sensitive else text.lower()


# ---------- config ----------
def load_config(path):
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    cfg = {
        "host": str(raw.get("host", "0.0.0.0")),
        "port": int(raw.get("port", 8765)),
        "duration": max(5, int(raw.get("duration_seconds", 300))),
        "countdown": max(0, int(raw.get("countdown_seconds", 3))),
        "case_sensitive": bool(raw.get("case_sensitive", False)),
        "leaderboard": os.path.join(HERE, str(raw.get("leaderboard_file") or "matches.json")),
    }
    sets = {}
    for level, pairs in (raw.get("sets") or {}).items():
        good = []
        for p in pairs:
            if isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(w, str) and w.strip() for w in p):
                good.append((p[0].strip(), p[1].strip()))
            else:
                print(f"! ignoring invalid set in level {level}: {p!r}")
        if good:
            sets[int(level)] = good
    seq = [int(x) for x in raw.get("sequence", [1, 1, 1, 2])]
    if not seq:
        raise ValueError("'sequence' must not be empty")
    missing = sorted({lv for lv in seq if lv not in sets})
    if missing:
        raise ValueError(f"'sequence' uses level(s) {missing} but 'sets' has no word pairs for them")
    cfg["sets"], cfg["sequence"] = sets, seq
    return cfg


# ---------- leaderboard (matches.json) ----------
def lb_load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return [m for m in data if isinstance(m, dict)]
    except (OSError, ValueError):
        return []


def lb_append(path, match):
    matches = lb_load(path)
    matches.append(match)
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(matches, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        print(f"! could not save {path}: {e}")


def lb_stats(matches):
    rows = {}
    for m in matches:
        try:
            for i, name in enumerate(m["names"]):
                s = rows.setdefault(name, {"name": name, "wins": 0, "losses": 0, "draws": 0,
                                           "points": 0, "matches": 0})
                s["matches"] += 1
                s["points"] += m["scores"][i]
                if m.get("winner") is None:
                    s["draws"] += 1
                elif m["winner"] == i:
                    s["wins"] += 1
                else:
                    s["losses"] += 1
        except (KeyError, TypeError, IndexError):
            continue
    return sorted(rows.values(), key=lambda s: (-s["wins"], -s["points"], s["name"]))[:50]


# ---------- game ----------
class Player:
    def __init__(self, slot, name, writer):
        self.slot, self.name, self.writer, self.ready = slot, name, writer, False

    async def send(self, obj):
        try:
            self.writer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            await self.writer.drain()
        except (ConnectionError, OSError, RuntimeError):
            pass


class Game:
    def __init__(self, cfg):
        self.cfg = cfg
        self.players = [None, None]
        self.phase = "lobby"              # lobby | countdown | playing
        self.scores, self.history, self.cur = [0, 0], [], None
        self.round_no = self.seq_i = 0
        self.pools = {}
        self.timer_task = self.start_task = None

    def names(self):
        return [p.name if p else None for p in self.players]

    async def broadcast(self, obj):
        for p in self.players:
            if p:
                await p.send(obj)

    async def lobby_update(self):
        await self.broadcast({"t": "lobby", "names": self.names(), "phase": self.phase,
                              "ready": [bool(p and p.ready) for p in self.players]})

    def join(self, name, writer):
        for slot in (0, 1):
            if self.players[slot] is None:
                self.players[slot] = Player(slot, name, writer)
                return self.players[slot]
        return None

    async def leave(self, player):
        if self.players[player.slot] is not player:
            return
        self.players[player.slot] = None
        other = self.players[1 - player.slot]
        if self.phase in ("countdown", "playing"):
            self._cancel_tasks()
            self.phase = "lobby"
            for p in self.players:
                if p:
                    p.ready = False
            if other:
                await other.send({"t": "opponent_left", "name": player.name})
            print(f"- {player.name} left during a match: match cancelled")
        else:
            print(f"- {player.name} left")
            if other:
                other.ready = False
        await self.lobby_update()

    def _cancel_tasks(self):
        for task in (self.timer_task, self.start_task):
            if task and task is not asyncio.current_task():
                task.cancel()
        self.timer_task = self.start_task = None

    async def on_message(self, player, msg):
        kind = msg.get("t")
        if kind == "ready" and self.phase == "lobby":
            player.ready = True
            await self.lobby_update()
            if all(self.players) and all(p.ready for p in self.players):
                self.start_task = asyncio.create_task(self.countdown())
        elif kind == "rename" and self.phase == "lobby":
            name = str(msg.get("name", "")).strip()[:30]
            if name:
                print(f"~ {player.name} is now {name}")
                player.name = name
                await self.lobby_update()
        elif kind == "submit":
            await self.on_submit(player, msg)
        elif kind == "leaderboard":
            await player.send({"t": "leaderboard", "rows": lb_stats(lb_load(self.cfg["leaderboard"]))})

    async def countdown(self):
        self.phase = "countdown"
        await self.lobby_update()
        for n in range(self.cfg["countdown"], 0, -1):
            await self.broadcast({"t": "countdown", "n": n})
            await asyncio.sleep(1)
        await self.start_match()

    async def start_match(self):
        self.phase = "playing"
        self.scores, self.history, self.cur = [0, 0], [], None
        self.round_no = self.seq_i = 0
        self.pools = {}
        print(f"* match started: {self.names()[0]} vs {self.names()[1]}")
        await self.broadcast({"t": "start", "duration": self.cfg["duration"],
                              "case_sensitive": self.cfg["case_sensitive"]})
        self.timer_task = asyncio.create_task(self.match_timer())
        await self.next_round(None)

    async def match_timer(self):
        await asyncio.sleep(self.cfg["duration"])
        await self.end_match()

    async def next_round(self, last):
        seq = self.cfg["sequence"]
        level = seq[self.seq_i % len(seq)]
        self.seq_i += 1
        pool = self.pools.setdefault(level, [])
        if not pool:                                  # every set used once -> reshuffle and reuse
            pool.extend(random.sample(self.cfg["sets"][level], len(self.cfg["sets"][level])))
        pair = list(pool.pop())
        random.shuffle(pair)                          # which client gets which word
        self.round_no += 1
        self.cur = {"n": self.round_no, "level": level, "words": pair}
        for p in self.players:
            if p:
                await p.send({"t": "round", "n": self.round_no, "level": level,
                              "word": pair[p.slot], "scores": self.scores, "last": last})

    async def on_submit(self, player, msg):
        cur = self.cur
        if self.phase != "playing" or not cur or msg.get("n") != cur["n"]:
            return                                    # late message from the previous round
        cs = self.cfg["case_sensitive"]
        text = str(msg.get("text", ""))
        if not normalize(text, cs) or normalize(text, cs) != normalize(cur["words"][player.slot], cs):
            await player.send({"t": "reject", "n": cur["n"]})   # must be 100% correct
            return
        # first correct submit wins the round. No await between the check above and the
        # next line, so the opponent's simultaneous submit sees the new round number and is ignored.
        self.scores[player.slot] += cur["level"]
        last = {"n": cur["n"], "level": cur["level"], "points": cur["level"],
                "winner": player.slot, "words": cur["words"]}
        self.history.append(last)
        await self.next_round(last)

    async def end_match(self):
        if self.phase != "playing":
            return
        self.phase = "lobby"
        self._cancel_tasks()
        cur = self.cur
        if cur:                                       # the round nobody finished in time
            self.history.append({"n": cur["n"], "level": cur["level"], "points": 0,
                                 "winner": None, "words": cur["words"]})
        a, b = self.scores
        winner = None if a == b else (0 if a > b else 1)
        names = self.names()
        lb_append(self.cfg["leaderboard"], {"date": time.strftime("%Y-%m-%d %H:%M"), "names": names,
                                            "scores": list(self.scores), "winner": winner,
                                            "rounds": len(self.history)})
        print(f"* match finished: {names[0]} {a} - {b} {names[1]}")
        for p in self.players:
            if p:
                p.ready = False
        await self.broadcast({"t": "end", "scores": self.scores, "winner": winner, "names": names,
                              "history": self.history})
        await self.lobby_update()


async def handle(game, reader, writer):
    player = None
    try:
        line = await asyncio.wait_for(reader.readline(), 15)
        hello = json.loads(line.decode("utf-8"))
        if hello.get("t") != "hello":
            return
        name = str(hello.get("name", "")).strip()[:30] or "Player"
        player = game.join(name, writer)
        if player is None:
            writer.write((json.dumps({"t": "error", "msg": "The server already has two players."})
                          + "\n").encode("utf-8"))
            await writer.drain()
            return
        print(f"+ {name} joined as player {player.slot + 1}")
        await player.send({"t": "welcome", "slot": player.slot, "duration": game.cfg["duration"],
                           "case_sensitive": game.cfg["case_sensitive"]})
        await game.lobby_update()
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                msg = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                await game.on_message(player, msg)
    except (ConnectionError, OSError, asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
        pass
    finally:
        if player:
            await game.leave(player)
        try:
            writer.close()
        except OSError:
            pass


def lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


async def main():
    try:
        cfg = load_config(CONFIG_PATH)
    except (OSError, ValueError, TypeError) as e:
        sys.exit(f"Could not read {CONFIG_PATH}: {e}")
    game = Game(cfg)
    server = await asyncio.start_server(lambda r, w: handle(game, r, w), cfg["host"], cfg["port"],
                                        limit=65536)
    sets = {lv: len(v) for lv, v in cfg["sets"].items()}
    print(f"Word Duel server listening on {cfg['host']}:{cfg['port']}  (clients connect to {lan_ip()}:{cfg['port']})")
    print(f"match {cfg['duration']}s | sequence {cfg['sequence']} | word sets per level {sets}")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nserver stopped")

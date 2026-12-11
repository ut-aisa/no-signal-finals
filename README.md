![NO SIGNAL finals](poster.jpg)

# NO SIGNAL — Finals

LAN game used for the final of **NO SIGNAL**, a contest held by the Artificial Intelligence Scientific Association, College of Farabi, University of Tehran, at the Faculty of Engineering.

After the preliminary round, the top eight teams played head to head, two at a time, until one champion remained. In each turn a word is dealt out, teammates pass the meaning across, and the player at the keyboard types it and presses Enter. The first correct entry takes the point. The higher score when time runs out wins the match. The final was on Wednesday, 17 Azar 1405, from 12:30 to 14:00, on the upper floor of the Faculty of Engineering.

## Run

Python 3. Clients also need Tkinter (ships with the python.org installers on Windows and macOS). The server uses only the standard library.

On each client, Persian text is drawn right to left only if these packages are installed:

```bash
pip install arabic-reshaper python-bidi
```

All three machines must see each other on the LAN. The default port is **8765**.

1. On the server machine, from this folder:

```bash
python duel_server.py
```

The process prints the address clients should use. An optional first argument selects another config file. The admin window can start the same server:

```bash
python server_config_editor.pyw
```

2. On each of the two team machines, set `host` and `port` in `client_config.json` to that address, then:

```bash
python duel_client.pyw
```

On Windows, double-click `duel_client.pyw`. Each side enters a team name. When both press **Ready**, a countdown starts the match. **F11** toggles fullscreen, **Esc** leaves it.

## How a match works

Exactly two clients. Each round the server draws a pair of words and gives one word to each side. A submit counts only when it matches that side's word exactly; Enter does nothing until it does. The first correct submit scores the pair's level (1 or 2 in the default `sequence`) and both sides move on. The match lasts `duration_seconds`. The higher score wins, and the result is appended to `matches.json`.

`server_config.json` holds `host`, `port`, `duration_seconds`, `countdown_seconds`, `sequence`, and `sets` (word pairs per level). `client_config.json` holds the server address, team name, fonts, and fullscreen.

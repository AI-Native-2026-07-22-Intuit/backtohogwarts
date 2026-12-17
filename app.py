"""
The Quidditch Cup — a standalone four-house tournament.

Extracted from "Back to Hogwarts — House Cup Night": only the Quidditch game
is kept, and the one-night bracket is replaced by a multi-day tournament.

  * One shared host screen (on the call) plus one device per player.
  * Every player flies their own broom. 3-minute matches; the Golden Snitch
    is released with 40 seconds left and is worth 150.
  * League stage: every house plays every other house once (6 games).
    Win 3, draw 1, loss 0. Ties on the table go to points difference.
  * Knockouts (everybody qualifies, but league position matters):
        Quarter-final 1  "Qualifier"   1st v 2nd  -> winner straight to the Final
        Quarter-final 2  "Eliminator"  3rd v 4th  -> loser is out
        Semi-final                     loser QF1 v winner QF2
        Final                          winner QF1 v winner SF
    A knockout level at full time goes to GOLDEN GOAL: first score wins.

The tournament is saved to tournament.json after every change. Hosting on a
free tier that wipes the disk on sleep is fine too: the host's browser keeps
a copy and hands it back to the server when it reconnects.
"""
import asyncio
import datetime as dt
import json
import math
import os
import random
import time
from typing import Optional

from starlette.applications import Starlette
from starlette.routing import Route, WebSocketRoute
from starlette.responses import HTMLResponse, JSONResponse
from starlette.websockets import WebSocket, WebSocketDisconnect

HOST_PIN = os.environ.get("HOST_PIN", "9110")
ALLOW_GUESTS = os.environ.get("ALLOW_GUESTS", "1") not in ("0", "false", "False", "")
_HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.environ.get("DATA_FILE", os.path.join(_HERE, "tournament.json"))
START_DATE = os.environ.get("START_DATE", "2026-12-17")   # matchday 1

# ---------------------------------------------------------------------------
# Tunables (unchanged from the original game)
# ---------------------------------------------------------------------------
TICK_HZ = 10
DT = 1.0 / TICK_HZ

FIELD_W, FIELD_H = 1600, 900
ACCEL = 1500.0
MAX_SPEED = 430.0
DRAG = 0.90
CATCH_R = 34
THROW_SPEED = 980.0
QUAFFLE_DRAG = 0.985
BLUDGER_R = 30
STUN_SECONDS = 2.2
SNITCH_R = 26
SNITCH_AT = 40                                         # seconds left when the Snitch appears
QUID_SECONDS = int(os.environ.get("QUID_SECONDS", 180))  # 3 minutes
QUID_COUNTDOWN = 5
GOAL_POINTS = 10
SNITCH_POINTS = 150
GOLDEN_MAX = 120         # a golden-goal period that drags past this is settled by a coin toss

WIN_PTS, DRAW_PTS, LOSS_PTS = 3, 1, 0

# ---------------------------------------------------------------------------
# Roster
# ---------------------------------------------------------------------------
HOUSES = ["Gryffindor", "Slytherin", "Ravenclaw", "Hufflepuff"]
HOUSE_MEMBERS = {
    "Gryffindor": ["Ayush", "Het", "Gauri", "Chirag", "Geetika", "Utkarsh", "Riapreet"],
    "Slytherin": ["Poorva", "Chinmay", "Siddhant", "Jayesh", "Riya Aggarwal", "Mehul", "Sahil"],
    "Ravenclaw": ["Hridam", "Charan", "Kartik", "Asmi", "Shagun", "Sameer", "Sasanka"],
    "Hufflepuff": ["Anushka", "Suhas", "Archit", "Sayali", "Parikshith", "Anamika"],
}
NAME_TO_HOUSE = {}
for _h, _m in HOUSE_MEMBERS.items():
    for _n in _m:
        NAME_TO_HOUSE[_n.strip().lower()] = _h
ALL_NAMES = [n for m in HOUSE_MEMBERS.values() for n in m]
GUESTS: dict[str, str] = {}          # guest display name -> house (kept in the tournament file)

# ---------------------------------------------------------------------------
# Tournament
# ---------------------------------------------------------------------------
# Days after matchday 1 on which each fixture is played (Thu 17, Fri 18, Mon 21, Tue 22).
SCHEDULE = {"L1": 0, "L2": 1, "L3": 1, "QF1": 4, "QF2": 4, "SF": 4, "F": 5}


def date_for(fid: str) -> str:
    return _day(SCHEDULE.get(fid, SCHEDULE.get(fid[:2], 0)))


def apply_dates(t: dict):
    """Stamp every fixture with the current schedule, so a saved or restored
    tournament from an older schedule picks up the new dates."""
    for f in t.get("fixtures", []):
        f["date"] = date_for(f["id"])


def _day(offset: int) -> str:
    d = dt.date.fromisoformat(START_DATE) + dt.timedelta(days=offset)
    return d.isoformat()


def new_tournament() -> dict:
    """Random draw for the league. Circle method on a shuffled list gives three
    matchdays in which every house plays exactly once; the matchdays, and who
    starts on which end, are shuffled too."""
    hs = HOUSES[:]
    random.shuffle(hs)
    a, b, c, d = hs
    rounds = [[(a, b), (c, d)], [(a, c), (b, d)], [(a, d), (b, c)]]
    random.shuffle(rounds)
    fixtures = []
    for r, pairs in enumerate(rounds):
        random.shuffle(pairs)
        for g, (x, y) in enumerate(pairs):
            if random.random() < 0.5:
                x, y = y, x
            fixtures.append({"id": f"L{r + 1}{g + 1}", "stage": "league", "label": f"Matchday {r + 1}",
                             "date": date_for(f"L{r + 1}"), "a": x, "b": y, "result": None})
    ko = [
        ("QF1", "qf", "Quarter-final 1 · Qualifier", 3, "1st in the league", "2nd in the league"),
        ("QF2", "qf", "Quarter-final 2 · Eliminator", 3, "3rd in the league", "4th in the league"),
        ("SF", "sf", "Semi-final", 4, "Loser of QF1", "Winner of QF2"),
        ("F", "final", "THE FINAL", 5, "Winner of QF1", "Winner of the Semi-final"),
    ]
    for fid, stage, label, off, sa, sb in ko:
        fixtures.append({"id": fid, "stage": stage, "label": label, "date": date_for(fid),
                         "a": None, "b": None, "srcA": sa, "srcB": sb, "result": None})
    return {"created": time.time(), "rev": 0, "fixtures": fixtures, "stats": {}, "guests": {}}


def load_tournament() -> dict:
    try:
        with open(DATA_FILE, encoding="utf-8") as fh:
            t = json.load(fh)
        if isinstance(t, dict) and t.get("fixtures"):
            apply_dates(t)
            return t
    except (OSError, ValueError):
        pass
    return new_tournament()


def save_tournament():
    T["rev"] = T.get("rev", 0) + 1
    T["guests"] = dict(GUESTS)
    try:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(T, fh, indent=1)
        os.replace(tmp, DATA_FILE)
    except OSError:
        pass          # read-only disk: the host's browser copy still has it


def fx(fid: str) -> Optional[dict]:
    return next((f for f in T["fixtures"] if f["id"] == fid), None)


def played(f) -> bool:
    return bool(f and f.get("result"))


def standings():
    rows = {h: {"house": h, "P": 0, "W": 0, "D": 0, "L": 0, "PF": 0, "PA": 0, "Pts": 0} for h in HOUSES}
    for f in T["fixtures"]:
        if f["stage"] != "league" or not played(f):
            continue
        sa, sb = f["result"]["score"][f["a"]], f["result"]["score"][f["b"]]
        for me, them, mine, theirs in ((f["a"], f["b"], sa, sb), (f["b"], f["a"], sb, sa)):
            r = rows[me]
            r["P"] += 1
            r["PF"] += mine
            r["PA"] += theirs
            if mine > theirs:
                r["W"] += 1
                r["Pts"] += WIN_PTS
            elif mine == theirs:
                r["D"] += 1
                r["Pts"] += DRAW_PTS
            else:
                r["L"] += 1
                r["Pts"] += LOSS_PTS

    def h2h(x, y):
        for f in T["fixtures"]:
            if f["stage"] == "league" and played(f) and {f["a"], f["b"]} == {x, y}:
                s = f["result"]["score"]
                return (s[x] > s[y]) - (s[x] < s[y])
        return 0

    out = sorted(rows.values(), key=lambda r: (-r["Pts"], -(r["PF"] - r["PA"]), -r["PF"], r["house"]))
    # a straight two-way tie on everything above is settled head-to-head
    for i in range(len(out) - 1):
        x, y = out[i], out[i + 1]
        if (x["Pts"], x["PF"] - x["PA"], x["PF"]) == (y["Pts"], y["PF"] - y["PA"], y["PF"]) \
                and h2h(x["house"], y["house"]) < 0:
            out[i], out[i + 1] = y, x
    for r in out:
        r["Diff"] = r["PF"] - r["PA"]
    return out


def league_done() -> bool:
    return all(played(f) for f in T["fixtures"] if f["stage"] == "league")


def winner_of(fid):
    f = fx(fid)
    return f["result"]["winner"] if played(f) else None


def loser_of(fid):
    f = fx(fid)
    if not played(f):
        return None
    return f["b"] if f["result"]["winner"] == f["a"] else f["a"]


def resolve_knockouts():
    """Fill in who plays in each knockout tie as soon as it is known. A tie
    already played keeps the teams it was played with."""
    table = [r["house"] for r in standings()] if league_done() else None
    want = {
        "QF1": (table[0], table[1]) if table else (None, None),
        "QF2": (table[2], table[3]) if table else (None, None),
        "SF": (loser_of("QF1"), winner_of("QF2")),
        "F": (winner_of("QF1"), winner_of("SF")),
    }
    for fid, (a, b) in want.items():
        f = fx(fid)
        if f and not played(f):
            f["a"], f["b"] = a, b


def playable(f) -> bool:
    return bool(f and not played(f) and f.get("a") and f.get("b"))


def stats_for(name: str) -> dict:
    return T["stats"].setdefault(name, {"goals": 0, "snitch": 0, "throws": 0, "games": 0})


def bump(name: str, key: str, n: int = 1):
    if name:
        s = stats_for(name)
        s[key] = s.get(key, 0) + n


T = load_tournament()
GUESTS.update(T.get("guests") or {})
for _g, _h in GUESTS.items():
    NAME_TO_HOUSE[_g.lower()] = _h
resolve_knockouts()

# ---------------------------------------------------------------------------
# Players and match state
# ---------------------------------------------------------------------------
CONNECTIONS: dict[WebSocket, dict] = {}   # ws -> {role, name, house, pid}
PLAYERS: dict[int, dict] = {}             # pid -> {name, house, ws}
INPUT: dict[int, dict] = {}               # pid -> {dx, dy}
NEXT_PID = 1
LOCK = asyncio.Lock()
RT_GEN = 0
FLASH_SEQ = 0


def pid_for(name: str) -> int:
    """Stable per-name id, so a reconnect keeps its broom."""
    global NEXT_PID
    for pid, p in PLAYERS.items():
        if p["name"] == name:
            return pid
    pid = NEXT_PID
    NEXT_PID += 1
    return pid


def fresh_match():
    return {
        "fixture": None,
        "matchState": "idle",     # idle | countdown | live | done
        "houses": [],
        "score": {},
        "endsAt": None,
        "startsAt": None,
        "snitchOut": False,
        "golden": False,
        "events": [],
        "flash": None,
        "bodies": {},
        "quaffle": {"x": FIELD_W / 2, "y": FIELD_H / 2, "vx": 0.0, "vy": 0.0, "carrier": None, "cool": 0.0},
        "bludgers": [],
        "snitch": {"x": FIELD_W / 2, "y": 200.0, "vx": 0.0, "vy": 0.0},
        "played": set(),          # names who flew in this match
    }


Q = fresh_match()


def flash(kind: str, house: str = ""):
    global FLASH_SEQ
    FLASH_SEQ += 1
    Q["flash"] = {"kind": kind, "house": house, "n": FLASH_SEQ}


def say(text: str, kind: str = "info"):
    Q["events"].append({"text": text, "kind": kind, "t": time.time()})
    del Q["events"][:-8]


# ---------------------------------------------------------------------------
# Broadcasting
# ---------------------------------------------------------------------------
async def _send_all(payload: str):
    dead = []
    for ws in list(CONNECTIONS.keys()):
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        drop_connection(ws)


def drop_connection(ws):
    info = CONNECTIONS.pop(ws, None)
    if info and info.get("pid") in PLAYERS and PLAYERS[info["pid"]].get("ws") is ws:
        PLAYERS[info["pid"]]["ws"] = None


async def broadcast():
    await _send_all(json.dumps({"type": "state", "state": public_state()}))


async def broadcast_frame():
    await _send_all(json.dumps({"type": "f", "f": frame()}))


def roster_public():
    out = {}
    for info in CONNECTIONS.values():
        if info.get("name"):
            out[info["name"]] = {"house": info.get("house")}
    return out


def public_state():
    return {
        "houses": HOUSES,
        "houseMembers": HOUSE_MEMBERS,
        "guestMembers": {h: [n for n, gh in GUESTS.items() if gh == h] for h in HOUSES},
        "allowGuests": ALLOW_GUESTS,
        "roster": roster_public(),
        "hostsOnline": sum(1 for i in CONNECTIONS.values() if i.get("role") == "host"),
        "players": {str(pid): {"name": v["name"], "house": v["house"]} for pid, v in PLAYERS.items()},
        "tournament": T,
        "standings": standings(),
        "leagueDone": league_done(),
        "rules": {"win": WIN_PTS, "draw": DRAW_PTS, "loss": LOSS_PTS, "seconds": QUID_SECONDS,
                  "snitchAt": SNITCH_AT, "snitchPoints": SNITCH_POINTS, "goal": GOAL_POINTS},
        "match": {
            "fixture": Q["fixture"], "matchState": Q["matchState"], "houses": Q["houses"],
            "score": Q["score"], "endsAt": Q["endsAt"], "startsAt": Q["startsAt"],
            "snitchOut": Q["snitchOut"], "golden": Q["golden"], "events": Q["events"][-4:],
            "field": [FIELD_W, FIELD_H],
        },
        "serverNow": time.time(),
    }


def frame():
    return {
        "st": Q["matchState"],
        "p": [[pid, int(b["x"]), int(b["y"]), round(max(0.0, b["stun"] - time.time()), 1)]
              for pid, b in Q["bodies"].items()],
        "q": [int(Q["quaffle"]["x"]), int(Q["quaffle"]["y"]), Q["quaffle"]["carrier"]],
        "b": [[int(b["x"]), int(b["y"])] for b in Q["bludgers"]],
        "s": ([int(Q["snitch"]["x"]), int(Q["snitch"]["y"])] if Q["snitchOut"] else None),
        "sc": Q["score"],
        "tl": round((Q["endsAt"] or 0) - time.time(), 1),
        "gg": Q["golden"],
        "ev": Q["events"][-3:],
        "fl": Q["flash"],
    }


def emptiest_house() -> str:
    live = {h: 0 for h in HOUSES}
    for info in CONNECTIONS.values():
        if info.get("house") in live:
            live[info["house"]] += 1
    total = {h: len(HOUSE_MEMBERS[h]) + sum(1 for g in GUESTS.values() if g == h) for h in HOUSES}
    return sorted(HOUSES, key=lambda h: (live[h], total[h]))[0]


def resolve_name(raw: Optional[str]):
    if not raw:
        return None, None
    key = raw.strip().lower()
    house = NAME_TO_HOUSE.get(key)
    if not house:
        return None, None
    for n in list(ALL_NAMES) + list(GUESTS):
        if n.strip().lower() == key:
            return n, house
    return raw, house


def register_guest(raw: str):
    name = " ".join((raw or "").split())[:18].strip()
    if not name or not ALLOW_GUESTS:
        return None, None
    if name.lower() in NAME_TO_HOUSE:
        return resolve_name(name)
    house = emptiest_house()
    GUESTS[name] = house
    NAME_TO_HOUSE[name.lower()] = house
    save_tournament()          # a guest keeps their house for the whole tournament
    return name, house


# ===========================================================================
# QUIDDITCH — every player flies their own broom (physics as in the original)
# ===========================================================================
def hoops(side: int):
    if side == 0:
        return [(118, 330, 50), (196, 226, 56), (274, 344, 44)]
    return [(FIELD_W - 118, 330, 50), (FIELD_W - 196, 226, 56), (FIELD_W - 274, 344, 44)]


def spawn_bodies():
    Q["bodies"] = {}
    for pid, p in PLAYERS.items():
        if p["house"] in Q["houses"] and p.get("ws") is not None:
            place_body(pid, p["house"])


def place_body(pid: int, house: str):
    side = 0 if house == Q["houses"][0] else 1
    n = len([1 for b in Q["bodies"].values() if b["house"] == house])
    x = 380 + (n % 3) * 90 if side == 0 else FIELD_W - 380 - (n % 3) * 90
    y = 220 + (n // 3) * 130 + random.uniform(-30, 30)
    Q["bodies"][pid] = {
        "x": float(x), "y": float(min(FIELD_H - 60, y)), "vx": 0.0, "vy": 0.0,
        "fx": 1.0 if side == 0 else -1.0, "fy": 0.0, "stun": 0.0, "house": house,
    }
    nm = PLAYERS.get(pid, {}).get("name")
    if nm:
        Q["played"].add(nm)


def start_match(fid: str):
    global RT_GEN, Q
    f = fx(fid)
    if not playable(f) or Q["matchState"] in ("countdown", "live"):
        return None
    RT_GEN += 1
    now = time.time()
    a, c = f["a"], f["b"]
    Q = fresh_match()
    Q.update({
        "fixture": fid, "matchState": "countdown", "houses": [a, c], "score": {a: 0, c: 0},
        "startsAt": now + QUID_COUNTDOWN, "endsAt": now + QUID_COUNTDOWN + QUID_SECONDS,
    })
    Q["bludgers"] = [
        {"x": 500.0, "y": 260.0, "vx": 210.0, "vy": 140.0},
        {"x": 1100.0, "y": 640.0, "vx": -190.0, "vy": -160.0},
    ]
    Q["snitch"] = {"x": FIELD_W / 2, "y": 240.0, "vx": 120.0, "vy": 60.0}
    INPUT.clear()
    spawn_bodies()
    say(f"{f['label']}: {a} v {c}. Brooms up!", "info")
    return RT_GEN


def step_quidditch():
    """One tick. Returns False once the match is over."""
    now = time.time()
    if Q["matchState"] == "countdown":
        if now < Q["startsAt"]:
            return True
        Q["matchState"] = "live"
        say("And they're away!", "info")
    if Q["matchState"] != "live":
        return False

    score_before = dict(Q["score"])

    # --- players
    for pid, b in Q["bodies"].items():
        if b["stun"] > now:
            b["vx"] *= 0.86
            b["vy"] *= 0.86
        else:
            inp = INPUT.get(pid) or {}
            try:
                dx, dy = float(inp.get("dx", 0) or 0), float(inp.get("dy", 0) or 0)
            except (TypeError, ValueError):
                dx = dy = 0.0
            m = math.hypot(dx, dy)
            if m > 1:
                dx, dy = dx / m, dy / m
            if m > 0.05:
                b["fx"], b["fy"] = dx, dy
            b["vx"] += dx * ACCEL * DT
            b["vy"] += dy * ACCEL * DT
        b["vx"] *= DRAG
        b["vy"] *= DRAG
        sp = math.hypot(b["vx"], b["vy"])
        if sp > MAX_SPEED:
            b["vx"] *= MAX_SPEED / sp
            b["vy"] *= MAX_SPEED / sp
        b["x"] = min(FIELD_W - 40, max(40, b["x"] + b["vx"] * DT))
        b["y"] = min(FIELD_H - 40, max(40, b["y"] + b["vy"] * DT))

    # --- quaffle
    qf = Q["quaffle"]
    qf["cool"] = max(0.0, qf["cool"] - DT)
    if qf["carrier"] is not None:
        c = Q["bodies"].get(qf["carrier"])
        if not c or c["stun"] > now:
            qf["carrier"] = None
        else:
            qf["x"] = c["x"] + c["fx"] * 34
            qf["y"] = c["y"] + c["fy"] * 34
            qf["vx"] = qf["vy"] = 0.0
    else:
        qf["x"] += qf["vx"] * DT
        qf["y"] += qf["vy"] * DT
        qf["vx"] *= QUAFFLE_DRAG
        qf["vy"] *= QUAFFLE_DRAG
        if qf["x"] < 30 or qf["x"] > FIELD_W - 30:
            qf["vx"] *= -0.6
            qf["x"] = min(FIELD_W - 30, max(30, qf["x"]))
        if qf["y"] < 30 or qf["y"] > FIELD_H - 30:
            qf["vy"] *= -0.6
            qf["y"] = min(FIELD_H - 30, max(30, qf["y"]))
        for side in (0, 1):
            scored = False
            for (hx, hy, hr) in hoops(side):
                if math.hypot(qf["x"] - hx, qf["y"] - hy) < hr * 0.8:
                    scorer = Q["houses"][1] if side == 0 else Q["houses"][0]
                    Q["score"][scorer] = Q["score"].get(scorer, 0) + GOAL_POINTS
                    thrower = qf.get("last")
                    tname = PLAYERS.get(thrower, {}).get("name") if thrower else None
                    if tname and NAME_TO_HOUSE.get(tname.lower()) == scorer:
                        bump(tname, "goals")
                        say(f"GOAL — {tname} puts it through for {scorer}!", "goal")
                    else:
                        say(f"GOAL for {scorer}!", "goal")
                    flash("goal", scorer)
                    qf.update({"x": FIELD_W / 2, "y": FIELD_H / 2, "vx": 0.0, "vy": 0.0,
                               "carrier": None, "cool": 0.6, "last": None})
                    scored = True
                    break
            if scored:
                break
        if qf["carrier"] is None and qf["cool"] <= 0:
            best, bestd = None, 1e9
            for pid, b in Q["bodies"].items():
                if b["stun"] > now:
                    continue
                d = math.hypot(b["x"] - qf["x"], b["y"] - qf["y"])
                if d < CATCH_R and d < bestd:
                    best, bestd = pid, d
            if best is not None:
                qf["carrier"] = best
                nm = PLAYERS.get(best, {}).get("name")
                if nm:
                    say(f"{nm} takes the Quaffle!", "catch")

    # --- bludgers
    for bl in Q["bludgers"]:
        bl["x"] += bl["vx"] * DT
        bl["y"] += bl["vy"] * DT
        if bl["x"] < 40 or bl["x"] > FIELD_W - 40:
            bl["vx"] *= -1
            bl["x"] = min(FIELD_W - 40, max(40, bl["x"]))
        if bl["y"] < 40 or bl["y"] > FIELD_H - 40:
            bl["vy"] *= -1
            bl["y"] = min(FIELD_H - 40, max(40, bl["y"]))
        for pid, b in Q["bodies"].items():
            if b["stun"] > now:
                continue
            if math.hypot(b["x"] - bl["x"], b["y"] - bl["y"]) < BLUDGER_R + 18:
                b["stun"] = now + STUN_SECONDS
                b["vx"] = bl["vx"] * 0.7
                b["vy"] = bl["vy"] * 0.7
                if qf["carrier"] == pid:
                    qf["carrier"] = None
                    qf["vx"], qf["vy"] = bl["vx"] * 0.5, bl["vy"] * 0.5
                    qf["cool"] = 0.5
                nm = PLAYERS.get(pid, {}).get("name")
                say(f"BLUDGER! {nm} is knocked off the play!" if nm else "BLUDGER!", "bludger")
                flash("bludger", b["house"])

    # --- snitch
    remaining = (Q["endsAt"] or now) - now
    if not Q["snitchOut"] and remaining <= SNITCH_AT:
        Q["snitchOut"] = True
        say(f"THE GOLDEN SNITCH IS OUT — {SNITCH_POINTS} to whoever catches it!", "snitch_out")
        flash("snitch_out")
    if Q["snitchOut"]:
        s = Q["snitch"]
        near, nd = None, 1e9
        for pid, b in Q["bodies"].items():
            d = math.hypot(b["x"] - s["x"], b["y"] - s["y"])
            if d < nd:
                near, nd = b, d
        ax = ay = 0.0
        if near and nd < 320:
            ax = (s["x"] - near["x"]) / max(1.0, nd) * 520
            ay = (s["y"] - near["y"]) / max(1.0, nd) * 520
        s["vx"] += (ax + random.uniform(-260, 260)) * DT
        s["vy"] += (ay + random.uniform(-260, 260)) * DT
        sp = math.hypot(s["vx"], s["vy"])
        if sp > 400:
            s["vx"] *= 400 / sp
            s["vy"] *= 400 / sp
        s["x"] += s["vx"] * DT
        s["y"] += s["vy"] * DT
        if s["x"] < 60 or s["x"] > FIELD_W - 60:
            s["vx"] *= -1
            s["x"] = min(FIELD_W - 60, max(60, s["x"]))
        if s["y"] < 60 or s["y"] > FIELD_H - 60:
            s["vy"] *= -1
            s["y"] = min(FIELD_H - 60, max(60, s["y"]))
        for pid, b in Q["bodies"].items():
            if b["stun"] > now:
                continue
            if math.hypot(b["x"] - s["x"], b["y"] - s["y"]) < SNITCH_R + 20:
                house = b["house"]
                Q["score"][house] = Q["score"].get(house, 0) + SNITCH_POINTS
                nm = PLAYERS.get(pid, {}).get("name")
                bump(nm, "snitch")
                say(f"{nm} CATCHES THE SNITCH! That's the match!" if nm else "SNITCH CAUGHT!", "snitch")
                flash("snitch", house)
                finish_match()
                return False

    # --- golden goal: in a knockout, the first score after full time wins it
    if Q["golden"] and Q["score"] != score_before:
        finish_match()
        return False

    if remaining <= 0:
        a, c = Q["houses"]
        f = fx(Q["fixture"])
        level = Q["score"].get(a, 0) == Q["score"].get(c, 0)
        if level and f and f["stage"] != "league":
            if not Q["golden"]:
                Q["golden"] = True
                say("Level at full time — GOLDEN GOAL! The next score wins it.", "snitch_out")
                flash("golden")
            elif remaining <= -GOLDEN_MAX:
                finish_match(coin=True)
                return False
            return True
        finish_match()
        return False
    return True


def quid_act(pid: int):
    """Space / tap: throw if carrying, otherwise a short grab lunge."""
    if Q["matchState"] != "live":
        return
    b = Q["bodies"].get(pid)
    if not b or b["stun"] > time.time():
        return
    qf = Q["quaffle"]
    if qf["carrier"] == pid:
        fx_, fy_ = b["fx"], b["fy"]
        m = math.hypot(fx_, fy_) or 1.0
        qf["carrier"] = None
        qf["last"] = pid
        qf["x"] = b["x"] + fx_ / m * 40
        qf["y"] = b["y"] + fy_ / m * 40
        qf["vx"] = fx_ / m * THROW_SPEED + b["vx"] * 0.3
        qf["vy"] = fy_ / m * THROW_SPEED + b["vy"] * 0.3
        qf["cool"] = 0.45
        bump(PLAYERS.get(pid, {}).get("name"), "throws")
    else:
        b["vx"] += b["fx"] * 240
        b["vy"] += b["fy"] * 240


def finish_match(coin: bool = False, abandoned: bool = False):
    """Writes the result into the tournament. `abandoned` (host pressed
    'Abandon') throws the match away so it can be replayed."""
    f = fx(Q["fixture"])
    if not f or Q["matchState"] == "done":
        return
    Q["matchState"] = "done"
    if abandoned:
        say("Match abandoned — it will be replayed.", "info")
        return
    a, c = Q["houses"]
    sa, sc = Q["score"].get(a, 0), Q["score"].get(c, 0)
    knockout = f["stage"] != "league"
    note = None
    if sa > sc:
        winner = a
    elif sc > sa:
        winner = c
    elif not knockout:
        winner = None
        say("Full time — honours even. A point each.", "info")
    else:
        winner = random.choice([a, c])
        note = "coin toss"
        say(f"Still level — {winner} win it on the toss of a Galleon.", "info")
    if Q["golden"] and not note:
        note = "golden goal"
    f["result"] = {"score": {a: sa, c: sc}, "winner": winner, "at": time.time(),
                   "note": note, "snitch": next((e["text"] for e in Q["events"] if e["kind"] == "snitch"), None)}
    for nm in Q["played"]:
        bump(nm, "games")
    resolve_knockouts()
    save_tournament()


# ===========================================================================
# Realtime loop
# ===========================================================================
async def rt_loop(gen: int):
    while True:
        await asyncio.sleep(DT)
        async with LOCK:
            if gen != RT_GEN:
                return
            alive = step_quidditch()
            if alive:
                await broadcast_frame()
            else:
                await broadcast_frame()
                await broadcast()
                return


# ===========================================================================
# Host + player actions
# ===========================================================================
def played_count(t) -> int:
    return sum(1 for f in (t or {}).get("fixtures", []) if f.get("result"))


async def host_action(action: str, payload: dict):
    global T, RT_GEN
    if action == "start_match":
        gen = start_match(str(payload.get("id", "")))
        if gen:
            asyncio.create_task(rt_loop(gen))

    elif action == "end_match":                 # blow the whistle early; the score stands
        if Q["matchState"] in ("countdown", "live"):
            RT_GEN += 1
            finish_match()

    elif action == "abandon_match":             # throw it away; replay later
        if Q["matchState"] in ("countdown", "live"):
            RT_GEN += 1
            finish_match(abandoned=True)

    elif action == "close_result":
        if Q["matchState"] == "done":
            Q["matchState"] = "idle"

    elif action == "redraw":
        if not any(played(f) for f in T["fixtures"]) and Q["matchState"] not in ("countdown", "live"):
            guests = T.get("guests") or {}
            T = new_tournament()
            T["guests"] = guests
            save_tournament()

    elif action == "set_result":                # manual entry / correction
        f = fx(str(payload.get("id", "")))
        try:
            sa, sb = int(payload.get("a")), int(payload.get("b"))
        except (TypeError, ValueError):
            sa = sb = None
        if f and f.get("a") and f.get("b") and sa is not None and sa >= 0 and sb >= 0 \
                and not (Q["matchState"] in ("countdown", "live") and Q["fixture"] == f["id"]):
            if sa == sb and f["stage"] != "league":
                w = payload.get("winner")
                winner = w if w in (f["a"], f["b"]) else None
                if not winner:
                    await broadcast()
                    return
            else:
                winner = f["a"] if sa > sb else (f["b"] if sb > sa else None)
            f["result"] = {"score": {f["a"]: sa, f["b"]: sb}, "winner": winner, "at": time.time(),
                           "note": "entered by host", "snitch": None}
            resolve_knockouts()
            save_tournament()

    elif action == "clear_result":
        f = fx(str(payload.get("id", "")))
        if f and played(f):
            # clearing a result also clears anything downstream that depended on it
            f["result"] = None
            order = ["QF1", "QF2", "SF", "F"]
            if f["stage"] == "league":
                for k in order:
                    fx(k)["result"] = None
            elif f["id"] in ("QF1", "QF2"):
                for k in ("SF", "F"):
                    fx(k)["result"] = None
            elif f["id"] == "SF":
                fx("F")["result"] = None
            resolve_knockouts()
            save_tournament()

    elif action == "restore":
        # The host's browser hands back its copy after a server restart wiped
        # the disk. Only ever accepted if it knows about MORE results.
        cand = payload.get("tournament")
        if isinstance(cand, dict) and isinstance(cand.get("fixtures"), list) \
                and played_count(cand) > played_count(T) and Q["matchState"] not in ("countdown", "live"):
            T = cand
            T.setdefault("stats", {})
            apply_dates(T)
            for g, h in (T.get("guests") or {}).items():
                if h in HOUSES:
                    GUESTS[g] = h
                    NAME_TO_HOUSE[g.lower()] = h
            resolve_knockouts()
            save_tournament()

    await broadcast()


async def player_action(pid: int, action: str, payload: dict):
    if action == "move":
        INPUT[pid] = {"dx": payload.get("dx", 0), "dy": payload.get("dy", 0)}
    elif action == "act":
        quid_act(pid)


# ===========================================================================
# WebSocket + HTTP
# ===========================================================================
async def ws_endpoint(websocket: WebSocket):
    role = websocket.query_params.get("role", "player")
    name = websocket.query_params.get("name")
    pin = websocket.query_params.get("pin")
    await websocket.accept()

    canonical, house, pid = None, None, None
    if role == "host" and pin != HOST_PIN:
        await websocket.send_text(json.dumps({"type": "error", "message": "Wrong host PIN."}))
        await websocket.close()
        return
    if role not in ("host", "player", "watch"):
        role = "watch"
    async with LOCK:
        if role == "player":
            canonical, house = resolve_name(name)
            if not canonical and websocket.query_params.get("guest") == "1":
                canonical, house = register_guest(name)
            if not canonical:
                msg = ("Name not recognised. Pick your name from the list"
                       + (", or join as a guest." if ALLOW_GUESTS else "."))
                await websocket.send_text(json.dumps({"type": "error", "message": msg}))
                await websocket.close()
                return
            pid = pid_for(canonical)
            PLAYERS[pid] = {"name": canonical, "house": house, "ws": websocket}
            # late arrivals join a match already in progress
            if Q["matchState"] in ("countdown", "live") and house in Q["houses"] and pid not in Q["bodies"]:
                place_body(pid, house)
        CONNECTIONS[websocket] = {"role": role, "name": canonical, "house": house, "pid": pid}
        await websocket.send_text(json.dumps({"type": "welcome", "role": role, "name": canonical,
                                              "house": house, "pid": pid}))
        await broadcast()
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            mtype = msg.get("type")
            async with LOCK:
                if mtype == "host_action" and role == "host":
                    await host_action(msg.get("action"), msg.get("payload") or {})
                elif mtype == "player_action" and role == "player" and canonical:
                    await player_action(pid, msg.get("action"), msg.get("payload") or {})
    except Exception:
        pass
    async with LOCK:
        drop_connection(websocket)
        try:
            await broadcast()
        except Exception:
            pass


_INDEX_PATH = os.path.join(_HERE, "index.html")


async def index(request):
    with open(_INDEX_PATH, encoding="utf-8") as fh:
        return HTMLResponse(fh.read())


async def api_names(request):
    return JSONResponse({"names": ALL_NAMES + sorted(GUESTS), "allowGuests": ALLOW_GUESTS})


async def api_tournament(request):
    return JSONResponse({"tournament": T, "standings": standings()})


async def health(request):
    return JSONResponse({"ok": True})


app = Starlette(routes=[
    Route("/", index),
    Route("/api/names", api_names),
    Route("/api/tournament", api_tournament),
    Route("/healthz", health),
    WebSocketRoute("/ws", ws_endpoint),
])

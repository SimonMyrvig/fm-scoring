"""Score Football Manager players and staff from transcribed screenshots, and write the pages.

    python3 score.py                  score the active save (config.toml) -> out/<save>/*.html
    python3 score.py --open [PAGE]    ...then open a page in the browser (default: last)
    python3 score.py --save NAME      score another save
    python3 score.py init             first-time setup: config.toml and a save
    python3 score.py screenshots      list the newest screenshots in config.toml's screenshots_dir
    python3 score.py share-leagues    copy the save's latest league searches to leagues/ (public), names anonymised
    python3 score.py import           read the managed club's players and staff from the save file (save.toml's save_file)
                                      with fmsave, instead of screenshots; then score

Reads saves/<save>/obs/<YYYY-MM-DD>_<source>_<view>.csv (players) and saves/<save>/staff/<YYYY-MM-DD>_<source>.csv,
scores them with weights/<save.toml's weights>.toml, and writes one page per entry in PAGES.
"""
import argparse
import csv
import datetime
import functools
import html
import json
import math
import platform
import re
import subprocess
import sys
import time
import tomllib
import webbrowser
from collections import Counter
from operator import itemgetter
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG = ROOT / "config.toml"
PAGES = ["squad", "players", "last", "staff", "last_staff", "charts", "xi", "targets", "search", "tactics"]  # keys 1-9, then 0, in this order
PAGE_LABELS = {"last": "latest", "last_staff": "latest staff", "xi": "best XI"}  # nav labels that differ from the page's name (squad: save.toml's short_name)
TILE_PAGES = ("xi", "targets", "search")  # pages of tiles (template.html renderTiles), no table
CHANGES_DAYS = 28  # page 3 without screenshots: the squad's changes against their observation at least this many days before the latest
META = {"Name", "Club", "Age", "Left Foot", "Wage", "Transfer Value", "Loan", "Minutes", "Rating", "Division"}  # every other column is an attribute
STAFF_META = {"Name", "Club", "Age", "Job", "Personality"}
LEFT_FOOTED = {"Fairly Strong", "Strong", "Very Strong"}
PARTIAL_SQUAD = re.compile(r"-(u\d+s?|reserves|first-team)$")  # source of a youth/reserve/first-team squad screen: not the whole club
YOUTH_TEAM = re.compile(r"-(u\d+)s?$")  # a youth squad screen's team: "u18" from "my-club-u18s"
SEARCH_MIN_WEIGHT = 2  # attributes weighted below this are left out of the filters page's search minimums
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
LAST_BATCHES = 3  # the last and last_staff pages cycle through this many recent batches (b / B)
LEAGUES = ROOT / "leagues"  # shared league searches, names anonymised: the charts page's divisions a save hasn't searched
MIN_DIVISION = 20  # a division needs this many players from league searches to count as searched (charts.html: the same)



def load_toml(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


def money(text):
    """'£1.5K p/w' -> 1500.0, '€2.1M' -> 2100000.0; None for N/A or blank. Any currency symbol."""
    m = re.match(r"\D*?([\d.]+)\s*([KMB]?)", text.strip(), re.I)
    return float(m.group(1)) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()] if m else None


XI_ROLE_TOTAL = 9  # a slot's roles together add this much on top of its position weights (sum ~31-38, so the match-engine attributes stay the main driver): split between the roles (XI_IN_POSSESSION), then evenly over each role's key attributes
XI_IN_POSSESSION = 2 / 3  # of that, the in-possession role's share when a slot has two roles (in possession first, then out): in possession matters more. A slot with one role gets it all


def weighted(attrs, groups):
    """Each group's Σ(attribute × weight) / Σ(weights), for the groups whose attributes are all known."""
    return {key: sum(attrs[a] * x for a, x in w.items()) / sum(w.values())
            for key, w in groups.items() if all(a in attrs for a in w)}


def role_weights(w, pos, roles):
    """A position's weights plus XI_ROLE_TOTAL for the slot, split between `roles` (the first, in possession, takes XI_IN_POSSESSION of it; a single role takes all) and then evenly over each role's key attributes (the weights file's [roles])."""
    out = dict(w["gk"] if pos == "GK" else w["outfield"][pos])
    shares = [1.0] if len(roles) == 1 else [XI_IN_POSSESSION] + [(1 - XI_IN_POSSESSION) / (len(roles) - 1)] * (len(roles) - 1)
    for role, share in zip(roles, shares):
        keys = w.get("roles", {})[role]
        for a in keys:
            out[a] = out.get(a, 0) + XI_ROLE_TOTAL * share / len(keys)
    return out


def curve_value(points, x):
    """An attribute's win-rate value at level x: straight lines through (1, 6, 12, 18) = (*points[:2], 0, points[2])."""
    (x0, y0), (x1, y1) = ((1, points[0]), (6, points[1])) if x < 6 else ((6, points[1]), (12, 0)) if x < 12 else ((12, 0), (18, points[2]))
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def curve_scores(attrs, w):
    """Each [curve_scores.<label>]: Σ(curve value × weight/5) over the known attributes, as the level at which a player
    with all of them equal would be worth the same. Attributes not observed are left out."""
    out = {}
    for label, prof in w.get("curve_scores", {}).items():
        m = {a: prof.get(a, 5) / 5 for a in w["curve"] if a in attrs and prof.get(a, 5)}
        total = sum(x * curve_value(w["curve"][a], attrs[a]) for a, x in m.items())
        lo, hi = 1.0, 20.0
        for _ in range(30):  # the total rises with the level: bisect for it
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if sum(x * curve_value(w["curve"][a], mid) for a, x in m.items()) < total else (lo, mid)
        if m:
            out[label] = lo
    return out


def win_score(attrs, w):
    """%win: Σ [win] value at the player's level over their observed attributes (None without a [win] table)."""
    return sum(curve_value(pts, attrs[a]) for a, pts in w["win"].items() if a in attrs) if w.get("win") else None


PTS_LEVELS = (1, 8, 12, 16, 20)


def pts_value(points, x):
    """A keeper attribute's points per season at level x: straight lines through (1, 8, 12, 16, 20) = (*points[:2], 0, *points[2:])."""
    ys = (*points[:2], 0, *points[2:])
    i = next(i for i in range(1, 4) if x < PTS_LEVELS[i]) if x < 16 else 4
    (x0, y0), (x1, y1) = (PTS_LEVELS[i - 1], ys[i - 1]), (PTS_LEVELS[i], ys[i])
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def pts_score(attrs, w):
    """Keeper pts: Σ [gk_pts] value at the keeper's level over their observed attributes (None without a [gk_pts] table)."""
    return sum(pts_value(pts, attrs[a]) for a, pts in w["gk_pts"].items() if a in attrs) if w.get("gk_pts") else None


def timeline(dates):
    """(date, snapshot, attributes known by then), oldest first: each attribute carries forward until re-observed."""
    attrs = {}
    for date in sorted(dates):
        attrs.update(dates[date]["attrs"])
        yield date, dates[date], dict(attrs)


def read_rows(folder):
    """(path, row) for every CSV row in a folder (or one file), oldest file first."""
    for path in [folder] if folder.is_file() else sorted(folder.glob("*.csv")) if folder.exists() else []:
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                yield path, row


# --- players ---

def load_players(obs_dir, aliases=None):
    """Every observation row, grouped by player name (truncated names via `aliases` to the full one) and then game date;
    plus each file's date, source and clubs."""
    players, files = {}, {}
    for path, row in read_rows(obs_dir):
        row["Name"] = (aliases or {}).get(row["Name"], row["Name"])
        date, source, view = path.stem[:10], path.stem[11:].rsplit("_", 1)[0], path.stem.rsplit("_", 1)[1]
        files.setdefault(path.name, {"date": date, "source": source, "clubs": set()})["clubs"].add(row["Club"])
        p = players.setdefault(row["Name"], {"keeper": False, "files": set(), "dates": {}})
        p["keeper"] |= view == "gk"  # anyone in a GK view is a keeper
        p["files"].add(path.name)
        snap = p["dates"].setdefault(date, {"attrs": {}})
        snap.update(club=row["Club"], age=int(row["Age"]))
        if row.get("Left Foot"):
            snap["leftFoot"] = row["Left Foot"]
        if row.get("Wage"):
            snap["wage"] = money(row["Wage"])
        if row.get("Transfer Value"):
            lo, _, hi = row["Transfer Value"].partition(" - ")
            snap["value"] = (money(lo), money(hi or lo))
        if "Loan" in row:  # squad screens only: "in" (blue name), "out" (red name), "trial" (yellow name) or blank
            snap["loan"] = row["Loan"] or None
        if row.get("Division"):  # league searches; minutes and rating once the season's started (blank in the off-season)
            snap["division"] = row["Division"]
        if row.get("Rating"):
            snap.update(minutes=int(row["Minutes"]), rating=float(row["Rating"]))
        snap["attrs"].update({k: int(v) for k, v in row.items() if k not in META and v})  # blank = unreadable
    return players, files


def player_row(name, p, w):
    """A player's latest state, plus their history: one entry per observation date."""
    positions = {"GK": w["gk"]} if p["keeper"] else w["outfield"]
    ages = sorted(int(a) for a in w["age_benchmark"])
    known = {"leftFoot": None, "wage": None, "value": (None, None), "loan": None}
    history = []
    for date, snap, attrs in timeline(p["dates"]):
        known.update({k: v for k, v in snap.items() if k in known})
        scores = weighted(attrs, positions)
        if not scores:  # e.g. seen before the views showed every attribute the weights need: history starts once it can score
            continue
        best = max(scores, key=scores.get)
        bench = w["age_benchmark"][str(min(max(snap["age"], ages[0]), ages[-1]))]
        history.append({"date": date, "club": snap["club"], "age": snap["age"], "leftFoot": known["leftFoot"],
                        **scores, **({} if p["keeper"] else curve_scores(attrs, w)), "win": None if p["keeper"] else win_score(attrs, w),
                        "pts": pts_score(attrs, w) if p["keeper"] else None, "best": best, "score": scores[best], "vsAge": scores[best] / bench,
                        "minutes": snap.get("minutes"), "rating": snap.get("rating"), "division": snap.get("division"),
                        "attrs": attrs})
    if not history or history[-1]["date"] != max(p["dates"]):
        raise SystemExit(f"{name}: not enough attributes to score any position on {max(p['dates'])}")
    latest = history[-1]
    return {
        "name": name,
        **{k: v for k, v in latest.items() if k not in ("date", "leftFoot", "attrs")},  # rating: latest observation only
        "left": None if known["leftFoot"] is None else "yes" if known["leftFoot"] in LEFT_FOOTED else "no",
        "loan": known["loan"], "wage": known["wage"], "valueLo": known["value"][0], "value": known["value"][1],  # value sorts on the top of FM's range
        "history": history,
    }


# Which FM positions a weights position needs (keep in step with template.html's POS_FM): a player can play a weights position
# when FM rates him at least ACCOMPLISHED (15) in one of them. Best, score and vs Age count only those (positions: FM_POSITIONS' letters).
POS_FM = {"GK": ["gk"], "CB": ["dc"], "FB": ["dl", "dr"], "WB": ["wbl", "wbr"], "6": ["dm"], "8": ["mc"], "wing": ["ml", "mr", "aml", "amr"], "10": ["amc"], "9": ["stc"]}
PLAYABLE = 15


def can_play(key, pos):
    """True when `pos` (FM's ratings, one letter each) rates a FM position of weights position `key` at PLAYABLE or more; True with no ratings or no mapping."""
    if not pos or len(pos) < 15 or key not in POS_FM:
        return True
    return any(ord(pos[FM_POSITIONS.index(f)]) - 64 >= PLAYABLE for f in POS_FM[key])


def playable_best(scores, pos):
    """(best position, off): the highest score among positions the player can play; if none, the highest of all and off = True."""
    ok = [k for k in scores if can_play(k, pos)]
    if ok:
        return max(ok, key=scores.get), False
    return max(scores, key=scores.get), True


def set_best(r, w):
    """Recompute an outfield row's best / score / vsAge (and its latest history entry) from its `pos`, once attached. Keepers unchanged."""
    if r.get("keeper") or not r.get("pos"):
        return
    ages = sorted(int(a) for a in w["age_benchmark"])
    for o in (r, *r["history"]):  # the row, then every history entry (each at its own age), by the player's current positions
        scores = {k: o[k] for k in w["outfield"] if o.get(k) is not None}
        if not scores:
            continue
        best, off = playable_best(scores, r["pos"])
        bench = w["age_benchmark"][str(min(max(o["age"], ages[0]), ages[-1]))]
        o.update(best=best, score=scores[best], vsAge=scores[best] / bench, bestOff=off)


POS_TITLES = {"GK": "goalkeeper", "FB": "full-back", "WB": "wing-back", "CB": "centre-back", "6": "defensive midfielder", "8": "central midfielder",
              "wing": "winger", "10": "attacking midfielder", "9": "striker", "WB/6": "wing-back / defensive midfielder"}  # column tooltips


def player_cols(w, with_club, with_rating=None):
    with_rating = with_club if with_rating is None else with_rating
    wage = {"key": "wage", "label": "Wage", "num": True, "fmt": "money"}
    club = [{"key": "club", "label": "Club"}, wage, {"key": "value", "label": "Value", "num": True, "fmt": "range"}]
    return [
        {"key": "name", "label": "Player"},
        *(club if with_club else []),
        {"key": "age", "label": "Age", "num": True},
        *([] if with_club else [wage]),
        {"key": "left", "label": "Left", "fmt": "yesno", "title": "left-footed: Fairly Strong or better with the left foot"},
        *({"key": p, "label": p, "num": True, "fmt": "f1", "title": POS_TITLES.get(p, "")} for p in ["GK", *w["outfield"]]),  # curve scores: computed, not shown
        *([{"key": "win", "label": "%win", "num": True, "fmt": "win",
                                                  "title": "how much a whole team of this player would change win rate, in points; 0 = average"}] if w.get("win") else []),
        *([{"key": "pts", "label": "GKpts", "num": True, "fmt": "pts",
                                                  "title": "league points a season a keeper like this adds against an average (level-12) keeper"}] if w.get("gk_pts") else []),  # keepers only
        {"key": "best", "label": "Best", "title": "the position where this player scores highest"},
        {"key": "vsAge", "label": "vs Age", "num": True, "fmt": "pct", "title": "best score against the benchmark for their age; 100% = on track for their age"},
        *([{"key": "rating", "label": "Rating", "num": True, "fmt": "f2"},
           {"key": "minutes", "label": "Mins", "num": True}] if with_rating else []),
    ]


def filters(squad, w):
    """Per position: the squad's best (top 3 outfield, top 1 GK) and suggested FM search minimums."""
    out = []
    for pos, pw in {"GK": w["gk"], **w["outfield"]}.items():
        ranked = sorted((r for r in squad if r.get(pos) is not None), key=lambda r: -r[pos])[:1 if pos == "GK" else 3]
        if not ranked:
            continue
        rows = []
        for attr, weight in sorted(pw.items(), key=lambda kv: -kv[1]):
            values = [r["history"][-1]["attrs"][attr] for r in ranked]
            rows.append({"attr": attr, "weight": weight, "values": values,
                         "min": int(sum(values) / len(values) + 0.5) if weight >= SEARCH_MIN_WEIGHT else None})
        out.append({"pos": pos, "rows": rows,
                    "players": [{"name": r["name"], "age": r["age"], "score": r[pos]} for r in ranked]})
    return out


# Attributes the charts page plots by position
CHART_ATTRS = ["Acceleration", "Pace", "Stamina", "Strength", "Jumping Reach", "Anticipation", "Concentration"]


CORE, CORE_GK = 18, 3  # the charts page's by-position strips, and the filters page's division medians: each club's first team


def mark_core(players):
    """Flag each club's first team (`core`): its top CORE outfield players by %win and top CORE_GK keepers by GKpts, not
    its whole squad, youth included. The managed club's squad counts as one club. Returns players."""
    clubs = {}
    for p in players:
        clubs.setdefault(None if p["squad"] else p["club"], []).append(p)
    for ps in clubs.values():
        for key, n in (("win", CORE), ("pts", CORE_GK)):
            for p in sorted((p for p in ps if p.get(key) is not None), key=lambda p: -p[key])[:n]:
                p["core"] = True
    return players


def division_medians(chart):
    """The filters page's %win tile: each division's median of every CHART_ATTRS attribute over its clubs' core outfield
    players (as the charts page's strips), then the managed club's. None without a division."""
    per = {}
    for p in chart["players"]:
        if p.get("core") and p["win"] is not None:
            per.setdefault(chart["managed"] if p["squad"] else p["division"], []).append(p)
    divs = sorted(d for d, ps in per.items() if d != chart["managed"] and len(ps) >= MIN_DIVISION)
    if not divs:
        return None
    cols = [*divs, *([chart["managed"]] if chart["managed"] in per else [])]
    def median(vs):
        vs = sorted(vs)
        return None if not vs else vs[len(vs) // 2] if len(vs) % 2 else (vs[len(vs) // 2 - 1] + vs[len(vs) // 2]) / 2
    return {"medians": True, "pos": "%win filter", "title": f"division medians · each club's top {CORE} outfield by %win",
            "cols": [{"name": c.replace("Sky Bet ", ""), "n": len(per[c]), "squad": c == chart["managed"]} for c in cols],
            "rows": [{"attr": a, "values": [median([p[a] for p in per[c] if p.get(a) is not None]) for c in cols]} for a in CHART_ATTRS]}


def divisions(rows):
    """Divisions with a league-wide search among these players: a few stray players from other searches don't make one."""
    counts = {}
    for r in rows:
        if r["division"]:
            counts[r["division"]] = counts.get(r["division"], 0) + 1
    return {d for d, n in counts.items() if n >= MIN_DIVISION}


def charts(rows, squad, w, cfg):
    """Players whose latest observation is a league search (one per division), plus the squad; then leagues/'s
    shared searches (`ref`) for any division the save hasn't searched itself."""
    own = divisions(rows)
    shared = [player_row(n, p, w) for f in sorted(LEAGUES.glob("*.csv")) for n, p in load_players(f)[0].items()]  # each file alone:
    # its names ("Arsenal 1") aren't the same players as another file's
    out = []
    for r, mine, ref in [*((r, False, False) for r in rows if r["division"] is not None and r not in squad), *((r, True, False) for r in squad),
                         *((r, False, True) for r in shared if r["division"] not in own)]:
        attrs = r["history"][-1]["attrs"]
        out.append({"name": r["name"], "club": r["club"], "division": r["division"], "age": r["age"], "squad": mine, "ref": ref, "wage": r["wage"],
                    "rating": r["rating"], "minutes": r["minutes"], "best": r["best"], "win": r["win"], "pts": r.get("pts"),
                    "scores": {p: r[p] for p in ["GK", *w["outfield"]] if r.get(p) is not None},
                    **{a: attrs.get(a) for a in CHART_ATTRS}})
    return {"positions": [*w["outfield"], "GK"], "players": mark_core(out),
            "managed": cfg["managed_club"], "division": cfg.get("division")}


# --- the players page from the save: every player in the game ---

WORLD_SHARDS = 128  # the history overlay loads one of these files (players whose uid % 128 = n) when it opens


def world_files(save_dir):
    return sorted(p for p in (save_dir / "world").glob("*.csv.gz") if not p.name.endswith("_staff.csv.gz"))  # the staff files are beside them


@functools.cache  # the players page, the charts page and the squad's positions each read the latest one
def read_world(path):
    """(attribute names, rows as dicts) from one world/<date>.csv.gz."""
    import gc, gzip
    gc.disable()  # 8M small objects, none garbage: the collector only slows this down (2x)
    try:
        with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
            reader = csv.reader(f)  # zip into dicts ourselves: csv.DictReader is twice as slow on 128k rows
            header = next(reader)
            return [k for k in header if k not in WORLD_META], [dict(zip(header, row)) for row in reader]
    finally:
        gc.enable()


class _Letters(dict):
    """An attribute's CSV text -> its letter (1–20 -> A–T, blank -> -)."""
    def __missing__(self, text):
        self[text] = letter = chr(64 + int(text))
        return letter


LETTERS = _Letters({"": "-"})


def attr_string(row, attrs):
    """A player's attributes as one letter each (1–20 -> A–T, unknown -> -): the page decodes them and scores in the browser."""
    return "".join(map(LETTERS.__getitem__, [row[a] for a in attrs]))


@functools.cache  # the players page and the history both want the latest file's
def world_strings(path):
    """attr_string for each row of read_world(path), in its order."""
    attrs, rows = read_world(path)
    pick = itemgetter(*attrs) if len(attrs) > 1 else lambda r: (r[attrs[0]],)
    get = LETTERS.__getitem__
    return ["".join(map(get, pick(r))) for r in rows]


# Persuadable: would a player consider a transfer to the managed club (FM's "Player's interest: Transfer only, Persuadable")?
# Fitted 2030-03-14 in a League One save (club reputation 4,789) on the 817 players at English and Scottish clubs earning
# ≥ £3.45K p/w under the cap, 131 of them persuadable; ambition, loyalty, contract length and age added nothing. Out of
# sample, its expected count over the whole save was 8,624 against FM's 7,697. Refit it as more such searches come in.
PERSUADE_CAP = 1.2  # no one with a current reputation above this × the managed club's was persuadable (0 of 959)
PERSUADE_MODEL = {"const": -0.87, "club_rep": -1.13, "rep": -3.02, "club_below": 2.20}  # reputations: per 1,000 above the managed club's
PERSUADE_STATUS = {"surplus": 3.01, "fringe": 1.59, "squad": 0.41, "key": 0, "star": -1.98, "young": -1.82}
PERSUADE_LOAN = -1.80  # out on loan
STATUS_GROUP = {"surplus_to_requirements": "surplus", "squad_player": "squad", "star_player": "star",
                **dict.fromkeys(["fringe_player", "impact_sub", "backup", "emergency_backup", "goalkeeper_emergency_backup",
                                 "cup_goalkeeper", "domestic_cup_goalkeeper"], "fringe"),
                **dict.fromkeys(["breakthrough_prospect", "future_prospect", "youngster", "b_team_regular"], "young")}  # else key


def home_nations(my_div):
    """The nations whose clubs the persuadable model covers: the managed club's (England's saves: England and Scotland,
    where it was fitted)."""
    nat = my_div[:3]
    return {"ENG", "SCO"} if nat in ("ENG", "SCO", "") else {nat}


def persuadable(r, my_rep, home=("ENG", "SCO")):
    """The chance (0–1) a player at another club would consider a transfer to a club of reputation my_rep; 0 above the
    cap. None (unknown) for free agents, at a club outside the home nations (home_nations: where the model was fitted),
    or where their club's reputation isn't known."""
    if not r["club"] or not my_rep:
        return None
    if r["div"][:3] not in home:
        return None
    rep = int(r["rep"] or 0)
    if rep > PERSUADE_CAP * my_rep:
        return 0.0
    if not r.get("club_rep"):
        return None
    club_rep = int(r["club_rep"])
    m = PERSUADE_MODEL
    x = (m["const"] + m["club_rep"] * (club_rep - my_rep) / 1000 + m["rep"] * (rep - my_rep) / 1000
         + (m["club_below"] if club_rep < my_rep - 100 else 0)
         + PERSUADE_STATUS[STATUS_GROUP.get(r.get("status"), "key")] + (PERSUADE_LOAN if r.get("loan") else 0))
    return 1 / (1 + math.exp(-x))


def world_page(save_dir, w, managed):
    """The players page from the latest world file: compact rows the page decodes and scores itself (40k+ players), and
    the reputation cap and division the page's toggles start from. None without a world file."""
    files = world_files(save_dir)
    if not files:
        return None
    attrs, rows = read_world(files[-1])
    strings = world_strings(files[-1])
    game = files[-1].name[:10]
    clubs, divs = {}, {}
    mine = [r for r in rows if r["club"] == managed]
    my_rep = next((int(r["club_rep"]) for r in mine if r.get("club_rep")), None)
    my_div = max({r["div"] for r in mine}, key=[r["div"] for r in mine].count) if mine else ""
    home = home_nations(my_div)
    pers = lambda r: None if (p := persuadable(r, my_rep, home)) is None else round(p * 100)
    out = [[int(r["uid"]), r["name"], clubs.setdefault(r["club"], len(clubs)), divs.setdefault(r["div"], len(divs)), r["nat"],
            int(r["age"]) if r["age"] else None, int(r["foot"]) if r["foot"] else None, int(r["wage"]) if r["wage"] else None,
            int(r["value"]) if r["value"] else None, int(r["rep"]) if r["rep"] else 0, 1 if r["keeper"] else 0,
            int(r["minutes"]) if r["minutes"] else None, float(r["rating"]) if r["rating"] else None, s, pers(r),
            r.get("positions") or None, (r.get("loan_from") or 1) if r.get("loan") else None,  # on loan: from this club (1: not known)
           days_left(r, game), int(r["ca"]) if r.get("ca") else None, int(r["pa"]) if r.get("pa") else None]  # contract: days from the game date
           for r, s in zip(rows, strings) if r["club"] != managed]  # your own players: the squad page
    data = {"world": True, "date": files[-1].name[:10], "attrs": attrs, "clubs": list(clubs), "divs": list(divs), "rows": out,
            "cap": PERSUADE_CAP * my_rep if my_rep else None, "myDiv": my_div, "myNat": my_div[:3] or "ENG", "managed": managed,
            "shards": WORLD_SHARDS, "scoring": {"win": w.get("win", {}), "gk_pts": w.get("gk_pts", {}), "age": w["age_benchmark"]}}
    cols = player_cols(w, True)
    cols.insert(2, {"key": "div", "label": "Div"})
    if rows and "ca" in rows[0]:  # files from before 2030-08 have no contract or ability
        at = next(i for i, c in enumerate(cols) if c["key"] == "age") + 1
        cols[at:at] = [{"key": "contract", "label": "Contract", "num": True, "fmt": "cdate", "title": "contract end (blank: none); sorts by time left; filter in months left: contract<=6"},
                       {"key": "ca", "label": "CA", "num": True, "title": "current ability, FM's 1–200 (the true number; FM shows stars)"},
                       {"key": "pa", "label": "PA", "num": True, "title": "potential ability, FM's 1–200"},
                       {"key": "potGap", "label": "Pot gap", "num": True, "title": "PA minus CA: room left to grow"}]
    return cols, data


def days_left(r, game):
    """Days from the game date (YYYY-MM-DD) to a world row's contract end; None without a contract."""
    end = r.get("contract_end")
    return (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(game)).days if end else None


PRE_CONTRACT_DAYS = 183  # FM lets a player sign a pre-contract (no fee) once his contract has this long or less to run (6 months)
YOUNG_AGE = 21  # the young talents list, and a squad player kept for his potential
INJURY_PRONE, INCONSISTENT = 15, 8  # hidden attributes (1–20): injury proneness at least this, consistency at most this get a warning
SELL_LIST, YOUNG_LIST, STAFF_SIGNINGS = 25, 15, 5  # rows in the sell list, the young talents and per staff role


def wage_x(ca, rep, club_rep, age):
    """The wage model's inputs: a constant, CA/100, the player's and his club's reputation per 1,000, age (years from 25, per 10) and its square."""
    a = (age - 25) / 10
    return [1.0, ca / 100, rep / 1000, club_rep / 1000, a, a * a]


@functools.cache
def wage_fit(path):
    """Least squares (normal equations) of log(wage) on wage_x over every player at a club with a wage in the world file:
    {beta, r2, rmse, n}, or None when the file has no abilities (before 2030-08)."""
    attrs, rows = read_world(path)
    xs, ys = [], []
    for r in rows:
        if r["club"] and r["wage"] not in ("", "0") and r.get("ca") and r.get("club_rep") and r["age"]:
            xs.append(wage_x(int(r["ca"]), int(r["rep"] or 0), int(r["club_rep"]), int(r["age"])))
            ys.append(math.log(int(r["wage"])))
    if len(xs) < 100:
        return None
    k = len(xs[0])
    a = [[0.0] * k for _ in range(k)]
    b = [0.0] * k
    for x, y in zip(xs, ys):
        for i in range(k):
            b[i] += x[i] * y
            for j in range(i, k):
                a[i][j] += x[i] * x[j]
    for i in range(k):
        for j in range(i):
            a[i][j] = a[j][i]
    m = [a[i] + [b[i]] for i in range(k)]  # Gauss-Jordan with partial pivoting
    for i in range(k):
        piv = max(range(i, k), key=lambda r: abs(m[r][i]))
        m[i], m[piv] = m[piv], m[i]
        for r in range(k):
            if r != i:
                f = m[r][i] / m[i][i]
                for c in range(i, k + 1):
                    m[r][c] -= f * m[i][c]
    beta = [m[i][k] / m[i][i] for i in range(k)]
    mean = sum(ys) / len(ys)
    sse = sum((y - sum(c * v for c, v in zip(beta, x))) ** 2 for x, y in zip(xs, ys))
    sst = sum((y - mean) ** 2 for y in ys)
    return {"beta": beta, "r2": 1 - sse / sst, "rmse": (sse / len(ys)) ** 0.5, "n": len(ys)}


def wage_estimate(fit, r, my_rep):
    """What a player would ask a club of reputation my_rep (€ a week, FM's rounding): the fit's median for his ability, reputation
    and age. None without a fit or those."""
    if not fit or not my_rep or not r.get("ca") or not r["age"]:
        return None
    x = wage_x(int(r["ca"]), int(r["rep"] or 0), my_rep, int(r["age"]))
    return fm_round(math.exp(sum(c * v for c, v in zip(fit["beta"], x))), WAGE_STEPS)


def warnings(r):
    """Hidden-attribute flags for a candidate: [[tag, tooltip]]."""
    out = []
    if r.get("injury_proneness") and int(r["injury_proneness"]) >= INJURY_PRONE:
        out.append(["injury-prone", f"injury proneness {r['injury_proneness']} of 20 (hidden; high = injured often)"])
    if r.get("consistency") and int(r["consistency"]) <= INCONSISTENT:
        out.append(["inconsistent", f"consistency {r['consistency']} of 20 (hidden; low = performances vary)"])
    return out


XI_ACCOMPLISHED = 15  # a slot takes players FM rates at least this (accomplished) in one of its FM positions
XI_CANDIDATES = 10  # signings listed per slot group
XI_MIN_GAIN = 0.2  # a signing must beat the slot's weakest starter by this much (score points)
NO_FIT = 1e6  # assignment cost of a player who can't play a slot


def assign(cost):
    """Hungarian algorithm: for a cost matrix with no more rows than columns, the column each row takes to minimise the total."""
    n, m = len(cost), len(cost[0])
    u, v, p, way = [0.0] * (n + 1), [0.0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [float("inf")] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], float("inf"), 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
    out = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


YOUTH_MAX_AGE = 21  # the youth pathway lists the club's players up to this age
YOUTH_LIST = 25  # rows shown
YOUTH_READY_GAP = 0.3  # ready now: within this many score points of the slot's starter (or above)
YOUTH_CLOSE_GAP = 1.0  # close: within this, and young (YOUTH_CLOSE_AGE) or with the potential to out-grow the starter
YOUTH_CLOSE_AGE = 19
YOUTH_LOAN_MIN_AGE = 18  # loan: old enough to go out, but too far off the starter, with under YOUTH_LOAN_MINUTES this season
YOUTH_LOAN_MINUTES = 450
YOUTH_VERDICTS = ["ready", "close", "develop", "loan", "unlikely"]  # best first
YOUTH_WHY = {"ready": "within 0.3 of the slot's starter, or better, and can play the slot", "close": "within 1.0 of the starter, and 19 or younger or with a PA at least the starter's CA",
             "develop": "PA reaches the XI's level but he's more than 1.0 behind: keep training him", "loan": "18-21, more than 1.0 behind, under 450 minutes this season: a loan would give him games",
             "unlikely": "PA is below the CA of the weakest starter in that slot group"}


def youth_verdict(age, gap, pa, starter_ca, weakest_ca, mins, playable):
    """A young player's readiness for the slot he fits best, from his score gap to its starter (None: no starter), PA, the starter's CA,
    the CA of the weakest starter in the slot's group, his minutes this season and whether he can play the slot now. One of YOUTH_VERDICTS."""
    if playable and (gap is None or gap <= YOUTH_READY_GAP):
        return "ready"
    if playable and gap <= YOUTH_CLOSE_GAP and (age <= YOUTH_CLOSE_AGE or (pa is not None and starter_ca is not None and pa >= starter_ca)):
        return "close"
    if pa is not None and weakest_ca is not None and pa < weakest_ca:
        return "unlikely"
    if age >= YOUTH_LOAN_MIN_AGE and (mins or 0) < YOUTH_LOAN_MINUTES and (gap is None or gap > YOUTH_CLOSE_GAP or not playable):
        return "loan"
    return "develop"


def youth_tile(rows, mine, slots, sc, pick, xi, managed, score):
    """The best XI page's youth pathway: the club's players up to YOUTH_MAX_AGE (loaned-out ones too; loan-ins aren't ours), each with the
    slot he fits best (only those he can play; else the one he's rated highest for, flagged), the starter there and the gap, and a verdict."""
    ca = lambda r: int(r["ca"]) if r.get("ca") else None
    group = lambda sl: (sl["score"], tuple(sl.get("fm", [])))
    weakest = {}  # a slot group's weakest starter's CA
    for i, sl in enumerate(slots):
        if pick[i] is not None and (c := ca(mine[pick[i]])) is not None:
            weakest[group(sl)] = min(c, weakest.get(group(sl), c))
    kids = [r for r in rows if r["age"] and int(r["age"]) <= YOUTH_MAX_AGE
            and ((r["club"] == managed and not r.get("loan")) or r.get("loan_from") == managed)]
    starting = {sl["player"]["name"]: sl["slot"] for sl in xi if sl["player"]}  # in the XI: listed in a note, not as rows
    backup_at = {}  # first reserve of a slot: name -> slots
    for sl in xi:
        if sl["backup"]:
            backup_at.setdefault(sl["backup"]["name"], []).append(sl["slot"])
    already = [f"{r['name']} ({starting[r['name']]})" for r in kids if r["name"] in starting]
    kids = [r for r in kids if r["name"] not in starting]
    out = []
    for r in kids:
        best = None  # (playable, score, slot index)
        for i, sl in enumerate(slots):
            if bool(r["keeper"]) != sl["keeper"]:
                continue
            t = score(r, sl)
            if t is not None:
                cand = (1, t, i)
            elif (t := score(r, sl, check=False)) is not None:
                pos = r.get("positions") or ""
                rate = max((ord(pos[k]) - 64 for k in sl["fmi"] if k < len(pos)), default=0)
                cand = (0, rate + t / 100, i)  # not playable yet: the slot he's rated highest for
            else:
                continue
            if best is None or cand[:2] > best[:2]:
                best = cand
        age, pa = int(r["age"]), int(r["pa"]) if r.get("pa") else None
        mins = int(r["minutes"]) if r["minutes"] else None
        on_loan = r["club"] != managed
        row = {"name": r["name"], "age": age, "ca": ca(r), "pa": pa, "mins": mins, "rating": float(r["rating"]) if r["rating"] else None,
               "where": f"on loan at {r['club']}" if on_loan else "youth / reserves" if STATUS_GROUP.get(r.get("status"), "") == "young" else "first team",
               "loan": on_loan, "slot": None, "playable": False, "score": None, "starter": None, "gap": None}
        row["backup"] = None
        if best:
            playable, _, i = best
            ba = backup_at.get(r["name"], [])
            row["backup"] = slots[i]["slot"] if slots[i]["slot"] in ba else ba[0] if ba else None
            mine_j = pick[i]
            starter = mine[mine_j] if mine_j is not None else None
            mine_score = score(r, slots[i], check=False)
            st = xi[i]["player"]
            row.update(slot=slots[i]["slot"], playable=bool(playable), score=mine_score, starter={"name": st["name"], "score": st["score"], "ca": ca(starter)} if st else None,
                       gap=st["score"] - mine_score if st else None)
            row["verdict"] = youth_verdict(age, row["gap"], pa, ca(starter) if starter else None, weakest.get(group(slots[i])), mins, bool(playable))
        else:
            row["backup"] = backup_at.get(r["name"], [None])[0]
            row["verdict"] = youth_verdict(age, 99, pa, None, min(weakest.values(), default=None), mins, False)
        if row["verdict"] == "ready" and row["gap"] is None and row["starter"] is None and not row["playable"]:
            row["verdict"] = "develop"
        out.append(row)
    out.sort(key=lambda x: (YOUTH_VERDICTS.index(x["verdict"]), -(x["pa"] or 0)))
    return {"youth": True, "pos": "Youth pathway", "n": len(out), "rows": out[:YOUTH_LIST], "why": YOUTH_WHY, "already": already,
            "sub": f"your players aged {YOUTH_MAX_AGE} or under (loaned-out ones too), against the starter of the XI slot each fits best"}


def xi_page(save_dir, w, cfg, managed):
    """The filters page's XI tiles: save.toml's `xi` (the tactic's slots: a label, the weights position to score it on and
    FM positions the player must be accomplished in), the squad's best XI for it (the assignment of players to slots with
    the highest total score), and per group of like slots the players in the save who'd beat its weakest starter, within
    `transfer_budget` and `wage_budget` when set. [] without both."""
    files = world_files(save_dir)
    if not files or not cfg.get("xi"):
        return []
    attrs, rows = read_world(files[-1])
    game = files[-1].name[:10]
    fit = wage_fit(files[-1])
    groups = {"GK": w["gk"], **w["outfield"]}
    mine = [r for r in rows if r["club"] == managed]  # loan-ins too; players out on loan are at their borrower
    my_rep = next((int(r["club_rep"]) for r in mine if r.get("club_rep")), None)
    my_div = Counter(r["div"] for r in mine).most_common(1)[0][0] if mine else ""
    home = home_nations(my_div)
    roles = w.get("roles", {})
    slots = []  # local copies: cfg isn't changed
    for s in cfg["xi"]:
        if s["score"] not in groups:
            raise SystemExit(f"save.toml's xi: {s['slot']} scores on {s['score']}, not a position in weights/{cfg['weights']}.toml")
        if unknown := [r for r in s.get("roles", []) if r not in roles]:
            raise SystemExit(f"save.toml's xi: {s['slot']} has roles {unknown}, not in weights/{cfg['weights']}.toml's [roles]")
        bad = [p for p in s.get("fm", []) if p not in FM_POSITIONS]
        if bad:
            raise SystemExit(f"save.toml's xi: {s['slot']} has {bad}: FM positions are {', '.join(FM_POSITIONS)}")
        wt = role_weights(w, s["score"], s.get("roles", []))  # the position's weights, plus each role's key attributes
        slots.append({**s, "wl": list(wt.items()), "tot": sum(wt.values()), "keeper": s["score"] == "GK",
                      "fmi": [FM_POSITIONS.index(p) for p in s.get("fm", [])]})

    def fits(r, slot, lenient):  # accomplished in one of the slot's FM positions; no ratings: only the squad passes
        if not slot["fmi"]:
            return True
        pos = r.get("positions")
        if not pos or len(pos) < len(FM_POSITIONS):
            return lenient
        return any(ord(pos[i]) - 64 >= XI_ACCOMPLISHED for i in slot["fmi"])

    def score(r, slot, lenient=False, check=True):  # check=False: whether or not he can play the slot yet
        if bool(r["keeper"]) != slot["keeper"] or (check and not fits(r, slot, lenient)):
            return None
        total = 0
        for a, x in slot["wl"]:
            v = r[a]
            if not v:
                return None
            total += int(v) * x
        return total / slot["tot"]

    def player(r, s):
        return {"name": r["name"], "age": int(r["age"]) if r["age"] else None, "score": s}

    def abil(r):  # contract end (days from the game date), CA and PA
        return {"cdays": days_left(r, game), "cend": r.get("contract_end") or None, "ca": int(r["ca"]) if r.get("ca") else None, "pa": int(r["pa"]) if r.get("pa") else None}

    # The XI: the assignment of squad players to slots with the highest total score
    sc = [[score(r, slot, True) for r in mine] for slot in slots]  # [slot][player]
    pick = [None] * len(slots)
    if mine:
        cols = max(len(mine), len(slots))
        cost = [[-s if s is not None else NO_FIT for s in row] + [NO_FIT] * (cols - len(mine)) for row in sc]
        pick = [j if j < len(mine) and sc[i][j] is not None else None for i, j in enumerate(assign(cost))]
    used = {j for j in pick if j is not None}
    backups = set()  # the first reserve of each slot
    xi = []
    for i, slot in enumerate(slots):
        j = pick[i]
        backup = max(((t, k) for k, t in enumerate(sc[i]) if t is not None and k not in used), default=None)  # the best not in the XI
        if backup:
            backups.add(backup[1])
        xi.append({"slot": slot["slot"], "pos": slot["score"], "roles": slot.get("roles", []),
                   "player": player(mine[j], sc[i][j]) if j is not None else None,
                   "backup": player(mine[backup[1]], backup[0]) if backup else None})

    budget, wages = cfg.get("transfer_budget"), cfg.get("wage_budget")
    out = [{"xi": True, "pos": "Best XI", "name": cfg.get("xi_name"), "n": len(mine), "slots": xi, "budget": budget, "wages": wages,
            "fit": {"r2": round(fit["r2"], 3), "n": fit["n"], "rmse": round(fit["rmse"], 2)} if fit else None}]
    out.append(youth_tile(rows, mine, slots, sc, pick, xi, managed, score))
    # Signings: per group of like slots (the same position, FM positions and roles), anyone beating its weakest starter
    # The sell list: squad players in no slot's XI nor first reserve (loan-ins aren't yours to sell), by value; young ones with the
    # potential to reach the XI's level (its median CA) are kept
    xi_ca = sorted(int(mine[j]["ca"]) for j in used if mine[j].get("ca"))
    bar = xi_ca[len(xi_ca) // 2] if xi_ca else None
    sell = []
    for k, r in enumerate(mine):
        if k in used or k in backups or r.get("loan"):
            continue
        age = int(r["age"]) if r["age"] else None
        ab = abil(r)
        if age is not None and age <= YOUNG_AGE:
            keep = bar is not None and ab["pa"] is not None and ab["pa"] >= bar
            note, kind = (f"keep: young, PA {ab['pa']} reaches the XI's CA {bar}", "keep") if keep else ("young, but PA stays under the XI's level: sell", "sell")
        elif age is not None and age >= 29:
            note, kind = "sell: older surplus", "sell"
        else:
            note, kind = "surplus", ""
        sell.append({"name": r["name"], "age": age, "value": int(r["value"]) if r["value"] else None, "wage": int(r["wage"]) if r["wage"] else None,
                     **ab, "note": note, "kind": kind, "warn": []})
    sell.sort(key=lambda c: -(c["value"] or 0))
    out.append({"sell": True, "pos": "Sell list", "n": len(sell), "bar": bar, "rows": sell[:SELL_LIST],
                "sub": f"in no slot's XI nor its first reserve, by value · young players whose PA reaches {bar} (the XI's median CA) are kept" if bar else "by value"})
    pool = {False: [], True: []}  # everyone who could be signed, filtered once, outfield and keepers: (row, value, wage, FM's position ratings, one letter each, pre-contract, wage estimate)
    cap = PERSUADE_CAP * my_rep if my_rep else None
    for r in rows:
        if r["club"] == managed or r.get("loan_from") == managed:  # not your own, nor those you've loaned out
            continue
        left = days_left(r, game)
        pre = bool(r["club"]) and left is not None and 0 <= left <= PRE_CONTRACT_DAYS  # a pre-contract costs no fee: the value doesn't count
        if r["club"] and not r["value"] and not pre:  # no value: FM's Not for Sale
            continue
        if cap is not None and int(r["rep"] or 0) > cap:  # no one above the cap would come (persuadable())
            continue
        value, wage = int(r["value"] or 0), int(r["wage"] or 0)
        est = wage_estimate(fit, r, my_rep)
        ask = max(wage, est or 0)  # what he'd cost a week: his wage now, or the estimate if that's more
        if (budget is not None and value > budget and not pre) or (wages is not None and ask > wages):
            continue
        pos = r.get("positions")
        pool[bool(r["keeper"])].append((r, value, wage, pos if pos and len(pos) >= len(FM_POSITIONS) else None, pre, est))
    seen = {}
    for i, slot in enumerate(slots):
        seen.setdefault((slot["score"], tuple(slot.get("fm", [])), tuple(slot.get("roles", []))), []).append(i)
    for (pos, fm, rls), idx in seen.items():
        starters = [xi[i]["player"]["score"] for i in idx if xi[i]["player"]]  # slots with no eligible player don't count
        weakest = min(starters) if starters else None
        cands = []
        slot, accomplished = slots[idx[0]], chr(64 + XI_ACCOMPLISHED)  # ratings are letters: A = 1
        fmi = slot["fmi"]
        get = itemgetter(*fmi) if fmi else None
        for r, value, wage, rating, pre, est in pool[slot["keeper"]]:
            if fmi and (rating is None or (get(rating) < accomplished if len(fmi) == 1 else max(get(rating)) < accomplished)):  # candidates need ratings
                continue
            s = 0
            for a, x in slot["wl"]:
                if not (v := r[a]):
                    break
                s += int(v) * x
            else:
                s /= slot["tot"]
                if weakest is None or s >= weakest + XI_MIN_GAIN:
                    p = persuadable(r, my_rep, home)
                    cands.append({**player(r, s), **abil(r), "gain": s - (weakest or 0), "club": r["club"] or "Free agent", "div": r["div"],
                                  "wage": wage or None, "est": est, "value": value, "pers": None if p is None else round(p * 100), "uid": int(r["uid"]),
                                  "pre": pre, "warn": warnings(r)})
        cands.sort(key=lambda c: -c["score"])
        free = [c for c in cands if c["club"] == "Free agent"]
        nofee = [c for c in cands if c["pre"] or c["club"] == "Free agent"]  # no fee: free agents and contracts with 6 months or less
        names = " · ".join(xi[i]["slot"] for i in idx)
        out.append({"xiCands": True, "pos": names, "title": " / ".join(rls) or pos,
                    "sub": f"{pos} weights + roles, " + (f"beating {weakest:.1f}" if weakest is not None else "no one of yours fits")
                           + (f" · FM {'/'.join(p.upper() for p in fm)} {XI_ACCOMPLISHED}+" if fm else ""),
                    "n": len(cands), "nFree": len(free), "nPre": len(nofee), "rows": cands[:XI_CANDIDATES], "free": free[:XI_CANDIDATES], "pre": nofee[:XI_CANDIDATES]})
    # Young talents: players up to YOUNG_AGE in the pool (so within budget: pre-contracts at any value) whose PA reaches the XI's median CA,
    # highest PA first, with the slot group they score best in
    groups_ = [(" · ".join(xi[i]["slot"] for i in idx), slots[idx[0]]) for idx in seen.values()]
    young = []
    for keeper in (False, True):
        for r, value, wage, rating, pre, est in pool[keeper]:
            if not r["age"] or int(r["age"]) > YOUNG_AGE or not r.get("pa") or int(r["pa"]) < (bar or 0):
                continue
            best = None
            for label, slot in groups_:
                if slot["keeper"] != keeper:
                    continue
                if slot["fmi"] and (rating is None or max(ord(rating[i]) for i in slot["fmi"]) - 64 < XI_ACCOMPLISHED):
                    continue
                t = 0
                for a, x in slot["wl"]:
                    if not (v := r[a]):
                        break
                    t += int(v) * x
                else:
                    t /= slot["tot"]
                    if best is None or t > best[0]:
                        best = (t, label)
            if best:
                young.append((int(r["pa"]), int(r["ca"] or 0), r, value, wage, pre, est, best))
    young.sort(key=lambda y: (-y[0], -y[1]))
    rows_ = []
    for pa, ca, r, value, wage, pre, est, (t, label) in young[:YOUNG_LIST]:
        p = persuadable(r, my_rep, home)
        rows_.append({**player(r, t), **abil(r), "slot": label, "club": r["club"] or "Free agent", "div": r["div"], "wage": wage or None, "est": est,
                      "value": value, "pre": pre, "pers": None if p is None else round(p * 100), "warn": warnings(r)})
    out.insert(2, {"young": True, "pos": "Young talents", "n": len(young), "rows": rows_,
                   "sub": f"{YOUNG_AGE} or younger, PA at least {bar or 0} (the XI's median CA), best PA first, within the budget"})
    return out


def world_positions(save_dir, managed, wanted=None):
    """{(name, club): FM's position ratings, one letter each} from the latest world file, for players from obs files (the
    squad, last): matched on name and club, as the obs files show them (the managed club as save.toml names it).
    `wanted`: the (name, club) pairs to look up (only those are built: 128k players, a few dozen asked for); None: all."""
    files = world_files(save_dir)
    if not files:
        return {}
    names = None if wanted is None else {n for n, _ in wanted}
    return {(r["name"], r["club"]): r["positions"] for r in read_world(files[-1])[1]
            if r.get("positions") and (names is None or r["name"] in names) and (wanted is None or (r["name"], r["club"]) in wanted)}


def world_charts(save_dir, w, managed):
    """The charts page from the latest world file: every player at a club in a coded league (ENG1–ENG6: not ENG7 or a
    nation's code alone, which are no one league), plus the managed club's players as its squad. None without one."""
    files = world_files(save_dir)
    if not files:
        return None
    attrs, rows = read_world(files[-1])
    leagues = set(load_toml(DIVISIONS)["divisions"].values())
    out = []
    for r in rows:
        squad = r["club"] == managed
        if not squad and r["div"] not in leagues:
            continue
        a = {k: int(r[k]) for k in attrs if r[k]}
        keeper = bool(r["keeper"])
        scores = weighted(a, {"GK": w["gk"]} if keeper else w["outfield"])
        if not scores:
            continue
        out.append({"name": r["name"], "club": r["club"], "division": r["div"], "age": int(r["age"]), "squad": squad, "ref": False,
                    "wage": int(r["wage"]) if r["wage"] else None, "rating": float(r["rating"]) if r["rating"] else None,
                    "minutes": int(r["minutes"]) if r["minutes"] else None, "best": max(scores, key=scores.get) if keeper else playable_best(scores, r.get("positions"))[0],
                    "win": None if keeper else win_score(a, w), "pts": pts_score(a, w) if keeper else None, "scores": scores,
                    **{c: a.get(c) for c in CHART_ATTRS}})
    mine = [p["division"] for p in out if p["squad"]]
    return {"positions": [*w["outfield"], "GK"], "players": mark_core(out), "managed": managed,
            "division": max(set(mine), key=mine.count) if mine else None}


HISTORY_VERSION = "2"  # bump when write_world_history's output (or attr_string's) changes: it's part of the stamp


def write_world_history(save, out):
    """out/<save>/history/<n>.js: every world file's snapshot of each player, for the history overlay, split into
    WORLD_SHARDS files so opening one player loads a small file (a file:// page can load scripts, not fetch files).
    Skipped when history/.stamp (every world file's name, size and mtime, HISTORY_VERSION, WORLD_SHARDS) matches and every shard is there."""
    files = world_files(ROOT / "saves" / save)
    folder = out / "history"
    if not files:
        return
    stamp = json.dumps([HISTORY_VERSION, WORLD_SHARDS, *[[f.name, (st := f.stat()).st_size, st.st_mtime_ns] for f in files]])
    stamp_file = folder / ".stamp"
    try:
        if stamp_file.read_text(encoding="utf-8") == stamp and all((folder / f"{n}.js").exists() for n in range(WORLD_SHARDS)):
            return
    except OSError:
        pass
    folder.mkdir(exist_ok=True)
    stamp_file.unlink(missing_ok=True)  # an interrupted build must not look finished
    shards, names = [{} for _ in range(WORLD_SHARDS)], None
    for path in reversed(files):  # newest first: every file must have its attributes in the same order
        attrs, rows = read_world(path)
        if names and attrs != names:
            raise SystemExit(f"world/{path.name}: its attributes aren't the latest world file's")
        names = attrs
        date = path.name[:10]
        for r, letters in zip(rows, world_strings(path)):
            shards[int(r["uid"]) % WORLD_SHARDS].setdefault(r["uid"], []).append(
                [date, int(r["age"]) if r["age"] else None, r["club"], r["div"], int(r["foot"]) if r["foot"] else None, letters])
    for shard in shards:
        for h in shard.values():
            h.reverse()  # oldest first, as the overlay expects
    for n, shard in enumerate(shards):
        (folder / f"{n}.js").write_text(f"HISTORY({n},{json.dumps(shard, ensure_ascii=False, separators=(',', ':'))});", encoding="utf-8")
    stamp_file.write_text(stamp, encoding="utf-8")


# --- staff ---

def load_staff(staff_dir, words):
    """Every staff observation row, grouped by name and then game date; FM's words become numbers."""
    staff = {}
    for path, row in read_rows(staff_dir):
        p = staff.setdefault(row["Name"], {"files": set(), "dates": {}})
        p["files"].add(path.name)
        snap = p["dates"].setdefault(path.stem[:10], {"attrs": {}})
        snap.update(club=row["Club"], age=int(row["Age"]) if row.get("Age") else None,
                    job=row.get("Job") or None, personality=row.get("Personality") or None)
        for k, v in row.items():
            if k not in STAFF_META and v:  # blank = unreadable
                if v not in words:
                    raise SystemExit(f"{path.name}: {row['Name']}: {k} = {v!r} isn't in the weights file's [staff_words]")
                snap["attrs"][k] = words[v]
    return staff


def staff_row(name, p, roles):
    """A staff member's latest state and role scores, plus their history by observation date."""
    history, known = [], {"job": None, "personality": None}
    for date, snap, attrs in timeline(p["dates"]):
        known.update({k: snap[k] for k in known if snap[k]})
        scores = weighted(attrs, roles)
        best = max(scores, key=scores.get, default=None)
        history.append({"date": date, "club": snap["club"], "age": snap["age"], **scores,
                        "best": best, "score": scores.get(best), "attrs": attrs})
    latest = history[-1]
    return {"name": name, **{k: v for k, v in latest.items() if k not in ("date", "attrs")}, **known, "history": history}


def staff_cols(roles, names=None):
    names = names or {}
    return [{"key": "name", "label": "Name"}, {"key": "club", "label": "Club"}, {"key": "age", "label": "Age", "num": True},
            {"key": "job", "label": "Job"}, {"key": "personality", "label": "Personality"},
            *({"key": r, "label": r, "num": True, "fmt": "f1", "title": names.get(r, "")} for r in roles)]


def staff_filters(club_staff, roles, words, names):
    """Per role: the club's best staff at it (top 3) and suggested minimums for FM's staff search, as FM's words."""
    def word(v):  # the word whose value is nearest
        return min(words, key=lambda w: abs(words[w] - v))
    out = []
    for role, rw in roles.items():
        ranked = sorted((r for r in club_staff if r.get(role) is not None), key=lambda r: -r[role])[:3]
        if not ranked:
            continue
        rows = []
        for attr, weight in sorted(rw.items(), key=lambda kv: -kv[1]):
            values = [r["history"][-1]["attrs"][attr] for r in ranked]
            rows.append({"attr": attr, "weight": weight, "values": values, "labels": [word(v) for v in values],
                         "min": word(sum(values) / len(values)) if weight >= SEARCH_MIN_WEIGHT else None})
        out.append({"pos": role, "title": names.get(role) if names.get(role) != role else None, "rows": rows,
                    "players": [{"name": r["name"], "age": r["age"], "score": r[role]} for r in ranked]})
    return out


STAFF_BOARD = {"chairperson", "director", "managing director", "president", "owner"}  # the board: not hirable staff


def staff_signings(save_dir, cfg, w, club_staff, managed):
    """Per staff role: the best staff in the game's latest staff world file (employed or free agents; not the club's own, nor
    those FM no longer lists) who'd beat the club's current best, within `wage_budget`: top STAFF_SIGNINGS. [] without the file."""
    files = sorted(save_dir.glob("world/*_staff.csv.gz"))
    roles, words = w.get("staff", {}), w.get("staff_words", {})
    if not files or not roles:
        return []
    import gzip
    with gzip.open(files[-1], "rt", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    wages, game = cfg.get("wage_budget"), files[-1].name[:10]
    best = {role: max(((r[role], r["name"]) for r in club_staff if r.get(role) is not None), default=None) for role in roles}
    top = {role: [] for role in roles}
    for r in rows:
        if r["status"] not in ("employed", "free_agent") or r["club"] == managed or r["job"].lower() in STAFF_BOARD:
            continue
        wage = int(r["wage"]) if r["wage"] else 0
        if wages is not None and wage > wages:
            continue
        attrs = {k: words[v] for k, v in r.items() if v in words and k not in ("job", "club", "name", "nat", "status")}
        for role, score in weighted(attrs, roles).items():
            if best[role] is None or score > best[role][0]:
                top[role].append((score, r, wage))
    out = []
    for role, found in top.items():
        found.sort(key=lambda t: -t[0])
        out.append({"staffCands": True, "pos": role, "title": w.get("staff_names", {}).get(role),
                    "sub": (f"beating your {best[role][1]} ({best[role][0]:.1f})" if best[role] else "no one of yours") + f" · {len(found)} in the game",
                    "n": len(found), "rows": [{"name": r["name"], "age": int(r["age"]) if r["age"] else None, "job": r["job"] or None,
                                                "club": r["club"] or "Free agent", "free": not r["club"], "wage": wage or None,
                                                "cdays": days_left(r, game), "cend": r["contract_end"] or None, "score": score, "ca": int(r["ca"]) if r["ca"] else None,
                                                "pa": int(r["pa"]) if r["pa"] else None} for score, r, wage in found[:STAFF_SIGNINGS]]})
    return [o for o in out if o["rows"]]


# --- pages ---

def check_listed(cfg, key, known, what):
    if missing := set(cfg.get(key, [])) - known:
        raise SystemExit(f"save.toml {key} {what}: {sorted(missing)}")


def recent_batches(save, cfg, files_key, names_key, n=LAST_BATCHES):
    """The last n distinct values of save.toml's (files_key, names_key), newest first: the current save.toml, then
    its earlier versions in the saves/ git repo (no repo: just the current one)."""
    versions = [cfg]
    try:
        run = lambda *a: subprocess.run(["git", "-C", str(ROOT / "saves"), *a], capture_output=True, text=True, check=True).stdout
        for commit in run("log", "--format=%H", "-n", "60", "--", f"{save}/save.toml").split():
            try:
                versions.append(tomllib.loads(run("show", f"{commit}:{save}/save.toml")))
            except (subprocess.CalledProcessError, tomllib.TOMLDecodeError):
                continue
    except (OSError, subprocess.CalledProcessError):  # no git, or saves/ isn't a repo
        pass
    batches = []
    for v in versions:
        b = (tuple(v.get(files_key, [])), tuple(v.get(names_key, [])))
        if (b[0] or b[1]) and b not in batches:
            batches.append(b)
            if len(batches) == n:
                break
    return batches


def batched(rows, batches, member):
    """The rows in any of the recent batches, each with `batches` (indexes into the labels, 0 = newest), and the labels.
    Files or names since gone from the save (renamed, aliased) just drop out of an older batch."""
    out, labels = [], []
    for files, names in batches:
        labels.append(batch_label(files, names))
    for r in rows:
        if idx := [i for i, (files, names) in enumerate(batches) if member(r, set(files), set(names))]:
            out.append({**r, "batches": idx})
    return out, labels


def batch_label(files, names):
    """'2028-01-01 search-non-league', from the files' names; '+ 3 named' for names picked from earlier observations"""
    parts = list(dict.fromkeys(f"{f[:10]} {Path(f).stem[11:].removesuffix('_outfield').removesuffix('_gk')}" for f in files))
    return " · ".join(parts + ([f"{len(names)} named"] if names else []))


# --- tactics page (key 8): the match data from `import` (saves/<save>/match/<date>/) ---

TACTICS_MIN_MATCHES = 5                   # a season shows when the managed club has this many league matches with match stats
TACTICS_MIN = {"last": 450, "now": 270}   # minutes before a starter's per-90 numbers are coloured (last season / this season)
TACTICS_POOL = {"last": 450, "now": 180}  # minutes before a division player counts in the same-position average
TACTICS_PERF_MIN = 450                    # the over/under-performers table: minutes
# Team metrics, per match: (key, label, tooltip, better, decimals); better is "hi" / "lo" (None: a style, not good or bad)
TEAM_METRICS = [
    ("xgf", "xG for", "Expected goals for: the quality of the chances the team created, per match. A 0.1 chance is a shot that goes in about 1 time in 10.", "hi", 2),
    ("xga", "xG against", "Expected goals against: the quality of the chances the team allowed, per match. Lower is better.", "lo", 2),
    ("xgd", "xG diff", "xG for minus xG against, per match: the best single guide to how good a team really is.", "hi", 2),
    ("gf", "Goals for", "Goals scored per match.", "hi", 2),
    ("ga", "Goals against", "Goals conceded per match. Lower is better.", "lo", 2),
    ("gxg", "Goals - xG", "Goals scored minus xG for, per match. Above 0 = finishing better than the chances deserved (often luck that fades).", "hi", 2),
    ("sh", "Shots", "Shots taken per match.", "hi", 1),
    ("sha", "Shots against", "Shots faced per match. Lower is better.", "lo", 1),
    ("sot", "On target", "Shots on target per match.", "hi", 1),
    ("xgs", "xG / shot", "Average chance quality per shot (xG for / shots). High = fewer, better shots, as a counter-attack makes.", "hi", 3),
    ("poss", "Possession %", "Share of the ball. Low is not bad: counter-attacking teams give it away on purpose.", None, 1),
    ("pass", "Pass %", "Passes completed / passes attempted.", None, 1),
    ("cross", "Crosses", "Crosses attempted per match.", None, 1),
    ("tkl", "Tackles", "Tackles completed per match.", None, 1),
    ("corn", "Corners", "Corners won per match.", None, 1),
]
# What a starter is judged on, by position group. key: (label, tooltip, better, decimals); per 90 minutes unless the tooltip says %
PLAYER_STATS = {
    "clr": ("Clearances", "Clearances per 90", "hi", 1), "int": ("Interceptions", "Interceptions per 90", "hi", 2),
    "hdr": ("Headers won", "Headers won per 90", "hi", 1), "prog": ("Prog. passes", "Progressive passes per 90: passes that move the ball well up the pitch", "hi", 1),
    "tkl": ("Tackles", "Tackles completed per 90", "hi", 2), "kp": ("Key passes", "Key passes per 90: passes that lead straight to a shot", "hi", 2),
    "cross": ("Crosses", "Completed crosses per 90", "hi", 2), "drb": ("Dribbles", "Successful dribbles per 90", "hi", 2),
    "shots": ("Shots", "Shots per 90", "hi", 2), "xg": ("xG", "Expected goals per 90: the quality of the chances they get", "hi", 2),
    "xa": ("xA", "Expected assists per 90: the quality of the chances they create for others", "hi", 2), "gls": ("Goals", "Goals per 90", "hi", 2),
    "won": ("Poss. won", "Times the ball was won back per 90", "hi", 1), "pass": ("Pass %", "Passes completed / attempted, %", "hi", 1),
    "xgp": ("xG prevented", "Expected goals prevented per 90: goals a keeper saved above what the shots faced should have scored. Above 0 = better than average", "hi", 2),
    "ga": ("Goals allowed", "Goals conceded per 90 while in goal. Lower is better", "lo", 2), "sv": ("Save %", "Shots on target saved, %", "hi", 1),
}
PLAYER_GROUPS = {"GK": ["xgp", "sv", "ga"], "CB": ["clr", "int", "hdr", "prog", "tkl"], "FB": ["cross", "kp", "prog", "drb"],
                 "6": ["int", "tkl", "prog", "pass"], "8": ["prog", "kp", "tkl", "won"], "wing": ["shots", "xg", "drb", "kp", "xa"],
                 "10": ["kp", "xa", "xg", "prog", "drb"], "9": ["gls", "xg", "xa", "kp", "hdr"]}
GROUP_NAMES = {"GK": "Goalkeepers", "CB": "Centre-backs", "FB": "Full-backs and wing-backs", "6": "Defensive midfielders", "8": "Central midfielders",
               "wing": "Wingers and inside forwards", "10": "Attacking midfielders", "9": "Strikers"}
SLOT_GROUP = {"GK": "GK", "CB": "CB", "FB": "FB", "WB": "FB", "6": "6", "8": "8", "wing": "wing", "10": "10", "9": "9"}  # the XI's score position -> group
FM_GROUP = {"gk": "GK", "dc": "CB", "sw": "CB", "dl": "FB", "dr": "FB", "wbl": "FB", "wbr": "FB", "dm": "6", "mc": "8", "ml": "wing", "mr": "wing",
            "aml": "wing", "amr": "wing", "amc": "10", "stc": "9"}  # a player's group = where FM rates them highest
SUM_COLS = ["minutes", "starts", "goals", "assists", "expected_goals", "expected_assists", "shots", "key_passes", "progressive_passes",
            "crosses_completed", "dribbles", "tackles_completed", "interceptions", "possession_won", "clearances", "headers_won",
            "expected_goals_prevented", "passes_attempted", "passes_completed", "goals_allowed", "shots_on_target_faced"]


def read_gz_rows(path, cols):
    """The rows of a gzipped CSV as dicts of just `cols` (the match files have ~100 columns)."""
    import gzip
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        rd = csv.reader(f)
        head = next(rd)
        idx = [(c, head.index(c)) for c in cols if c in head]
        for row in rd:
            yield {c: (row[i] if i < len(row) else "") for c, i in idx}


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def season_label(y):
    return f"{y}/{str(y + 1)[2:]}"


def player_stat(a, key):
    """One PLAYER_STATS value from a summed season row (per 90, or a % for `pass` and `sv`); None if not recorded."""
    if key == "pass":
        return 100 * a["passes_completed"] / a["passes_attempted"] if a.get("passes_attempted") and a.get("passes_completed") is not None else None
    if key == "sv":
        faced, let = a.get("shots_on_target_faced"), a.get("goals_allowed")
        return 100 * (faced - let) / faced if faced and let is not None else None
    col = {"clr": "clearances", "int": "interceptions", "hdr": "headers_won", "prog": "progressive_passes", "tkl": "tackles_completed",
           "kp": "key_passes", "cross": "crosses_completed", "drb": "dribbles", "shots": "shots", "xg": "expected_goals", "xa": "expected_assists",
           "gls": "goals", "won": "possession_won", "xgp": "expected_goals_prevented", "ga": "goals_allowed"}[key]
    v, m = a.get(col), a.get("minutes") or 0
    return None if v is None or m <= 0 else v / m * 90


def season_pool(rows, comp=None, league_clubs=None):
    """{player uid: summed league season row}: from player_season_history rows of league `comp`, or (comp None) from
    player_season_stats rows at `league_clubs`. A player who moved within the league has the stints added together."""
    out = {}
    for r in rows:
        if r.get("kind") != "league":
            continue
        if comp is not None and r.get("competition_reference") != comp:
            continue
        if comp is None and r.get("club_uid") not in league_clubs:
            continue
        a = out.setdefault(r["player_uid"], {"name": r["player_name"], "w": 0, "rw": 0.0, **{c: None for c in SUM_COLS}})
        for c in SUM_COLS:
            v = fnum(r.get(c))
            if v is not None:
                a[c] = (a[c] or 0) + v
        rate, rated = fnum(r.get("average_rating")), fnum(r.get("rated_appearances")) or 0
        if rate and rated:
            a["w"] += rated
            a["rw"] += rate * rated
    for a in out.values():
        a["rating"] = a["rw"] / a["w"] if a["w"] else None
    return out


def finishing_note(sh):
    """Sentence on the best and worst finishers (goals minus xG) among the rows `sh`."""
    def part(x):
        g = round(x["goals"])
        return f"{x['name']} {g} goal{'' if g == 1 else 's'} from {x['xg']:.1f} xG"
    best, worst = max(sh, key=lambda x: x["goals"] - x["xg"]), min(sh, key=lambda x: x["goals"] - x["xg"])
    if best is worst or best["name"] == worst["name"]:
        return f"Finishing by player: {part(best)}."
    g = round(worst["goals"])
    return f"Best finisher: {part(best)}; worst: {worst['name']} {g} from {worst['xg']:.1f}."


def tactics_page(save_dir, w, cfg, managed, xi_tiles=None):
    """The tactics page's data: how the managed club's team and starters compare with its league, from the latest
    match/<date>/ (written by `import`). None without it."""
    dirs = sorted(d for d in (save_dir / "match").glob("*") if (d / "team_match_stats.csv.gz").exists() and (d / "fixtures.csv.gz").exists()) \
        if (save_dir / "match").is_dir() else []
    files = world_files(save_dir)
    if not dirs or not files:
        return None
    mdir = dirs[-1]
    fx = list(read_gz_rows(mdir / "fixtures.csv.gz", ["competition_id", "date", "season_start_year", "home_team_id", "away_team_id", "home_club_uid",
                                                      "away_club_uid", "home_club_short_name", "away_club_short_name", "home_goals", "away_goals", "played"]))
    me = next((f["home_club_uid"] for f in fx if f["home_club_short_name"] == managed), None) \
        or next((f["away_club_uid"] for f in fx if f["away_club_short_name"] == managed), None)
    if not me:
        return None
    # A club has several teams (first team, reserves, youth), each with its own team_id. The first team is the one with the most
    # matches (ties: the lower id); a reserve or youth team plays fewer, in its own competitions. Only its matches count as the club's.
    club_matches = [f for f in fx if me in (f["home_club_uid"], f["away_club_uid"])]
    team_n = Counter(f["home_team_id"] if f["home_club_uid"] == me else f["away_team_id"] for f in club_matches)
    me_team = min(team_n, key=lambda t: (-team_n[t], int(t) if t.isdigit() else 0))
    mine = [f for f in club_matches if me_team in (f["home_team_id"], f["away_team_id"])]
    comp = Counter(f["competition_id"] for f in mine).most_common(1)[0][0]  # the league: where the club plays most
    names = {}
    for f in fx:
        names[f["home_club_uid"]], names[f["away_club_uid"]] = f["home_club_short_name"], f["away_club_short_name"]
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    league = [f for f in fx if f["competition_id"] == comp]
    cur_year = max((int(f["season_start_year"]) for f in league if played(f)), default=None)
    if cur_year is None:
        return None
    cur_clubs = {u for f in league if int(f["season_start_year"]) == cur_year for u in (f["home_club_uid"], f["away_club_uid"])}

    # Team stats: one row per team per match, joined to fixtures on competition + both teams + date
    team_cols = ["competition_id", "home_team_id", "away_team_id", "date", "team_id", "expected_goals", "shots", "shots_on_target",
                 "possession_percent", "passes_attempted", "passes_completed", "crosses_attempted", "tackles_completed", "corners"]
    stats = {}
    for r in read_gz_rows(mdir / "team_match_stats.csv.gz", team_cols):
        stats.setdefault((r["competition_id"], r["home_team_id"], r["away_team_id"], r["date"]), {})[r["team_id"]] = r

    def match_stats(f):  # (home row, away row), or None when the match's stats weren't kept
        rows = stats.get((f["competition_id"], f["home_team_id"], f["away_team_id"], f["date"]))
        if rows and f["home_team_id"] in rows and f["away_team_id"] in rows and fnum(rows[f["home_team_id"]].get("expected_goals")) is not None:
            return rows[f["home_team_id"]], rows[f["away_team_id"]]
        return None

    seasons = []
    for year in sorted({int(f["season_start_year"]) for f in league if played(f)}, reverse=True)[:3]:
        acc, table = {}, {}
        for f in league:
            if int(f["season_start_year"]) != year or not played(f):
                continue
            hg, ag = int(f["home_goals"]), int(f["away_goals"])
            for uid, gf, gaa in ((f["home_club_uid"], hg, ag), (f["away_club_uid"], ag, hg)):
                t = table.setdefault(uid, {"p": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0})
                t["p"] += 1
                t["gf"] += gf
                t["ga"] += gaa
                t["w" if gf > gaa else "l" if gf < gaa else "d"] += 1
            ms = match_stats(f)
            if not ms:
                continue
            h, a = ms
            for uid, gf, gaa, x, o in ((f["home_club_uid"], hg, ag, h, a), (f["away_club_uid"], ag, hg, a, h)):
                c = acc.setdefault(uid, Counter())
                for k, v in (("n", 1), ("gf", gf), ("ga", gaa), ("xgf", fnum(x["expected_goals"])), ("xga", fnum(o["expected_goals"])),
                             ("sh", fnum(x["shots"])), ("sha", fnum(o["shots"])), ("sot", fnum(x["shots_on_target"])), ("poss", fnum(x["possession_percent"])),
                             ("pc", fnum(x["passes_completed"])), ("pa", fnum(x["passes_attempted"])), ("cross", fnum(x["crosses_attempted"])),
                             ("tkl", fnum(x["tackles_completed"])), ("corn", fnum(x["corners"]))):
                    c[k] += v or 0
        if me not in acc or acc[me]["n"] < TACTICS_MIN_MATCHES:
            continue
        clubs = []
        for uid, c in acc.items():
            n = c["n"]
            vals = {"xgf": c["xgf"] / n, "xga": c["xga"] / n, "xgd": (c["xgf"] - c["xga"]) / n, "gf": c["gf"] / n, "ga": c["ga"] / n,
                    "gxg": (c["gf"] - c["xgf"]) / n, "sh": c["sh"] / n, "sha": c["sha"] / n, "sot": c["sot"] / n, "xgs": c["xgf"] / c["sh"] if c["sh"] else None,
                    "poss": c["poss"] / n, "pass": 100 * c["pc"] / c["pa"] if c["pa"] else None, "cross": c["cross"] / n, "tkl": c["tkl"] / n, "corn": c["corn"] / n}
            clubs.append({"uid": uid, "name": names.get(uid, uid), "n": n, "now": uid in cur_clubs, "me": uid == me,
                          "vals": {k: None if v is None else round(v, 4) for k, v in vals.items()}, "tot": {"gf": c["gf"], "xgf": round(c["xgf"], 2)}})
        standings = sorted(({"uid": u, "name": names.get(u, u), "me": u == me, **t, "pts": 3 * t["w"] + t["d"]} for u, t in table.items()),
                           key=lambda t: (-t["pts"], -(t["gf"] - t["ga"]), -t["gf"]))
        seasons.append({"year": year, "label": season_label(year), "clubs": clubs, "table": standings})
    if not seasons:
        return None

    # The match log: the club's latest played matches (league and cup), with xG and possession when the stats were kept
    recent = []
    for f in sorted((f for f in mine if played(f)), key=lambda f: f["date"], reverse=True)[:12]:
        home = f["home_club_uid"] == me
        ms = match_stats(f)
        mx, ox = (ms if home else ms[::-1]) if ms else (None, None)
        hg, ag = int(f["home_goals"]), int(f["away_goals"])
        recent.append({"date": f["date"], "opp": names.get(f["away_club_uid" if home else "home_club_uid"]), "home": home,
                       "gf": hg if home else ag, "ga": ag if home else hg, "cup": f["competition_id"] != comp,
                       "xgf": fnum(mx["expected_goals"]) if mx else None, "xga": fnum(ox["expected_goals"]) if ox else None,
                       "poss": fnum(mx["possession_percent"]) if mx else None})

    # Players: the world file gives each uid's positions and attributes; season rows come from last seasons' history and this season's stats
    attrs, wrows = read_world(files[-1])
    by_uid = {r["uid"]: r for r in wrows}
    squad = [r for r in wrows if r["club"] == managed]
    years = {cur_year - 1, *(s["year"] for s in seasons)} - {cur_year}
    hist = [r for r in read_gz_rows(mdir / "player_season_history.csv.gz",
                                    ["player_uid", "player_name", "kind", "competition_reference", "season_year", "average_rating", "rated_appearances", *SUM_COLS])
            if r["season_year"] in {str(y) for y in years}]
    pools = {y: season_pool((r for r in hist if r["season_year"] == str(y)), comp=comp) for y in years}
    pools[cur_year] = season_pool(read_gz_rows(mdir / "player_season_stats.csv.gz", ["player_uid", "player_name", "kind", "club_uid", "average_rating",
                                                                                     "rated_appearances", *SUM_COLS]), league_clubs=cur_clubs)
    prio = list(FM_GROUP)

    def group_of(r):
        if r["keeper"]:
            return "GK"
        pos = r.get("positions")
        if not pos or len(pos) < len(FM_POSITIONS):
            return None
        return FM_GROUP.get(max(FM_POSITIONS, key=lambda p: (ord(pos[FM_POSITIONS.index(p)]), -prio.index(p) if p in prio else -99)))

    groups = {u: group_of(by_uid[u]) for u in set().union(*pools.values()) if u in by_uid}

    def average(pool, group, minutes):  # per stat: (mean, sd, n) over the group's players with the minutes; none under 5 players
        out = {}
        peers = [a for u, a in pool.items() if groups.get(u) == group and (a["minutes"] or 0) >= minutes]
        for k in PLAYER_GROUPS[group]:
            vs = [v for a in peers if (v := player_stat(a, k)) is not None]
            if len(vs) >= 5:
                m = sum(vs) / len(vs)
                out[k] = (m, math.sqrt(sum((v - m) ** 2 for v in vs) / len(vs)), len(vs))
        return out

    # Starters: the filters page's XI, each with last season's and this season's numbers against their group's league average
    xi = next((t for t in (xi_tiles if xi_tiles is not None else xi_page(save_dir, w, cfg, managed) or []) if t.get("xi")), None)
    avgs = {g: {"last": average(pools.get(cur_year - 1, {}), g, TACTICS_POOL["last"]), "now": average(pools[cur_year], g, TACTICS_POOL["now"])} for g in PLAYER_GROUPS}
    starters = []
    for s in (xi["slots"] if xi else []):
        g = SLOT_GROUP.get(s["pos"])
        r = next((r for r in squad if s["player"] and r["name"] == s["player"]["name"]), None)
        if not g or not r:
            continue
        cells = {}
        for when, year in (("last", cur_year - 1), ("now", cur_year)):
            a = pools.get(year, {}).get(r["uid"])
            mins = int(a["minutes"] or 0) if a else 0
            vals = {}
            for k in PLAYER_GROUPS[g]:
                v = player_stat(a, k) if a and mins >= 90 else None
                av = avgs[g][when].get(k)
                z = None
                if v is not None and av and av[1] and mins >= TACTICS_MIN[when]:
                    z = (v - av[0]) / av[1] * (1 if PLAYER_STATS[k][2] == "hi" else -1)
                vals[k] = None if v is None else [round(v, 3), round(av[0], 3) if av else None, None if z is None else round(z, 2)]
            cells[when] = {"min": mins, "vals": vals}
        starters.append({"slot": s["slot"], "name": s["player"]["name"], "group": g, "role": (s["roles"] or [""])[0], **cells})

    # Over and under-performers: goals vs xG, assists vs xA, rating vs what a player with the same attribute score usually gets
    def best_score(r):
        sc = weighted({k: int(r[k]) for k in attrs if r[k]}, {"GK": w["gk"]} if r["keeper"] else w["outfield"])
        return sc[playable_best(sc, r.get("positions"))[0]] if sc else None

    perf = {}
    for s in seasons:
        pool = pools.get(s["year"], {})
        pts = [(best_score(by_uid[u]), a["rating"], bool(by_uid[u]["keeper"])) for u, a in pool.items()
               if u in by_uid and a["rating"] and (a["minutes"] or 0) >= TACTICS_PERF_MIN]
        pts = [p for p in pts if p[0] is not None]
        fits = {}
        for keeper in (False, True):
            xs = [p for p in pts if p[2] == keeper]
            if len(xs) >= 8:
                mx, my = sum(p[0] for p in xs) / len(xs), sum(p[1] for p in xs) / len(xs)
                sxx = sum((p[0] - mx) ** 2 for p in xs)
                b = sum((p[0] - mx) * (p[1] - my) for p in xs) / sxx if sxx else 0
                fits[keeper] = (my - b * mx, b)
        rows = []
        for r in squad:
            a = pool.get(r["uid"])
            if not a or (a["minutes"] or 0) < TACTICS_PERF_MIN:
                continue
            score, k = best_score(r), bool(r["keeper"])
            rows.append({"name": r["name"], "keeper": k, "min": int(a["minutes"]), "goals": a["goals"], "xg": a["expected_goals"],
                         "assists": a["assists"], "xa": a["expected_assists"], "rating": a["rating"], "score": score,
                         "exp": fits[k][0] + fits[k][1] * score if score is not None and k in fits else None})
        perf[s["year"]] = rows

    # A few plain-English observations about the latest season shown
    top = seasons[0]
    mec = next(c for c in top["clubs"] if c["me"])
    mev = mec["vals"]

    def rank(key, hi=True):
        vs = sorted(((c["vals"][key], c["me"]) for c in top["clubs"] if c["vals"][key] is not None), key=lambda x: x[0], reverse=hi)
        return 1 + next(i for i, (_, m) in enumerate(vs) if m), len(vs)

    avg = lambda k: sum(c["vals"][k] for c in top["clubs"] if c["vals"][k] is not None) / len(top["clubs"])
    lab = top["label"]
    r, n = rank("xga", hi=False)
    notes = [f"{managed} concede {mev['xga']:.2f} xG a match in {lab}: the {ordinal(r)} fewest of {n} clubs (league average {avg('xga'):.2f})." if r <= (n + 1) // 2
             else f"{managed} concede {mev['xga']:.2f} xG a match in {lab}: the {ordinal(n + 1 - r)} most of {n} clubs (league average {avg('xga'):.2f})."]
    rs, _ = rank("xgs")
    rp, _ = rank("poss")
    fp = ("That is the counter-attacking fingerprint: little of the ball, good chances. " if rp > n / 2 and rs <= 4
          else "That is not the typical counter-attacking pattern (little of the ball, but good chances). " if rp > n / 2 and rs > n - 4 else "")
    notes.append(f"Possession {mev['poss']:.0f}% ({ordinal(rp)} most of {n}) and xG per shot {mev['xgs']:.3f} ({ordinal(rs)} best of {n}). {fp}".strip())
    gx = mec["tot"]["gf"] - mec["tot"]["xgf"]
    notes.append(f"{mec['tot']['gf']} goals scored from {mec['tot']['xgf']:.1f} xG ({gx:+.1f} over {mec['n']} matches). " +
                 ("Finishing is above the chances created, which often fades." if gx >= 3 else "Finishing is below the chances created: some goals may be due." if gx <= -3
                  else "Finishing is in line with the chances created."))
    pos_in_table = next(i for i, t in enumerate(top["table"], 1) if t["me"])
    rd, _ = rank("xgd")
    notes.append(f"Table position {ordinal(pos_in_table)} of {len(top['table'])}, but {ordinal(rd)} of {n} on xG difference: " +
                 ("results are better than the chances suggest." if pos_in_table < rd - 1 else "results are worse than the chances suggest." if pos_in_table > rd + 1
                  else "results match the chances."))
    sh = [x for x in perf.get(top["year"], []) if x["xg"] is not None and not x["keeper"] and x["xg"] >= 1]
    if sh:
        notes.append(finishing_note(sh))
    tac = None
    if (mdir / "tactics.json").exists():
        tac = next((t for t in json.loads((mdir / "tactics.json").read_text(encoding="utf-8")) if t.get("club_uid") == me), None)
    return {"managed": managed, "date": mdir.name, "curLabel": season_label(cur_year), "lastLabel": season_label(cur_year - 1),
            "curN": sum(1 for f in league if played(f) and int(f["season_start_year"]) == cur_year and me in (f["home_club_uid"], f["away_club_uid"])),
            "tactic": {"name": tac["name"], "style": tac["style"], "mentality": tac["mentality"]} if tac else None,
            "metrics": [{"key": k, "label": l, "tip": t, "better": b, "dec": d} for k, l, t, b, d in TEAM_METRICS],
            "stats": {k: {"label": l, "tip": t, "better": b, "dec": d} for k, (l, t, b, d) in PLAYER_STATS.items()},
            "groups": {g: {"name": GROUP_NAMES[g], "stats": ks} for g, ks in PLAYER_GROUPS.items()},
            "min": TACTICS_MIN, "pool": TACTICS_POOL, "perfMin": TACTICS_PERF_MIN,
            "seasons": seasons, "recent": recent, "starters": starters, "perf": {str(y): v for y, v in perf.items()}, "notes": notes}


def squad_changes(squad, w):
    """Page 3 when there's no screenshot batch (everything comes from the save file): the squad, each player's
    attribute changes since their observation CHANGES_DAYS or more before their latest (else their first), and
    the change in their best score. (columns, rows, [label])"""
    rows, since = [], set()
    for r in squad:
        h = r["history"]
        cutoff = (datetime.date.fromisoformat(h[-1]["date"]) - datetime.timedelta(days=CHANGES_DAYS)).isoformat()
        ref = next((x for x in reversed(h[:-1]) if x["date"] <= cutoff), h[0] if len(h) > 1 else None)
        if ref is None:
            rows.append({**r, "gain": None, "chg": "new", "batches": [0]})
            continue
        since.add(ref["date"])
        a, b = ref["attrs"], h[-1]["attrs"]
        d = sorted(((k, b[k] - a[k]) for k in b if k in a and b[k] != a[k]), key=lambda kv: (-abs(kv[1]), -kv[1], kv[0]))
        text = " ".join(f"{'+' if v > 0 else '−'}{abs(v)} {k}" for k, v in d[:6]) + (f" (+{len(d) - 6} more)" if len(d) > 6 else "")
        rows.append({**r, "gain": h[-1]["score"] - ref["score"], "batches": [0], "chg": text or None})
    cols = player_cols(w, False)
    cols[1:1] = [{"key": "gain", "label": "Δ best", "num": True, "fmt": "delta", "default": True,
                  "title": "change in their best score since the date in the label at the top"},
                 {"key": "chg", "label": "Changes", "title": "attributes that went up or down, biggest first"}]
    when = f"since {min(since)}" if len(since) == 1 else f"since {min(since)}–{max(since)}" if since else "no earlier import yet"
    return cols, rows, [f"squad changes, {when}: screenshots replace this"]


def build(save):
    """Every page's (columns, data)."""
    save_dir = ROOT / "saves" / save
    if not (save_dir / "save.toml").exists():
        raise SystemExit(f"No saves/{save}/save.toml: run `python3 score.py init` to set up a save")
    cfg = load_toml(save_dir / "save.toml")
    w = load_toml(ROOT / "weights" / f"{cfg['weights']}.toml")
    managed = cfg["managed_club"]

    players, obs_files = load_players(save_dir / "obs", cfg.get("aliases"))
    rows = [player_row(n, p, w) for n, p in players.items()]
    positions = world_positions(save_dir, managed, {(r["name"], r["club"]) for r in rows})
    for r in rows:
        r["pos"] = positions.get((r["name"], r["club"]))
        set_best(r, w)  # Best counts only positions FM rates 15+
    check_listed(cfg, "last_names", players.keys(), "has players never observed")
    check_listed(cfg, "last_batch", set(obs_files), "names files with no players")

    # Anyone at the managed club but missing from its latest squad screen has left (sold, released).
    # A youth or reserve squad screen (`my-club-u18s`) shows only part of the club, so it doesn't count.
    squad_date = max((f["date"] for f in obs_files.values() if not f["source"].startswith("search-")
                      and not PARTIAL_SQUAD.search(f["source"]) and managed in f["clubs"]), default="")
    # ...as has anyone in save.toml's `released` (sold or released since the latest squad screen)
    check_listed(cfg, "released", players.keys(), "has players never observed")
    for r in rows:
        if r["club"] == managed and (r["history"][-1]["date"] < squad_date or r["name"] in cfg.get("released", [])):
            r["club"] = f"left {managed}"
    # ...and anyone in `signed` (signed since the latest squad screen) has joined, until a newer squad screen leaves them out
    check_listed(cfg, "signed", players.keys(), "has players never observed")
    for r in rows:
        if r["name"] in cfg.get("signed", []) and r["history"][-1]["date"] >= squad_date:
            r["club"] = managed
    # ...and anyone in `recalled` is back from loan (clears the "out" flag until the next squad screen)
    check_listed(cfg, "recalled", players.keys(), "has players never observed")
    for r in rows:
        if r["name"] in cfg.get("recalled", []) and r["loan"] == "out":
            r["loan"] = None
    squad = [r for r in rows if r["club"] == managed]
    # Youth team: the player's latest screen of the club's own squad was a youth team's (`my-club-u18s` → "U18")
    for r in squad:
        own = [obs_files[f] for f in players[r["name"]]["files"] if not obs_files[f]["source"].startswith("search-")]
        m = own and YOUTH_TEAM.search(max(own, key=lambda f: f["date"])["source"])
        r["team"] = m.group(1).upper() if m else None
    # The latest youth intake: players in the newest obs file(s) whose source mentions "intake", until a squad screen
    # shows them (signed: they join the youth; let go: they've left)
    intake_date = max((f["date"] for f in obs_files.values() if "intake" in f["source"]), default="")
    intake = {n for n, p in players.items()
              if any(obs_files[f]["date"] == intake_date and "intake" in obs_files[f]["source"] for f in p["files"])
              and not any(obs_files[f]["date"] >= intake_date and not obs_files[f]["source"].startswith("search-") for f in p["files"])}
    # Until then they're candidates, not the squad: only last shows them, unless kept (`intake_kept`)
    kept = set(cfg.get("intake_kept", []))
    signed_up = [r for r in squad if r["name"] not in intake - kept]

    roles = w.get("staff", {})
    staff = load_staff(save_dir / "staff", w.get("staff_words", {}))
    staff_rows = [staff_row(n, p, roles) for n, p in staff.items()]
    # save.toml's `staff_released`: the club's staff let go since their latest observation
    check_listed(cfg, "staff_released", staff.keys(), "has staff never observed")
    for r in staff_rows:
        if r["club"] == managed and r["name"] in cfg.get("staff_released", []):
            r["club"] = f"left {managed}"
    check_listed(cfg, "last_staff_batch", {f for p in staff.values() for f in p["files"]}, "names files with no staff")
    check_listed(cfg, "last_staff_names", staff.keys(), "has staff never observed")
    # The club's staff: as for players, anyone at the managed club but missing from its latest staff screen has left
    club_dates = [f[:10] for p in staff.values() for f in p["files"]
                  if not f[11:].startswith("search-") and p["dates"][f[:10]]["club"] == managed]
    club_staff = [r for r in staff_rows if r["club"] == managed and r["history"][-1]["date"] >= max(club_dates, default="")]

    chart = world_charts(save_dir, w, managed) or charts(rows, signed_up, w, cfg)  # from the save, else searches
    last_batches = recent_batches(save, cfg, "last_batch", "last_names")
    staff_batches = recent_batches(save, cfg, "last_staff_batch", "last_staff_names")
    xi = xi_page(save_dir, w, cfg, managed) or []
    return cfg, {
        "squad": (player_cols(w, False), signed_up),
        # every player in the save (world/, from `import`), else every other player observed
        "players": world_page(save_dir, w, managed) or (player_cols(w, True), [r for r in rows if r["club"] != managed]),
        # a screenshot of just names (e.g. a shortlist) picks players already observed; otherwise the batch's files
        # with no screenshot batch (everything from the save file): the squad's attribute changes over the last month
        "last": (player_cols(w, True, with_rating=False), *batched(rows, last_batches,
                                                lambda r, files, names: r["name"] in names if names
                                                else bool(players[r["name"]]["files"] & files))) if last_batches else squad_changes(signed_up, w),
        "staff": (staff_cols(roles, w.get("staff_names", {})), staff_rows),
        # the batch's files, plus anyone named in last_staff_names
        # with no staff screenshot batch: the club's own staff
        "last_staff": (staff_cols(roles, w.get("staff_names", {})), *batched(staff_rows, staff_batches,
                                                   lambda r, files, names: bool(staff[r["name"]]["files"] & files) or r["name"] in names))
                      if staff_batches else (staff_cols(roles, w.get("staff_names", {})), [{**r, "batches": [0]} for r in club_staff],
                                             [f"your staff at {managed} (no staff screenshots yet)"]),
        "charts": ([], chart),
        # the best XI and the sell list
        "xi": ([], [t for t in xi if t.get("xi") or t.get("youth") or t.get("sell")]
               or [{"note": "No best XI yet: it needs the save file (import) and an `xi` list in save.toml (the tactic's slots)."}]),
        # who'd improve the XI, young talents, then staff who'd beat the club's
        "targets": ([], [*([{"section": "Players who'd improve your XI", "xi": True}, *(t for t in xi if t.get("xiCands")), *(t for t in xi if t.get("young"))]
                           if any(t.get("xiCands") for t in xi) else [{"note": "No signings yet: they need the save file (import) and an `xi` list in save.toml."}]),
                         *([{"section": "Staff who'd beat yours"}, *ss] if (ss := staff_signings(save_dir, cfg, w, club_staff, managed)) else [])]),
        # the divisions' medians of the charts page's attributes, then players' search minimums per position, then staff's per role
        "search": ([], [*filter(None, [division_medians(chart)]),
                        {"section": "Player search minimums"}, *filters(signed_up, w),
                        {"section": "Staff search minimums"}, *staff_filters(club_staff, roles, w.get("staff_words", {}), w.get("staff_names", {}))]),
        "tactics": ([], tactics_page(save_dir, w, cfg, managed, xi)),  # the team and starters against the league, from the match data
    }


def dumps(data):
    """Compact JSON for the pages' data (no spaces after , and :)."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def round_chart(data):
    """The charts page's data with each player's scores to 2 decimals and %win / GKpts to 1 (output only: the filters page's
    medians and mark_core already used the full values). A copy."""
    r1 = lambda v: None if v is None else round(v, 1)
    return {**data, "players": [{**p, "scores": {k: round(v, 2) for k, v in p["scores"].items()}, "win": r1(p["win"]), "pts": r1(p.get("pts"))}
                                for p in data["players"]]}


def write_pages(save, config, cfg, pages):
    out = ROOT / "out" / save
    out.mkdir(parents=True, exist_ok=True)
    home = html.escape(cfg["short_name"])
    labels = {p: home if p == "squad" else PAGE_LABELS.get(p, p) for p in PAGES}
    keys = {p: str(i % 10) for i, p in enumerate(PAGES, 1)}  # 1-9, then 0
    for old in ("filters",):  # pages since split or renamed: no stale copy left in out/
        (out / f"{old}.html").unlink(missing_ok=True)
    dates = [f.name[:10] for d in ("obs", "staff") for f in (ROOT / "saves" / save / d).glob("*.csv")]
    site = dumps({"pages": {keys[p]: p for p in PAGES}, "currency": config.get("currency", "£"),
                  "gameDate": max(dates, default=None)})  # the latest game date: the history overlay's "years ago"
    theme = (ROOT / "theme.css").read_text(encoding="utf-8")
    w = load_toml(ROOT / "weights" / f"{cfg['weights']}.toml")
    weights = dumps({"GK": w["gk"], **w["outfield"], **w.get("staff", {})})  # for the history overlay
    win = dumps({a: [round(curve_value(pts, x), 2) for x in range(1, 19)]  # %win by level 1–18: the overlay's breakdown
                      for a, pts in w.get("win", {}).items()})
    pts = dumps({a: [round(pts_value(v, x), 2) for x in range(1, 21)]  # keeper pts by level 1–20: the overlay's breakdown
                      for a, v in w.get("gk_pts", {}).items()})
    for page, (columns, data, *batches) in pages.items():  # last pages: + their recent batches' labels
        on = ' class="on"'  # a backslash inside an f-string's braces needs Python 3.12
        nav = "".join(f'<a href="{p}.html"{on if p == page else ""}>{keys[p]} {labels[p]}</a>' for p in PAGES)
        data = dumps(round_chart(data) if page == "charts" else data).replace("</", "<\\/")  # a "</script>" in a name can't end the script
        template = (ROOT / {"charts": "charts.html", "tactics": "tactics.html"}.get(page, "template.html")).read_text(encoding="utf-8")
        page_html = (template.replace("__THEME__", theme).replace("__NAV__", nav)
                     .replace("__TITLE__", f"{home} · {labels[page]}").replace("__SAVE__", save)
                     .replace("__HOME__", home).replace("__PAGE__", page).replace("__SITE__", site)
                     .replace("__BATCHES__", dumps(batches[0] if batches else []))
                     .replace("__COLS__", dumps(columns)).replace("__WEIGHTS__", weights).replace("__WIN__", win).replace("__PTS__", pts).replace("__DATA__", data))
        (out / f"{page}.html").write_text(page_html, encoding="utf-8")
    write_world_history(save, out)
    print(f"[{save}] out/{save}/: " + ", ".join(f"{p} ({len(d['rows']) if isinstance(d, dict) else sum(0 in r.get('batches', [0]) for r in d)})" for p, (_, d, *_) in pages.items()
                                                 if p not in (*TILE_PAGES, "charts", "tactics")))
    return out


# --- commands ---

def load_config():
    if not CONFIG.exists():
        raise SystemExit("No config.toml yet: run `python3 score.py init` to set one up")
    return load_toml(CONFIG)


def default_screenshots_dir():
    """Where the OS's own screenshot shortcut saves, by default."""
    if platform.system() == "Darwin":
        return "~/Desktop"  # macOS, unless changed in the Screenshot app's Options
    return "~/Pictures/Screenshots"  # Windows (Win+PrtScn) and GNOME


def toml_str(s):
    return json.dumps(s, ensure_ascii=False)  # a JSON string is a valid TOML basic string


def init():
    """Ask for the settings a new user needs, and write config.toml and saves/<save>/save.toml."""
    old = load_toml(CONFIG) if CONFIG.exists() else {}

    def ask(prompt, default=""):
        answer = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
        return answer or default

    weights = sorted(p.stem for p in (ROOT / "weights").glob("*.toml"))
    print("Set up config.toml and a save. Press enter to keep the [default].\n")
    shots = ask("Folder your screenshots are saved to", old.get("screenshots_dir", default_screenshots_dir()))
    currency = ask("Currency symbol FM shows", old.get("currency", "£"))
    club = ask("Club you manage, exactly as FM shows it")
    while not club:
        club = ask("Club you manage (needed)")
    save = ask("Name for this save (a folder name)", re.sub(r"[^a-z0-9]+", "-", club.lower()).strip("-"))
    division = ask("Your club's division, exactly as FM shows it (optional)")
    save_file = ask("Your FM save file (.fm), to read the squad from it instead of screenshots (optional)")
    weight = ask(f"Weights to score with ({', '.join(weights)})", weights[-1] if weights else "")

    save_toml = ROOT / "saves" / save / "save.toml"
    if save_toml.exists():
        print(f"\nsaves/{save}/save.toml already exists: left as it is")
    else:
        (save_toml.parent / "obs").mkdir(parents=True, exist_ok=True)
        (save_toml.parent / "staff").mkdir(exist_ok=True)
        save_toml.write_text(f"# A save managing {club}: see config.example.toml and README.md for each setting.\n"
                             f"weights = {toml_str(weight)}\nmanaged_club = {toml_str(club)}\n"
                             f"short_name = {toml_str(save)}\ndivision = {toml_str(division)}\n"
                             + (f"save_file = {toml_str(save_file)}\n" if save_file else "") +
                             "last_batch = []\nlast_staff_batch = []\n", encoding="utf-8")
        print(f"\nWrote saves/{save}/save.toml")
    CONFIG.write_text("# Settings for this computer: config.example.toml explains each one.\n"
                      f"active_save = {toml_str(save)}\nscreenshots_dir = {toml_str(shots)}\n"
                      f"currency = {toml_str(currency)}\n", encoding="utf-8")
    print("Wrote config.toml. Next: screenshot your squad screen in FM, then ask your agent to add the screenshots.")


def share_leagues(save):
    """Copy the save's latest league search per division to leagues/, for everyone: names become "<club> <n>", loan flags go."""
    latest = {}  # division -> (date, [files])
    for path in sorted((ROOT / "saves" / save / "obs").glob("*_search-*.csv")):
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        divs = {r.get("Division") for r in rows} - {None, ""}
        if "intake" in path.stem or len(divs) != 1 or len(rows) < MIN_DIVISION:
            continue
        div, date = divs.pop(), path.stem[:10]
        if div not in latest or date > latest[div][0]:
            latest[div] = (date, [path])
        elif date == latest[div][0]:
            latest[div][1].append(path)
    LEAGUES.mkdir(exist_ok=True)
    for div, (date, paths) in sorted(latest.items()):
        slug = re.sub(r"[^a-z0-9]+", "-", re.sub(r"^Sky Bet ", "", div).lower()).strip("-")
        for old in LEAGUES.glob(f"*_search-{slug}_*.csv"):
            old.unlink()
        for path in paths:
            with open(path, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                fields = [c for c in reader.fieldnames if c != "Loan"]
                rows = list(reader)
            seen = {}
            for r in rows:
                club = r["Club"]  # clubs stay: %win by club needs them
                seen[club] = seen.get(club, 0) + 1
                r["Name"] = f"{club} {seen[club]}" + (" (GK)" if path.stem.endswith("_gk") else "")
            out = LEAGUES / f"{date}_search-{slug}_{path.stem.rsplit('_', 1)[1]}.csv"
            with open(out, "w", newline="", encoding="utf-8") as f:
                wr = csv.DictWriter(f, fields, extrasaction="ignore", lineterminator="\n")
                wr.writeheader()
                wr.writerows(rows)
            print(f"{out.relative_to(ROOT)}: {len(rows)} players")


# --- reading the save file: fmsave (github.com/rhiever/fmsave, Python 3.12+) runs as its own program, so this stays stdlib ---

FMSAVE_PYTHON = ["uvx", "--python", "3.12", "--with", "fmsave>=0.12.6", "python"]  # uv fetches fmsave and Python 3.12 itself
DIVISIONS = ROOT / "leagues" / "divisions.toml"  # FM's database ids -> division and nation codes (ENG3, ESP)
HIDDEN_ATTRS = {"consistency", "dirtiness", "important_matches", "injury_proneness", "versatility"}  # FM never shows these
GK_ONLY = {"aerial_reach", "command_of_area", "communication", "eccentricity", "handling", "kicking", "one_on_ones", "punching",
           "reflexes", "rushing_out", "throwing"}  # left out of the outfield file
OUTFIELD_ONLY = {"corners", "crossing", "dribbling", "finishing", "free_kick_taking", "heading", "long_shots", "long_throws",
                 "marking", "penalty_taking", "tackling", "technique"}  # left out of the gk file: FM's keeper profile doesn't show them
FOOT_WORDS = [(20, "Very Strong"), (15, "Strong"), (12, "Fairly Strong"), (9, "Reasonable"), (5, "Weak"), (1, "Very Weak")]  # foot 1–20: lowest of each
STAFF_SCALE_20 = {"adaptability", "authority", "working_with_youngsters"}  # fmsave gives the other staff attributes on 1–100
BOARD_JOBS = {"chairperson", "director"}  # the board: not in FM's staff screens
WORLD_META = ["uid", "name", "age", "club", "div", "nat", "rep", "foot", "wage", "value", "keeper", "minutes", "rating",
              "club_rep", "status", "loan", "positions", "loan_from",
              "contract_end", "ca", "pa", "pa_range", "consistency", "important_matches", "injury_proneness", "professionalism",
              "ambition"]  # then attributes (older files end at rating, loan, positions or loan_from)
# contract_end: YYYY-MM-DD or empty. ca / pa: FM's current and potential ability, 1–200 (true values; FM shows stars). pa_range: fmsave's
# `ability_potential_range_code` for a potential FM stores as a range (empty in every player of the one save checked: pa is then the number).
# consistency, important_matches, injury_proneness: FM's hidden attributes, 1–20; professionalism, ambition: personality, 1–20.
FM_POSITIONS = ["gk", "sw", "dl", "dc", "dr", "dm", "ml", "mc", "mr", "aml", "amc", "amr", "stc", "wbl", "wbr"]  # world's positions: FM's 1–20 ratings, one letter each (template.html POS_CODES)


def fm_name(key):
    """fmsave's key -> FM's name: off_the_ball -> Off The Ball, one_on_ones -> One on Ones, command_of_area -> Command of Area."""
    return " ".join(w if w in ("of", "on") else w.capitalize() for w in key.split("_"))


# FM's rounding for display: (from, step), the first band the number reaches. Checked against FM27 screens: wages on
# 2,763 search and squad rows (£100–£350K p/w), values on 173 single-number search rows the same day as the save.
# template.html and charts.html: the same.
WAGE_STEPS = [(250e3, 1e4), (100e3, 5e3), (50e3, 1e3), (20e3, 500), (5e3, 250), (1e3, 100), (500, 25), (0, 10)]
VALUE_STEPS = [(100e6, 1e6), (10e6, 5e5), (1e6, 1e5), (250e3, 25e3), (100e3, 1e4), (30e3, 5e3), (10e3, 2e3), (5e3, 1e3), (0, 500)]


def fm_round(value, steps):
    """A number rounded as FM shows it: wage 5365 -> 5250, value 468693 -> 475000 (halves up)."""
    step = next(s for low, s in steps if value >= low)
    return math.floor(value / step + 0.5) * step


def fm_money(value, currency, suffix=""):
    """A number (fm_round it first) -> FM's text: 2500000 -> £2.5M, 12750 -> £12.75K, 925 -> £925."""
    for unit, size in (("M", 1e6), ("K", 1e3)):
        if value >= size:
            text = f"{value / size:.2f}".rstrip("0").rstrip(".")
            return f"{currency}{text}{unit}{suffix}"
    return f"{currency}{value:.0f}{suffix}"


def foot_word(value):
    return next((word for low, word in FOOT_WORDS if value and int(value) >= low), "")


def staff_word(key, value, words):
    """A staff attribute as FM's word: 1–100 -> 1–20 as FM rounds it (up), then the [staff_words] word nearest it."""
    v = value if key in STAFF_SCALE_20 else -(-value // 5)
    cache = _STAFF_WORDS.setdefault(id(words), {})  # a few dozen distinct values, 10 million calls in an import
    if v not in cache:
        cache[v] = min(words, key=lambda w: abs(words[w] - v))
    return cache[v]


_STAFF_WORDS = {}


def set_toml_key(text, key, value):
    """Set `key = value` (value already TOML) in save.toml's text if the key is there, keeping everything else as it is."""
    return re.sub(rf"^{re.escape(key)}\s*=\s*(\[[^\]]*\]|.*)$", lambda m: f"{key} = {value}", text, count=1, flags=re.M)


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.reader(f)
        head = next(rd, [])
        return [dict(zip(head, row)) for row in rd if row]  # about twice as fast as DictReader


def club_divisions(tmp, clubs):
    """Each club's division code: its first team's league (ENG3), else its nation's code (ESP); plus leagues with no code."""
    codes = load_toml(DIVISIONS)
    nations = {n["nation_id"]: codes["nations"].get(n["database_id"], "") for n in read_csv(tmp / "nations.csv")}
    comp_db = {c["id"]: c["database_id"] for c in read_csv(tmp / "competitions.csv")}
    div = {uid: nations.get(c["nation_id"], "") for uid, c in clubs.items()}
    comps = {}  # competition -> its tables' teams (a split league or a cup's groups has several tables)
    for t in json.loads((tmp / "league_tables.json").read_text(encoding="utf-8")):
        comps.setdefault(comp_db.get(str(t["competition_id"])), []).append([x for x in t["teams"] if x["club_uid"] is not None])
    unnamed = {}
    for db, tables in comps.items():
        tables = [teams for teams in tables if len(teams) >= 8]  # not cup groups or play-offs (the Premier League has a 2-team table)
        if not tables or any(x["team_slot"] != 0 for teams in tables for x in teams):  # nor youth or reserve leagues
            continue
        uids = [str(x["club_uid"]) for teams in tables for x in teams]
        if db in codes["divisions"]:
            div.update({u: codes["divisions"][db] for u in uids})
        elif len({clubs[u]["nation_id"] for u in uids if u in clubs}) == 1:  # one nation's league (not a continental one): no code yet
            unnamed[db] = [clubs[u]["short_name"] for u in uids[:4] if u in clubs]
    # a nation with coded leagues: its clubs in none of them are below them all (ENG7: English clubs below step 6), unless
    # their reputation is above every club's in its lowest coded league: then a league the save has no table for (a top
    # league, or a club in European competition), so the nation's code alone
    bottom = {}
    for code in codes["divisions"].values():
        m = re.match(r"([A-Z]{3})(\d+)", code)
        bottom[m.group(1)] = max(bottom.get(m.group(1), 0), int(m.group(2)))
    rep = lambda u: int(clubs[u]["reputation"] or 0) if u in clubs else 0
    lowest = {}  # nation -> the reputations of the clubs in its lowest coded league
    for u, d in div.items():
        m = re.match(r"([A-Z]{3})(\d+)$", d)
        if m and int(m.group(2)) == bottom.get(m.group(1)):
            lowest.setdefault(m.group(1), []).append(rep(u))
    # the league's ceiling: its 2nd-highest reputation (4+ clubs: one outlier doesn't raise it), else its highest. A nation
    # with no table for its lowest league has none: its clubs in no coded league are all below it
    ceiling = {n: sorted(reps, reverse=True)[1 if len(reps) >= 4 else 0] for n, reps in lowest.items()}
    return {u: f"{d}{bottom[d] + 1}" if d in bottom and (d not in ceiling or rep(u) <= ceiling[d]) else d
            for u, d in div.items()}, nations, unnamed


def write_staff_world(tmp, save_dir, date, clubs, nations, rate, words):
    """world/<date>_staff.csv.gz: every staff member in the game, employed (staff.csv) and the rest of fmsave's candidates
    (free agents, and people with no club known: `status` says which). Attributes as FM's words, like staff/*.csv. Wage ×
    money_rate, in fmsave's unit (per week for players: staff not checked against FM)."""
    import gzip
    staff, cands = read_csv(tmp / "staff.csv"), read_csv(tmp / "staff_candidates.csv")
    keys = sorted(k[11:] for k in (staff[0] if staff else cands[0] if cands else {}) if k.startswith("attributes_"))
    rows, seen = [], set()
    for s in staff:
        c = clubs.get(s["club_uid"])
        if (c and c["gender"] == "women") or not s["name"]:
            continue
        seen.add(s["uid"])
        rows.append([s["uid"], s["name"], s["age"], c["short_name"] if c else "", "" if s["job"] in ("", "unknown") else fm_name(s["job"]),
                     nations.get(s["nation_id"], ""), round(float(s["wage"]) * rate) if s["wage"] else "", s["contract_end"],
                     "employed", s["ability_current"], s["ability_potential"],
                     *(staff_word(k, int(s[f"attributes_{k}"]), words) if s[f"attributes_{k}"] else "" for k in keys)])
    for s in cands:  # the ones staff.csv hasn't got: no job or club
        if s["uid"] in seen or not s["name"]:
            continue
        rows.append([s["uid"], s["name"], s["age"], "", "", nations.get(s["nation_id"], ""), "", "",
                     s["employment"] if s["employment"] != "employed" else "unknown", s["ability_current"], s["ability_potential"],
                     *(staff_word(k, int(s[f"attributes_{k}"]), words) if s[f"attributes_{k}"] else "" for k in keys)])
    out = save_dir / "world" / f"{date}_staff.csv.gz"
    with gzip.open(out, "wt", newline="", encoding="utf-8", compresslevel=6) as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow(["uid", "name", "age", "club", "job", "nat", "wage", "contract_end", "status", "ca", "pa", *map(fm_name, keys)])
        wr.writerows(rows)
    return f"world/{out.name} ({len(rows)})"


def write_match(tmp, save_dir, date, players, divs, uid, reuse=None):
    """match/<date>/: only what the tactics page reads, for the managed club's league (the competition where it plays most)
    and its own matches in other competitions: fixtures, team_match_stats (those fixtures'), player_season_stats (league rows of
    that league's clubs), player_season_history (that league's, this season and last), tactics.json. fmsave_read.py has already
    cut the columns; the rows are cut here."""
    import gzip
    import shutil
    m = tmp / "match"
    if not m.is_dir():
        return ""
    out = save_dir / "match" / date
    out.mkdir(parents=True, exist_ok=True)
    csv.field_size_limit(2**30)
    counts = []

    def rows_of(src):
        with (gzip.open(src, "rt", newline="", encoding="utf-8") if str(src).endswith(".gz") else open(src, newline="", encoding="utf-8")) as f:
            rd = csv.reader(f)
            header = next(rd)
            yield header
            yield from rd

    def gz(src, name, test=None):
        rd = rows_of(src)
        header = next(rd)
        with gzip.open(out / f"{name}.csv.gz.tmp", "wt", newline="", encoding="utf-8", compresslevel=6) as g:
            wr = csv.writer(g, lineterminator="\n")
            wr.writerow(header)
            n = 0
            for row in rd:
                if test is None or test(row, header):
                    wr.writerow(row)
                    n += 1
        (out / f"{name}.csv.gz.tmp").replace(out / f"{name}.csv.gz")  # the source may be the file's own earlier version
        counts.append(f"{name} {n}")

    comp, clubs, keys = None, set(), set()
    if (m / "fixtures.csv").exists():
        fx = list(rows_of(m / "fixtures.csv"))
        h = {c: i for i, c in enumerate(fx[0])}
        mine = Counter(r[h["competition_id"]] for r in fx[1:] if uid in (r[h["home_club_uid"]], r[h["away_club_uid"]]))
        comp = mine.most_common(1)[0][0] if mine else None
        for r in fx[1:]:
            if r[h["competition_id"]] == comp:
                clubs.update((r[h["home_club_uid"]], r[h["away_club_uid"]]))
        fixture_ok = lambda r, _h: r[h["competition_id"]] == comp or uid in (r[h["home_club_uid"]], r[h["away_club_uid"]])
        gz(m / "fixtures.csv", "fixtures", fixture_ok)
        keys = {(r[h["competition_id"]], r[h["home_team_id"]], r[h["away_team_id"]], r[h["date"]]) for r in fx[1:] if fixture_ok(r, None)}
    if keys:
        gz(m / "team_match_stats.csv", "team_match_stats",
           lambda r, hd: (r[hd.index("competition_id")], r[hd.index("home_team_id")], r[hd.index("away_team_id")], r[hd.index("date")]) in keys)
    stat = lambda r, hd: r[hd.index("kind")] == "league" and r[hd.index("club_uid")] in clubs and r[hd.index("minutes")] not in ("", "0")
    gz(tmp / "player_season_stats.csv", "player_season_stats", stat)
    if reuse is not None:  # an earlier import's, from this season (fmsave_read.py didn't read it again)
        gz(reuse / "player_season_history.csv.gz", "player_season_history", lambda r, hd: r[hd.index("competition_reference")] == comp)
    elif (m / "player_season_history_raw.csv").exists() and comp is not None:
        gz(m / "player_season_history_raw.csv", "player_season_history", lambda r, hd: r[hd.index("competition_reference")] == comp)
    if (m / "tactics.json").exists():
        shutil.copyfile(m / "tactics.json", out / "tactics.json")
    return f"match/{date} ({', '.join(counts)})"


def import_save(save, config, save_file=None, match=True):
    """Read the FM save file with fmsave. The managed club's players and staff become a squad screen and a staff screen
    would (obs/<date>_<club>-save_{outfield,gk}.csv, staff/<date>_<club>-save.csv); every player in the game goes to
    world/<date>.csv.gz for the players page. All dated the game date."""
    import gzip
    import shlex
    import shutil
    import tempfile
    save_dir = ROOT / "saves" / save
    cfg = load_toml(save_dir / "save.toml")
    path = Path(save_file or cfg.get("save_file") or "").expanduser()
    if not (save_file or cfg.get("save_file")):
        raise SystemExit(f'saves/{save}/save.toml has no save_file: add save_file = "<path to the .fm file>", or pass --file')
    if not path.is_file():
        raise SystemExit(f"Save file not found: {path}")
    cmd = shlex.split(config["fmsave_python"]) if config.get("fmsave_python") else FMSAVE_PYTHON
    if cmd == FMSAVE_PYTHON and not shutil.which("uvx"):
        raise SystemExit("Reading the save needs uv (https://docs.astral.sh/uv/), or a Python 3.12+ with fmsave installed "
                         '(`pip install fmsave`) named in config.toml: fmsave_python = "<command>"')
    managed, currency, rate = cfg["managed_club"], config.get("currency", "£"), float(config.get("money_rate", 1))
    words = load_toml(ROOT / "weights" / f"{cfg['weights']}.toml").get("staff_words", {})

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        t0 = time.time()
        copy = tmp / "save.fm"  # FM may be writing the real one
        shutil.copyfile(path, copy)
        prior = sorted(d for d in (save_dir / "match").glob("*") if (d / "player_season_history.csv.gz").exists()) if (save_dir / "match").is_dir() else []
        flags = ["--no-match"] if not match else [f"--reuse-history={prior[-1].name}"] if prior else []  # last season's history doesn't change
        r = subprocess.run([*cmd, "-I", str(ROOT / "fmsave_read.py"), str(copy), str(tmp), *flags], capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            raise SystemExit(f"Reading the save failed:\n{r.stderr.strip()[-2000:]}")
        read_secs = time.time() - t0
        info = json.loads((tmp / "info.json").read_text(encoding="utf-8"))
        club = next((c for c in read_csv(tmp / "managed_clubs.csv") if managed in (c["club_short_name"], c["club_name"])), None)
        if not club:
            raise SystemExit(f"{path.name} manages {', '.join(c['club_short_name'] for c in read_csv(tmp / 'managed_clubs.csv')) or 'no club'}, "
                             f"but save.toml's managed_club is {managed}: another save?")
        date = info["game_date"]
        latest = max((p.name[:10] for d in ("obs", "staff", "world") for p in (save_dir / d).glob("*.csv*")), default="")
        if date < latest:
            raise SystemExit(f"{path.name} is at {date}, before this save's latest observation ({latest}): another save, or an old one?")
        if not info.get("known_build"):
            print(f"fmsave reads FM build {info.get('build')} with its nearest known layout: worth checking a few values against FM")
        clubs = {c["uid"]: c for c in read_csv(tmp / "clubs.csv")}
        divs, nations, unnamed = club_divisions(tmp, clubs)
        players, staff = read_csv(tmp / "players.csv"), read_csv(tmp / "staff.csv")
        season = {}  # this season's minutes and average rating, all competitive matches ("overall"), over all of a player's teams
        with open(tmp / "player_season_stats.csv", newline="", encoding="utf-8") as f:
            for s in csv.DictReader(f):
                if s["kind"] == "overall":
                    m = season.setdefault(s["player_uid"], [0, 0, 0.0])
                    n = int(s["rated_appearances"] or 0)
                    m[0] += int(s["minutes"] or 0)
                    m[1] += n
                    m[2] += float(s["average_rating"]) * n if n and s["average_rating"] else 0
        uid = club["club_uid"]
        (save_dir / "world").mkdir(exist_ok=True)
        staff_note = write_staff_world(tmp, save_dir, date, clubs, nations, rate, words)
        match_note = write_match(tmp, save_dir, date, players, divs, uid, prior[-1] if prior and json.loads((tmp / "reused_history.json").read_text()) else None) if match else ""

    uid = club["club_uid"]
    rating = lambda p: f"{season[p['uid']][2] / season[p['uid']][1]:.2f}" if season.get(p["uid"], [0, 0])[1] else ""
    minutes = lambda p: season.get(p["uid"], [0])[0]
    attrs = sorted(k[11:] for k in (players[0] if players else {}) if k.startswith("attributes_") and k[11:] not in HIDDEN_ATTRS)
    keeper = lambda p: "GK" in p["natural_positions"].split(";")
    # transfer value: "ok" is a number, "zero" FM's £0; anything else (a placeholder: FM shows Not for Sale) none
    value = lambda p: float(p["transfer_value"] or 0) if p["transfer_value_state"] in ("ok", "zero") else None
    slug = re.sub(r"[^a-z0-9]+", "-", managed.lower()).strip("-") + "-save"
    written = []

    # The managed club, as a squad screen (players out on loan included, as FM lists them)
    squad = [p for p in players if p["club_uid"] == uid or (p["on_loan"] == "true" and p["loan_parent_club_uid"] == uid)]
    for view, skip in (("outfield", GK_ONLY), ("gk", OUTFIELD_ONLY)):
        keys = [k for k in attrs if k not in skip]
        rows = []
        for p in sorted(squad, key=lambda p: p["name"]):
            if keeper(p) != (view == "gk"):
                continue
            loan = ("out" if p["loan_parent_club_uid"] == uid else "in") if p["on_loan"] == "true" else ""
            rows.append([p["name"], managed, p["age"], foot_word(p["left_foot"]),
                         fm_money(fm_round(float(p["contract_wage"]) * rate, WAGE_STEPS), currency, " p/w") if float(p["contract_wage"] or 0) else "N/A",  # no contract yet
                         fm_money(fm_round(value(p) * rate, VALUE_STEPS), currency) if value(p) is not None else "",
                         loan, minutes(p), rating(p), *(p[f"attributes_{k}"] for k in keys)])
        if rows:
            out = save_dir / "obs" / f"{date}_{slug}_{view}.csv"
            with open(out, "w", newline="", encoding="utf-8") as f:
                wr = csv.writer(f, lineterminator="\n")
                wr.writerow(["Name", "Club", "Age", "Left Foot", "Wage", "Transfer Value", "Loan", "Minutes", "Rating", *map(fm_name, keys)])
                wr.writerows(rows)
            written.append(f"obs/{out.name} ({len(rows)})")

    # The club's staff, as a staff screen
    staff_keys = sorted(k[11:] for k in (staff[0] if staff else {}) if k.startswith("attributes_"))
    rows = [[s["name"], managed, s["age"], "" if s["job"] in ("", "unknown") else fm_name(s["job"]), "",
             *(staff_word(k, int(s[f"attributes_{k}"]), words) if s[f"attributes_{k}"] else "" for k in staff_keys)]
            for s in sorted(staff, key=lambda s: s["name"]) if s["club_uid"] == uid
            if s["is_human_manager"] != "true" and s["job"] not in BOARD_JOBS and any(s[f"attributes_{k}"] for k in staff_keys)]
    if rows:
        out = save_dir / "staff" / f"{date}_{slug}.csv"
        with open(out, "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f, lineterminator="\n")
            wr.writerow(["Name", "Club", "Age", "Job", "Personality", *map(fm_name, staff_keys)])
            wr.writerows(rows)
        written.append(f"staff/{out.name} ({len(rows)})")

    # Every player in the game (men's football), for the players page: one gzipped file per import, so history builds up
    rows, nameless = [], 0
    for p in players:
        c = clubs.get(p["club_uid"])
        if c and c["gender"] == "women":
            continue
        if not p["name"] or not p["age"]:  # fmsave couldn't read who they are: no use for a search in FM
            nameless += 1
            continue
        rows.append([p["uid"], p["name"], p["age"], managed if p["club_uid"] == uid else c["short_name"] if c else "",
                     divs.get(p["club_uid"], ""), nations.get(p["nation_id"], ""), p["reputation_current"], p["left_foot"],
                     round(float(p["contract_wage"]) * rate) if p["contract_wage"] else "",
                     round(value(p) * rate) if value(p) is not None else "",
                     1 if keeper(p) else "", minutes(p) or "", rating(p), p["club_reputation"] if c else "",
                     p["contract_squad_status"], 1 if p["on_loan"] == "true" else "",
                     "".join(chr(64 + int(p[f"positions_{k}"] or 1)) for k in FM_POSITIONS),
                     clubs[p["loan_parent_club_uid"]]["short_name"] if p["on_loan"] == "true" and p["loan_parent_club_uid"] in clubs else "",
                     p["contract_end"], p["ability_current"], p["ability_potential"],
                     p["ability_potential_range_code"], p["attributes_consistency"], p["attributes_important_matches"],
                     p["attributes_injury_proneness"], p["personality_professionalism"], p["personality_ambition"],
                     *(p[f"attributes_{k}"] for k in attrs)])
    (save_dir / "world").mkdir(exist_ok=True)
    out = save_dir / "world" / f"{date}.csv.gz"
    with gzip.open(out, "wt", newline="", encoding="utf-8", compresslevel=6) as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow([*WORLD_META, *map(fm_name, attrs)])
        wr.writerows(rows)
    written.append(f"world/{out.name} ({len(rows)}{f'; {nameless} without a name left out' if nameless else ''})")
    written += [x for x in (staff_note, match_note) if x]
    for db, names in unnamed.items():
        print(f"League {db} ({', '.join(names)}, …) has no code: add it to leagues/divisions.toml's [divisions]")

    # a new squad screen and staff screen: whoever's gone, joined or come back since the last one is now in the files
    text = (save_dir / "save.toml").read_text(encoding="utf-8")
    for key in ("released", "signed", "recalled", "staff_released"):
        text = set_toml_key(text, key, "[]")
    (save_dir / "save.toml").write_text(text, encoding="utf-8")
    print(f"[{save}] {date}, from {path.name}: " + ", ".join(written) + f" (reading the save {read_secs:.0f}s, all {time.time() - t0:.0f}s)")


def watch(save, config, args):
    """Poll the save file every 10 s; when it changes and then stays the same for 10 s (FM has finished saving), import and rebuild."""
    sys.stdout.reconfigure(line_buffering=True)  # show each message as it happens, even into a pipe
    cfg = load_toml(ROOT / "saves" / save / "save.toml")
    path = Path(args.file or cfg.get("save_file") or "").expanduser()
    if not (args.file or cfg.get("save_file")) or not path.is_file():
        raise SystemExit(f"Can't find the save file ({path}). Set save_file in saves/{save}/save.toml, or pass --file.")
    stamp = lambda: (path.stat().st_mtime, path.stat().st_size)
    last, failed = stamp(), None  # the import runs on a change, not for the file as it is now
    print(f"Watching {path.name} for [{save}]: save in Football Manager and the pages update by themselves. Ctrl+C to stop.")
    try:
        while True:
            time.sleep(10)
            try:
                now = stamp()
            except OSError:
                continue  # FM is replacing the file
            if now == last or now == failed:
                continue
            time.sleep(10)
            try:
                if stamp() != now:
                    continue  # still being written: look again in 10 s
            except OSError:
                continue
            print(f"{time.strftime('%H:%M:%S')}  {path.name} changed: updating…")
            try:
                import_save(save, config, args.file, not args.no_match)
                cfg, pages = build(save)
                out = write_pages(save, config, cfg, pages)
                print(f"{time.strftime('%H:%M:%S')}  Done: {out}. Watching again.")
                last = now
            except SystemExit as e:  # a message for people (wrong save, FM still writing…): keep watching
                print(f"{time.strftime('%H:%M:%S')}  Not updated: {e}\nWatching again.")
                failed = now
    except KeyboardInterrupt:
        print("Stopped.")


def screenshots(minutes):
    """The newest images in screenshots_dir, newest first, so an agent can find the ones just taken on any OS."""
    folder = Path(load_config().get("screenshots_dir", default_screenshots_dir())).expanduser()
    if not folder.is_dir():
        raise SystemExit(f"Screenshots folder {folder} doesn't exist: set screenshots_dir in config.toml")
    images = sorted((p for p in folder.iterdir() if p.suffix.lower() in IMAGE_TYPES),
                    key=lambda p: p.stat().st_mtime, reverse=True)
    now = time.time()
    recent = [p for p in images if now - p.stat().st_mtime <= minutes * 60]
    for p in recent:
        print(f"{int(now - p.stat().st_mtime):>6}s ago  {p}")
    if not recent:
        newest = f"; the newest is {images[0].name}, {int((now - images[0].stat().st_mtime) / 60)} min ago" if images else ""
        print(f"No images in {folder} from the last {minutes:g} min{newest}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--save", help="score this save instead of config.toml's active_save")
    ap.add_argument("--open", nargs="?", const="last", choices=PAGES, metavar="PAGE",
                    help=f"open a page afterwards (default: last): {', '.join(PAGES)}")
    sub = ap.add_subparsers(dest="command")
    sub.add_parser("init", help="first-time setup: config.toml and a save")
    sp = sub.add_parser("screenshots", help="list the newest screenshots in screenshots_dir")
    sp.add_argument("--minutes", type=float, default=10, help="how far back to look (default 10)")
    sub.add_parser("share-leagues", help="copy the save's latest league searches to leagues/, names anonymised")
    ip = sub.add_parser("import", help="read the managed club's players and staff from the save file with fmsave, then score")
    ip.add_argument("--file", help="the .fm save file, if not save.toml's save_file")
    ip.add_argument("--no-match", action="store_true", help="skip the match data (match/<date>/): quicker")
    wp = sub.add_parser("watch", help="keep watching the save file: import and rebuild each time FM saves (Ctrl+C to stop)")
    wp.add_argument("--file", help="the .fm save file, if not save.toml's save_file")
    wp.add_argument("--no-match", action="store_true", help="skip the match data: quicker")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):  # a Windows console can't print every name (ğ): don't stop for that
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    if args.command == "init":
        return init()
    if args.command == "screenshots":
        return screenshots(args.minutes)
    config = load_config()
    save = args.save or config["active_save"]
    if args.command == "share-leagues":
        return share_leagues(save)
    if args.command == "watch":
        return watch(save, config, args)
    if args.command == "import":
        import_save(save, config, args.file, not args.no_match)
    cfg, pages = build(save)
    out = write_pages(save, config, cfg, pages)
    if args.open:
        webbrowser.open((out / f"{args.open}.html").resolve().as_uri())


if __name__ == "__main__":
    sys.exit(main())

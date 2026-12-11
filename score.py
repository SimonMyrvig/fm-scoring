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
import ast
import bisect
import csv
import datetime
import functools
import gzip
import hashlib
import heapq
import html
import inspect
import itertools
import json
import math
import os
import platform
import random
import re
import subprocess
import sys
import textwrap
import time
import tomllib
import webbrowser
import zlib
from collections import Counter
from operator import itemgetter, mul
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG = ROOT / "config.toml"


@functools.cache
def out_root():
    """Where the pages go: $FM_OUT_DIR, else config.toml's optional out_dir (e.g. outside OneDrive, so a rebuild isn't uploaded), else out/ beside
    score.py. Read once per process; worker processes inherit the environment and read the same config."""
    if env := os.environ.get("FM_OUT_DIR"):
        return Path(env).expanduser()
    try:
        with open(CONFIG, "rb") as f:
            d = tomllib.load(f).get("out_dir")
    except (OSError, tomllib.TOMLDecodeError):
        d = None
    return Path(d).expanduser() if d else ROOT / "out"
PAGES = ["squad", "plan", "tactics", "signings", "players", "finance", "staff", "charts"]  # keys 1-8, in this order
PAGE_AREAS = (("Squad", ("squad", "plan", "tactics")), ("Market", ("signings", "players")), ("Club", ("finance", "staff", "charts")))  # the nav's three groups
PAGE_ALIASES = {"xi": "plan", "development": "plan", "targets": "signings"}  # old page names: --open accepts them, out/ gets a redirect page for each
EXTRA_PAGES = ["last", "last_staff"]  # unnumbered: linked at the end of the nav only when there are screenshot batches
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
PAGE_LABELS = {"last": "Latest", "last_staff": "Latest staff"}  # nav labels that differ from the page's name (the others: the name, capitalised)
TILE_PAGES = ("plan", "signings")  # pages of tiles (template.html renderTileList), no table
CHANGES_DAYS = 28  # page 3 without screenshots: the squad's changes against their observation at least this many days before the latest
META = {"Name", "Club", "Age", "Left Foot", "Wage", "Transfer Value", "Loan", "Minutes", "Rating", "Division"}  # every other column is an attribute
STAFF_META = {"Name", "Club", "Age", "Job", "Personality", "Team Slot"}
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


# Position names used to be numbers and a word ("6", "wing"); files that still use them keep working: renamed as they're read
POS_ALIAS = {"6": "DM", "8": "CM", "10": "AM", "9": "ST", "wing": "W", "WB/6": "WB/DM"}
STAFF_ALIAS = {"AM": "AsstMgr"}  # the Assistant Manager's label clashed with the attacking midfielder's


def load_weights(name):
    """weights/<name>.toml with old position names renamed (POS_ALIAS) and the staff role AM renamed (STAFF_ALIAS), order kept."""
    w = load_toml(ROOT / "weights" / f"{name}.toml")
    if "outfield" in w:
        w["outfield"] = {POS_ALIAS.get(k, k): v for k, v in w["outfield"].items()}
    for table in ("staff", "staff_names"):
        if table in w:
            w[table] = {STAFF_ALIAS.get(k, k): v for k, v in w[table].items()}
    return w


def load_save_toml(path):
    """A save.toml with old position names in its xi slots' `score` renamed (POS_ALIAS)."""
    cfg = load_toml(path)
    if cfg.get("xi"):
        cfg["xi"] = [{**x, "score": POS_ALIAS.get(x["score"], x["score"])} if "score" in x else x for x in cfg["xi"]]
    return cfg


def money(text):
    """'£1.5K p/w' -> 1500.0, '€2.1M' -> 2100000.0; None for N/A or blank. Any currency symbol."""
    m = re.match(r"\D*?(?:(\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?)|(\d+,\d+)|([\d.]+))\s*([KMB]?)", text.strip(), re.I)  # 1st: thousands separators ('£1,500 p/w' -> 1500.0); 2nd: any other digit,digit is a decimal comma ('1,5K' -> 1500.0)
    return float((m.group(1) or "").replace(",", "") or (m.group(2) or "").replace(",", ".") or m.group(3)) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(4).upper()] if m else None


XI_ROLE_TOTAL = 9  # a slot's roles together add this much on top of its position weights (sum ~31-38, so the match-engine attributes stay the main driver): split between the roles (XI_IN_POSSESSION), then evenly over each role's key attributes
XI_IN_POSSESSION = 2 / 3  # of that, the in-possession role's share when a slot has two roles (in possession first, then out): in possession matters more. A slot with one role gets it all


_WEIGHTED_PLANS = {}  # id(groups) -> (groups, plan): the groups' attribute getters, weights and totals, built once per groups dict


def _weighted_plan(groups):
    hit = _WEIGHTED_PLANS.get(id(groups))
    if hit is not None and hit[0] is groups:
        return hit[1]
    plan = []
    for key, w in groups.items():
        ks = tuple(w)
        get = itemgetter(*ks) if len(ks) > 1 else (lambda attrs, a=ks[0]: (attrs[a],))
        plan.append((key, frozenset(ks), get, tuple(w.values()), sum(w.values())))
    if len(_WEIGHTED_PLANS) > 64:  # throwaway groups dicts (roles built per call) must not pile up
        _WEIGHTED_PLANS.clear()
    _WEIGHTED_PLANS[id(groups)] = (groups, plan)
    return plan


def weighted(attrs, groups):
    """Each group's Σ(attribute × weight) / Σ(weights), for the groups whose attributes are all known."""
    keys = attrs.keys()
    return {key: sum(map(mul, get(attrs), ws)) / total
            for key, ks, get, ws, total in _weighted_plan(groups) if keys >= ks}


def role_weights(w, pos, roles, pos2=None):
    """A position's weights plus XI_ROLE_TOTAL for the slot, split between `roles` (the first, in possession, takes XI_IN_POSSESSION of it; a single role takes all) and then evenly over each role's key attributes (the weights file's [roles]).
    `pos2` (a hybrid slot: a different position out of possession): the base is the two positions' weights, each scaled to its own total, mixed XI_IN_POSSESSION (in
    possession) to the rest (out of possession), and rescaled to the mean of the two totals."""
    base = lambda p: w["gk"] if p == "GK" else w["outfield"][p]
    out = dict(base(pos))
    if pos2 and pos2 != pos:
        a, b = base(pos), base(pos2)
        ta, tb = sum(a.values()), sum(b.values())
        scale = (ta + tb) / 2
        out = {k: (XI_IN_POSSESSION * a.get(k, 0) / ta + (1 - XI_IN_POSSESSION) * b.get(k, 0) / tb) * scale for k in dict.fromkeys([*a, *b])}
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


_CURVE_MEMO = {}  # id(w["curve"]) -> (that dict, {(label, weights, total): level})


def curve_scores(attrs, w):
    """Each [curve_scores.<label>]: Σ(curve value × weight/5) over the known attributes, as the level at which a player
    with all of them equal would be worth the same. Attributes not observed are left out."""
    out = {}
    if not w.get("curve_scores"):
        return out
    hit = _CURVE_MEMO.get(id(w["curve"]))
    if hit is None or hit[0] is not w["curve"]:
        if len(_CURVE_MEMO) > 4:
            _CURVE_MEMO.clear()
        hit = _CURVE_MEMO[id(w["curve"])] = (w["curve"], {})
    memo = hit[1]  # the same attributes at the same total always bisect to the same level: many players share them
    for label, prof in w.get("curve_scores", {}).items():
        m = {a: prof.get(a, 5) / 5 for a in w["curve"] if a in attrs and prof.get(a, 5)}
        total = sum(x * curve_value(w["curve"][a], attrs[a]) for a, x in m.items())
        if not m:
            continue
        memo_key = (label, tuple(m.items()), total)
        lo = memo.get(memo_key)
        if lo is None:
            lo, hi = 1.0, 20.0
            for _ in range(30):  # the total rises with the level: bisect for it
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if sum(x * curve_value(w["curve"][a], mid) for a, x in m.items()) < total else (lo, mid)
            memo[memo_key] = lo
        out[label] = lo
    return out


_LEVEL_TABLES = {}  # id(table dict) -> (the dict, [(attribute, {level: value})]): a curve's value at every whole level, worked out with the same function


def _level_tables(tab, fn):
    hit = _LEVEL_TABLES.get(id(tab))
    if hit is not None and hit[0] is tab:
        return hit[1]
    plan = [(a, {x: fn(pts, x) for x in range(0, 41)}) for a, pts in tab.items()]
    if len(_LEVEL_TABLES) > 16:
        _LEVEL_TABLES.clear()
    _LEVEL_TABLES[id(tab)] = (tab, plan)
    return plan


def win_score(attrs, w):
    """%win: Σ [win] value at the player's level over their observed attributes (None without a [win] table)."""
    if not w.get("win"):
        return None
    try:
        return sum([t[attrs[a]] for a, t in _level_tables(w["win"], curve_value) if a in attrs])
    except KeyError:  # a level that isn't a whole number 0–40
        return sum(curve_value(pts, attrs[a]) for a, pts in w["win"].items() if a in attrs)


PTS_LEVELS = (1, 8, 12, 16, 20)


def pts_value(points, x):
    """A keeper attribute's points per season at level x: straight lines through (1, 8, 12, 16, 20) = (*points[:2], 0, *points[2:])."""
    ys = (*points[:2], 0, *points[2:])
    i = next(i for i in range(1, 4) if x < PTS_LEVELS[i]) if x < 16 else 4
    (x0, y0), (x1, y1) = (PTS_LEVELS[i - 1], ys[i - 1]), (PTS_LEVELS[i], ys[i])
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def pts_score(attrs, w):
    """Keeper pts: Σ [gk_pts] value at the keeper's level over their observed attributes (None without a [gk_pts] table)."""
    if not w.get("gk_pts"):
        return None
    try:
        return sum([t[attrs[a]] for a, t in _level_tables(w["gk_pts"], pts_value) if a in attrs])
    except KeyError:
        return sum(pts_value(pts, attrs[a]) for a, pts in w["gk_pts"].items() if a in attrs)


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
        "fcode": "L" if known["leftFoot"] in ("Strong", "Very Strong") else None,  # no right foot in the screenshots: a strong left foot only (squad_world_info overrides it from the save)
        "ftip": "right foot not imported yet" + (f" (left foot {known['leftFoot']})" if known["leftFoot"] else ""),
        "loan": known["loan"], "wage": known["wage"], "valueLo": known["value"][0], "value": known["value"][1],  # value sorts on the top of FM's range
        "history": history,
    }


# FM's position familiarity bands on its 1–20 position ratings (the pre-game editor's scale, as the FM community documents it; not
# confirmed against FM27's UI): natural 18–20 (green), accomplished 13–17 (light green), competent 10–12 (yellow),
# unconvincing 5–9 (orange), awkward 2–4 (red), ineffectual 1. fmsave's "accomplished" (15–17) is its own label, not FM's.
# Keep in step with template.html's BANDS. A band is 5 (natural) … 0 (ineffectual).
BANDS = [18, 13, 10, 5, 2]  # the lowest rating of natural, accomplished, competent, unconvincing, awkward
NATURAL, ACCOMPLISHED = BANDS[0], BANDS[1]
BAND_NAMES = {5: "natural", 4: "accomplished", 3: "competent", 2: "unconvincing", 1: "awkward", 0: "ineffectual"}
# The factor on a position score by familiarity: natural and accomplished play at full strength; competent (yellow) and
# unconvincing (orange: "can be trained there") a little below, so an equal natural wins; awkward or worse: not playable (None).
# A judgement call, not from FM: small enough that a clearly better trainable player still ranks above a natural.
FAMILIARITY = {5: 1.0, 4: 1.0, 3: 0.97, 2: 0.93}
# Which FM positions (zones) a weights position takes (keep in step with template.html's POS_FM / FM_NEIGH): its own, at their band,
# plus each one's neighbours in FM_NEIGH, one band lower (a natural MC counts as accomplished at DM). Positions: FM_POSITIONS' letters.
POS_FM = {"GK": ["gk"], "CB": ["dc", "sw"], "FB": ["dl", "dr", "wbl", "wbr"], "WB": ["wbl", "wbr", "dl", "dr"], "WB/DM": ["wbl", "wbr", "dm"], "DM": ["dm"], "CM": ["mc"],
          "W": ["ml", "mr", "aml", "amr"], "AM": ["amc"], "ST": ["stc"]}
FM_NEIGH = {"dm": ["mc"], "mc": ["dm", "amc"], "amc": ["mc"], "stc": ["amc"]}


def rating_band(x):
    """FM's familiarity band (5 natural … 0 ineffectual) for a 1–20 position rating."""
    for b, lo in zip((5, 4, 3, 2, 1), BANDS):
        if x >= lo:
            return b
    return 0


class _BandOf(dict):
    """A position-rating letter (A–T = 1–20) -> its familiarity band."""
    def __missing__(self, ch):
        self[ch] = band = rating_band(ord(ch) - 64)
        return band


_BAND_OF = _BandOf()


@functools.lru_cache(maxsize=None)
def zone(fm):
    """(own, neighbours): FM position indexes for a tuple of FM positions; neighbours are FM_NEIGH's, less the own ones."""
    own = [FM_POSITIONS.index(p) for p in fm]
    neigh = sorted({FM_POSITIONS.index(n) for p in fm for n in FM_NEIGH.get(p, [])} - set(own))
    return tuple(own), tuple(neigh)


@functools.lru_cache(maxsize=None)  # a few thousand distinct (ratings string, zone) pairs against ~1M calls on a build
def zone_band(pos, own, neigh):
    """The best band over FM position indexes `own` (a tuple, from zone()), and `neigh` one band lower; None with no ratings."""
    if not pos or len(pos) < len(FM_POSITIONS):
        return None
    bc = _BAND_OF
    b = max([bc[pos[i]] for i in own], default=0)
    if neigh and b < 5:
        b = max(b, max([bc[pos[i]] for i in neigh]) - 1)
    return b


_POS_ZONE = {}  # weights position -> zone(its FM positions)


def pos_band(key, pos):
    """Familiarity band of weights position `key` (None: no ratings, or a position with no mapping)."""
    z = _POS_ZONE.get(key)
    if z is None:
        if key not in POS_FM:
            return None
        z = _POS_ZONE[key] = zone(tuple(POS_FM[key]))
    return zone_band(pos, *z)


def fam_factor(band):
    """FAMILIARITY's factor for a band; 1.0 for None (unknown: full); None when not playable (awkward or worse)."""
    return 1.0 if band is None else FAMILIARITY.get(band)


def slot_band(pos, slot):
    """A player's familiarity band (ratings string `pos`) with an XI slot: zone_band over the slot's FM positions (in possession for a hybrid slot, which
    is what the score's factor follows); a hybrid slot's out-of-possession zone (`zone2`) only has to be unconvincing or better (XI_HYBRID_OTHER_BAND):
    below that the band is 0 (can't play it). None: no FM positions on the slot, or no ratings."""
    if not slot["fmi"]:
        return None
    b = zone_band(pos, *slot["zone"])
    if b is not None and slot.get("zone2"):
        b2 = zone_band(pos, *slot["zone2"])
        if b2 is not None and b2 < XI_HYBRID_OTHER_BAND:
            return 0
    return b


def slot_oop_band(pos, slot):
    """The out-of-possession band of a hybrid slot (None: not hybrid, or no ratings)."""
    return zone_band(pos, *slot["zone2"]) if slot.get("zone2") and slot["fmi"] else None


def slot_starter_ok(pos, slot):
    """Whether a player (ratings string `pos`) may start at an XI slot without the XI_TRAIN_PENALTY: band >= XI_STARTER_BAND over the slot's
    zone; a hybrid slot: XI_HYBRID_IP_BAND (competent) in possession (the phase that matters most) and at least XI_HYBRID_OTHER_BAND out of possession
    (slot_band gives 0 below it). No FM positions on the slot or no ratings: ok."""
    b = slot_band(pos, slot)
    return b is None or b >= (XI_HYBRID_IP_BAND if slot.get("zone2") else XI_STARTER_BAND)


def slot_key(sl):
    """What makes XI slots like each other (one slot group): score position, FM positions and, for a hybrid slot, the out-of-possession pair."""
    return (sl["score"], tuple(sl.get("fm", [])), sl.get("score2"), tuple(sl.get("fm2", [])))


def can_play(key, pos):
    """True unless FM rates him awkward or worse in every zone of weights position `key`; True with no ratings or no mapping."""
    return fam_factor(pos_band(key, pos)) is not None


def playable_score(scores, pos):
    """(best position, its score, off): the highest raw score × familiarity factor among positions he can play (an equal natural wins
    over a trainable one); if none, the highest raw score and off = True."""
    best, top = None, None
    for k, v in scores.items():
        f = fam_factor(pos_band(k, pos))
        if f is not None and (top is None or v * f > top):
            best, top = k, v * f
    if best is not None:
        return best, top, False
    k = max(scores, key=scores.get)
    return k, scores[k], True


def playable_best(scores, pos):
    """(best position, off): playable_score's position."""
    best, _, off = playable_score(scores, pos)
    return best, off


def set_best(r, w):
    """Recompute an outfield row's best / score / vsAge (and its latest history entry) from its `pos`, once attached. Keepers unchanged."""
    if r.get("keeper") or not r.get("pos"):
        return
    ages = sorted(int(a) for a in w["age_benchmark"])
    for o in (r, *r["history"]):  # the row, then every history entry (each at its own age), by the player's current positions
        scores = {k: o[k] for k in w["outfield"] if o.get(k) is not None}
        if not scores:
            continue
        best, s, off = playable_score(scores, r["pos"])  # s: raw × familiarity factor (the cells stay raw)
        bench = w["age_benchmark"][str(min(max(o["age"], ages[0]), ages[-1]))]
        o.update(best=best, score=s, vsAge=s / bench, bestOff=off)


POS_TITLES = {"GK": "goalkeeper", "FB": "full-back", "WB": "wing-back", "CB": "centre-back", "DM": "defensive midfielder", "CM": "central midfielder",
              "W": "winger", "AM": "attacking midfielder", "ST": "striker", "WB/DM": "wing-back / defensive midfielder"}  # column tooltips


def player_cols(w, with_club, with_rating=None, with_ability=False):
    with_rating = with_club if with_rating is None else with_rating
    wage = {"key": "wage", "label": "Wage", "num": True, "fmt": "money"}
    club = [{"key": "club", "label": "Club"}, wage, {"key": "value", "label": "Value", "num": True, "fmt": "range"}]
    return [
        {"key": "name", "label": "Player"},
        *(club if with_club else []),
        {"key": "age", "label": "Age", "num": True},
        *([{"key": "contract", "label": "Contract", "num": True, "fmt": "cdate", "title": "contract end; sorts by time left"},
           {"key": "ca", "label": "CA", "num": True, "title": "current ability, FM's 1–200 (the true number; FM shows stars)"},
           {"key": "pa", "label": "PA", "num": True, "title": "potential ability, FM's 1–200"}] if with_ability else []),
        *([] if with_club else [wage]),
        {"key": "fcode", "label": "Foot", "fmt": "foot", "title": "preferred foot: L / R, or L/R when both are Strong (15+); hover for both feet. Before the right foot is imported only a strong left foot shows. (The filter left=yes still means Fairly Strong or better with the left foot.)"},
        *({"key": p, "label": p, "num": True, "fmt": "f1", "title": POS_TITLES.get(p, "")} for p in ["GK", *w["outfield"]]),  # curve scores: computed, not shown
        *([{"key": "win", "label": "%win", "num": True, "fmt": "win",
                                                  "title": "how much a whole team of this player would change win rate, in points; 0 = average"}] if w.get("win") else []),
        *([{"key": "pts", "label": "GKpts", "num": True, "fmt": "pts",
                                                  "title": "league points a season a keeper like this adds against an average (level-12) keeper"}] if w.get("gk_pts") else []),  # keepers only
        {"key": "best", "label": "Best", "title": "the position where this player scores highest"},
        {"key": "vsAge", "label": "vs Age", "num": True, "fmt": "pct", "title": "best score against the benchmark for their age; 100% = on track for their age"},
        *([{"key": "rating", "label": "Rating", "num": True, "fmt": "f2", "dimUnder": ["minutes", TACTICS_RELIABLE],
            "title": f"average match rating this season; dim under {TACTICS_RELIABLE} minutes (too few to mean much)"},
           {"key": "minutes", "label": "Mins", "num": True}] if with_rating else []),
    ]


STATUS_LABELS = {"star_player": "star", "important_player": "important", "first_choice_goalkeeper": "important",
                 "regular_starter": "regular", **dict.fromkeys(["squad_player", "fringe_player", "impact_sub", "b_team_regular"], "squad"),
                 **dict.fromkeys(["backup", "emergency_backup", "goalkeeper_emergency_backup", "cup_goalkeeper", "domestic_cup_goalkeeper"], "backup"),
                 **dict.fromkeys(["breakthrough_prospect", "future_prospect", "youngster"], "prospect"), "surplus_to_requirements": "surplus"}
STATUS_ORDER = ["star", "important", "regular", "squad", "backup", "prospect", "surplus"]  # the Status column sorts in this order, best first


def squad_cols(w):
    """The squad page's columns: the main ones in the order of a scout's read (who, age, role, best position and score, ability, minutes,
    contract, wage, vs Age); the rest ("more": value, left foot, every position, %win, GKpts) show with all columns (v)."""
    by = {c["key"]: c for c in player_cols(w, False, with_rating=True, with_ability=True)}
    by["minutes"]["title"] = "minutes played this season, all competitive matches"
    by["score"] = {"key": "score", "label": "Score", "num": True, "fmt": "score", "default": True,
                   "title": "the best position's score (keepers: the goalkeeper score), on FM's 1-20 scale; the default sort"}
    by["status"] = {"key": "status", "sortKey": "statusRank", "label": "Status", "title": "his squad status in the save: star, important, regular, squad, backup, prospect, surplus"}
    by["value"] = {"key": "value", "label": "Value", "num": True, "fmt": "range"}
    main = ["name", "age", "status", "best", "fcode", "score", "ca", "pa", "minutes", "rating", "contract", "wage", "vsAge"]
    more = [k for k in by if k not in main]
    return [by[k] for k in main] + [{**by[k], "more": True} for k in more]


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

# The players page's region choice (key h): FIFA nation codes (as the world file's `div` prefix and `nat`) by confederation. A player is in the
# region of his club's nation (div[:3]); a free agent, or a club with no division, in his nationality's. "Home" is the managed club's nation.
REGIONS = {
    "eur": "ALB AND ARM AUT AZE BEL BIH BLR BUL CRO CYP CZE DEN ENG ESP EST FIN FRA FRO GEO GER GIB GRE HUN IRL ISL ISR ITA KAZ KOS LIE LTU LUX "
           "LVA MDA MKD MLT MNE NED NIR NOR POL POR ROU RUS SCO SMR SRB SUI SVK SVN SWE TUR UKR WAL",
    "sam": "ARG BOL BRA CHI COL ECU PAR PER URU VEN",
    "nca": "AIA ANT ARU ATG BAH BER BLZ BRB CAN CRC CUB CUW DMA DOM GLP GRN GUA GUF HAI HON JAM LCA MEX MSR MTQ PAN SKN SLV SMN SXM TCA TRI USA VGB VIN",
    "aso": "AFG AUS BHR CHN FIJ HKG IDN IND IRN IRQ JPN KGZ KOR KSA KUW LBN MAC MAS MDV NCL NZL OMA PAK PHI PLE QAT SIN SYR THA TJK TKM TLS UAE UZB VAN VIE YEM",
    "afr": "ALG ANG BDI BEN BFA BOT CGO CHA CIV CMR COD COM CPV CTA DJI EGY EQG ERI ETH GAB GAM GHA GNB GUI KEN LBR LBY LES MAD MAR MLI MOZ MRI MTN MWI NAM NGA NIG "
           "REU RSA RWA SDN SEN SEY SLE SOM SSD STP SWZ TAN TOG TUN UGA ZAM ZAN ZIM",
}
REGIONS = {k: v.split() for k, v in REGIONS.items()}
REGION_LABELS = [("home", "Home"), ("eur", "Europe"), ("sam", "South America"), ("nca", "North & Central America"), ("aso", "Asia & Oceania"),
                 ("afr", "Africa"), ("all", "All")]
REGION_OF = {code: region for region, codes in REGIONS.items() for code in codes}
# EU and EEA nationalities (no work permit needed in a member club). The save holds ONE nationality per player (no second passport, no
# work-permit data), so the page's non-EU tag is a hint only: check in FM. Switzerland and the UK are told apart in the tag's tooltip.
EU_EEA = ("AUT BEL BUL CRO CYP CZE DEN EST FIN FRA GER GRE HUN IRL ITA LVA LTU LUX MLT NED POL POR ROU SVK SVN ESP SWE ISL LIE NOR").split()
NON_EU_NOTES = {"SUI": "Swiss: not EU / EEA, but EU free-movement terms by treaty", **{c: "UK nationality: not EU since Brexit" for c in ("ENG", "SCO", "WAL", "NIR")}}

WORLD_MORE_CHUNK = 10000  # rows per out/<save>/world/<n>.js: the players page's "whole database" toggle (key z) loads them
WORLD_SHARDS = 128  # the history overlay loads one of these files (players whose uid % 128 = n) when it opens


_FP_MEMO = {}


def file_fp(path):
    """[name, size, crc32 of the content] of a file: what a stamp or cache keys a world file on. Not the mtime: out/ and saves/ sync
    between computers (OneDrive), which rewrite mtimes, so the same file would never match. Remembered for the run per (path, size, mtime)."""
    path = Path(path)
    st = path.stat()
    k = (str(path), st.st_size, st.st_mtime_ns)
    fp = _FP_MEMO.get(k)
    if fp is None:
        crc = 0
        with open(path, "rb") as f:
            while chunk := f.read(1 << 22):
                crc = zlib.crc32(chunk, crc)
        fp = _FP_MEMO[k] = [path.name, st.st_size, crc]
    return fp


def _code_text(o):
    """What code_fp hashes for one object: for a function / class, its syntax tree without docstrings (ast.dump: no comments, no line
    numbers, the same on every OS); for anything else, repr(). Source that can't be read gives the qualified name and a marker, so the
    build goes on (the version constants still invalidate)."""
    if not callable(o):
        return repr(o)
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(o)))
    except (OSError, TypeError, SyntaxError, IndentationError):
        return f"{getattr(o, '__module__', '')}.{getattr(o, '__qualname__', repr(o))}<no source>"
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(tree)


def code_fp(*objs):
    """A short fingerprint (blake2b hex) of code and constants: the syntax tree of each function / class given (docstrings and comments
    don't count), repr() of anything else. Cache keys add it so they follow the code that produces the cached numbers, whether or not
    someone bumped a version constant."""
    h = hashlib.blake2b(digest_size=8)
    for o in objs:
        h.update(_code_text(o).encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


@functools.cache  # per process; clear_memory_caches() drops it for `watch`
def _growth_fp():
    """code_fp of the growth fit: _fit_growth, what it calls, and the GROWTH_* constants they read."""
    return code_fp(_fit_growth, _growth_read, _growth_files, _growth_cells, _growth_cell, _growth_adj, _gap_bucket, _quantile, world_files, _world_has_ca,
                   GROWTH_VERSION, GROWTH_AGES, GROWTH_GAP_CUTS, GROWTH_MIN_CELL, GROWTH_MIN_USE, GROWTH_PAIR_DAYS, GROWTH_BASE_SPACING,
                   GROWTH_MOM_DAYS, GROWTH_WIDEN, GROWTH_PROF_CUTS, GROWTH_AMB_CUTS, GROWTH_ADJ_AGE, GROWTH_ADJ_GAP, GROWTH_MOM_AGE,
                   GROWTH_MOM_GAP, GROWTH_MOM_CAP, GROWTH_FALLBACK)


@functools.cache  # per process; clear_memory_caches() drops it for `watch`
def _history_fp():
    """code_fp of the history files: write_world_history, the world readers and letter coding it uses, and their constants."""
    return code_fp(write_world_history, _history_cache_load, world_strings, read_world, _read_world_csv, world_files, _Letters,
                   HISTORY_VERSION, WORLD_SHARDS, WORLD_META, LETTERS_SEED)


def world_files(save_dir):
    return sorted(p for p in (save_dir / "world").glob("*.csv.gz") if not p.name.endswith("_staff.csv.gz"))  # the staff files are beside them


@functools.cache  # the players page, the charts page and the squad's positions each read the latest one
def read_world(path):
    """(attribute names, rows as dicts) from one world/<date>.csv.gz."""
    import gc, gzip
    with open(path, "rb") as f:
        text = gzip.decompress(f.read()).decode("utf-8")
    gc.disable()  # 8M small objects, none garbage: the collector only slows this down (2x)
    try:
        # a line with no quote is split on its commas (3x quicker than the csv module); the few with quotes (a name with a comma) go
        # through csv. A quoted field holding a line break would be cut in two: those files are read by csv from the top
        nl = "\r\n" if "\r\n" in text[:100000] else "\n"
        lines = text.split(nl)
        if lines and lines[-1] == "":
            lines.pop()
        del text
        header = next(csv.reader(lines[:1]), [])
        rows = []
        for line in lines[1:]:
            if '"' in line:
                if line.count('"') % 2:
                    return _read_world_csv(path)
                rows.append(dict(zip(header, next(csv.reader([line]), []))))
            elif line:
                rows.append(dict(zip(header, line.split(","))))
            else:
                rows.append({})  # a blank line: what the csv module makes of it
        return [k for k in header if k not in WORLD_META], rows
    finally:
        gc.enable()


def _read_world_csv(path):
    """read_world through the csv module alone (a quoted field with a line break in it)."""
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        return [k for k in header if k not in WORLD_META], [dict(zip(header, row)) for row in reader]


def read_world_uids(path, uids):
    """(attribute names, the rows of read_world(path) whose uid is in `uids`, in file order), without parsing the other 99%: only
    a line whose first field (the uid, never quoted) is wanted goes through the csv module (the file is unzipped and split as bytes,
    which is much quicker than decoding every line). For the older files a trend or loan walk looks up a handful of players in.
    Reads the whole file the usual way if a wanted line ends inside a quoted field."""
    import gzip
    wanted = {u.encode() for u in uids}
    with open(path, "rb") as f:
        data = gzip.decompress(f.read())
    lines = data.split(b"\n")
    del data
    header = next(csv.reader([lines[0].decode("utf-8")]), [])
    if header and header[0] == "uid":
        rows = []
        for line in lines:
            if line[:line.find(b",")] in wanted:
                text = line.decode("utf-8")
                row = next(csv.reader([text]), [])
                if len(row) != len(header) or text.count('"') % 2:
                    break  # a line break inside a name: let the csv module read the whole file
                rows.append(dict(zip(header, row)))
        else:
            return [k for k in header if k not in WORLD_META], rows
    attrs, rows = read_world.__wrapped__(path)
    return attrs, [r for r in rows if r["uid"] in uids]


_UID_ROWS = {}  # world file -> (name, size, mtime) key, the uids read, the rows read (file order): older files are read once per build
_UID_HINT = set()  # uids the plan page will ask older files about (the club's players, its loans out): read together with the first ask


def read_world_uids_shared(path, uids):
    """read_world_uids, but a file is read once per build for everything asked: the first read also takes _UID_HINT's uids, later asks
    about uids already covered answer from the saved rows (only those, not whole files: the older files stay out of memory)."""
    st = path.stat()
    key = (path.name, st.st_size, st.st_mtime_ns)
    hit = _UID_ROWS.get(path)
    uids = set(uids)
    if hit is None or hit[0] != key or not uids <= hit[1]:
        covered = uids | _UID_HINT | (hit[1] if hit is not None and hit[0] == key else set())
        attrs, rows = read_world_uids(path, covered)
        hit = _UID_ROWS[path] = (key, covered, attrs, rows)
    return hit[2], [r for r in hit[3] if r["uid"] in uids]


class _Letters(dict):
    """An attribute's CSV text -> its letter (1–20 -> A–T, blank -> -)."""
    def __missing__(self, text):
        self[text] = letter = chr(64 + int(text))
        return letter


LETTERS_SEED = {"": "-"}  # the letters table starts with this (part of the history fingerprint)
LETTERS = _Letters(LETTERS_SEED)


class _Ints(dict):
    """An attribute's CSV text -> its int, looked up (faster than int() on 100k rows of 45 attributes)."""
    def __missing__(self, text):
        self[text] = n = int(text)
        return n


INTS = _Ints()
INTS_OR_NONE = _Ints({"": None})  # the same, an empty attribute (no value) being None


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


def parent_clubs(rows):
    """{club: (its reputation, its division)} from a world file's rows, for persuadable(): a player out on loan is judged by his parent club."""
    parents = {}
    for r in rows:
        if r["club"] and r.get("club_rep") and r["club"] not in parents:
            parents[r["club"]] = (r["club_rep"], r["div"])
    return parents


def persuadable(r, my_rep, home=("ENG", "SCO"), parents=None):
    """The chance (0–1) a player at another club would consider a transfer to a club of reputation my_rep; 0 above the
    cap. None (unknown) for free agents, at a club outside the home nations (home_nations: where the model was fitted),
    or where their club's reputation isn't known. With `parents` (parent_clubs()), a player on loan from a club in it is judged
    by that club (its reputation and division, and without the PERSUADE_LOAN term: the model was fitted on the club he's at and the loan flag, so
    parent reputation plus the flag would be off-model); every page passes it, so they agree."""
    if parents and r.get("loan") and r.get("loan_from") in parents:
        rep_, div_ = parents[r["loan_from"]]
        r = {**r, "club": r["loan_from"], "club_rep": rep_, "div": div_, "loan": None}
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


WORLD_CA_MARGIN = 20  # the players page drops anyone whose CA is more than this below the squad bar...
WORLD_PA_MARGIN = 10  # ...unless he's young (YOUNG_AGE or under) with a PA within this of it...
WORLD_FREE_CA_MARGIN = 40  # ...or a free agent with a CA within this of it. Players without a CA (files before 2030-08) stay.


def squad_bar(mine, xi=None):
    """The squad's CA bar: its best XI's weakest starter's CA when xi (xi_page's tiles) has one, else the median CA of
    the managed club's players in the world file. None when none of them has a CA."""
    by_name = {r["name"]: r for r in mine}
    tile = next((t for t in xi or [] if t.get("xi")), None)
    cas = [int(by_name[s["player"]["name"]]["ca"]) for s in (tile["slots"] if tile else []) if s.get("player")
           and by_name.get(s["player"]["name"], {}).get("ca")]
    if cas:
        return min(cas)
    cas = sorted(int(r["ca"]) for r in mine if r.get("ca"))
    return cas[len(cas) // 2] if cas else None


def xi_bars(mine, xi, w, attrs, cfg):
    """The players page's Gain bars, one per slot group (slots sharing score position, FM positions and roles: the signings page's groups, `xi_page`):
    [{pos, slots, label, own, neigh, needs, bar}], bar = the weakest starter's plain position score plus the foot rule at his own slot (`foot_adj`; the
    signings page's bar has the slot's role weights on top, which the page doesn't have), own / neigh = the FM position indexes `zone()` of the group's
    positions (no FM positions: both empty, full factor), needs = `slot_foot` of each slot of the group and slots their names (a candidate is judged at
    the slot that suits his feet best, `foot_best`). The page's Gain = his plain score at a group's position x familiarity + the best `footAdj` - bar, the best over groups
    (template.html gainOf: keep in step). None without a best XI."""
    tile = next((t for t in xi or [] if t.get("xi")), None)
    if not tile:
        return None
    by_name = {r["name"]: r for r in mine}
    gk_groups = {"GK": w["gk"]}
    cfg_slots = [{**s, "fneed": slot_foot(s)} for s in cfg.get("xi", [])]
    groups = {}
    for slot, cs in zip(tile["slots"], cfg_slots):
        g = groups.setdefault((*slot_key(cs), tuple(cs.get("roles", []))), {"first": cs, "bar": None, "labels": [], "needs": []})
        g["labels"].append(cs["slot"])
        g["needs"].append(cs["fneed"])
        r = by_name.get(slot["player"]["name"]) if slot.get("player") else None
        if r is None:
            continue
        ws = weighted({k: INTS[r[k]] for k in attrs if r[k]}, gk_groups if cs["score"] == "GK" else w["outfield"])
        sc = ws.get(cs["score"])
        if sc is not None and cs.get("score2"):  # a hybrid slot: the plain score is the mean of its two positions'
            sc = None if ws.get(cs["score2"]) is None else XI_IN_POSSESSION * sc + (1 - XI_IN_POSSESSION) * ws[cs["score2"]]
        if sc is None:
            continue
        sc += foot_adj(r, cs)[0]
        if g["bar"] is None or sc < g["bar"]:
            g["bar"] = sc
    out = []
    for (pos, fm, pos2, fm2, _), g in groups.items():
        if g["bar"] is None:
            continue
        own, neigh = zone(fm)
        o = {"pos": pos, "slot": g["first"]["slot"], "label": " · ".join(g["labels"]), "own": list(own), "neigh": list(neigh),
             "needs": [list(n) if n else None for n in g["needs"]], "slots": g["labels"], "bar": round(g["bar"], 3)}
        if pos2:  # hybrid group: his plain score = XI_IN_POSSESSION of the first position's + the rest of the second's, his band the in-possession zone's, the out-of-possession one unconvincing or better (template.html gainOf)
            own2, neigh2 = zone(fm2)
            o.update({"pos2": pos2, "own2": list(own2), "neigh2": list(neigh2)})
        out.append(o)
    return out or None


def bar_slopes(rows, bars, w, attrs):
    """k per Gain bar (xi_bars order): the score a CA point carries at the bar's position, the least-squares slope of the plain position score on CA
    over the same deterministic sample of world players as youth_slopes (YOUTH_K_CA, YOUTH_K_AGES, about YOUTH_K_SAMPLE rows; keepers for a GK bar,
    outfield players otherwise). YOUTH_K_FALLBACK under 30 usable rows or no CA spread. Feeds the players page's Gain 2y."""
    pool = [r for r in rows if r.get("ca") and r.get("age") and YOUTH_K_CA[0] <= int(r["ca"]) <= YOUTH_K_CA[1] and YOUTH_K_AGES[0] <= int(r["age"]) <= YOUTH_K_AGES[1]]
    pool = pool[::max(1, len(pool) // YOUTH_K_SAMPLE)]
    scored = [(bool(r["keeper"]), int(r["ca"]), weighted({k: INTS[r[k]] for k in attrs if r[k]}, {"GK": w["gk"]} if r["keeper"] else w["outfield"])) for r in pool]
    out = []
    for b in bars:
        p2 = b.get("pos2")  # a hybrid bar: XI_IN_POSSESSION of the in-possession position's score + the rest of the other's (as xi_bars / gainOf)
        pts = [(ca, sc[b["pos"]] if not p2 else XI_IN_POSSESSION * sc[b["pos"]] + (1 - XI_IN_POSSESSION) * sc[p2])
               for keeper, ca, sc in scored if keeper == (b["pos"] == "GK") and b["pos"] in sc and (not p2 or p2 in sc)]
        k = YOUTH_K_FALLBACK
        if len(pts) >= 30:
            mx, my = sum(x for x, _ in pts) / len(pts), sum(y for _, y in pts) / len(pts)
            sxx = sum((x - mx) ** 2 for x, _ in pts)
            if sxx:
                k = round(sum((x - mx) * (y - my) for x, y in pts) / sxx, 3)
        out.append(k)
    return out


def grow_pers(r):
    """[professionalism, ambition] of a world row for the players page's Proj column: only where growth adjustments apply (age <= GROWTH_ADJ_AGE
    and PA - CA >= GROWTH_ADJ_GAP), else [None, None] (the projection ignores them there, so the page doesn't need them)."""
    if r.get("age") and r.get("ca") and r.get("pa") and int(r["age"]) <= GROWTH_ADJ_AGE and int(r["pa"]) - int(r["ca"]) >= GROWTH_ADJ_GAP:
        return [int(r[k]) if r.get(k) else None for k in ("professionalism", "ambition")]
    return [None, None]


def growth_page(model):
    """The growth model as the players page needs it (WORLD.growth; template.html's growCell / projCA must stay in step with _growth_cell,
    _growth_adj and project_ca, 12 months, no momentum): cells {"age:bucket": [p10, p50, p90]}, the fallback table, the shifts and cuts."""
    return {"ages": list(GROWTH_AGES), "gapCuts": list(GROWTH_GAP_CUTS), "cells": {k: v[:3] for k, v in model["cells"].items()},
            "fallback": [[lo, hi, [list(t) for t in row]] for (lo, hi), row in GROWTH_FALLBACK],
            "prof": model["prof"], "amb": model["amb"], "profCuts": list(GROWTH_PROF_CUTS), "ambCuts": list(GROWTH_AMB_CUTS),
            "adjAge": GROWTH_ADJ_AGE, "adjGap": GROWTH_ADJ_GAP}


def world_page(save_dir, w, managed, xi=None, cfg=None):
    """The players page from the latest world file: compact rows the page decodes and scores itself (those who could be
    targets: see WORLD_CA_MARGIN), and the reputation cap and division the page's toggles start from. None without a world file."""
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
    parents = parent_clubs(rows)  # a player out on loan is judged by his parent club, not the club he's at

    def parent_view(r):  # the row as the parent club sees it (for the club reputation column)
        if r.get("loan") and r.get("loan_from") in parents:
            return {**r, "club_rep": parents[r["loan_from"]][0]}
        return r

    pers = lambda r: None if (p := persuadable(r, my_rep, home, parents)) is None else round(p * 100)
    bar = squad_bar(mine, xi)
    bars = xi_bars(mine, xi, w, attrs, cfg or {})
    if bars:  # k: the score a CA point carries in each bar's group (Gain 2y = Gain + k x the CA he gains in 2 years)
        bars = [{**b, "k": k} for b, k in zip(bars, bar_slopes(rows, bars, w, attrs))]
    covered = my_div[:3] in ("ENG", "SCO", "")  # the persuadable model was fitted on English and Scottish clubs

    def keep(r):  # could he be a target? (no bar or no CA: yes)
        if bar is None or not r.get("ca"):
            return True
        ca = int(r["ca"])
        if ca >= bar - WORLD_CA_MARGIN:
            return True
        if not r["club"] and ca >= bar - WORLD_FREE_CA_MARGIN:
            return True
        return bool(r["age"]) and int(r["age"]) <= YOUNG_AGE and bool(r.get("pa")) and int(r["pa"]) >= bar - WORLD_PA_MARGIN

    out, more, moved = [], [], 0  # the page's rows (possible targets) and the rest of the database (world/<n>.js chunks, loaded by the "whole database" toggle)
    for r, s in zip(rows, strings):
        if r["club"] == managed or r.get("loan_from") == managed:  # your own players, and those you've loaned out: the squad page
            continue
        if r.get("future_club") and (r.get("future_date") or "") > game:  # an agreed move that has not started (sold, or signed by someone, incl. you): not a target
            if keep(r):  # count only players who'd otherwise be possible targets: the whole database has ~1,100 agreed moves, mostly irrelevant
                moved += 1
            continue
        pv = parent_view(r)
        (out if keep(r) else more).append(
            [int(r["uid"]), r["name"], clubs.setdefault(r["club"], len(clubs)), divs.setdefault(r["div"], len(divs)), r["nat"],
             int(r["age"]) if r["age"] else None, int(r["foot"]) if r["foot"] else None, int(r["wage"]) if r["wage"] else None,
             int(r["value"]) if r["value"] else None, int(r["rep"]) if r["rep"] else 0, 1 if r["keeper"] else 0,
             int(r["minutes"]) if r["minutes"] else None, float(r["rating"]) if r["rating"] else None, s, pers(r),
             r.get("positions") or None, (r.get("loan_from") or 1) if r.get("loan") else None,  # on loan: from this club (1: not known)
             days_left(r, game), int(r["ca"]) if r.get("ca") else None, int(r["pa"]) if r.get("pa") else None,
             int(pv["club_rep"]) if pv.get("club_rep") else None,  # contract: days from the game date; then the player's club's reputation (his parent club's on loan)
             *grow_pers(r),  # professionalism, ambition (only where the growth model uses them)
             int(r["right_foot"]) if r.get("right_foot") else None])  # last: the right foot (1-20; `foot` above is the left)
    data = {"world": True, "total": len(rows), "bar": bar,"date": files[-1].name[:10], "attrs": attrs, "clubs": list(clubs), "divs": list(divs), "rows": out,
            "moved": moved, "moreRows": len(more), "moreChunks": -(-len(more) // WORLD_MORE_CHUNK), "more": more,  # `more` goes to world/<n>.js in write_pages (write_world_more), never into the page
            "cap": PERSUADE_CAP * my_rep if my_rep else None, "ipShare": XI_IN_POSSESSION, "bars": bars, "footRule": {"fine": FOOT_DEF_FINE, "okAt": FOOT_DEF_OK_AT, "ok": FOOT_DEF_OK, "weak": FOOT_DEF_WEAK, "wide": FOOT_WIDE, "wideAt": FOOT_WIDE_AT},
            "myRep": my_rep, "myDiv": my_div, "myNat": my_div[:3] or "ENG", "managed": managed,
            "growth": growth_page(growth_model(save_dir)),
            "regionOf": REGION_OF, "regionLabels": REGION_LABELS, "euEea": EU_EEA, "nonEuNotes": NON_EU_NOTES,
            "shards": WORLD_SHARDS, "scoring": {"win": w.get("win", {}), "gk_pts": w.get("gk_pts", {}), "age": w["age_benchmark"]}}
    cols = player_cols(w, True)
    cols.insert(2, {"key": "div", "label": "Div"})
    if rows and "ca" in rows[0]:  # files from before 2030-08 have no contract or ability
        at = next(i for i, c in enumerate(cols) if c["key"] == "age") + 1
        cols[at:at] = [{"key": "contract", "label": "Contract", "num": True, "fmt": "cdate", "title": "contract end (blank: none); sorts by time left; filter in months left: contract<=6"},
                       {"key": "ca", "label": "CA", "num": True, "title": "current ability, FM's 1–200 (the true number; FM shows stars)"},
                       {"key": "pa", "label": "PA", "num": True, "title": "potential ability, FM's 1–200"},
                       {"key": "potGap", "label": "Pot gap", "num": True, "title": "PA minus CA: room left to grow"},
                       {"key": "proj", "label": "Proj", "num": True, "fmt": "proj",
                        "title": "projected CA in 12 months (median), capped at his PA; hover a cell for the 10th-90th percentile. The growth model fitted on this save's world "
                                 "files (age, PA - CA, professionalism and ambition); unlike the plan page it leaves out momentum (his pace over the last months)"}]
    # Default view for people: the rest ("more": Left, the score at each position, %win, GKpts, vs Age, Pot gap, Nat, and Maybe where the model isn't
    # fitted) shows with the page's "all columns" (v)
    for c in cols:
        if c.get("fmt") in ("f1", "win") or c["key"] in ("pts", "potGap", "proj", "nat", "vsAge"):
            c["more"] = True
    at = next(i for i, c in enumerate(cols) if c["key"] == "best") + 1
    extra = [{"key": "score", "label": "Score", "num": True, "fmt": "score", "title": "the best position's score, on FM's 1–20 scale"}]
    if bars:
        extra.append({"key": "gain", "label": "Gain", "num": True, "fmt": "gain",
                      "title": "his Score at the XI slot he can play where he beats your weakest starter by most: his position score there, with position familiarity and the foot rule "
                               "(a weak foot for the slot's side costs 0.1 / 0.3), minus that starter's score at it (same rule); position scores only, no slot roles: the signings "
                               "page has those, so its gains differ a little; positive = better than your weakest starter there"})
    if bars:
        extra.append({"key": "g2", "label": "Gain 2y", "num": True, "fmt": "gain2", "default": True,
                      "title": "Gain plus what his growth is worth: Gain + k x (his median CA in 24 months - CA now), k = the score a CA point carries at the slot group that gave his Gain "
                               "(fitted on the world file's players, as the plan page's youth pathway does). The growth model's two 12-month steps, capped at PA, no momentum. "
                               "A 20-year-old with room to grow ranks above a 34-year-old at the same ability. Blank: no best XI; no CA: same as Gain"})
    else:
        extra[0]["default"] = True  # sorted on first: Gain 2y (with a best XI), else Score
    extra.append({"key": "maybe", "sortKey": "maybeSort", "label": "Maybe", "num": True, "fmt": "maybe", "more": not covered,
                  "title": (f"chance he'd consider a transfer to {managed} (FM's \"Player's interest\": Persuadable); free = a free agent; – = unknown. A player out on loan is judged by his "
                            "parent club. ") + ("The model was fitted on English and Scottish clubs." if covered
                                                else "An estimate: the model was fitted on English and Scottish clubs, not on this save's.")})
    cols[at:at] = extra
    return cols, data


def world_count(d):
    """'61,500 of 128,212': the players page's rows kept, of everyone in the world file."""
    return f"{len(d['rows']):,} of {d['total']:,}" + (f", +{d['moreRows']:,} extra rows in {d['moreChunks']} chunks" if d.get("moreRows") else "")


def write_world_more(data, out):
    """The players page's whole-database rows: data['more'] (rows in the page's compact format: every player of the latest world file that
    world_page left out) into out/<save>/world/<n>.js, WORLD_MORE_CHUNK rows each, as `WORLDMORE(n,[rows])` (a script tag loads them: works from
    file://). Returns the page's data without the rows. A file that is already right is left alone; chunk files an earlier build left beyond the
    last one are removed (only <digits>.js in that folder)."""
    more = data.get("more") or []
    data = {k: v for k, v in data.items() if k != "more"}
    folder = out / "world"
    n = 0
    if more:
        folder.mkdir(exist_ok=True)
        for n, i in enumerate(range(0, len(more), WORLD_MORE_CHUNK), 1):
            text = f"WORLDMORE({n - 1},{dumps(more[i:i + WORLD_MORE_CHUNK])});".replace("</", "<\\/")
            f = folder / f"{n - 1}.js"
            if not f.exists() or f.read_text(encoding="utf-8") != text:
                f.write_text(text, encoding="utf-8")
    if folder.is_dir():
        for f in folder.glob("*.js"):
            if f.stem.isdigit() and int(f.stem) >= n:
                f.unlink()
    return data


def leaving(r, game):
    """(new club, start date, new weekly wage or None) when a world row has an agreed move that starts after the game date (future_club / future_date,
    from fmsave's contract chain: a completed transfer whose window has not opened, or a pre-contract), else None. Only meaningful for the managed club's
    own players: they are still at the club in the save but are sold."""
    d = r.get("future_date")
    if not d or d <= game or not r.get("future_club"):
        return None
    return r["future_club"], d, int(r["future_wage"]) if r.get("future_wage") else None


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


_WAGE_EST = {}  # id(fit) -> (fit, {(ca, rep, age, my_rep): estimate})


def wage_estimate(fit, r, my_rep):
    """What a player would ask a club of reputation my_rep (€ a week, FM's rounding): the fit's median for his ability, reputation
    and age. None without a fit or those."""
    if not fit or not my_rep or not r.get("ca") or not r["age"]:
        return None
    key = (r["ca"], r["rep"], r["age"], my_rep)  # players share abilities, reputations and ages: ~10k distinct against ~125k asks
    memo = _WAGE_EST.get(id(fit))
    if memo is None or memo[0] is not fit:
        _WAGE_EST.clear()
        memo = _WAGE_EST[id(fit)] = (fit, {})
    est = memo[1].get(key)
    if est is None:
        x = wage_x(int(r["ca"]), int(r["rep"] or 0), my_rep, int(r["age"]))
        est = memo[1][key] = fm_round(math.exp(sum(c * v for c, v in zip(fit["beta"], x))), WAGE_STEPS)
    return est


def warnings(r):
    """Hidden-attribute flags for a candidate: [[tag, tooltip]]."""
    out = []
    if r.get("injury_proneness") and int(r["injury_proneness"]) >= INJURY_PRONE:
        out.append(["injury-prone", f"injury proneness {r['injury_proneness']} of 20 (hidden; high = injured often)"])
    if r.get("consistency") and int(r["consistency"]) <= INCONSISTENT:
        out.append(["inconsistent", f"consistency {r['consistency']} of 20 (hidden; low = performances vary)"])
    return out


# --- Preferred foot (squad / players / signings pills) and the foot rule on a slot's score ---
FOOT_EITHER = 15  # both feet at least this (FM's "Strong"): "either" (L/R)
FOOT_DEF_FINE = 15  # CB / FB / WB slot: the foot of that side at least this: no change
FOOT_DEF_OK_AT = 11  # ... this up to FOOT_DEF_FINE - 1: FOOT_DEF_OK; below it: FOOT_DEF_WEAK
FOOT_DEF_OK, FOOT_DEF_WEAK = -0.1, -0.3  # score points off a defender's slot score for a mid / weak foot on the slot's side (a centre-back on the left wants a left foot)
FOOT_WIDE, FOOT_WIDE_AT = -0.1, 10  # wide attacker / midfielder: his preferred foot (by role) this weak or weaker: this off. Roles decide the foot, so the rule is small
FOOT_SIDE_FM = {"dl": "L", "wbl": "L", "aml": "L", "ml": "L", "dr": "R", "wbr": "R", "amr": "R", "mr": "R"}  # an FM position's side; the rest (dc, dm, mc, amc, stc, sw, gk) is central
FOOT_DEF_POS = {"CB", "FB", "WB"}  # weights positions whose slot wants the foot of its side
FOOT_SAME_ROLES = {"Winger", "Wide Midfielder"}  # in-possession roles that want the same-side foot (a right winger: right foot, to cross)
FOOT_OPP_ROLES = {"Inside Winger", "Inside Forward", "Wide Playmaker"}  # ... and the opposite foot (cuts inside to shoot or pass); other roles: no foot rule


def foot_pref(left, right):
    """(code, tooltip) for the foot pills: code L / R / L/R (either: both feet FOOT_EITHER+) or None. With no right foot (a world file from before
    it was imported) a left foot of 15+ shows L, else no code; the tooltip says what's missing."""
    l = int(left) if left not in (None, "") else None
    r = int(right) if right not in (None, "") else None
    if l is None:
        return None, "foot not known"
    if r is None:
        return ("L" if l >= FOOT_EITHER else None), f"left foot {foot_word(l)}; right foot not imported yet"
    code = "L/R" if l >= FOOT_EITHER and r >= FOOT_EITHER else "L" if l > r else "R" if r > l else None
    return code, f"left foot {foot_word(l)} ({l}), right foot {foot_word(r)} ({r})"


def slot_foot(slot):
    """(kind, hand) the foot rule applies to this slot: ("def", "L"/"R") for a CB / FB / WB slot with a side, ("wide", hand) for a wide attacker /
    midfielder slot whose first role has a foot (FOOT_SAME_ROLES: its own side, FOOT_OPP_ROLES: the other), else None (central slots, goalkeepers).
    The side: its FM positions' (FOOT_SIDE_FM), else "(L)" / "(R)" in its label."""
    if slot.get("score") == "GK":
        return None
    sides = {FOOT_SIDE_FM[p] for p in [*slot.get("fm", []), *slot.get("fm2", [])] if p in FOOT_SIDE_FM}  # a hybrid slot: both phases' positions
    if not sides:
        m = re.search(r"\((L|R)\)\s*$", slot.get("slot", ""))
        sides = {m.group(1)} if m else set()
    if len(sides) != 1:
        return None
    side = next(iter(sides))
    if slot["score"] in FOOT_DEF_POS or slot.get("score2") in FOOT_DEF_POS:
        return ("def", side)
    role = (slot.get("roles") or [""])[0]
    if role in FOOT_SAME_ROLES:
        return ("wide", side)
    if role in FOOT_OPP_ROLES:
        return ("wide", "R" if side == "L" else "L")
    return None


def foot_adj(r, slot):
    """(score change, note) the foot rule gives world row r at a slot (slot["fneed"] = slot_foot): (0.0, None) when it doesn't bite or he has
    no foot data. The note reads like "-0.3: weak left foot at WCB (L)"."""
    need = slot.get("fneed")
    if not need:
        return 0.0, None
    kind, hand = need
    raw = r.get("foot") if hand == "L" else r.get("right_foot")
    if not raw:
        return 0.0, None
    v = int(raw)
    d = (0.0 if v >= FOOT_DEF_FINE else FOOT_DEF_OK if v >= FOOT_DEF_OK_AT else FOOT_DEF_WEAK) if kind == "def" else (FOOT_WIDE if v <= FOOT_WIDE_AT else 0.0)
    if not d:
        return 0.0, None
    return d, f"{d:+.1f}: {foot_word(v).lower()} {'left' if hand == 'L' else 'right'} foot at {slot['slot']}"


def foot_best(r, group):
    """(score change, note) of the slot in `group` (slot dicts of one slot group: the same weights, so only the side differs) that suits world row r's
    feet best, the least negative foot_adj, the first on a tie: a right-footed centre-back in "WCB (L) / WCB (R)" is judged at the (R) slot. The note
    names that slot. template.html gainOf takes the same best over the group's needs."""
    best = (0.0, None)
    for i, sl in enumerate(group):
        a = foot_adj(r, sl)
        if i == 0 or a[0] > best[0]:
            best = a
    return best


def foot_fields(r):
    """The pill's keys for a world row: fcode (L / R / L/R / None) and ftip (hover text)."""
    code, tip = foot_pref(r.get("foot"), r.get("right_foot"))
    return {"fcode": code, "ftip": tip}


# A slot takes players by their familiarity (BANDS) with its FM positions (and FM_NEIGH's, one band lower): accomplished or natural
# at full score, competent / unconvincing at FAMILIARITY's factor (tagged "trainable"), awkward or worse not at all
XI_CANDIDATES = 10  # signings kept per slot group (the pool the page shows from)
XI_SHOW = 5  # ... shown at first: "show 10" on the page opens the rest
XI_MIN_GAIN = 0.2  # a signing must beat the slot's weakest starter by this much (score points)
XI_STARTER_BAND = 4  # a starter must be accomplished (FM rating 13+) or natural at his slot; competent / unconvincing players only start when no one accomplished is left (cost + XI_TRAIN_PENALTY), and cover freely
XI_HYBRID_IP_BAND = 3  # a hybrid slot's starter only needs this band (competent) in possession (the score still carries the ×0.97 factor); ordinary slots need XI_STARTER_BAND
XI_HYBRID_OTHER_BAND = 2  # a hybrid slot (two phases): the out-of-possession zone only has to be this band (unconvincing) or better; the score's factor and the starter rule follow the in-possession band (`slot_band`, `slot_starter_ok`)
XI_TRAIN_PENALTY = 10.0  # score points added to the assignment cost of a starter below XI_STARTER_BAND (larger than any score gap, so he starts only as a last resort)
BUDGET_STEPS = (0, 250_000, 1_000_000, 3_000_000)  # "what money would buy": the best gain per group at each transfer budget (0 = free agents and pre-contracts), config currency
# Transfer windows by nation (`div_parts(division)[0]`), as (month, day) of opening and of closing, each end included. fmsave does read the game's
# window rules (`Save.transfer_windows()`: 22 distinct windows, season-relative dates) but with no link to a nation or league, so these are
# real-world dates, APPROXIMATE (check FM's transfer screen); save.toml's `transfer_windows = { summer = ["06-10", "09-01"], winter = ["01-01", "02-01"] }` overrides.
TRANSFER_WINDOWS = {"DEN": [((6, 10), (9, 1)), ((1, 1), (2, 1))], "ENG": [((6, 14), (9, 1)), ((1, 1), (2, 1))], "SCO": [((6, 14), (9, 1)), ((1, 1), (2, 1))]}
VFM_YEARS = 2  # value for money: a signing's cost is his fee plus this many years of the wage he'd ask
VFM_MIN_COST = 50_000  # ... and gain per 1M divides by at least this (config currency), so a free agent on a tiny wage doesn't explode the ratio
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


# --- growth projection: where a player's CA is likely to be in 12 and 24 months, fitted on the save's own world files ---

GROWTH_LOCK_STALE = 120  # seconds: an older growth lock file is a stopped build's, removed
GROWTH_VERSION = 2  # bump when the model's code or layout changes (the cached fit is keyed on it)
GROWTH_AGES = (15, 35)  # base ages are clamped to this range
GROWTH_GAP_CUTS = (5, 15, 25, 40)  # PA - CA buckets: <5, 5-14, 15-24, 25-39, 40+
GROWTH_MIN_CELL = 200  # a cell with fewer pairs borrows from the neighbouring ages (same gap bucket) until it has this many...
GROWTH_MIN_USE = 30  # ...and is not used at all (the fallback table is) when even that leaves fewer than this
GROWTH_PAIR_DAYS = (330, 400)  # a pair of world files this far apart (days) is one 12-month observation
GROWTH_BASE_SPACING = 45  # days between the base files of the pairs used (so near-identical files aren't counted twice)
GROWTH_MOM_DAYS = (150, 250)  # momentum: the player's change since the file this many days before the base
GROWTH_WIDEN = 1.1  # p10 and p90 are moved this much further from the median (the fitted bands covered 84-89% where 80% was meant)
GROWTH_PROF_CUTS, GROWTH_AMB_CUTS = (7, 11, 14, 17), (8, 13, 17)  # professionalism 1-6 / 7-10 / 11-13 / 14-16 / 17+; ambition 1-7 / 8-12 / 13-16 / 17+
GROWTH_ADJ_AGE, GROWTH_ADJ_GAP = 20, 15  # the professionalism and ambition adjustments: ages up to this, PA - CA at least this
GROWTH_MOM_AGE, GROWTH_MOM_GAP, GROWTH_MOM_CAP = 23, 5, 6  # momentum: ages up to this, gap at least this, adjustment capped at +-this CA
_GROWTH = {}  # save dir -> the fitted model (one fit per run)

# Used when the save has no pair of world files about a year apart: ages (lo, hi) -> per gap bucket (p10, p50, p90) of the 12-month change.
# Read off one save's fit (about 120k players per year); rough, and labelled as such on the page.
GROWTH_FALLBACK = [
    ((15, 17), [(-1, 0, 4), (0, 2, 9), (0, 5, 13), (1, 8, 17), (2, 11, 21)]),
    ((18, 20), [(-2, 0, 2), (-1, 1, 5), (0, 2, 8), (0, 3, 11), (1, 5, 14)]),
    ((21, 27), [(-3, 0, 2), (-2, 0, 3), (-1, 1, 6), (-1, 1, 7), (-1, 2, 8)]),
    ((28, 28), [(-7, -1, 1)] * 5), ((29, 29), [(-5, 0, 2)] * 5), ((30, 30), [(-7, -1, 1)] * 5), ((31, 31), [(-11, -5, 0)] * 5),
    ((32, 34), [(-14, -9, -3)] * 5), ((35, 99), [(-15, -10, -4)] * 5)]


def _gap_bucket(gap):
    return bisect.bisect_right(GROWTH_GAP_CUTS, gap)


def _quantile(xs, q):
    """The q-quantile (0-1) of the sorted list xs, linear between ranks."""
    if not xs:
        return None
    pos = q * (len(xs) - 1)
    lo = int(pos)
    return xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (pos - lo)


def _growth_read(path):
    """{uid: (age, ca, pa, professionalism, ambition)} from a world file, or None when it has no CA (files before 2030-08-23). Only the
    first columns are looked at, so a line with no quote is cut after them (the file is split as bytes, like read_world_uids)."""
    import gzip
    with open(path, "rb") as f:
        data = gzip.decompress(f.read())
    lines = data.split(b"\n")
    del data
    header = next(csv.reader([lines[0].decode("utf-8")]), [])
    try:
        ix = [header.index(c) for c in ("uid", "age", "ca", "pa")]
    except ValueError:
        return None
    ix += [header.index(c) if c in header else None for c in ("professionalism", "ambition")]
    if None in ix[4:]:
        return None
    top = max(ix) + 1
    pick = itemgetter(*ix)
    out = {}
    for line in lines[1:]:
        try:
            u, age, ca, pa, prof, amb = pick(next(csv.reader([line.decode("utf-8")])) if b'"' in line else line.split(b",", top))
            out[int(u)] = (int(age), int(ca), int(pa), int(prof) if prof else None, int(amb) if amb else None)
        except (ValueError, IndexError, StopIteration):  # a blank line, a missing CA or PA
            continue
    return out


def _growth_files(save_dir):
    """The world files with a CA column, oldest first, as [(date, path)]."""
    return [(datetime.date.fromisoformat(p.name[:10]), p) for p in world_files(save_dir) if _world_has_ca(p)]


def _growth_cells(samples):
    """{"age:bucket": [p10, p50, p90, mean, n]} from samples {(age, bucket): [dCA...]}: p10 and p90 widened by GROWTH_WIDEN around the median;
    a cell under GROWTH_MIN_CELL pairs takes the neighbouring ages' too (same bucket, growing one year each side, up to 4) before it's cut."""
    cells = {}
    lo, hi = GROWTH_AGES
    for age in range(lo, hi + 1):
        for b in range(len(GROWTH_GAP_CUTS) + 1):
            xs = list(samples.get((age, b), ()))
            r = 0
            while len(xs) < GROWTH_MIN_CELL and r < 4:
                r += 1
                for a in (age - r, age + r):
                    xs += samples.get((a, b), ())
            if len(xs) < GROWTH_MIN_USE:
                continue
            xs.sort()
            p50 = _quantile(xs, .5)
            p10, p90 = _quantile(xs, .1), _quantile(xs, .9)
            cells[f"{age}:{b}"] = [round(p50 - GROWTH_WIDEN * (p50 - p10), 2), round(p50, 2), round(p50 + GROWTH_WIDEN * (p90 - p50), 2),
                                   round(sum(xs) / len(xs), 2), len(xs)]
    return cells


def _growth_cell(model, age, gap):
    """(p10, p50, p90, mean, n) of the 12-month CA change for this age and PA - CA: the fitted cell, else the fallback table."""
    a = min(max(age, GROWTH_AGES[0]), GROWTH_AGES[1])
    b = _gap_bucket(gap)
    c = model["cells"].get(f"{a}:{b}")
    if c:
        return c
    for (l, h), row in GROWTH_FALLBACK:
        if l <= a <= h:
            return (*row[b], None, 0)
    return (0, 0, 0, 0, 0)


def _growth_adj(model, age, ca, pa, prof, amb, mom, p50):
    """Additive shift of the 12-month change: professionalism and ambition (young players with a gap), momentum (young players)."""
    adj = 0.0
    gap = pa - ca
    if age <= GROWTH_ADJ_AGE and gap >= GROWTH_ADJ_GAP:
        if prof is not None:
            adj += model["prof"][bisect.bisect_right(GROWTH_PROF_CUTS, prof)]  # = how many cuts he reaches (the cuts ascend)
        if amb is not None:
            adj += model["amb"][bisect.bisect_right(GROWTH_AMB_CUTS, amb)]
    if age <= GROWTH_MOM_AGE and gap >= GROWTH_MOM_GAP and mom is not None:
        adj += max(-GROWTH_MOM_CAP, min(GROWTH_MOM_CAP, model["momK"] * (mom - p50)))
    return adj


def _growth_prefetch(paths, data):
    """Reads the world files `paths` with _growth_read into `data` ({path: result}), several at a time in worker processes (each read is
    about 0.3 s of parsing; the result is the same either way). Not with a pool unavailable, FM_SCORE_SERIAL=1, or few files: then
    _fit_growth reads each when it asks."""
    if len(paths) < 4 or not _workers_wanted():
        return
    try:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(max_workers=min(4, len(paths))) as pool:
            for p, rows in zip(paths, pool.map(_growth_read, paths)):
                data[p] = rows
    except Exception:  # no pool, a worker that died: the rest is read as asked
        data.clear()


def _fit_growth(save_dir):
    """The growth model fitted on the save's world files (see growth_model)."""
    files = _growth_files(save_dir)
    pairs, last = [], None
    for d, p in files:  # base files at least GROWTH_BASE_SPACING apart, each with the file nearest a year later
        if last is not None and (d - last).days < GROWTH_BASE_SPACING:
            continue
        cands = [(abs((d2 - d).days - 365), p2.name, d2, p2) for d2, p2 in files if GROWTH_PAIR_DAYS[0] <= (d2 - d).days <= GROWTH_PAIR_DAYS[1]]
        if cands:
            _, _, d2, p2 = min(cands)
            pairs.append((d, p, d2, p2))
            last = d
    if not pairs:
        return {"v": GROWTH_VERSION, "fallback": True, "cells": {}, "prof": [0] * 5, "amb": [0] * 4, "momK": 0.0, "mom": {}, "pairs": 0,
                "files": [], "n": 0}
    data = {}

    def get(p):
        if p not in data:
            data[p] = _growth_read(p)
        return data[p]

    def mom_ref(d):  # (date, path) of the file nearest 180 days before d, GROWTH_MOM_DAYS apart, or None
        c = [(abs((d - d0).days - 180), p0.name, d0, p0) for d0, p0 in files if GROWTH_MOM_DAYS[0] <= (d - d0).days <= GROWTH_MOM_DAYS[1]]
        return min(c)[2:] if c else None

    todo = []  # the files the loop below reads, in the order it asks for them: read together in worker processes when there are some
    for d, p, d2, p2 in pairs:
        ref = mom_ref(d)
        todo += [p, p2] + ([ref[1]] if ref else [])
    _growth_prefetch(list(dict.fromkeys(todo)), data)
    samples, young = {}, []  # young: (age, gap, dca, prof, amb, mom or None) for the adjustments
    age_lo, age_hi = GROWTH_AGES
    bucket_of = bisect.bisect_right
    for d, p, d2, p2 in pairs:
        a, b = get(p), get(p2)
        ref = mom_ref(d)
        r = get(ref[1]) if ref else None
        rk = 365 / (d - ref[0]).days if ref else 0
        bget = b.get
        sget = samples.get
        for uid, (age, ca, pa, prof, amb) in a.items():
            o = bget(uid)
            if o is None or o[2] != pa:  # a changed PA is a range resolving or a recycled uid, not growth
                continue
            gap = pa - ca
            key = (age_lo if age < age_lo else age_hi if age > age_hi else age, bucket_of(GROWTH_GAP_CUTS, gap))
            xs = sget(key)
            if xs is None:
                xs = samples[key] = []
            xs.append(o[1] - ca)
            if age <= GROWTH_MOM_AGE:
                m = r.get(uid) if r else None
                young.append((age, gap, o[1] - ca, prof, amb, (ca - m[1]) * rk if m is not None and m[2] == pa else None))
    model = {"v": GROWTH_VERSION, "fallback": False, "cells": _growth_cells(samples), "prof": [0] * 5, "amb": [0] * 4, "momK": 0.0, "mom": {},
             "pairs": len(pairs), "files": sorted({x.name[:10] for _, p, _, p2 in pairs for x in (p, p2)}), "n": sum(len(v) for v in samples.values())}
    # professionalism, then ambition: the median residual per bucket, young players with a gap
    res = []
    cell50 = {}  # (clamped age, gap bucket) -> the cell's median: the lookup depends on nothing else
    for age, gap, dca, prof, amb, mom in young:
        if age <= GROWTH_ADJ_AGE and gap >= GROWTH_ADJ_GAP:
            k50 = (age_lo if age < age_lo else age_hi if age > age_hi else age, bucket_of(GROWTH_GAP_CUTS, gap))
            c50 = cell50.get(k50)
            if c50 is None:
                c50 = cell50[k50] = _growth_cell(model, age, gap)[1]
            res.append([dca - c50, prof, amb])
    for k, cuts, name, nb in ((1, GROWTH_PROF_CUTS, "prof", 5), (2, GROWTH_AMB_CUTS, "amb", 4)):
        by = [[] for _ in range(nb)]
        for x in res:
            if x[k] is not None:
                by[bisect.bisect_right(cuts, x[k])].append(x[0])  # = how many cuts it reaches (the cuts ascend)
        model[name] = [round(_quantile(sorted(v), .5), 2) if len(v) >= 100 else 0 for v in by]
        if k == 1:
            for x in res:  # ambition's residual is what professionalism left
                if x[1] is not None:
                    x[0] -= model["prof"][bisect.bisect_right(cuts, x[1])]
    # momentum: least squares through the origin of the residual on (the player's past 12-month pace - the cell's median)
    sxy = sxx = 0.0
    nomom = {**model, "momK": 0.0}
    c50s = {}
    for age, gap, dca, prof, amb, mom in young:
        if gap >= GROWTH_MOM_GAP and mom is not None:
            k50 = (age_lo if age < age_lo else age_hi if age > age_hi else age, bucket_of(GROWTH_GAP_CUTS, gap))
            if k50 not in c50s:
                c50s[k50] = _growth_cell(model, age, gap)[1]
            c50 = c50s[k50]
            e = mom - c50
            y = dca - c50 - (_growth_adj(nomom, age, 0, gap, prof, amb, None, 0) if age <= GROWTH_ADJ_AGE and gap >= GROWTH_ADJ_GAP else 0)
            sxy += e * y
            sxx += e * e
    model["momK"] = round(max(0.0, min(0.6, sxy / sxx)), 3) if sxx else 0.0
    # each young player's pace over the last ~6 months in the latest file (the page's projections add his momentum)
    d, p = files[-1]
    ref = mom_ref(d)
    if ref:
        now, old = get(p), get(ref[1])
        k = 365 / (d - ref[0]).days
        model["mom"] = {str(u): round((c[1] - old[u][1]) * k, 1) for u, c in now.items() if c[0] <= GROWTH_MOM_AGE and u in old and old[u][2] == c[2]}
    return model


def growth_model(save_dir):
    """The growth model for a save: from each pair of its world files about a year apart (GROWTH_PAIR_DAYS), a player's 12-month CA change
    by age (a year each, 15-35) and PA - CA (GROWTH_GAP_CUTS) as p10 / p50 / p90 / mean / n, with additive shifts for professionalism and
    ambition (young players with a gap) and a momentum coefficient (the pace over the last ~6 months). Pairs where PA changed are left out.
    {"cells", "prof", "amb", "momK", "mom" (uid -> pace in the latest file), "pairs", "files", "n", "fallback": True with no usable pair
    (GROWTH_FALLBACK then)}. Cached per run and on disk (out/<save>/.cache/growth.json, keyed on the world files' file_fp(): name, size, content crc32): the
    build's workers all ask, one fits and the others wait for the file (a lock file; they fit on their own after 3 minutes)."""
    key = str(save_dir)
    if key in _GROWTH:
        return _GROWTH[key]
    files = world_files(save_dir)
    fkey = [GROWTH_VERSION, _growth_fp(), [file_fp(p) for p in files]]
    path = out_root() / save_dir.name / ".cache" / "growth.json"

    def load():
        try:
            with open(path, encoding="utf-8") as f:
                c = json.load(f)
            return c["model"] if c.get("key") == fkey else None
        except (OSError, ValueError, KeyError):
            return None
    model = load()
    if model is None:
        lock = path.with_suffix(".lock")
        mine = False
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:  # a lock left by a build that was stopped mid-fit (Ctrl+C in watch) would make every later build wait: older than GROWTH_LOCK_STALE s = abandoned
                if time.time() - lock.stat().st_mtime > GROWTH_LOCK_STALE:
                    os.remove(lock)
            except OSError:
                pass
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            mine = True
        except FileExistsError:
            for _ in range(180):  # another process is fitting: wait for its file
                time.sleep(1)
                if (model := load()) is not None or not lock.exists():
                    break
        except OSError:
            pass
        if model is None:
            try:
                model = load() or _fit_growth(save_dir)
                if mine:
                    tmp = path.with_suffix(f".{os.getpid()}.tmp")
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump({"key": fkey, "model": model}, f, separators=(",", ":"))
                    os.replace(tmp, path)
            except OSError:
                pass
            finally:
                if mine:
                    try:
                        os.remove(lock)
                    except OSError:
                        pass
    _GROWTH[key] = model
    return model


def grow_input(r, model):
    """The projection's input from a world-file row: {age, ca, pa, prof, amb, mom} (None when age, CA or PA is missing)."""
    if not (r.get("age") and r.get("ca") and r.get("pa")):
        return None
    num = lambda k: int(r[k]) if r.get(k) else None
    return {"age": int(r["age"]), "ca": int(r["ca"]), "pa": int(r["pa"]), "prof": num("professionalism"), "amb": num("ambition"),
            "mom": model["mom"].get(str(r.get("uid")))}


def project_ca(row, model, months):
    """(p10, p50, p90) of a player's CA `months` (a multiple of 12) ahead, capped at his PA (or his CA if that's already above) and at least 1.
    `row` is grow_input()'s dict. One 12-month step from the age's and gap's cell plus the adjustments (momentum on the first step only);
    a second step starts from the first's median with a year added to the age. The band widens as the square root of the summed squared
    half-widths (steps taken as independent: an extrapolation, nothing in the data checks a 24-month figure). None when row is None."""
    if row is None:
        return None
    age, ca, pa = row["age"], row["ca"], row["pa"]
    cap = max(pa, ca)
    mid, lo2, hi2 = float(ca), 0.0, 0.0
    for step in range(max(1, round(months / 12))):
        p10, p50, p90, _, _ = _growth_cell(model, age, pa - round(mid))
        adj = _growth_adj(model, age, round(mid), pa, row["prof"], row["amb"], row["mom"] if step == 0 else None, p50)
        mid = min(cap, max(1.0, mid + p50 + adj))
        lo2 += (p50 - p10) ** 2
        hi2 += (p90 - p50) ** 2
        age += 1
    lo, hi = max(1, round(mid - lo2 ** .5)), min(cap, round(mid + hi2 ** .5))
    return (min(lo, round(mid)), round(mid), max(hi, round(mid)))


def growth_by(game, months):
    """The season label ('2032/33') the date `months` after `game` falls in."""
    d = datetime.date.fromisoformat(game)
    y, mo = divmod(d.year * 12 + d.month - 1 + months, 12)
    end = y + (mo + 1 > 6)
    return f"{end - 1}/{str(end)[2:]}"


YOUTH_MAX_AGE = 21  # the youth pathway lists the club's players up to this age
YOUTH_LIST = 25  # rows shown
YOUTH_READY_GAP = 0.3  # ready now: within this many score points of the slot's starter (or above)
YOUTH_LOAN_MIN_AGE = 18  # loan: old enough to go out, and no first-team path within YOUTH_HORIZON months even if he develops well
YOUTH_LOAN_MINUTES = 450  # the loan tile: a player out on loan with this many minutes is "working"
YOUTH_HORIZON = 24  # months the verdicts look ahead (growth projection: project_ca)
YOUTH_VERDICTS = ["ready", "likely", "develop", "cover", "loan", "unlikely"]  # best first
YOUTH_NEAR_GAP = 1.0  # likely, second route: within this many score points of the starter now...
YOUTH_CA_SLACK = 3  # ...and his projected CA reaches the starter's projected CA minus this (the attribute mix is already close; CA alone is a blunt bar)
YOUTH_K_CA = (70, 170)  # the score-per-CA fit uses world players with a CA in this range,
YOUTH_K_AGES = (16, 33)  # of these ages,
YOUTH_K_SAMPLE = 4000  # about this many of them (every n-th row of the world file: deterministic)
YOUTH_K_FALLBACK = 0.05  # score points per CA point when a slot group has too few rows to fit
YOUTH_WHY = {"ready": "within 0.3 of the slot's starter, or better, and can play the slot",
             "likely": "his projected score (median) reaches the starter's projected score within 24 months, or he is within 1.0 of the starter now and his median projected CA gets within 3 of the starter's; the season is when",
             "develop": "only if he develops well: his 90th-percentile projection does what 'likely' asks, the median doesn't",
             "cover": "no first-team path within 24 months, but he is the best XI's cover at a slot now: keep him until a better cover is signed, don't loan him out",
             "loan": "18 or older and even a strong development doesn't get there within 24 months, and he is no XI cover: no first-team path for 2 years, so a loan or a sale frees the squad slot and the wages (minutes don't speed up growth: they had no effect in the data)",
             "unlikely": "PA is below the CA of the weakest starter in that slot group, or he is under 18 and doesn't get there within 24 months"}


def youth_slopes(rows, slots, score):
    """k per slot group: the score change per CA point, the least-squares slope of a slot's raw score on CA over a deterministic sample of the
    world file's players (YOUTH_K_CA, YOUTH_K_AGES, about YOUTH_K_SAMPLE rows, scored for the slot whether or not they can play it). The
    score adds up attributes and CA is FM's own summary of them, so how much score a CA point carries depends on the position's weights.
    {(score position, fm positions): k}; YOUTH_K_FALLBACK where a group has under 30 usable rows or no CA spread."""
    pool = [r for r in rows if r.get("ca") and r.get("age") and YOUTH_K_CA[0] <= int(r["ca"]) <= YOUTH_K_CA[1] and YOUTH_K_AGES[0] <= int(r["age"]) <= YOUTH_K_AGES[1]]
    pool = pool[::max(1, len(pool) // YOUTH_K_SAMPLE)]
    out = {}
    for sl in slots:
        g = slot_key(sl)
        if g in out:
            continue
        xs, ys = [], []
        for r in pool:
            if bool(r["keeper"]) == sl["keeper"] and (t := score(r, sl, check=False)) is not None:
                xs.append(int(r["ca"]))
                ys.append(t)
        if len(xs) >= 30:
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            sxx = sum((x - mx) ** 2 for x in xs)
            out[g] = round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx, 3) if sxx else YOUTH_K_FALLBACK
        else:
            out[g] = YOUTH_K_FALLBACK
    return out


def youth_verdict(age, gap, pa, kid, starter, weakest_ca, playable, ca=None, k=YOUTH_K_FALLBACK, sca=None):
    """A young player's verdict for the slot he fits best: (one of YOUTH_VERDICTS, months until it holds or None). `gap`: score gap to the
    slot's starter (None: no starter); `kid` / `starter`: {12: (p10, p50, p90), 24: ...} projected CA (project_ca), the starter's as
    {12: p50, 24: p50} (None: no starter, then `weakest_ca` is the bar); `weakest_ca`: the weakest starter's CA in the slot group; `ca` / `sca`:
    his and the starter's CA now; `k`: score per CA point (youth_slopes). Projected score = score now + (projected CA - CA now) x k, so the
    projected gap at m months = gap - (his CA gain - the starter's CA gain) x k. A player reaches the slot at m months when that gap is <= 0
    (score route), or when he is within YOUTH_NEAR_GAP now and his projected CA is at least the starter's minus YOUTH_CA_SLACK (CA route; with no
    starter: his CA reaches the weakest starter's CA). ready (score within YOUTH_READY_GAP and playable) first; likely: his median reaches
    it within YOUTH_HORIZON months; develop: only his 90th percentile does; else loan (YOUTH_LOAN_MIN_AGE+) or unlikely (PA under the weakest
    starter, or younger). With no projection (no CA / PA in the save) he is `develop`."""
    if playable and (gap is None or gap <= YOUTH_READY_GAP):
        return "ready", 0
    if not kid:
        return "develop", None
    hz = [m for m in (12, 24) if m <= YOUTH_HORIZON]

    def reaches(m, i):  # i: 1 = median, 2 = 90th percentile
        p = kid[m][i]
        if starter and gap is not None and ca is not None and sca is not None:
            if gap - ((p - ca) - (starter[m] - sca)) * k <= 0:
                return True
            return gap <= YOUTH_NEAR_GAP and p >= starter[m] - YOUTH_CA_SLACK
        bar = starter[m] if starter else weakest_ca
        return bar is not None and p >= bar - (YOUTH_CA_SLACK if gap is not None and gap <= YOUTH_NEAR_GAP else 0)
    for m in hz:
        if reaches(m, 1):
            return "likely", m
    if pa is not None and weakest_ca is not None and pa < weakest_ca:
        return "unlikely", None
    for m in hz:
        if reaches(m, 2):
            return "develop", m
    return ("loan", None) if age >= YOUTH_LOAN_MIN_AGE else ("unlikely", None)


def youth_tile(rows, mine, slots, sc, pick, xi, managed, score, trainable=lambda r, sl: None, gm=None, game=None):
    """The plan page's youth pathway: the club's players up to YOUTH_MAX_AGE (loaned-out ones too; loan-ins aren't ours), each with the
    slot he fits best (only those he can play; else the one he's rated highest for, flagged), the starter there and the gap, and a verdict
    (youth_verdict: from his projected CA at 12 and 24 months, `gm` the growth model, against the starter's, `game` the latest world file's date)."""
    ca = lambda r: int(r["ca"]) if r.get("ca") else None
    group = slot_key
    ks = youth_slopes(rows, slots, score) if gm else {}  # score per CA point, per slot group
    weakest = {}  # a slot group's weakest starter's CA
    for i, sl in enumerate(slots):
        if pick[i] is not None and (c := ca(mine[pick[i]])) is not None:
            weakest[group(sl)] = min(c, weakest.get(group(sl), c))
    # academy players only (the user: "only suggest promotion for academy players"): registered to another team than the first (team_slot > 0),
    # or out on loan; a player already in the first team is not "promoted". Without team_slot (older world files) the squad status decides.
    academy = lambda r: (r.get("team_slot") or "") != "0" if (r.get("team_slot") or "") != "" else STATUS_GROUP.get(r.get("status"), "") == "young"
    kids = [r for r in rows if r["age"] and int(r["age"]) <= YOUTH_MAX_AGE
            and ((r["club"] == managed and not r.get("loan") and academy(r) and not leaving(r, game or "")) or r.get("loan_from") == managed)]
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
            t = score(r, sl)  # × his familiarity factor: competent / unconvincing count, a little below
            if t is not None:
                cand = (1, t, i)
            elif (t := score(r, sl, check=False)) is not None:
                pos = r.get("positions") or ""
                rate = max((ord(pos[k]) - 64 for k in sl["fmi"] if k < len(pos)), default=0)
                if sl.get("fmi2"):  # hybrid slot: the lower of his two phases' best ratings
                    rate = min(rate, max((ord(pos[k]) - 64 for k in sl["fmi2"] if k < len(pos)), default=0))
                cand = (0, rate + t / 100, i)  # not playable yet: the slot he's rated highest for
            else:
                continue
            if best is None or cand[:2] > best[:2]:
                best = cand
        age, pa = int(r["age"]), int(r["pa"]) if r.get("pa") else None
        mins = int(r["minutes"]) if r["minutes"] else None
        on_loan = r["club"] != managed
        row = {"name": r["name"], "age": age, "ca": ca(r), "pa": pa, "mins": mins, "rating": float(r["rating"]) if r["rating"] else None,
               "where": f"on loan at {r['club']}" if on_loan else "academy",
               "loan": on_loan, "slot": None, "playable": False, "score": None, "starter": None, "gap": None}
        row["backup"] = None
        kid = {m: project_ca(grow_input(r, gm), gm, m) for m in (12, 24)} if gm else {}
        kid = kid if kid and all(kid.values()) else None
        if kid:
            row["proj"] = {str(m): list(v) for m, v in kid.items()}
        sproj = None
        if best:
            playable, _, i = best
            ba = backup_at.get(r["name"], [])
            row["backup"] = slots[i]["slot"] if slots[i]["slot"] in ba else ba[0] if ba else None
            mine_j = pick[i]
            starter = mine[mine_j] if mine_j is not None else None
            mine_score = score(r, slots[i]) if playable else score(r, slots[i], check=False)
            st = xi[i]["player"]
            row["fam"] = trainable(r, slots[i]) if playable else None  # "competent" / "unconvincing": tagged trainable
            row.update(foot_fields(r))
            if note := foot_adj(r, slots[i])[1]:
                row["footNote"] = note
            row.update(slot=slots[i]["slot"], playable=bool(playable), score=mine_score, starter={"name": st["name"], "score": st["score"], "ca": ca(starter)} if st else None,
                       gap=st["score"] - mine_score if st else None)
            sp = {m: project_ca(grow_input(starter, gm), gm, m) for m in (12, 24)} if gm and starter else {}
            sproj = {m: v[1] for m, v in sp.items()} if sp and all(sp.values()) else None
            row["verdict"], when = youth_verdict(age, row["gap"], pa, kid, sproj, weakest.get(group(slots[i])), bool(playable), ca(r), ks.get(group(slots[i]), YOUTH_K_FALLBACK), ca(starter) if starter else None)
            if row["starter"]:
                row["starter"]["proj"] = sproj and {str(m): v for m, v in sproj.items()}
        else:
            row["backup"] = backup_at.get(r["name"], [None])[0]
            row["verdict"], when = youth_verdict(age, 99, pa, kid, None, min(weakest.values(), default=None), False, ca(r))
        if row["verdict"] == "loan" and row["backup"]:  # no path, but he is the best XI's cover at a slot now: not a loan
            row["verdict"] = "cover"
        row["by"] = growth_by(game, when) if when and game else None  # the season it holds by (likely / develop)
        if row["verdict"] == "ready" and row["gap"] is None and row["starter"] is None and not row["playable"]:
            row["verdict"] = "develop"
        out.append(row)
    out.sort(key=lambda x: (YOUTH_VERDICTS.index(x["verdict"]), -(x["pa"] or 0)))
    counts = {v: sum(x["verdict"] == v for x in out) for v in YOUTH_VERDICTS}  # over every player, not just the rows shown (the verdict headings and the decision strip)
    base = f"your players aged {YOUTH_MAX_AGE} or under (loaned-out ones too), against the starter of the XI slot each fits best; projected CA at +12 and +24 months"
    how = (f" (median; 10th-90th percentile on hover) from how {gm['n']:,} players' CA moved over a year in this save's own world files; 24 months is an extrapolation"
           if gm and not gm.get("fallback") else " from a rough built-in table (this save has no two world files about a year apart)")
    kv = sorted(ks.values())
    kt = (f". Projected score = score now + CA gain x k, k = the score a CA point carries at the position (fitted on the world file's players: 1 CA ≈ {kv[len(kv) // 2]:.3f} score,"
          f" {kv[0]:.3f} to {kv[-1]:.3f} by slot group)." if kv else "")
    return {"youth": True, "pos": "Youth pathway (academy)", "n": len(out), "rows": out[:YOUTH_LIST], "why": YOUTH_WHY, "already": already, "counts": counts,
            "k": ks and {f"{g[0]}|{','.join(g[1])}" + (f"+{g[2]}|{','.join(g[3])}" if g[2] else ""): v for g, v in ks.items()}, "sub": base + how + kt}


def gz_rows(path):
    """A gzipped CSV as a list of dicts (strings)."""
    import gzip
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        rd = csv.reader(f)
        head = next(rd, [])
        return [dict(zip(head, r)) for r in rd if r]


def fin_num(v):
    return int(float(v)) if v not in ("", None) else None


def finance_dirs(save_dir):
    """finance/<date>/ folders that hold a finance.csv.gz, oldest first."""
    d = save_dir / "finance"
    return sorted(x for x in d.glob("*") if (x / "finance.csv.gz").exists()) if d.is_dir() else []


_BUDGETS = {}


def club_budgets(save_dir, cfg, managed):
    """The managed club's money for the signings, from the latest finance import (the last row of its series, the month before the game date's
    month): transfer budget remaining, the wage budget and the weekly payroll, wage room = budget - payroll (negative: over the budget).
    save.toml's `transfer_budget` / `wage_budget` override when set (`wage_budget` there is the wage room left, as before; the override then
    stands in for the room and the payroll is unknown). {transfer, wageBudget, payroll, room, month, source, transferSource, roomSource}; a field
    is None when neither the import nor save.toml has it. `source`: "import <date>", "save.toml" or "save.toml (override)" for a mix."""
    key = (str(save_dir), managed, cfg.get("transfer_budget"), cfg.get("wage_budget"))
    if key in _BUDGETS:
        return _BUDGETS[key]
    out = {"transfer": None, "wageBudget": None, "payroll": None, "room": None, "month": None, "date": None, "transferSource": None, "roomSource": None}
    dirs = finance_dirs(save_dir)
    if dirs:
        series = sorted((r for r in gz_rows(dirs[-1] / "finance.csv.gz") if r["club"] == managed), key=lambda r: r["month"])
        if series:
            last = series[-1]
            out.update(transfer=fin_num(last["transfer_budget_remaining"]), wageBudget=fin_num(last["wage_budget_weekly"]),
                       payroll=fin_num(last["wage_payroll_weekly"]), month=last["month"][:7], date=dirs[-1].name)
            if out["wageBudget"] is not None and out["payroll"] is not None:
                out["room"] = out["wageBudget"] - out["payroll"]
            tag = f"import {dirs[-1].name}"
            out["transferSource"] = tag if out["transfer"] is not None else None
            out["roomSource"] = tag if out["room"] is not None else None
    if cfg.get("transfer_budget") is not None:
        out["transfer"], out["transferSource"] = cfg["transfer_budget"], "save.toml (override)"
    if cfg.get("wage_budget") is not None:
        out["room"], out["roomSource"] = cfg["wage_budget"], "save.toml (override)"
    _BUDGETS[key] = out
    return out


def transfer_window(cfg, nation, game):
    """Where the transfer window stands on the game date: {open, date (the close if open, else the next opening), approx, nation} or None for a
    nation with no dates and no save.toml override. `date` is YYYY-MM-DD."""
    from datetime import date as Date
    ov = cfg.get("transfer_windows")
    if ov:
        wins = []
        for v in ov.values():
            try:
                (m1, d1), (m2, d2) = ([int(x) for x in p.split("-")] for p in v)
                wins.append(((m1, d1), (m2, d2)))
            except (ValueError, TypeError):
                raise SystemExit("save.toml's transfer_windows: each window is [\"MM-DD\", \"MM-DD\"] (opens, closes)")
    else:
        wins = TRANSFER_WINDOWS.get(nation)
    if not wins:
        return None
    g = Date.fromisoformat(game)
    nxt = None
    for y in (g.year - 1, g.year, g.year + 1):
        for (m1, d1), (m2, d2) in wins:
            a, b = Date(y, m1, d1), Date(y if (m2, d2) >= (m1, d1) else y + 1, m2, d2)
            if a <= g <= b:
                return {"open": True, "date": b.isoformat(), "approx": not ov, "nation": nation}
            if a > g and (nxt is None or a < nxt):
                nxt = a
    return {"open": False, "date": nxt.isoformat(), "approx": not ov, "nation": nation}


def budget_caps(bud):
    """The (transfer, wages) caps for a signing pool outside the signings page (similar players, young talents, staff): the transfer budget,
    and no wage cap (wages are never filtered on; the signings page shows what has to go)."""
    return bud["transfer"], None


_POOLS = {}


def signing_cost(value, wage, est, pre, free):
    """What a signing costs over VFM_YEARS: the fee (none for a free agent or a pre-contract) plus the weekly wage he'd ask (the larger of his
    wage now and the estimate) x 52 x VFM_YEARS. Config currency."""
    return (0 if pre or free else value) + max(wage or 0, est or 0) * 52 * VFM_YEARS


def signing_pool(rows, managed, game, fit, my_rep, budget=None, wages=None, uncapped=False):
    """Everyone in the world file who could be signed, filtered once: {keeper?: [(row, value, wage, FM's position ratings, one letter each
    (None: no ratings), pre-contract, wage estimate)]}. Not the club's own nor those it has loaned out; not Not for Sale (no value) unless
    pre-contract; reputation at most PERSUADE_CAP x the club's; value within `budget` (pre-contracts at any value); the larger of his wage
    and his estimate within `wages`. Shared by the signings (xi_page) and the replacement finder (similar_players). `uncapped`: the signings page's
    "whole database": without the reputation cap and the Not for Sale rule (everyone but the club's own and its loanees)."""
    key = (id(rows), len(rows), managed, game, my_rep, budget, wages, uncapped)
    if key in _POOLS:
        return _POOLS[key]
    pool = _POOLS[key] = {False: [], True: []}  # memoised: the signings and the replacement finder ask for the same one
    cap = PERSUADE_CAP * my_rep if my_rep else None
    for r in rows:
        if r["club"] == managed or r.get("loan_from") == managed:  # not your own, nor those you've loaned out
            continue
        if leaving(r, game):  # an agreed move that has not started (a sale, a pre-contract): he is as good as gone, or already signed if it is to the managed club
            continue
        left = days_left(r, game)
        pre = bool(r["club"]) and left is not None and 0 <= left <= PRE_CONTRACT_DAYS  # a pre-contract costs no fee: the value doesn't count
        if r["club"] and not r["value"] and not pre and not uncapped:  # no value: FM's Not for Sale
            continue
        if cap is not None and int(r["rep"] or 0) > cap and not uncapped:  # no one above the cap would come (persuadable())
            continue
        value, wage = int(r["value"] or 0), int(r["wage"] or 0)
        est = wage_estimate(fit, r, my_rep)
        ask = max(wage, est or 0)  # what he'd cost a week: his wage now, or the estimate if that's more
        if (budget is not None and value > budget and not pre) or (wages is not None and ask > wages):
            continue
        pos = r.get("positions")
        pool[bool(r["keeper"])].append((r, value, wage, pos if pos and len(pos) >= len(FM_POSITIONS) else None, pre, est))
    return pool


# The XI from the tactic the user plays (match/<date>/tactics.json, lineups.csv.gz): `apply_tactic` replaces cfg["xi"] with it.
TACTIC_MATCHES = 5  # the last this many match dates' lineups decide which stored tactic is in use
TACTIC_MIN_STARTERS = 9  # a match date with fewer starters found (a cup tie of the reserves, a partial record) is ignored
# bit n of a position mask (fmsave TacticPosition) -> its label; bits 1, 5 and 6 have no label (the wing-back positions: the 3-4-3's wing-backs sit there in the lineups)
TACTIC_BITS = {0: "goalkeeper", 2: "defender_right", 3: "defender_left", 4: "defender_centre", 7: "defensive_midfielder", 8: "midfielder_right",
               9: "midfielder_left", 10: "midfielder_centre", 11: "attacking_midfielder_right", 12: "attacking_midfielder_left",
               13: "attacking_midfielder_centre", 14: "striker_centre"}
TACTIC_UNKNOWN_BITS = (1, 5, 6)
# tactic position -> (weights position, FM position code of FM_POSITIONS); "unknown" has no entry: a slot takes the other phase's position
TACTIC_POS = {"goalkeeper": ("GK", "gk"), "defender_right": ("FB", "dr"), "defender_left": ("FB", "dl"), "defender_centre": ("CB", "dc"),
              "defensive_midfielder": ("DM", "dm"), "midfielder_right": ("W", "mr"), "midfielder_left": ("W", "ml"), "midfielder_centre": ("CM", "mc"),
              "attacking_midfielder_right": ("W", "amr"), "attacking_midfielder_left": ("W", "aml"), "attacking_midfielder_centre": ("AM", "amc"),
              "striker_centre": ("ST", "stc")}


def tactics_first_team(save_dir, managed):
    """(match dir, the managed club's first-team tactics, oldest first) from the latest match/<date>/ that holds tactics.json: team_slot 0 only (a
    tactic is stored once per team). (None, []) without one. The club is the only one in the file; with several, found by its short name in the fixtures."""
    root = save_dir / "match"
    dirs = sorted(d for d in root.glob("*") if (d / "tactics.json").exists()) if root.is_dir() else []
    if not dirs:
        return None, []
    tacs = json.loads((dirs[-1] / "tactics.json").read_text(encoding="utf-8"))
    uids = {t.get("club_uid") for t in tacs}
    if len(uids) > 1 and (dirs[-1] / "fixtures.csv.gz").exists():
        cols = ["home_club_uid", "away_club_uid", "home_club_short_name", "away_club_short_name"]
        me = next((f["home_club_uid"] if f["home_club_short_name"] == managed else f["away_club_uid"] for f in read_gz_rows(dirs[-1] / "fixtures.csv.gz", cols)
                   if managed in (f["home_club_short_name"], f["away_club_short_name"])), None)
        tacs = [t for t in tacs if t.get("club_uid") == me]
    return dirs[-1], sorted((t for t in tacs if str(t.get("team_slot", "0")) == "0"), key=lambda t: int(t.get("index") or 0))


def tactic_labels(mask):
    """The tactic position labels set in a position mask ("unknown" for the unlabelled wing-back bits)."""
    return [TACTIC_BITS[b] if b in TACTIC_BITS else "unknown" for b in range(20) if mask >> b & 1 and (b in TACTIC_BITS or b in TACTIC_UNKNOWN_BITS)]


def lineup_matches(save_dir, last=TACTIC_MATCHES):
    """[(date, Counter of position labels of that day's starters)] for the last `last` match dates in the latest match/<date>/lineups.csv.gz with at
    least TACTIC_MIN_STARTERS starters; [] without the file."""
    root = save_dir / "match"
    dirs = sorted(d for d in root.glob("*") if (d / "lineups.csv.gz").exists()) if root.is_dir() else []
    if not dirs:
        return []
    days = {}
    for r in read_gz_rows(dirs[-1] / "lineups.csv.gz", ["date", "position_raw", "started"]):
        if r["started"] == "true" and r["position_raw"].isdigit():
            days.setdefault(r["date"], []).append(int(r["position_raw"]))
    return [(d, Counter(l for m in ms for l in tactic_labels(m))) for d, ms in sorted(days.items()) if len(ms) >= TACTIC_MIN_STARTERS][-last:]


def tactic_overlap(tac, labels):
    """How many of a day's starters' position labels (a Counter) the tactic's formation has: the better of its in- and out-of-possession shapes."""
    return max(sum((labels & Counter(p for s in tac["slots"] for p in s[f"{ph}_positions"])).values()) for ph in ("in", "out"))


def active_tactic(save_dir, cfg, managed, matches=None):
    """(tactic, how) the first team plays, or (None, None) with no stored tactics (a screenshot-only save): save.toml's `tactic = "<name>"` (exact
    name) when set; else the stored first-team tactic whose formation best fits the starters of the last TACTIC_MATCHES match dates (mean overlap,
    ties to the newest: the highest index); else the newest stored (the save doesn't say which is selected). `how` says which. `matches`: lineup_matches()'s
    result, for tests."""
    mdir, tacs = tactics_first_team(save_dir, managed)
    if not tacs:
        return None, None
    if (sel := cfg.get("tactic")) and sel != "manual":
        t = next((t for t in tacs if t["name"] == sel), None)
        if t is None:
            raise SystemExit(f"save.toml's tactic = {sel!r} is not a stored first-team tactic; the stored ones: {', '.join(repr(t['name']) for t in tacs)}")
        return t, "save.toml"
    matches = lineup_matches(save_dir) if matches is None else matches
    if matches:
        best = max(tacs, key=lambda t: (sum(tactic_overlap(t, c) for _, c in matches) / len(matches), int(t.get("index") or 0)))
        return best, f"matches since {matches[0][0]} ({len(matches)})"
    return tacs[-1], "newest stored, not played yet"


def phase_fm(pos, code):
    """The FM positions a slot phase accepts: the tactic's own `code` first, then the rest of POS_FM[weights position `pos`] on the same side (a right
    position: the R codes, a left one: the L codes, a central one: all of them), so a natural AMR can fill a right W phase and a WBR a right FB one."""
    side = FOOT_SIDE_FM.get(code)
    return [code, *(c for c in POS_FM.get(pos, []) if c != code and (side is None or FOOT_SIDE_FM.get(c) == side))]


def tactic_xi(tac, w, overrides=None, warn=print, dropped_out=None):
    """The tactic as xi slots (the shape of save.toml's `xi`): per slot `slot` (label), `score` (weights position), `fm` (FM positions), `roles`; a
    slot whose weights position differs between the phases is hybrid: `score` / `fm` in possession, `score2` / `fm2` out of possession. An unknown
    position takes the other phase's; both phases the same position: one slot, `fm` the union and the roles [in, out]. A null role takes the other
    phase's; `overrides` ({"5": ["Half-Back", "Defensive Midfielder"], "4": "Winger"}, save.toml's tactic_roles: slot number -> [in, out] or in only)
    replaces a slot's roles; roles not in the weights file's [roles] are dropped (one warning line; also, per affected slot, a {slot, dropped, kept} dict appended to `dropped_out`, a list, when given: a slot keeping one role is scored on it alone, a slot with none on position weights only)."""
    known_roles, dropped, out, hit = w.get("roles", {}), [], [], []
    short = lambda labels: [TACTIC_POS[p] for p in labels if p in TACTIC_POS]
    for s in sorted(tac["slots"], key=lambda s: int(s["slot"])):
        ip, op = short(s["in_positions"]), short(s["out_positions"])
        ip, op = ip or op, op or ip
        if not ip:
            warn(f"tactic {tac['name']}: slot {s['slot']} has no known position: left out")
            continue
        (p1, _), (p2, _) = ip[0], op[0]
        f1, f2 = list(dict.fromkeys(wc for pc in ip for wc in phase_fm(*pc))), list(dict.fromkeys(wc for pc in op for wc in phase_fm(*pc)))
        side = next((FOOT_SIDE_FM[c] for _, c in [*ip, *op] if c in FOOT_SIDE_FM), None)
        ov = (overrides or {}).get(str(s["slot"]))
        if ov is not None:
            roles = [ov] if isinstance(ov, str) else list(ov)
        else:
            i, o = s.get("in_role"), s.get("out_role")
            roles = list(dict.fromkeys(r for r in (i or o, o or i) if r))
        keep = [r for r in dict.fromkeys(roles) if r in known_roles]
        gone = [r for r in dict.fromkeys(roles) if r not in known_roles]
        dropped += [r for r in gone if r not in dropped]
        suffix = f" ({side})" if side else ""
        if gone:
            hit.append({"slot": f"{p1}{suffix}" if p1 == p2 else f"{p2}/{p1}{suffix}", "dropped": gone, "kept": keep})
        if p1 == p2:
            out.append({"slot": f"{p1}{suffix}", "score": p1, "fm": list(dict.fromkeys(f1 + f2)), "roles": keep})
        else:
            out.append({"slot": f"{p2}/{p1}{suffix}", "score": p1, "fm": f1, "score2": p2, "fm2": f2, "roles": keep})
    if dropped:
        warn(f"tactic {tac['name']}: roles not in the weights file's [roles], left out: " + "; ".join(
            f"{h['slot']}: {', '.join(h['dropped'])} ({'scored with ' + ', '.join(h['kept']) if h['kept'] else 'position weights only'})" for h in hit))
        if dropped_out is not None:
            dropped_out.extend(hit)
    return out


def apply_tactic(save_dir, cfg, w, managed):
    """cfg with `xi` / `xi_name` from the tactic the user plays (active_tactic, tactic_xi), `xi_how` saying where it came from and `tactic_used` its name;
    save.toml's hand-written `xi` stays as it is when `tactic = "manual"`, when the save has no stored tactics (screenshot-only saves), or when the
    tactic has no usable slots."""
    manual = {**cfg, "xi_how": "save.toml xi" if cfg.get("xi") else None, "tactic_used": None}
    if cfg.get("tactic") == "manual":
        return manual
    tac, how = active_tactic(save_dir, cfg, managed)
    dropped = []
    slots = tactic_xi(tac, w, cfg.get("tactic_roles"), dropped_out=dropped) if tac else []
    if not slots:
        return manual
    return {**cfg, "xi": slots, "xi_name": tac["name"], "xi_how": f"tactic: {how}", "tactic_used": tac["name"],
            **({"xi_dropped": dropped} if dropped else {})}  # roles the weights file doesn't know: the plan page says so


def xi_page(save_dir, w, cfg, managed, core=False, youth=True):
    """The filters page's XI tiles: save.toml's `xi` (the tactic's slots: a label, the weights position to score it on and
    FM positions the player must be accomplished in), the squad's best XI for it (the assignment of players to slots with
    the highest total score), and per group of like slots the players in the save who'd beat its weakest starter, within
    `club_budgets()` (the finance import's budgets, save.toml overrides). [] without save.toml's xi. `core`: only the first two tiles (the best XI and the youth pathway),
    which is all the players page's bar and the loan tiles take from it. `youth=False` (with `core`): the best XI only, for the callers that read just that tile
    (the youth pathway needs the growth model, which another stage may still be fitting)."""
    files = world_files(save_dir)
    if not files or not cfg.get("xi"):
        return []
    attrs, rows = read_world(files[-1])
    game = files[-1].name[:10]
    fit = None if core else wage_fit(files[-1])  # (the signings' wage estimates and the tile's fit note: the core tiles don't use them)
    groups = {"GK": w["gk"], **w["outfield"]}
    sold = [r for r in rows if r["club"] == managed and not r.get("loan") and leaving(r, game)]  # sold, the move not started (the other window is shut): gone
    mine = [r for r in rows if r["club"] == managed and r not in sold]  # loan-ins too; players out on loan are at their borrower
    my_rep = next((int(r["club_rep"]) for r in mine if r.get("club_rep")), None)
    my_div = Counter(r["div"] for r in mine).most_common(1)[0][0] if mine else ""
    home = home_nations(my_div)
    parents = parent_clubs(rows)
    roles = w.get("roles", {})
    slots = []  # local copies: cfg isn't changed
    for s in cfg["xi"]:
        for key in ("score", "score2"):
            if s.get(key, "GK") not in groups:
                raise SystemExit(f"the XI ({cfg.get('xi_how') or 'save.toml xi'}): {s['slot']} scores on {s[key]}, not a position in weights/{cfg['weights']}.toml")
        if unknown := [r for r in s.get("roles", []) if r not in roles]:
            raise SystemExit(f"the XI ({cfg.get('xi_how') or 'save.toml xi'}): {s['slot']} has roles {unknown}, not in weights/{cfg['weights']}.toml's [roles]")
        bad = [p for p in [*s.get("fm", []), *s.get("fm2", [])] if p not in FM_POSITIONS]
        if bad:
            raise SystemExit(f"the XI ({cfg.get('xi_how') or 'save.toml xi'}): {s['slot']} has {bad}: FM positions are {', '.join(FM_POSITIONS)}")
        wt = role_weights(w, s["score"], s.get("roles", []), s.get("score2"))  # the position's weights (a hybrid slot: both phases' averaged), plus each role's key attributes
        slots.append({**s, "wl": list(wt.items()), "tot": sum(wt.values()), "keeper": s["score"] == "GK",
                      "fmi": [FM_POSITIONS.index(p) for p in s.get("fm", [])], "zone": zone(tuple(s.get("fm", []))), "fneed": slot_foot(s),
                      "fmi2": [FM_POSITIONS.index(p) for p in s.get("fm2", [])], "zone2": zone(tuple(s["fm2"])) if s.get("fm2") else None})

    allk = sorted({a for sl in slots for a, _ in sl["wl"]})
    getall = itemgetter(*allk) if len(allk) > 1 else (lambda r: (r[allk[0]],))
    kpos = {a: i for i, a in enumerate(allk)}
    for sl in slots:  # the slot's attributes picked out of a row's ints (ivec), and their weights in the same order
        ix = [kpos[a] for a, _ in sl["wl"]]
        sl["get"] = itemgetter(*ix) if len(ix) > 1 else (lambda v, i=ix[0]: (v[i],))
        sl["ws"] = [x for _, x in sl["wl"]]
    ivecs = {}  # id(row) -> its slot attributes as ints (None where he has no value), worked out once however many slot groups ask

    def ivec(r):
        v = ivecs.get(id(r))
        if v is None:
            v = ivecs[id(r)] = tuple(map(INTS_OR_NONE.__getitem__, getall(r)))
        return v

    def band(r, slot):  # his familiarity band with the slot (None: the slot has no FM positions, or he has no ratings)
        return slot_band(r.get("positions"), slot)

    def fits(r, slot, lenient):  # the slot's factor on his score (FAMILIARITY), None if he can't play it; no ratings: only the squad passes (at 1.0)
        if not slot["fmi"]:
            return 1.0
        b = band(r, slot)
        if b is None:
            return 1.0 if lenient else None
        return FAMILIARITY.get(b)

    def score(r, slot, lenient=False, check=True):  # raw × familiarity factor; check=False: the raw score, whether or not he can play the slot yet
        if bool(r["keeper"]) != slot["keeper"]:
            return None
        f = fits(r, slot, lenient) if check else 1.0
        if f is None:
            return None
        total = 0
        for a, x in slot["wl"]:
            v = r[a]
            if not v:
                return None
            total += int(v) * x
        return total / slot["tot"] * f + foot_adj(r, slot)[0]  # the foot rule (FOOT_*): a weak foot for the slot's side costs a little

    def trainable(r, slot):  # "competent" / "unconvincing" when he'd play the slot below accomplished (tagged on the page), else None
        b = band(r, slot)
        return BAND_NAMES[b] if b in (2, 3) else None

    def trainable_oop(r, slot):  # a hybrid slot's out-of-possession position he is only competent / unconvincing at: "OOP: unconvincing at DR", else None
        b = slot_oop_band(r.get("positions"), slot)
        return f"OOP: {BAND_NAMES[b]} at {'/'.join(p.upper() for p in slot['fm2'])}" if b in (2, 3) else None

    def player(r, s, slot=None, fadj=None):  # fadj: the foot rule's (change, note) when it's a group's best slot rather than `slot`
        out = {"name": r["name"], "age": int(r["age"]) if r["age"] else None, "score": s,
               "ca": int(r["ca"]) if r.get("ca") else None, "pa": int(r["pa"]) if r.get("pa") else None}
        if slot is not None and (t := trainable(r, slot)):
            out["fam"] = t
        if slot is not None and (t := trainable_oop(r, slot)):
            out["famOop"] = t
        out.update(foot_fields(r))
        if slot is not None and (n := (fadj or foot_adj(r, slot))[1]):
            out["footNote"] = n
        return out

    def xi_player(r, s, slot):  # a starter or cover: the player plus contract end, minutes and rating this season
        return {**player(r, s, slot), **abil(r), "mins": int(r["minutes"]) if r["minutes"] else None, "rating": float(r["rating"]) if r["rating"] else None}

    def abil(r):  # contract end (days from the game date), CA and PA
        return {"cdays": days_left(r, game), "cend": r.get("contract_end") or None, "ca": int(r["ca"]) if r.get("ca") else None, "pa": int(r["pa"]) if r.get("pa") else None}

    # The XI: the assignment of squad players to slots with the highest total score
    sc = [[score(r, slot, True) for r in mine] for slot in slots]  # [slot][player]
    pick = [None] * len(slots)
    if mine:
        cols = max(len(mine), len(slots))
        low = lambda i, j: not slot_starter_ok(mine[j].get("positions"), slots[i])  # rated below accomplished there (a hybrid slot: see slot_starter_ok; no ratings: not penalised)
        cost = [[(-s + (XI_TRAIN_PENALTY if low(i, j) else 0)) if s is not None else NO_FIT for j, s in enumerate(row)] + [NO_FIT] * (cols - len(mine)) for i, row in enumerate(sc)]
        pick = [j if j < len(mine) and sc[i][j] is not None else None for i, j in enumerate(assign(cost))]
    used = {j for j in pick if j is not None}
    # The cover (the "backup" key): the same assignment run again on the players not in the XI, so one player covers one slot
    rest = [k for k in range(len(mine)) if k not in used]
    cover = [None] * len(slots)
    if rest:
        cols = max(len(rest), len(slots))
        cost2 = [[-sc[i][k] if sc[i][k] is not None else NO_FIT for k in rest] + [NO_FIT] * (cols - len(rest)) for i in range(len(slots))]
        cover = [rest[j] if j < len(rest) and sc[i][rest[j]] is not None else None for i, j in enumerate(assign(cost2))]
    backups = {k for k in cover if k is not None}  # the second XI: each slot's first reserve
    xi = []
    for i, slot in enumerate(slots):
        j, k = pick[i], cover[i]
        xi.append({"slot": slot["slot"], "pos": slot["score"], "pos2": slot.get("score2"), "roles": slot.get("roles", []),
                   "player": xi_player(mine[j], sc[i][j], slot) if j is not None else None,
                   "backup": xi_player(mine[k], sc[i][k], slot) if k is not None else None})

    bud = club_budgets(save_dir, cfg, managed)
    if sold and bud.get("room") is not None:  # sold players' wages are in the payroll until their move starts: count them as freed (a copy: club_budgets is memoised)
        bud = {**bud, "roomRaw": bud["room"], "room": bud["room"] + sum(int(r["wage"] or 0) for r in sold),
               "roomSource": f"{bud.get('roomSource') or 'wage room'} + wages of {len(sold)} sold, not yet gone"}
    budget, wages = bud["transfer"], bud["room"]
    out = [{"xi": True, "pos": "Best XI", "name": cfg.get("xi_name"), "how": cfg.get("xi_how"), **({"dropped": cfg["xi_dropped"]} if cfg.get("xi_dropped") else {}), "n": len(mine), "slots": xi, "budget": budget, "wages": wages, "reliable": TACTICS_RELIABLE,
            "fit": {"r2": round(fit["r2"], 3), "n": fit["n"], "rmse": round(fit["rmse"], 2)} if fit else None}]
    youth_at = len(out)
    if core:
        if youth:
            out.append(youth_tile(rows, mine, slots, sc, pick, xi, managed, score, trainable, growth_model(save_dir), game))
        return out
    out.append(None)  # the youth pathway needs the growth model, which another stage may still be fitting: it is built below, after the work that doesn't
    if rot := rotation_tile(save_dir, managed, game, files, xi, mine, pick, cfg):
        out.append(rot)
    # Signings: per group of like slots (the same position, FM positions and roles), anyone beating its weakest starter
    # The sell list: squad players in no slot's XI nor in the second XI (the cover; loan-ins aren't yours to sell), by wage (the saving), then value.
    # Young ones with the potential to reach the XI's level (its median CA) are kept: not listed (the plan page's youth pathway has them)
    xi_ca = sorted(int(mine[j]["ca"]) for j in used if mine[j].get("ca"))
    bar = xi_ca[len(xi_ca) // 2] if xi_ca else None
    sell, kept = [], 0
    for k, r in enumerate(mine):
        if k in used or k in backups or r.get("loan"):
            continue
        age = int(r["age"]) if r["age"] else None
        ab = abil(r)
        if age is not None and age <= YOUNG_AGE:
            if bar is not None and ab["pa"] is not None and ab["pa"] >= bar:
                kept += 1
                continue
            note, kind = (f"young, PA stays under the XI's level ({bar})" if bar else "young"), "young"
        elif age is not None and age >= 29:
            note, kind = "older surplus", "older"
        else:
            note, kind = "surplus", "surplus"
        sell.append({"name": r["name"], "age": age, "value": int(r["value"]) if r["value"] else None, "wage": int(r["wage"]) if r["wage"] else None,
                     "mins": int(r["minutes"]) if r["minutes"] else None, **ab, "note": note, "kind": kind, "warn": []})
    sell.sort(key=lambda c: (-(c["wage"] or 0), -(c["value"] or 0)))
    out.append({"sell": True, "pos": "Sell list", "n": len(sell), "bar": bar, "rows": sell[:SELL_LIST], "kept": kept,
                "totValue": sum(c["value"] or 0 for c in sell), "totWage": sum(c["wage"] or 0 for c in sell),
                "sub": "in neither the XI nor the cover (the second XI), by weekly wage, then value"
                       + (f" · {kept} young players whose PA reaches {bar} (the XI's median CA) are left out: see the youth pathway on the plan page" if kept else "")})
    pool = signing_pool(rows, managed, game, fit, my_rep)  # everyone who could be signed (no budget caps: the views below apply them), outfield and keepers
    sell_v, sell_w = sum(c["value"] or 0 for c in sell), sum(c["wage"] or 0 for c in sell)
    inf = float("inf")
    # (fee cap, weekly wage cap) of each view; the funded view has the sell list sold (its values freed). Wages are never filtered on (wage cap inf):
    # the page marks each row with the weekly wages that have to go first (ask - wage room, the funded view adding the sell list's wages)
    caps = {"plain": (inf if budget is None else budget, inf), "fund": (inf if budget is None else budget + sell_v, inf)}
    sell_order = sorted(sell, key=lambda c: (-(c["value"] or 0), -(c["wage"] or 0), c["name"]))

    def needs_sales(c):  # the fewest sell-list players (highest value first, then highest wage) whose values cover fee - budget (wages are not a filter, so only the fee needs paying for)
        need_v, need_w = max(0, c["fee"] - caps["plain"][0]), max(0, c["ask"] - caps["plain"][1])
        picks, got_v, got_w = [], 0, 0
        for x in sell_order:
            if got_v >= need_v:
                break
            picks.append(x)
            got_v, got_w = got_v + (x["value"] or 0), got_w + (x["wage"] or 0)
        for x in sorted((x for x in sell_order if x not in picks), key=lambda x: (-(x["wage"] or 0), x["name"])):
            if got_w >= need_w:
                break
            picks.append(x)
            got_w += x["wage"] or 0
        return [[x["name"], x["value"] or 0, x["wage"] or 0] for x in picks]

    seen = {}  # slot groups (like slots together): the young talents' and the players page's
    for i, slot in enumerate(slots):
        seen.setdefault((*slot_key(slot), tuple(slot.get("roles", []))), []).append(i)
    # The signings page: one group per slot, the bar its own starter's score. A label shared by two slots gets the starter's surname ("DM · Ouma")
    slot_names = [s["slot"] for s in slots]
    glabels = [f"{n} · {xi[i]['player']['name'].split()[-1]}" if slot_names.count(n) > 1 and xi[i]["player"] else n for i, n in enumerate(slot_names)]
    sgroups = [[i] for i in range(len(slots))]
    # Per slot: everyone who'd beat its starter
    def cands_for(slot, gslots, weakest, plist, whole=False):  # the pool's players who beat `weakest` at the slot (best score first); whole: tagged unlikely / not for sale
        cands = []
        fmi = slot["fmi"]
        fam = {}  # ratings string -> FAMILIARITY factor at this slot (None: can't play it): a few thousand strings against ~100k players
        for r, value, wage, rating, pre, est in plist:
            f = 1.0
            if fmi:  # candidates need ratings, and to be unconvincing or better there (FAMILIARITY: scored at its factor; a hybrid slot: the lower band of its two phases)
                if rating is None:
                    continue
                f = fam.get(rating, fam)
                if f is fam:
                    f = fam[rating] = FAMILIARITY.get(slot_band(rating, slot))
                if f is None:
                    continue
            vals = slot["get"](ivec(r))
            if None not in vals:  # an attribute he has no value for: not a candidate
                s = 0
                for v, x in zip(vals, slot["ws"]):  # a plain running sum, not sum(): the same floats as before
                    s += v * x
                fa = foot_best(r, gslots)  # the group's slot that suits his feet best
                s = s / slot["tot"] * f + fa[0]
                if weakest is None or s >= weakest + XI_MIN_GAIN:
                    p = persuadable(r, my_rep, home, parents)
                    cost = signing_cost(value, wage, est, pre, not r["club"])
                    gain = s - (weakest or 0)
                    c = {**player(r, s, slot, fa), **abil(r), "gain": gain, "cost": cost, "vfm": gain / (max(cost, VFM_MIN_COST) / 1e6),
                         "fee": 0 if pre or not r["club"] else value, "ask": max(wage or 0, est or 0),
                         "club": r["club"] or "Free agent", "div": r["div"], "nat": r["nat"],
                         "wage": wage or None, "est": est, "value": value, "pers": None if p is None else round(p * 100), "uid": int(r["uid"]),
                         "pre": pre, "warn": warnings(r), "also": []}
                    if whole:
                        if my_rep and int(r["rep"] or 0) > PERSUADE_CAP * my_rep:
                            c["unlikely"] = True  # over the reputation cap: wouldn't join
                        if r["club"] and not value and not pre:
                            c["nfs"] = True  # Not for Sale
                            c["fee"] = None
                    cands.append(c)
        cands.sort(key=lambda c: -c["score"])
        return cands

    found = []  # per group: [pos, fm, roles, idx, weakest, cands (best score first)]
    for idx in sgroups:
        pos, fm, pos2, fm2 = slot_key(slots[idx[0]])
        rls = tuple(slots[idx[0]].get("roles", []))
        starters = [xi[i]["player"]["score"] for i in idx if xi[i]["player"]]  # slots with no eligible player don't count
        weakest = min(starters) if starters else None
        slot = slots[idx[0]]
        found.append([pos, fm, rls, idx, weakest, cands_for(slot, [slots[i] for i in idx], weakest, pool[slot["keeper"]])])
    # The whole database (the signings page's `rowsAll`): the same without the reputation cap and the Not for Sale rule, no fee cap
    wpool = signing_pool(rows, managed, game, fit, my_rep, uncapped=True)
    foundW = [cands_for(slots[g[3][0]], [slots[i] for i in g[3]], g[4], wpool[slots[g[3][0]]["keeper"]], True) for g in found]
    # Each player once: in the slot group where his gain is highest (the first on a tie), tagged with the other groups he'd qualify in
    label = lambda idx: glabels[idx[0]]  # (a signings group is one slot)
    mlabel = lambda idx: " · ".join(xi[i]["slot"] for i in idx)  # a merged group's (the young talents')
    short = label  # the "also" tag
    best_at = {}  # uid -> (gain, group index)
    for g, (_, _, _, idx, _, cands) in enumerate(found):
        for c in cands:
            if c["uid"] not in best_at or c["gain"] > best_at[c["uid"]][0]:
                best_at[c["uid"]] = (c["gain"], g)
    uids = [{c["uid"] for c in grp[5]} for grp in found]
    orig = [grp[5] for grp in found]  # every candidate per group, before the repeats go (the money steps count them all)
    for g, grp in enumerate(found):
        for c in grp[5]:
            if best_at[c["uid"]][1] == g:
                c["also"] = [short(o[3]) for h, o in enumerate(found) if h != g and c["uid"] in uids[h]]
        grp[5] = [c for c in grp[5] if best_at[c["uid"]][1] == g]
    # the same one-per-player rule for the whole-database lists
    best_w = {}
    for g, cs in enumerate(foundW):
        for c in cs:
            if c["uid"] not in best_w or c["gain"] > best_w[c["uid"]][0]:
                best_w[c["uid"]] = (c["gain"], g)
    uids_w = [{c["uid"] for c in cs} for cs in foundW]
    orig_w = list(foundW)  # every whole-database candidate per group, before the repeats go
    for g, cs in enumerate(foundW):
        for c in cs:
            if best_w[c["uid"]][1] == g:
                c["also"] = [short(found[h][3]) for h in range(len(foundW)) if h != g and c["uid"] in uids_w[h]]
        foundW[g] = [c for c in cs if best_w[c["uid"]][1] == g]

    def whole_lists(g):  # one group's whole-database lists (same keys as the plain view's: the page swaps them in): no fee cap
        cs = foundW[g]
        byv = sorted(cs, key=lambda c: -c["vfm"])
        free = [c for c in cs if c["club"] == "Free agent"]
        nofee = [c for c in cs if c["pre"] or c["club"] == "Free agent"]
        freev = [c for c in byv if c["club"] == "Free agent"]
        nofeev = [c for c in byv if c["pre"] or c["club"] == "Free agent"]
        moved = Counter(label(found[best_w[c["uid"]][1]][3]) for c in orig_w[g] if best_w[c["uid"]][1] != g)
        return {"movedTo": [[lab, n] for lab, n in moved.most_common()], "n": len(cs), "nFree": len(free), "nPre": len(nofee), "nUnlikely": sum(1 for c in cs if c.get("unlikely")), "nNfs": sum(1 for c in cs if c.get("nfs")),
                "rows": cs[:XI_CANDIDATES], "free": free[:XI_CANDIDATES], "pre": nofee[:XI_CANDIDATES],
                "rowsV": byv[:XI_CANDIDATES], "freeV": freev[:XI_CANDIDATES], "preV": nofeev[:XI_CANDIDATES]}

    def view(g, which):  # one group's lists under a view's fee and wage caps: (lists, repeat rows left out, best by value for money)
        fcap, wcap = caps[which]
        within = lambda c: c["fee"] <= fcap and c["ask"] <= wcap
        dupes_ = sum(1 for c in [c for c in orig[g] if within(c)][:XI_CANDIDATES] if best_at[c["uid"]][1] != g)
        cands = [c for c in found[g][5] if within(c)]
        if which == "fund":
            for c in cands:  # fits only with the sell list sold: who to sell (a candidate in both views has none)
                if "sales" not in c:
                    c["sales"] = needs_sales(c) if c["fee"] > caps["plain"][0] or c["ask"] > caps["plain"][1] else []
        byv = sorted(cands, key=lambda c: -c["vfm"])  # the same lists by gain per 1M (the page's w key)
        free = [c for c in cands if c["club"] == "Free agent"]
        nofee = [c for c in cands if c["pre"] or c["club"] == "Free agent"]  # no fee: free agents and contracts with 6 months or less
        freev = [c for c in byv if c["club"] == "Free agent"]
        nofeev = [c for c in byv if c["pre"] or c["club"] == "Free agent"]
        moved = Counter(label(found[best_at[c["uid"]][1]][3]) for c in orig[g] if within(c) and best_at[c["uid"]][1] != g)  # who'd beat this starter but is listed at another slot
        lists = {"movedTo": [[lab, n] for lab, n in moved.most_common()], "n": len(cands), "nFree": len(free), "nPre": len(nofee), "rows": cands[:XI_CANDIDATES], "free": free[:XI_CANDIDATES], "pre": nofee[:XI_CANDIDATES],
                 "rowsV": byv[:XI_CANDIDATES], "freeV": freev[:XI_CANDIDATES], "preV": nofeev[:XI_CANDIDATES]}
        return lists, dupes_, byv[0] if byv else None

    bests, bests_f, dupes, dupes_f, step_rows = [], [], 0, 0, []
    for g, (pos, fm, rls, idx, weakest, cands) in enumerate(found):
        plain, d1, b1 = view(g, "plain")
        fund, d2, b2 = view(g, "fund")
        dupes, dupes_f = dupes + d1, dupes_f + d2
        title = " / ".join(rls) or pos
        for lst, b in ((bests, b1), (bests_f, b2)):
            if b:
                lst.append({"pos": label(idx), "title": title, "name": b["name"], "vfm": b["vfm"], "gain": b["gain"], "club": b["club"], "cost": b["cost"]})
        # what money would buy: the best gain among everyone who'd cost at most the step in fees (no wage cap: Cost/wk is on each row)
        steps = []
        for st in BUDGET_STEPS:
            top = max((c for c in orig[g] if c["fee"] <= st), key=lambda c: c["gain"], default=None)
            steps.append({"gain": top["gain"], "name": top["name"], "club": top["club"], "fee": top["fee"], "ask": top["ask"]} if top else None)
        step_rows.append({"pos": label(idx), "title": title, "steps": steps})
        out.append({"xiCands": True, "pos": label(idx), "title": title, "weakest": weakest,
                    "sub": f"{pos}{'+' + pos2 if pos2 else ''} weights{' (averaged)' if pos2 else ''} + roles, " + (f"beating {weakest:.1f}" if weakest is not None else "no one of yours fits")
                           + (f" · FM {'/'.join(p.upper() for p in fm)}{' and ' + '/'.join(p.upper() for p in fm2) if fm2 else ''} {ACCOMPLISHED}+, or unconvincing there (trainable, ×{FAMILIARITY[2]})" if fm else ""),
                    **plain, "fund": fund, "all": whole_lists(g), "steps": steps, "show": XI_SHOW,
                    "starter": (xi[idx[0]]["player"]["name"].split()[-1] if xi[idx[0]]["player"] else None)})
    my_nation = div_parts(my_div)[0]
    out.append({"kind": "signsum", "budget": budget, "wages": wages, "bud": {k: bud[k] for k in ("transfer", "wageBudget", "payroll", "room", "month", "transferSource", "roomSource")},
                "sell": {"n": len(sell), "value": sell_v, "wage": sell_w}, "stepAt": list(BUDGET_STEPS), "stepRows": step_rows,
                "window": transfer_window(cfg, my_nation, game), "best": bests, "bestF": bests_f, "dupes": dupes, "dupesF": dupes_f,
                "fit": {"r2": round(fit["r2"], 3), "n": fit["n"], "rmse": round(fit["rmse"], 2)} if fit else None})
    out[youth_at] = youth_tile(rows, mine, slots, sc, pick, xi, managed, score, trainable, growth_model(save_dir), game)
    if plan := summer_plan(cfg, game, my_nation, bud, mine, xi, sell, out[1], [(label(grp[3]), grp[3], grp[4], orig[g], slots[grp[3][0]]) for g, grp in enumerate(found)],
                           youth_slopes(rows, slots, score), growth_model(save_dir), rows, bar, sc, pick, sold):
        out.append(plan)  # the signings page's first tile (the plan page leaves it out)
    groups_ = [(mlabel(idx), slots[idx[0]], [slots[i] for i in idx]) for idx in seen.values()]
    young = []
    gm = growth_model(save_dir)
    cpool = signing_pool(rows, managed, game, fit, my_rep, *budget_caps(bud))  # the young talents keep the budget caps (transfer budget; the wage room while there is one)
    for keeper in (False, True):
        for r, value, wage, rating, pre, est in cpool[keeper]:
            if not r["age"] or int(r["age"]) > YOUNG_AGE or not r.get("pa") or int(r["pa"]) < (bar or 0):
                continue
            best = None
            for label, slot, gslots in groups_:
                if slot["keeper"] != keeper:
                    continue
                f = 1.0
                if slot["fmi"] and (rating is None or (f := FAMILIARITY.get(slot_band(rating, slot))) is None):
                    continue
                vals = slot["get"](ivec(r))
                if None not in vals:
                    t = 0
                    for v, x in zip(vals, slot["ws"]):
                        t += v * x
                    fa = foot_best(r, gslots)
                    t = t / slot["tot"] * f + fa[0]
                    if best is None or t > best[0]:
                        best = (t, label, slot, fa)
            if best:
                pr = {m: project_ca(grow_input(r, gm), gm, m) for m in (12, 24)}
                pr = pr if all(pr.values()) else None
                young.append((int(r["pa"]), int(r["ca"] or 0), r, value, wage, pre, est, best, pr))
    young.sort(key=lambda y: (-y[0], -(y[8][24][1] if y[8] else y[1]), -y[1]))  # PA, then the median CA in 24 months, then CA
    rows_ = []
    for pa, ca, r, value, wage, pre, est, (t, label, slot, fa), pr in young[:YOUNG_LIST]:
        p = persuadable(r, my_rep, home, parents)
        rows_.append({**player(r, t, slot, fa), **abil(r), "proj": pr and {str(m): list(v) for m, v in pr.items()}, "slot": label, "club": r["club"] or "Free agent", "div": r["div"], "nat": r["nat"], "wage": wage or None, "est": est,
                      "value": value, "pre": pre, "pers": None if p is None else round(p * 100), "warn": warnings(r),
                      "cost": signing_cost(value, wage, est, pre, not r["club"])})
    out.insert(2, {"young": True, "pos": "Young talents", "n": len(young), "rows": rows_,
                   "sub": f"{YOUNG_AGE} or younger, PA at least {bar or 0} (the XI's median CA), within the budget; ranked on PA, highest first "
                          f"(Proj +24m: the median, then the 90th percentile on hover; an extrapolation from {gm['n']:,} one-year changes in this save)" if not gm.get("fallback") else
                          f"{YOUNG_AGE} or younger, PA at least {bar or 0} (the XI's median CA), within the budget; ranked on PA, highest first (from a rough built-in table)"})
    return out


SUMMER_MAX_SIGNINGS = 3  # the plan signs at most this many players
SUMMER_NOFEE_BONUS = 0.2  # ranking only: a free agent or pre-contract (no fee) gets this many score points on his effective gain
SUMMER_MAX_COVERS = 2  # at most this many XI covers are sold in the plan, and only with a replacement within SUMMER_COVER_GAP of the starter
SUMMER_COVER_GAP = 1.5
SUMMER_POOL = 40  # candidates per slot group (best gain first) the plan looks at
SUMMER_FALL_AGE = 30 # "sell while value holds": XI players this old or older...
SUMMER_FALL_DROP = 3  # ...whose median CA 12 months ahead is this far under his CA now


def next_window(cfg, nation, game):
    """The coming transfer window from the game date: {name (Summer / Winter), start, end (YYYY-MM-DD), open (open on the game date), approx}.
    An open window counts as the coming one (it runs to its close). None for a nation with no window dates."""
    w = transfer_window(cfg, nation, game)
    if not w:
        return None
    start = game if w["open"] else w["date"]
    end = w["date"] if w["open"] else transfer_window(cfg, nation, start)["date"]
    return {"name": "Summer" if 5 <= int(start[5:7]) <= 8 else "Winter", "start": start, "end": end, "open": w["open"], "approx": w["approx"]}


def summer_plan(cfg, game, nation, bud, mine, xi, sell, youth, groups, slopes, gm, rows, bar, sc, pick, sold=()):
    """The signings page's first tile, kind "summer": one plan for the coming transfer window (next_window), worked out from what xi_page already
    holds, so serial and parallel builds match. Money now (wage room, transfer budget); who goes; who comes; money and XI after.
    Who goes: contracts ending by the window's close are let run out (no fee, the wage goes) unless he is a starter, cover or prospect (renew,
    with his projected CA); then the sell list, by weekly wage then value (fee = value). The required set is the fewest of those (highest wage
    first, never an XI starter or cover) whose wages bring the wage room to 0 or more; the rest is optional. XI players aged SUMMER_FALL_AGE+ whose
    projected CA falls SUMMER_FALL_DROP+ are listed as "sell while value holds" (optional, never counted: they need a replacement). Youth with the
    "loan" verdict are listed as loan out; their wages are not counted (the save has no loan wage terms).
    Who comes: per slot group (`groups`: (label, idx, weakest, every candidate before repeats, slot)) at most SUMMER_MAX_SIGNINGS signings, one per
    group, ranked on his gain plus the score value of his projected CA 12 months on (CA change x the group's score-per-CA slope, youth_slopes)
    plus SUMMER_NOFEE_BONUS if he costs no fee; each must have gain >= BRIEF_MIN_GAIN, and fit the transfer budget plus the fees of the players going
    and the wage room plus their wages; if he doesn't, the fewest optional players are added to the going set to make room (highest wage for wages,
    highest value for the fee). Returns None without a window date."""
    win = next_window(cfg, nation, game)
    if not win:
        return None
    currency = load_config().get("currency", "£")
    money = lambda v: fin_money(v, currency)
    gd = datetime.date.fromisoformat(game)
    end_days = (datetime.date.fromisoformat(win["end"]) - gd).days
    room, budget = bud.get("room"), bud.get("transfer")
    # players already sold whose move has not started (their wages are in the payroll until it does): their wages count as freed now, they are no one's Goes candidate
    already = sorted(({"name": r["name"], "to": leaving(r, game)[0], "date": leaving(r, game)[1], "wage": int(r["wage"] or 0), "role": "sold"} for r in sold), key=lambda x: (-x["wage"], x["name"]))
    sold_w = sum(x["wage"] for x in already)
    room_raw = bud.get("roomRaw", room)  # `room` already includes sold_w (xi_page adjusts the budgets)
    role = {}  # name -> (role, slot) for the XI's starters and cover
    for s in xi:
        for key, nm in (("player", "starter"), ("backup", "cover")):
            if s.get(key):
                role[s[key]["name"]] = (nm, s["slot"])
    prospects = {r["name"] for r in mine if r.get("age") and int(r["age"]) <= YOUNG_AGE and r.get("pa") and bar is not None and int(r["pa"]) >= bar}
    # academy players the youth pathway wants to keep (ready / likely / develop / cover) are never sold or let go: they are renewed
    prospects |= {r["name"] for r in (youth or {}).get("rows", []) if r["verdict"] in ("ready", "likely", "develop", "cover")}

    def proj12(r):
        p = project_ca(grow_input(r, gm), gm, 12) if gm else None
        return p[1] if p else None

    sold = {c["name"]: c for c in sell}
    renew, goes, falls, covers = [], [], [], []  # goes: every player who could leave without hurting the XI; covers: second-XI players, the last resort
    for r in mine:
        if r.get("loan_from"):  # a loan-in is not yours to sell or renew
            continue
        nm = r["name"]
        cd = days_left(r, game)
        wage, value = int(r["wage"] or 0), int(r["value"] or 0)
        ca, age = (int(r["ca"]) if r.get("ca") else None), (int(r["age"]) if r.get("age") else None)
        base = {"name": nm, "age": age, "ca": ca, "pa": int(r["pa"]) if r.get("pa") else None, "wage": wage, "cend": r.get("contract_end") or None, "proj": proj12(r)}
        r_, slot = role.get(nm, (None, None))
        if r_ is None and nm in prospects:
            r_ = "prospect"
        ts = r.get("team_slot") if r.get("team_slot") not in (None, "") else r.get("tslot")
        academy = str(ts if ts is not None else "").isdigit() and int(ts) > 0  # registered to a youth / reserve team
        if cd is not None and cd <= end_days:
            if r_:
                renew.append({**base, "role": r_, "slot": slot})
            elif academy:  # academy players never go in the plan (the user's rule): their wages free next to nothing
                pass
            else:
                goes.append({**base, "act": "run out", "fee": 0, "why": f"contract ends {base['cend']} and he is in no XI slot or cover: let it run out"})
            continue
        if nm in sold and r_ != "prospect" and not academy:
            goes.append({**base, "act": "sell", "fee": value, "why": f"{sold[nm]['note']} (in no XI slot or cover)"})
        elif r_ in ("starter", "cover") and age is not None and age >= SUMMER_FALL_AGE and value and base["proj"] is not None and ca is not None and base["proj"] <= ca - SUMMER_FALL_DROP:
            falls.append({**base, "act": "sell", "fee": value, "role": r_, "slot": slot,
                          "why": f"{r_} at {slot}, expected to fall from CA {ca} to {base['proj']} in 12 months: sell while his value holds (needs a replacement)"})
        elif r_ == "cover" and wage:
            covers.append({**base, "act": "sell", "fee": value, "cover": True, "slot": slot, "why": f"cover at {slot}: selling him thins the depth there"})
    filler = [g for g in goes if not g["wage"]]  # no wage to free: only a fee, so only the optional pool
    goes = sorted((g for g in goes if g["wage"]), key=lambda g: (-g["wage"], -g["fee"], g["name"]))
    covers.sort(key=lambda g: (g["wage"], g["name"]))
    renew.sort(key=lambda g: (g["role"] != "starter", g["cend"] or "", g["name"]))
    need = max(0, -room) if room is not None else 0
    req, freed, ncov = [], 0, 0
    # contracts running out cost nothing, so they go first; then the fewest players (highest wage first) from the surplus and, under the depth guard, covers
    slot_i = {s["slot"]: i for i, s in enumerate(xi)}
    midx = {r["name"]: j for j, r in enumerate(mine)}

    def depth_ok(g):  # a cover may go only if his slot keeps a playable replacement within SUMMER_COVER_GAP of the starter (the next-best squad player there)
        i = slot_i.get(g["slot"])
        if i is None or pick[i] is None or sc[i][pick[i]] is None:
            return False
        gone_ = {x["name"] for x in req} | {g["name"]}
        best = max((sc[i][j] for j, r in enumerate(mine) if j != pick[i] and r["name"] not in gone_ and sc[i][j] is not None), default=None)
        return best is not None and best >= sc[i][pick[i]] - SUMMER_COVER_GAP

    for g in sorted([*goes, *covers], key=lambda g: (g["act"] != "run out", -g["wage"], g["name"])):
        if g["act"] != "run out" and freed >= need:
            continue
        if g.get("cover"):
            if ncov >= SUMMER_MAX_COVERS or not depth_ok(g):
                g["blocked"] = True
                continue
            ncov += 1
        req.append(g)
        freed += g["wage"]
    short = max(0, need - freed)  # still over the wage budget after the guarded Goes: the plan can't fix it without weakening the XI
    left = [g for g in goes if g not in req] + [g for g in filler if g["fee"]]  # optional: surplus not needed for the wage room (covers are never optional)
    room1 = None if room is None else room + freed
    budget1 = None if budget is None else budget + sum(g["fee"] for g in req)
    starters_w = sorted(({"name": s["player"]["name"], "slot": s["slot"], "wage": int(mine[midx[s["player"]["name"]]]["wage"] or 0), "fee": int(mine[midx[s["player"]["name"]]]["value"] or 0)}
                         for s in xi if s["player"] and s["player"]["name"] in midx and not mine[midx[s["player"]["name"]]].get("loan_from")), key=lambda x: (-x["wage"], x["name"]))[:2]
    # who comes: every candidate with the gain the signings page shows, ranked on gain + projected-CA change (+ a bonus for no fee)
    want = [(label, idx, weakest, slot, c) for label, idx, weakest, cands, slot in groups for c in sorted(cands, key=lambda c: -c["gain"])[:SUMMER_POOL] if c["gain"] >= BRIEF_MIN_GAIN]
    uids = {str(c["uid"]) for *_, c in want}
    byuid = {r["uid"]: r for r in rows if r["uid"] in uids} if uids else {}
    ranked = []
    for label, idx, weakest, slot, c in want:
        row = byuid.get(str(c["uid"]))
        p = project_ca(grow_input(row, gm), gm, 12) if gm and row else None
        k_ = slopes.get(slot_key(slot), YOUTH_K_FALLBACK)
        dca = (p[1] - c["ca"]) * k_ if p and c.get("ca") is not None else 0.0
        nofee = bool(c["pre"] or c["club"] == "Free agent")
        ranked.append((c["gain"] + dca + (SUMMER_NOFEE_BONUS if nofee else 0), label, idx, weakest, c, p, dca))
    ranked.sort(key=lambda x: (-x[0], x[4]["name"]))
    picks, wif, taken, used_groups = [], [], set(), set()
    room_plan, bud_plan = room1, budget1  # what the guarded Goes leave; a signing must fit these (no more players are pulled in)

    def card(label, idx, weakest, c, p, dca):
        return {"name": c["name"], "age": c["age"], "club": c["club"], "div": c["div"], "slot": label, "ca": c["ca"], "pa": c["pa"], "proj": p[1] if p else None,
                "gain": c["gain"], "score": c["score"], "weakest": weakest, "dca": dca, "fee": c["fee"], "ask": c["ask"], "pre": c["pre"],
                "free": c["club"] == "Free agent", "cend": c.get("cend"), "pers": c.get("pers"), "idx": idx}

    for eff, label, idx, weakest, c, p, dca in ranked:
        if len(picks) >= SUMMER_MAX_SIGNINGS:
            break
        if c["uid"] in taken or label in used_groups or (room1 is not None and c["ask"] > room1) or (budget1 is not None and c["fee"] > budget1):
            continue
        room1 = None if room1 is None else room1 - c["ask"]
        budget1 = None if budget1 is None else budget1 - c["fee"]
        taken.add(c["uid"])
        used_groups.add(label)
        picks.append(card(label, idx, weakest, c, p, dca))
    # the ones that don't fit, as options: the smallest money gap first (wage gap over VFM_YEARS plus fee gap), so the option is one a club can close
    gap = lambda c: (max(0, c["ask"] - room1) * 52 * VFM_YEARS if room1 is not None else 0) + (max(0, c["fee"] - budget1) if budget1 is not None else 0)
    for eff, label, idx, weakest, c, p, dca in sorted(ranked, key=lambda x: (gap(x[4]), -x[0], x[4]["name"])):
        if len(wif) >= 2:
            break
        if c["uid"] in taken or label in used_groups:
            continue
        d = card(label, idx, weakest, c, p, dca)
        del d["idx"]
        d["needWage"] = 0 if room1 is None else max(0, c["ask"] - room1)
        d["needFee"] = 0 if budget1 is None else max(0, c["fee"] - budget1)
        if not (d["needWage"] or d["needFee"]):  # he fits: left out only by the signing cap, not an option that needs money
            continue
        wif.append(d)
        used_groups.add(label)
        taken.add(c["uid"])
    # the XI's average before and after: each signing replaces the weakest starter of his group not already replaced
    scores = {i: s["player"]["score"] for i, s in enumerate(xi) if s["player"]}
    avg0 = sum(scores.values()) / len(scores) if scores else None
    after = dict(scores)
    for pk in picks:
        i = min((i for i in pk["idx"] if i in after), key=lambda i: after[i], default=None)
        if i is not None:
            after[i] = max(after[i], pk["score"])
        del pk["idx"]
    avg1 = sum(after.values()) / len(after) if after else None
    out_w, out_f = sum(g["wage"] for g in req), sum(g["fee"] for g in req)
    room_after = None if room is None else room + out_w - sum(p["ask"] for p in picks)
    bud_after = None if budget is None else budget + out_f - sum(p["fee"] for p in picks)
    gone = {g["name"] for g in goes}
    loan = [{"name": r["name"], "age": r["age"], "slot": r.get("slot"), "proj24": ((r.get("proj") or {}).get("24") or [None, None])[1],
             "why": "no first-team path within 24 months: loan out (the wages saved depend on the loan terms: not counted)"}
            for r in (youth or {}).get("rows", []) if r["verdict"] == "loan" and not r["loan"] and r["name"] not in gone]
    names = lambda xs: ", ".join(x["name"] for x in xs[:3]) + (f" and {len(xs) - 3} more" if len(xs) > 3 else "")
    over = None
    if short:
        opts = " or ".join(f"{s['name']} ({s['slot']}, frees {money(s['wage'])}/wk)" for s in starters_w)
        over = (f"Still {money(short)}/wk over the wage budget: the plan can't fix this without weakening the XI. Options: sell starter {opts}, or ask the board for a wage budget increase."
                if starters_w else f"Still {money(short)}/wk over the wage budget: the plan can't fix this without weakening the XI. Option: ask the board for a wage budget increase.")
    sold_txt = (f"Already sold: {names(already)} (frees {money(sold_w)}/wk on {min(x['date'] for x in already)}). " if already else "")
    verdict = (sold_txt + (f"{'Let go ' if all(g['act'] == 'run out' for g in req) else 'Sell or let go '}{names(req)} ({money(out_w)}/wk, {money(out_f)} in fees)" if req else "No one has to go")
               + ("; " + (f"sign {names(picks)}" if picks else "no signing fits the money after that") + ". ")
               + (f"Wage room {money(room)} → {money(room_after)}/wk" if room is not None else "")
               + (f", transfer budget {money(budget)} → {money(bud_after)}" if budget is not None else "")
               + (f", XI average {avg0:.2f} → {avg1:.2f}." if avg0 is not None else ".")
               + (" " + over if over else ""))
    brief = None
    if req or picks or short:
        how = lambda p: "pre-contract" if p["pre"] else "free agent" if p["free"] else money(p["fee"])
        sells, runs = [g for g in req if g["act"] == "sell"], [g for g in req if g["act"] == "run out"]
        ncv = sum(1 for g in sells if g.get("cover"))
        bits = ([f"let {names(runs)} run out"] if runs else []) + ([f"sell {names(sells)} ({'surplus' if not ncv else 'surplus and ' + str(ncv) + ' cover' if ncv < len(sells) else 'cover'})"] if sells else [])
        bits += ["sign " + ", ".join(f"{p['name']} ({how(p)})" for p in picks)] if picks else []
        bits += [f"still {money(short)}/wk over"] if short else []
        brief = f"{win['name']} plan: " + "; ".join(bits)
    return {"kind": "summer", "pos": f"{win['name']} window plan", "window": win,
            "already": already, "alreadyWage": sold_w,  # sold, move not started: wages counted as freed in money.room (roomRaw is the finance figure)
            "money": {"room": room, "roomRaw": room_raw, "payroll": bud.get("payroll"), "wageBudget": bud.get("wageBudget"), "transfer": budget,
                      "roomSource": bud.get("roomSource"), "transferSource": bud.get("transferSource")},
            "need": need, "short": short, "req": req, "opt": left[:8], "nOpt": len(left), "optWage": sum(g["wage"] for g in left), "optFee": sum(g["fee"] for g in left),
            "falls": falls[:5], "renew": renew, "loan": loan[:6], "in": picks, "wif": wif, "over": over, "verdict": verdict, "brief": brief,
            "after": {"room": room_after, "transfer": bud_after, "avg0": avg0, "avg1": avg1, "outWage": out_w, "outFee": out_f},
            "bar": bar, "k": {"minGain": BRIEF_MIN_GAIN, "maxIn": SUMMER_MAX_SIGNINGS, "noFee": SUMMER_NOFEE_BONUS}}


def read_world_named(path, names):
    """The rows of read_world(path) whose name is in `names`, in file order (the same dicts), without parsing the other 99%: the file is
    unzipped and split as bytes, and only a line whose name (the second field, unquoted) is one asked about, or whose name is quoted,
    goes through the csv module. None (read the whole file the usual way) when the layout isn't the expected one or a line break
    sits inside a quoted field."""
    import gzip
    with open(path, "rb") as f:
        data = gzip.decompress(f.read())
    lines = data.split(b"\n")
    del data
    header = next(csv.reader([lines[0].decode("utf-8")]), [])
    if header[:2] != ["uid", "name"]:
        return None
    want = {n.encode("utf-8") for n in names}
    rows = []
    for line in lines[1:]:
        if b'"' in line and line.count(b'"') % 2:
            return None
        parts = line.split(b",", 2)
        nm = parts[1] if len(parts) > 2 else b""
        if nm in want or nm[:1] == b'"':
            row = dict(zip(header, next(csv.reader([line.decode("utf-8")]), [])))
            if row.get("name") in names:
                rows.append(row)
    return rows


def world_positions(save_dir, managed, wanted=None):
    """{(name, club): FM's position ratings, one letter each} from the latest world file, for players from obs files (the
    squad, last): matched on name and club, as the obs files show them (the managed club as save.toml names it).
    `wanted`: the (name, club) pairs to look up (only those are built: 128k players, a few dozen asked for); None: all."""
    files = world_files(save_dir)
    if not files:
        return {}
    names = None if wanted is None else {n for n, _ in wanted}
    rows = None if wanted is None else read_world_named(files[-1], names)  # a few dozen names: don't read all 128k players
    return {(r["name"], r["club"]): r["positions"] for r in (read_world(files[-1])[1] if rows is None else rows)
            if r.get("positions") and (names is None or r["name"] in names) and (wanted is None or (r["name"], r["club"]) in wanted)}


def world_charts(save_dir, w, managed):
    """The charts page from the latest world file: every player at a club in a coded league (ENG1–ENG6: not ENG7 or a
    nation's code alone, which are no one league), plus the managed club's players as its squad. None without one."""
    files = world_files(save_dir)
    if not files:
        return None
    attrs, rows = read_world(files[-1])
    leagues = set(load_toml(DIVISIONS)["divisions"].values())
    pick = itemgetter(*attrs) if len(attrs) > 1 else (lambda r: (r[attrs[0]],))
    gk_groups = {"GK": w["gk"]}  # one dict for every keeper: weighted() keeps its working per groups dict
    out = []
    for r in rows:
        squad = r["club"] == managed
        if not squad and r["div"] not in leagues:
            continue
        a = {k: INTS[v] for k, v in zip(attrs, pick(r)) if v}
        keeper = bool(r["keeper"])
        scores = weighted(a, gk_groups if keeper else w["outfield"])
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


HISTORY_VERSION = "5"  # bump when write_world_history's output (or attr_string's) changes: it's part of the stamp


def _history_cache_load(folder, files):
    """The cached per-uid history if it covers an unchanged prefix of `files` (and the current format): (n files covered, names, hist).
    The cache holds the state after every file but the newest (`cv` 3), so a world file rewritten for the same game date is the only
    one reread; a prefix covering all of `files` is refused (its newest file is the one a rewrite changes). Per uid it keeps
    [head, last kept snapshot, tail]: head = the JSON text of the kept snapshots before the last one, so a build decodes and encodes
    one string per player instead of every snapshot (~9 s each way on 55 world files)."""
    try:
        with gzip.open(folder / "cache.json.gz", "rt", encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, EOFError, ValueError, KeyError):  # a half-synced cache from OneDrive: rebuild it
        return None
    cur = [file_fp(f) for f in files]
    if c.get("v") != HISTORY_VERSION or c.get("fp") != _history_fp() or c.get("cv") != 3 or not c.get("files") or len(c["files"]) >= len(cur) or c["files"] != cur[:len(c["files"])]:
        return None
    return len(c["files"]), c["names"], c["hist"]


def write_world_history(save, out):
    """out/<save>/history/<n>.js: each player's snapshots from the world files (only where something changed, plus his latest),
    for the history overlay, split into WORLD_SHARDS files so opening one player loads a small file (a file:// page can load
    scripts, not fetch files). Skipped when history/.stamp (every world file's name, size and content checksum, HISTORY_VERSION, WORLD_SHARDS)
    matches and every shard is there. history/cache.json.gz holds the per-uid history ({uid: [kept snapshots, latest if not the last kept]})
    with the files it covers (all but the newest, `cv` 3): when those are an unchanged prefix of the world files, only the newer ones are read,
    so re-importing the same game date (which rewrites the newest world file) rereads one file, not all of them. A uid's entry is
    [head, last kept, tail]: head is the JSON text of the earlier kept snapshots (encoded once, when a newer one is kept), so the
    shard text is head + the last kept + the tail, byte-identical to dumping the whole list."""
    t0 = time.perf_counter()
    files = world_files(ROOT / "saves" / save)
    folder = out / "history"
    if not files:
        return
    stamp = json.dumps([HISTORY_VERSION, WORLD_SHARDS, _history_fp(), *[file_fp(f) for f in files]])
    stamp_file = folder / ".stamp"
    try:
        if stamp_file.read_text(encoding="utf-8") == stamp and all((folder / f"{n}.js").exists() for n in range(WORLD_SHARDS)):
            return
    except OSError:
        pass
    folder.mkdir(exist_ok=True)
    stamp_file.unlink(missing_ok=True)  # an interrupted build must not look finished
    cached = _history_cache_load(folder, files)
    done, names, hist = cached or (0, None, {})
    cache_text = None
    enc = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
    for path in files[done:]:  # oldest first; every file must have its attributes in the same order
        if path is files[-1]:  # the state before the newest file is what the cache keeps (see _history_cache_load)
            cache_text = json.dumps({"v": HISTORY_VERSION, "fp": _history_fp(), "cv": 3, "files": [file_fp(p) for p in files[:-1]], "names": names,
                                     "hist": hist}, ensure_ascii=False, separators=(",", ":"))
        attrs, rows = read_world(path)
        if names and attrs != names:
            if cached:  # the cache was built under another order: start over
                folder.joinpath("cache.json.gz").unlink(missing_ok=True)
                return write_world_history(save, out)
            raise SystemExit(f"world/{path.name}: its attributes aren't the other world files'")
        names = attrs
        date = path.name[:10]
        for r, letters in zip(rows, world_strings(path)):
            snap = [date, int(r["age"]) if r["age"] else None, r["club"], r["div"], int(r["foot"]) if r["foot"] else None, letters,
                    int(r["ca"]) if r.get("ca") else None, int(r["pa"]) if r.get("pa") else None]  # ca / pa: the overlay's ability line (files before 2030-08 have none)
            h = hist.get(r["uid"])
            if h is None:
                hist[r["uid"]] = ["", snap, None]
                continue
            prev = h[2] if h[2] is not None else h[1]  # the previous latest, if it wasn't kept, is the baseline to compare with
            if snap[1:] != prev[1:]:
                h[0] = f"{h[0]},{enc(h[1])}" if h[0] else enc(h[1])
                h[1], h[2] = snap, None
            else:
                h[2] = snap
    shards = [[] for _ in range(WORLD_SHARDS)]
    for uid, (head, last, tail) in hist.items():  # the text json.dumps gives the {uid: kept (+ tail)} dict, built from the parts
        body = f"{head},{enc(last)}" if head else enc(last)
        shards[int(uid) % WORLD_SHARDS].append(f"{enc(uid)}:[{body}{',' + enc(tail) if tail is not None else ''}]")
    for n, shard in enumerate(shards):
        (folder / f"{n}.js").write_text(f"HISTORY({n},{{{','.join(shard)}}});", encoding="utf-8")
    with gzip.open(folder / "cache.json.gz", "wt", encoding="utf-8", compresslevel=3) as f:
        # json.dumps (the C encoder, one pass) not json.dump (which streams 6M small chunks through the Python one): 5x faster, same text
        f.write(cache_text)
    stamp_file.write_text(stamp, encoding="utf-8")
    print(f"history: {len(files) - done} of {len(files)} world files read, {time.perf_counter() - t0:.1f}s")


# Season stats columns of out/<save>/history/stats.js, in this order (score.py's SUM_COLS names; the overlay computes per 90s)
STATS_COLS = ["minutes", "goals", "assists", "expected_goals", "expected_assists", "shots", "key_passes", "progressive_passes", "dribbles",
              "tackles_completed", "interceptions", "possession_won", "headers_won", "passes_attempted", "passes_completed",
              "expected_goals_prevented", "goals_allowed", "shots_on_target_faced"]


def player_stats(save_dir):
    """{"cols", "date", "players": {uid: [[year, club, apps, rating, *STATS_COLS values], ...] newest first}} for the history overlay,
    from the latest match/<date>/: the managed club's league only (tactics_page's league: where its first team plays most). Past seasons
    come from player_season_history, the current one from player_season_stats; a player who moved within the league has his stints
    added together. Players are matched by fmsave uid. None without match data."""
    dirs = sorted(d for d in (save_dir / "match").glob("*") if (d / "fixtures.csv.gz").exists() and (d / "player_season_stats.csv.gz").exists()) \
        if (save_dir / "match").is_dir() else []
    if not dirs:
        return None
    mdir = dirs[-1]
    managed = load_toml(save_dir / "save.toml")["managed_club"]
    fx = list(read_gz_rows(mdir / "fixtures.csv.gz", ["competition_id", "season_start_year", "home_team_id", "away_team_id", "home_club_uid",
                                                      "away_club_uid", "home_club_short_name", "away_club_short_name", "home_goals", "played"]))
    me = next((f["home_club_uid"] for f in fx if f["home_club_short_name"] == managed), None) \
        or next((f["away_club_uid"] for f in fx if f["away_club_short_name"] == managed), None)
    if not me:
        return None
    mine = [f for f in fx if me in (f["home_club_uid"], f["away_club_uid"])]
    team_n = Counter(f["home_team_id"] if f["home_club_uid"] == me else f["away_team_id"] for f in mine)
    team = min(team_n, key=lambda t: (-team_n[t], int(t) if t.isdigit() else 0))
    comp = Counter(f["competition_id"] for f in mine if team in (f["home_team_id"], f["away_team_id"])).most_common(1)[0][0]
    league = [f for f in fx if f["competition_id"] == comp]
    names = {}
    for f in fx:
        names[f["home_club_uid"]], names[f["away_club_uid"]] = f["home_club_short_name"], f["away_club_short_name"]
    years = [int(f["season_start_year"]) for f in league if f["played"] == "true" and f["home_goals"] != "" and f["season_start_year"]]
    if not years:
        return None
    cur = max(years)
    cur_clubs = {u for f in league if f["season_start_year"] == str(cur) for u in (f["home_club_uid"], f["away_club_uid"])}
    cols = ["player_uid", "player_name", "kind", "club_uid", "competition_reference", "season_year", "average_rating", "rated_appearances", *SUM_COLS]
    hist = [r for r in read_gz_rows(mdir / "player_season_history.csv.gz", cols) if r["season_year"] != str(cur)] \
        if (mdir / "player_season_history.csv.gz").exists() else []
    pools = {y: season_pool((r for r in hist if r["season_year"] == str(y)), comp=comp)
             for y in sorted({int(r["season_year"]) for r in hist if r["season_year"].isdigit()})}
    pools[cur] = season_pool(read_gz_rows(mdir / "player_season_stats.csv.gz", cols), league_clubs=cur_clubs)
    out = {}
    for y in sorted(pools, reverse=True):
        for uid, a in pools[y].items():
            club = " / ".join(names.get(u, "?") for u, _ in a["clubs"].most_common(2))
            out.setdefault(uid, []).append([y, club, round(a["w"]), None if a["rating"] is None else round(a["rating"], 2),
                                            *[None if a[c] is None else round(a[c], 2) for c in STATS_COLS]])
    return {"cols": STATS_COLS, "date": mdir.name, "players": out}


def write_player_stats(save, out):
    """out/<save>/history/stats.js: STATS({...}), loaded once, lazily, when the history overlay opens a player with a uid. Rebuilt every
    time (a few hundred KB, read from two small files); removed when the save has no match data."""
    path = out / "history" / "stats.js"
    data = player_stats(ROOT / "saves" / save)
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"STATS({json.dumps(data, ensure_ascii=False, separators=(',', ':'))});", encoding="utf-8")


# --- replacement finder: the history overlay's "Similar players you could sign" ---

SIMILAR_LIST = 10  # signable players listed per squad player
SIMILAR_MAX_DROP = 1.0  # a replacement may score at most this far below the player at his best position (familiarity factor included)
SIMILAR_CA_BELOW, SIMILAR_CA_ABOVE = 12, 20  # prefilter: candidates' CA from this far below to this far above his (a replacement may be better)
SIMILAR_MIN_BAND = 3  # candidates must be at least competent at his best position (BANDS; 3 = competent, scored at FAMILIARITY's factor)
SIMILAR_PARTS = 2  # similar_players runs as this many stages in worker processes, each taking every n-th position group
SIMILAR_SCALE = 4.0  # match % = 100 x (1 - distance / this), the distance being the weighted RMS gap in attribute points (1-20) over the position's weights


def similar_players(save_dir, w, cfg, managed, squad, part=None):
    """{"date", "players": {uid: {"pos", "score", "ca", "pa", "rows": [candidate, ...]}}} for out/<save>/history/similar.js: for each of the
    squad's players (rows with a uid; loan-ins skipped), the SIMILAR_LIST signable players from the latest world file whose attributes are
    closest to his over his best position's weights (weighted RMS gap, so what matters for the role dominates), ranked by that, as "match %".
    The pool is the signings' (signing_pool: budgets, reputation cap, Not for Sale); candidates need FM position ratings with at least
    SIMILAR_MIN_BAND at his best position, a CA within SIMILAR_CA_BELOW / SIMILAR_CA_ABOVE of his, and a score no more than
    SIMILAR_MAX_DROP under his. None without a world file. `part` = (i, k): only the position groups numbered i of every k (the result
    then also has "order": each player's group number; merge_similar puts the k parts together)."""
    files = world_files(save_dir)
    uids = {str(r["uid"]) for r in squad if r.get("uid") is not None and r.get("loan") != "in"}
    if not files or not uids:
        return None
    path = files[-1]
    attrs, rows = read_world(path)
    game = path.name[:10]
    fit = wage_fit(path)
    mine = [r for r in rows if r["club"] == managed]
    my_rep = next((int(r["club_rep"]) for r in mine if r.get("club_rep")), None)
    my_div = Counter(r["div"] for r in mine).most_common(1)[0][0] if mine else ""
    home = home_nations(my_div)
    parents = parent_clubs(rows)
    pool = signing_pool(rows, managed, game, fit, my_rep, *budget_caps(club_budgets(save_dir, cfg, managed)))
    col = {a: i for i, a in enumerate(attrs)}
    vecs = {}  # uid -> his attributes as bytes (letter = level + 64; '-' = unknown), built the first time a candidate passes the cheap filters

    def vec(r):
        v = vecs.get(r["uid"])
        if v is None:
            v = vecs[r["uid"]] = attr_string(r, attrs).encode("ascii")
        return v

    by_ca = {}  # per kind (outfield / keeper): the pool with ratings and a CA, by CA
    for kind, entries in pool.items():
        es = sorted(((int(e[0]["ca"]), e) for e in entries if e[3] is not None and e[0].get("ca")), key=lambda t: t[0])
        by_ca[kind] = ([c for c, _ in es], [e for _, e in es])
    # The squad's players: his best position (playable_score), its weights and his levels there; grouped by kind and position so each
    # group's candidates (competent or better there, with their raw score and factor) are built once, over the CA range its players need
    todo = []
    for s in (r for r in rows if r["uid"] in uids):
        if not s.get("ca") or not s["age"]:
            continue
        keeper = bool(s["keeper"])
        groups = {"GK": w["gk"]} if keeper else w["outfield"]
        sv = vec(s)
        levels = {a: sv[col[a]] - 64 for a in {a for g in groups.values() for a in g}}
        if any(v < 1 for v in levels.values()):
            continue
        raws = weighted(levels, groups)
        best, top, _ = playable_score(raws, s.get("positions"))
        todo.append((s, keeper, best, top, raws[best], sv))
    out = {}
    t0 = time.perf_counter()
    order = {}
    for gi, ((keeper, best), grp) in enumerate(itertools.groupby(sorted(todo, key=lambda t: (t[1], t[2])), key=lambda t: (t[1], t[2]))):
        if part and gi % part[1] != part[0]:
            continue
        grp = list(grp)
        wt = (w["gk"] if keeper else w["outfield"][best])
        cols = [col[a] for a in wt]
        weights = list(wt.values())
        total = sum(weights)
        get = itemgetter(*cols) if len(cols) > 1 else (lambda b, c=cols[0]: (b[c],))
        cas, entries = by_ca[keeper]
        lo = bisect.bisect_left(cas, min(int(t[0]["ca"]) for t in grp) - SIMILAR_CA_BELOW)
        hi = bisect.bisect_right(cas, max(int(t[0]["ca"]) for t in grp) + SIMILAR_CA_ABOVE)
        mapped = best in POS_FM  # a position with no FM mapping: no familiarity test, full factor (as pos_band)
        own, neigh = zone(tuple(POS_FM[best])) if mapped else ([0], [])
        zone_key = itemgetter(*own, *neigh, *own, *neigh)  # (at least two indexes, so it always returns a tuple) the ratings that matter here
        bands = {}  # those ratings -> his band here (-1: none): a few dozen distinct, against ~100k distinct ratings strings
        gc, graw, gfac, gband, gv, gsq, gent = [], [], [], [], [], [], []  # the group's candidates, by CA: CA, raw score, familiarity factor, band, levels, Σ weight × level² (when first needed), pool entry
        for ca_, e in zip(cas[lo:hi], entries[lo:hi]):
            key = zone_key(e[3])
            band = bands.get(key)
            if band is None:
                pb = pos_band(best, e[3]) if mapped else 5
                band = bands[key] = -1 if pb is None else pb
            if band < SIMILAR_MIN_BAND:
                continue
            v = get(vec(e[0]))
            if 45 in v:  # an attribute he hasn't got a value for ('-')
                continue
            gc.append(ca_)
            graw.append(sum(map(mul, weights, v)) / total - 64)
            gfac.append(FAMILIARITY[band])
            gband.append(band)
            gv.append(v)
            gsq.append(None)
            gent.append(e)
        for s, _, _, top, raw, sv in grp:
            ca = int(s["ca"])
            mine_v = get(sv)
            ws = [x * a for x, a in zip(weights, mine_v)]
            const = sum(map(mul, ws, mine_v))
            floor = top - SIMILAR_MAX_DROP
            i0, i1 = bisect.bisect_left(gc, ca - SIMILAR_CA_BELOW), bisect.bisect_right(gc, ca + SIMILAR_CA_ABOVE)
            # d (the weighted RMS gap) is at least |raw score gap| (Cauchy-Schwarz): look at the nearest scores first, stop once they can't beat the 10th
            near = sorted((abs(graw[i] - raw), i) for i in range(i0, i1) if graw[i] * gfac[i] >= floor)
            heap = []  # (-d2, i): the SIMILAR_LIST closest so far
            for gap, i in near:
                if len(heap) == SIMILAR_LIST and gap * gap >= -heap[0][0]:
                    break
                if gsq[i] is None:
                    gsq[i] = sum(map(mul, weights, map(mul, gv[i], gv[i])))
                d2 = (gsq[i] - 2 * sum(map(mul, ws, gv[i])) + const) / total  # Σ w (v - s)² expanded, so the inner sum is one multiply per attribute
                if len(heap) < SIMILAR_LIST:
                    heapq.heappush(heap, (-d2, i))
                elif d2 < -heap[0][0]:
                    heapq.heapreplace(heap, (-d2, i))
            rows_ = []
            for nd2, i in sorted(heap, reverse=True):
                r, value, wage, rating, pre, est = gent[i]
                p = persuadable(r, my_rep, home, parents)
                rows_.append({"name": r["name"], "uid": int(r["uid"]), "club": r["club"] or "Free agent", "div": r["div"], "age": int(r["age"]) if r["age"] else None,
                              "score": round(graw[i] * gfac[i], 2), "ca": gc[i], "pa": int(r["pa"]) if r.get("pa") else None, "value": value or None, "wage": wage or None, "est": est,
                              "pers": None if p is None else round(p * 100), "pre": pre, "cend": r.get("contract_end") or None, "cdays": days_left(r, game),
                              "warn": warnings(r), "match": round(max(0.0, 1 - math.sqrt(-nd2) / SIMILAR_SCALE) * 100), "fam": BAND_NAMES[gband[i]] if gband[i] < 4 else None})
            out[s["uid"]] = {"pos": best, "score": round(top, 2), "ca": ca, "pa": int(s["pa"]) if s.get("pa") else None, "rows": rows_}
            order[s["uid"]] = gi
    if part:
        return {"date": game, "drop": SIMILAR_MAX_DROP, "players": out, "order": order, "secs": time.perf_counter() - t0}
    print(f"similar: {len(out)} squad players, {time.perf_counter() - t0:.1f}s")
    return {"date": game, "drop": SIMILAR_MAX_DROP, "players": out}


def merge_similar(parts):
    """similar_players' result from its parts (similar_players(..., part=(i, k)) for every i), players in the order one run makes them."""
    if any(p is None for p in parts):
        return None
    ranked = sorted((p["order"][uid], n, uid, e) for p in parts for n, (uid, e) in enumerate(p["players"].items()))  # (group, place in its part): uids are unique
    print(f"similar: {len(ranked)} squad players, {max(p['secs'] for p in parts):.1f}s")
    return {"date": parts[0]["date"], "drop": parts[0]["drop"], "players": {uid: e for _, _, uid, e in ranked}}


def write_similar(out, data):
    """out/<save>/history/similar.js: SIMILAR({...}), loaded lazily by the squad page's history overlay. Removed without a world file."""
    path = out / "history" / "similar.js"
    if not data:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"SIMILAR({json.dumps(data, ensure_ascii=False, separators=(',', ':'))});", encoding="utf-8")


# --- staff ---

def load_staff(staff_dir, words):
    """Every staff observation row, grouped by name and then game date; FM's words become numbers."""
    staff = {}
    for path, row in read_rows(staff_dir):
        p = staff.setdefault(row["Name"], {"files": set(), "dates": {}})
        p["files"].add(path.name)
        snap = p["dates"].setdefault(path.stem[:10], {"attrs": {}})
        snap.update(club=row["Club"], age=int(row["Age"]) if row.get("Age") else None,
                    job=row.get("Job") or None, personality=row.get("Personality") or None,
                    tslot=int(row["Team Slot"]) if (row.get("Team Slot") or "").lstrip("-").isdigit() else None)  # the registered team's slot (0 = first team); older files have no column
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
    return {"name": name, **{k: v for k, v in latest.items() if k not in ("date", "attrs")}, **known, "history": history,
            "tslot": p["dates"][max(p["dates"])]["tslot"]}


STAFF_JOBS = {  # staff role -> the FM jobs (lower case) that hold it: a "Coach" scores on all six coach roles, a "Head Physio" on Physio
    "Mgr": {"manager"}, "AsstMgr": {"assistant manager"}, "HoYD": {"head of youth development"},
    "AttTct": {"coach"}, "AttTec": {"coach"}, "DefTct": {"coach"}, "DefTec": {"coach"}, "PosTct": {"coach"}, "PosTec": {"coach"},
    "GKC": {"goalkeeping coach"}, "FitC": {"fitness coach"}, "SetC": {"set piece coach"}, "DoF": {"director of football"},
    "Scout": {"scout", "chief scout"}, "PA": {"performance analyst", "head performance analyst"},
    "Physio": {"physio", "head physio"}, "SpSci": {"sports scientist", "head of sports science"}}
STAFF_MERGED = {"AttC": ("Att", ("AttTct", "AttTec")), "DefC": ("Def", ("DefTct", "DefTec")), "PosC": ("Pos", ("PosTct", "PosTec"))}  # the staff table's merged coach columns: key -> (label, the two roles it is the max of)
STAFF_USER = "Mgr"  # the role the user plays: no signings, no search minimums for it


def job_roles(job, roles):
    """The staff roles (of `roles`) a job holds: Coach -> the six coach roles."""
    j = (job or "").lower()
    return [r for r in roles if j in STAFF_JOBS.get(r, ())]


def staff_cols(roles, names=None):
    """The staff table's columns: who he is, his best role and how he does in his current job, wage, contract, CA / PA, then the role scores.
    Club, Personality and the six coach roles (merged into Att / Def / Pos, the better of each pair) and Mgr are behind `v` (more: the 17 original columns)."""
    names = names or {}
    cols = [{"key": "name", "label": "Name"}, {"key": "club", "label": "Club", "more": True}, {"key": "age", "label": "Age", "num": True},
            {"key": "job", "label": "Job"}, {"key": "personality", "label": "Personality", "more": True},
            {"key": "best", "label": "Best role", "title": "the role where he scores highest"},
            {"key": "score", "label": "Best score", "num": True, "fmt": "score", "title": "his score in that role, FM's 1–20 scale"},
            {"key": "jobScore", "label": "In job", "num": True, "fmt": "score", "title": "his score in the role his current job is (a Coach: the best of the coach roles)"},
            {"key": "gap", "label": "Δ", "num": True, "fmt": "gap", "title": "best score minus the score in his current job: how much better another role would suit him (red = far better elsewhere)"},
            {"key": "wage", "label": "Wage", "num": True, "fmt": "money", "title": "wage per week (the save's staff wage; not checked against FM)"},
            {"key": "contract", "label": "Contract", "num": True, "fmt": "cdate", "title": "contract end; sorts by time left"},
            {"key": "ca", "label": "CA", "num": True, "title": "current ability, FM's 1–200 (the true number)"},
            {"key": "pot", "label": "Pot", "num": True, "title": "potential ability, FM's 1–200 (not PA, the Performance Analyst role)"}]
    merged = {pair[0]: key for key, (_, pair) in STAFF_MERGED.items()}  # the first role of each pair -> the merged column that goes before it
    hidden = {r for _, pair in STAFF_MERGED.values() for r in pair} | {STAFF_USER}
    for r in roles:
        if r in merged and all(x in roles for x in STAFF_MERGED[merged[r]][1]):
            key = merged[r]
            cols.append({"key": key, "label": STAFF_MERGED[key][0], "num": True, "fmt": "f1", "less": True,
                         "title": "the better of " + " and ".join(names.get(x, x) for x in STAFF_MERGED[key][1])})
        cols.append({"key": r, "label": r, "num": True, "fmt": "f1", "title": names.get(r, ""), **({"more": True} if r in hidden else {})})
    seen = {}  # the page's filters find a column by key or label, case-insensitively, first match: no two columns may share a name
    for c in cols:
        for k in {c["key"].lower(), c["label"].lower()}:
            assert k not in seen or seen[k] is c, f"staff columns {seen[k]['key']!r} and {c['key']!r} share the name {k!r}"
            seen[k] = c
    return cols


def staff_world_index(save_dir):
    """({(name, club): row} for the employed staff in the latest world/*_staff.csv.gz, game date); ({}, None) without the file."""
    files = sorted(save_dir.glob("world/*_staff.csv.gz"))
    if not files:
        return {}, None
    import gzip
    with gzip.open(files[-1], "rt", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return {(r["name"], r["club"]): r for r in reader if r["club"]}, files[-1].name[:10]


def staff_extras(save_dir, rows, roles, managed):
    """Sets on each staff row: the merged coach columns (AttC / DefC / PosC), jobScore (his score in his current job's role) and gap (best minus
    that), and from the latest staff world file (name and club): wage, cend / cdays / contract (months), ca, pa."""
    index, game = staff_world_index(save_dir)
    for r in rows:
        for key, (_, pair) in STAFF_MERGED.items():
            got = [r[x] for x in pair if r.get(x) is not None]
            r[key] = max(got) if got else None
        held = [r[x] for x in job_roles(r.get("job"), roles) if r.get(x) is not None]
        r["jobScore"] = max(held) if held else None
        r["gap"] = r["score"] - r["jobScore"] if r.get("score") is not None and r["jobScore"] is not None else None
        x = index.get((r["name"], r["club"]))
        r["wage"] = int(x["wage"]) if x and x["wage"] else None
        r["cend"] = x["contract_end"] or None if x else None
        r["cdays"] = days_left(x, game) if x else None
        r["contract"] = None if r["cdays"] is None else round(r["cdays"] / 30.4375, 1)
        r["ca"], r["pot"] = (int(x["ca"]) if x and x["ca"] else None), (int(x["pa"]) if x and x["pa"] else None)


def staff_filters(club_staff, roles, words, names):
    """Per role: the club's best staff at it (top 3) and suggested minimums for FM's staff search, as FM's words."""
    def word(v):  # the word whose value is nearest
        return min(words, key=lambda w: abs(words[w] - v))
    out = []
    for role, rw in roles.items():
        if role == STAFF_USER:
            continue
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
    return [{"kind": "staffMins", "roles": out}] if out else []  # one tile: a role dropdown, one table at a time


def club_reputations(path):
    """{club: (reputation, division code)} from a world/<date>.csv.gz (just those columns): the division is the most common `div` among the
    club's players there (a club's first team's league; "" when the file has none)."""
    import gzip
    out, divs = {}, {}
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, [])
        ic, ir = header.index("club"), header.index("club_rep")
        idv = header.index("div") if "div" in header else None
        for row in reader:
            if len(row) > max(ic, ir) and row[ic] and row[ir]:
                out.setdefault(row[ic], int(row[ir]))
                if idv is not None and len(row) > idv and row[idv]:
                    d = divs.setdefault(row[ic], {})
                    d[row[idv]] = d.get(row[idv], 0) + 1
    return {c: (r, max(divs[c], key=divs[c].get) if c in divs else "") for c, r in out.items()}


STAFF_BOARD = {"chairperson", "director", "managing director", "president", "owner"}  # the board: not hirable staff


def staff_bar(role, club_staff):
    """What a signing for `role` has to beat, i.e. whom he would replace: the WEAKEST score at the role among the club's staff who hold that job now
    (by their FM job; for the shared job Coach, the weakest Coach on this role), else (nobody holds it: a vacancy) the best scorer at the role of
    everyone the club has, the stand-in. ((score, name, job), held) or (None, False)."""
    mine = [r for r in club_staff if r.get(role) is not None]
    held = [r for r in mine if (r.get("job") or "").lower() in STAFF_JOBS.get(role, ())]
    pick = min(held, key=lambda r: r[role]) if held else max(mine, key=lambda r: r[role], default=None)
    return ((pick[role], pick["name"], pick.get("job")) if pick else None), bool(held)


def staff_holders(role, club_staff):
    """(how many hold the job of `role`, the best holder, the weakest holder), the holders as (score, name, job); (0, None, None) for a vacancy."""
    held = [r for r in club_staff if r.get(role) is not None and (r.get("job") or "").lower() in STAFF_JOBS.get(role, ())]
    t = lambda r: (r[role], r["name"], r.get("job")) if r else None
    return len(held), t(max(held, key=lambda r: r[role], default=None)), t(min(held, key=lambda r: r[role], default=None))


def staff_pool(save_dir, cfg, w, managed):
    """What staff_signings and staff_vacancies both search: the latest staff world file's rows that a signing could be (employed or free agents, not
    the club's own, not the board, within `wage_budget`, at a club whose reputation is at most PERSUADE_CAP x the managed club's) as
    (header, [(row, wage)], game date, {club: (reputation, division)}, the managed club's (reputation, division)); None without the file."""
    files = sorted(save_dir.glob("world/*_staff.csv.gz"))
    if not files:
        return None
    import gzip
    with gzip.open(files[-1], "rt", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)  # plain rows: a dict is built only for the few that make a list
        header = next(reader, [])
        rows = [row for row in reader if row]
    ix = {k: i for i, k in enumerate(header)}
    i_status, i_club, i_job, i_wage = ix["status"], ix["club"], ix["job"], ix["wage"]
    wages = budget_caps(club_budgets(save_dir, cfg, managed))[1]
    reps = club_reputations(world_files(save_dir)[-1]) if world_files(save_dir) else {}
    me = reps.get(managed)  # (reputation, division)
    my_rep = me[0] if me else None
    cap = PERSUADE_CAP * my_rep if my_rep else None  # no one at a club above this would come (as for players); free agents have no club reputation here
    keep = []
    for row in rows:
        if row[i_status] not in ("employed", "free_agent") or row[i_club] == managed or row[i_job].lower() in STAFF_BOARD:
            continue
        if cap is not None and row[i_club] and reps.get(row[i_club], (0, ""))[0] > cap:
            continue
        wage = int(row[i_wage]) if row[i_wage] else 0
        if wages is not None and wage > wages:
            continue
        keep.append((row, wage))
    return header, keep, files[-1].name[:10], reps, me


def div_parts(code):
    """("DEN", 2) from a division code like DEN2; (nation, None) for a nation code alone (no tier known); ("", None) for none."""
    m = re.fullmatch(r"([A-Z]+?)(\d+)?", code or "")
    return (m.group(1), int(m.group(2)) if m.group(2) else None) if m else ("", None)


def staff_interest(row, i_club, reps, me):
    """Whether a staff member would likely take a job at the managed club: "free" (no club), "likely" (at a club in the managed club's own nation
    that is below it: a lower division there, or the same division with a lower club reputation; clubs with no division tier are never likely),
    else None. An estimate: fmsave has no staff willingness, applicant or interest data. `reps` = {club: (reputation, division)}, `me` = the
    managed club's (reputation, division)."""
    club = row[i_club]
    if not club:
        return "free"
    if not me or club not in reps:
        return None
    (nat, tier), (cnat, ctier) = div_parts(me[1]), div_parts(reps[club][1])
    if not nat or nat != cnat or tier is None or ctier is None:
        return None
    return "likely" if ctier > tier or (ctier == tier and reps[club][0] < me[0]) else None


def staff_cand_row(header, row, wage, score, game, interest, role=None, gain=None):
    """One candidate row for a staff tile."""
    r = dict(zip(header, row))
    out = {"name": r["name"], "age": int(r["age"]) if r["age"] else None, "job": r["job"] or None, "club": r["club"] or "Free agent", "free": not r["club"],
           "wage": wage or None, "cdays": days_left(r, game), "cend": r["contract_end"] or None, "score": score, "ca": int(r["ca"]) if r["ca"] else None,
           "pa": int(r["pa"]) if r["pa"] else None, "interest": interest}
    if role:
        out["role"], out["gain"] = role, gain
    return out


def staff_filtered(found, interest, make):
    """The lists a staff tile's filters switch between, from `found` (best first): `rows` the top STAFF_SIGNINGS overall, `free` the top ones with no
    club, `likely` the top "likely" ones (`staff_interest`), `willing` the top of free agents or likely ones (both filters on), so a filter shows
    real candidates, not the subset of the top 5; `nFree` / `nLikely` / `nWilling` count them all. `interest(t)` is a candidate's interest,
    `make(t)` his row."""
    top, free, likely, willing, nf, nl = [], [], [], [], 0, 0
    for t in found:
        it = interest(t)
        nf += it == "free"
        nl += it == "likely"
        if len(top) < STAFF_SIGNINGS:
            top.append(t)
        if it == "free" and len(free) < STAFF_SIGNINGS:
            free.append(t)
        if it == "likely" and len(likely) < STAFF_SIGNINGS:
            likely.append(t)
        if it and len(willing) < STAFF_SIGNINGS:
            willing.append(t)
    return {"rows": [make(t) for t in top], "free": [make(t) for t in free], "likely": [make(t) for t in likely], "willing": [make(t) for t in willing],
            "nFree": nf, "nLikely": nl, "nWilling": nf + nl}


def staff_team_views(club_staff, roles):
    """{slot: (that team's staff, the roles it staffs)} for the staff page's team pills (slots with staff; {} unless 2+ teams, as `squad_teams`):
    the first team (slot 0, with the club-wide scouts, medical and analysts) judges every role, any other team only the roles of STAFF_TEAM_JOBS
    (assistant manager, coach, fitness coach, goalkeeping coach, physio). The manager's role is never in it (the user is the manager)."""
    held = {}
    for r in club_staff:
        if (r.get("tslot") if r.get("tslot") is not None else -1) >= 0:
            held.setdefault(r["tslot"], []).append(r)
    if len(held) < 2:
        return {}
    return {slot: (rs, [x for x in roles if x != STAFF_USER and (slot == 0 or STAFF_JOBS.get(x, set()) & STAFF_TEAM_JOBS)])
            for slot, rs in sorted(held.items())}


def staff_signings(save_dir, cfg, w, club_staff, managed):
    """Per staff role (not the manager's): the best staff in the game's latest staff world file (`staff_pool`) who'd beat the WEAKEST holder of that
    job at the club (`staff_bar`: the one he'd replace; in a team view the weakest in that team); a job nobody holds is a vacancy (the bar is the
    stand-in, or none). Top STAFF_SIGNINGS, each with its `gain` over the bar and tagged `interest` (free agent / likely: `staff_interest`). [] without the file."""
    roles, words = {k: v for k, v in w.get("staff", {}).items() if k != STAFF_USER}, w.get("staff_words", {})
    pool = staff_pool(save_dir, cfg, w, managed) if roles else None
    if not pool:
        return []
    header, keep, game, reps, me = pool
    i_club = header.index("club")
    cols = [(k, i) for i, k in enumerate(header) if k not in ("job", "club", "name", "nat", "status")]
    bar = {role: staff_bar(role, club_staff) for role in roles}
    tv = staff_team_views(club_staff, roles)  # {slot: (that team's staff, the roles it staffs)}; {} without team slots
    tbar = {(slot, role): staff_bar(role, rs) for slot, (rs, rl) in tv.items() for role in rl}
    barval = lambda b: b[0][0] if b[0] else float("-inf")  # nobody to beat: any candidate does
    low = {role: min([barval(bar[role])] + [barval(b) for (s, r), b in tbar.items() if r == role]) for role in roles}
    top = {role: [] for role in roles}
    for row, wage in keep:
        attrs = {k: words[row[i]] for k, i in cols if row[i] in words}
        for role, score in weighted(attrs, roles).items():
            if score > low[role]:
                top[role].append((score, row, wage))
    job_names = w.get("staff_names", {})
    peer = staff_peer_short(save_dir, managed, reps, me)  # first-team jobs the club has fewer staff in than its peers' median: each role's `short` tag
    limits = staff_limits(cfg, club_staff, list(roles))  # jobs with a known limit: open places instead of the peer check
    covered = {j for l in limits for j in l["jobs"]}
    shortj = {j.lower(): f"{n} vs median {m:g}" for j, n, m in (peer["jobs"] if peer else []) if j.lower() not in covered}

    def entry(found, b, staff, role):
        """One role's tile fields against the bar `b` (staff_bar's result: the weakest holder, or the stand-in of a vacancy) among `staff`: the
        candidates in `found` (best first) who beat it, each row with its gain over it."""
        best, held = b
        found = [t for t in found if best is None or t[0] > best[0]]
        nh, top_h, _ = staff_holders(role, staff)
        who = lambda x: f"{x[1]} ({x[0]:.1f})"
        sub = ("vacancy: no one at the club has the attributes, any candidate fills it" if best is None else
               f"replaces your weakest {best[2] or 'staff'} {who(best)}" + (f" · {nh} hold this job, best {who(top_h)}" if nh > 1 else " · the only one in this job") if held else
               f"vacancy: no one holds this job, fills it (stand-in {who(best)}, your best at the role)")
        return {"held": held, "vacancy": not held, "holder": {"name": best[1], "job": best[2], "score": best[0]} if best else None, "nHold": nh,
                "sub": sub + f" · {len(found)} in the game", "n": len(found), "best": best[0] if best else None,
                **staff_filtered(found, lambda t: staff_interest(t[1], i_club, reps, me),
                                 lambda t: {**staff_cand_row(header, t[1], t[2], t[0], game, staff_interest(t[1], i_club, reps, me)),
                                            "gain": t[0] - best[0] if best else None})}
    out = []
    for role, found in top.items():
        found.sort(key=lambda t: -t[0])
        o = {"staffCands": True, "pos": role, "title": job_names.get(role), **entry(found, bar[role], club_staff, role),
             "short": next((shortj[j] for j in sorted(STAFF_JOBS.get(role, ())) if j in shortj), None), "open": staff_open_label(limits, role)}
        teams = {str(slot): entry(found, tbar[(slot, role)], rs, role) for slot, (rs, rl) in tv.items() if role in rl}  # per team: the bar is the holder in that team
        if teams:
            o["teams"] = teams
        if o["rows"] or any(t["rows"] for t in teams.values()):
            out.append(o)
    return out


STAFF_TEAM_JOBS = {"assistant manager", "coach", "fitness coach", "goalkeeping coach", "physio"}  # what every non-first team staffs (a second team and a youth team both have these; the manager is the user's to appoint): a team without one has a vacancy


def staff_limits(cfg, club_staff, roles=None):
    """save.toml's `staff_limits` (the board's limits on the first team's staff, from FM's staff screen; fmsave has none) against the first team's staff
    (`tslot` 0 or none: the club-wide staff included, other teams' staff not) as [{label, jobs (FM jobs, lower case), max, employed, open, extra,
    roles}]. A key with a number is one FM job (`scout = 7`); a key with a table is a pooled group sharing one limit: `coaches = { label, jobs = [...],
    max = 10, extra = 1 }` (`extra` = people FM counts that the staff file doesn't show). `roles` (when given) = the scored roles whose jobs it holds."""
    out = []
    first = [r for r in club_staff if not r.get("tslot")]
    for key, v in ((cfg or {}).get("staff_limits") or {}).items():
        if isinstance(v, dict):
            jobs, mx, extra, label = [str(j).lower() for j in v.get("jobs", [])], v.get("max"), v.get("extra", 0), v.get("label") or str(key).capitalize()
        else:
            jobs, mx, extra, label = [str(key).lower()], v, 0, str(key).title()
        if not jobs or not isinstance(mx, int) or isinstance(mx, bool) or not isinstance(extra, int):
            raise SystemExit(f"save.toml staff_limits {key!r}: a job = a number, or a table with `jobs` (a list) and `max` (a number)")
        employed = sum((r.get("job") or "").lower() in jobs for r in first) + extra
        out.append({"label": label, "jobs": sorted(jobs), "max": mx, "employed": employed, "open": max(0, mx - employed), "extra": extra,
                    "roles": [r for r in (roles or []) if STAFF_JOBS.get(r, set()) & set(jobs)]})
    return out


def staff_open_label(limits, role):
    """'2 open places' for a role whose jobs have open places under `staff_limits` (summed over the limits that hold it), else None."""
    n = sum(l["open"] for l in limits if role in l["roles"])
    return None if not n else f"{n} open place{'s' if n != 1 else ''}"


def staff_vacancy_jobs(club_staff, roles, cfg=None):
    """The club's empty staff jobs, [(team label or None, job label, [roles], that team's staff, team slot)]: first team (club-wide): a role (not the manager's)
    whose FM jobs (STAFF_JOBS) nobody at the club holds. Each other team (slot > 0 with staff, or named in save.toml's `team_names`): a core job
    (STAFF_TEAM_JOBS) that nobody registered to that team (`tslot`) holds. fmsave reads no limit on staff per job, so a vacancy is a job nobody
    holds; roles that share their jobs (the six coach roles: "Coach") are one vacancy. A first-team job with a limit in save.toml's `staff_limits`
    is left to `staff_vacancies` (open places = limit - employed), so it is not a vacancy here."""
    covered = {j for l in staff_limits(cfg, club_staff) for j in l["jobs"]}
    def groups(held, only=None):
        out = {}
        for role in roles:
            jobs = STAFF_JOBS.get(role, set())
            if role != STAFF_USER and not (jobs & held) and (only is None or jobs & only) and (only is not None or not jobs <= covered):
                out.setdefault(frozenset(jobs), []).append(role)
        return [(" / ".join(sorted(j.title() for j in jobs)), rs) for jobs, rs in out.items()]
    jobs_of = lambda rows: {(r.get("job") or "").lower() for r in rows}
    out = [(None, job, rs, club_staff, 0) for job, rs in groups(jobs_of(club_staff))]
    names = {}
    for k, v in ((cfg or {}).get("team_names") or {}).items():
        if str(k).isdigit():
            names[int(k)] = v
    for slot in sorted({r["tslot"] for r in club_staff if (r.get("tslot") or 0) > 0} | {k for k in names if k > 0}):
        team = [r for r in club_staff if r.get("tslot") == slot]
        out += [(names.get(slot, f"Team {slot + 1}"), job, rs, team, slot) for job, rs in groups(jobs_of(team), STAFF_TEAM_JOBS)]
    return out


STAFF_PEERS = 12  # peers a club is compared with when its division code can't name them (the world file's division codes are unreliable: a Superliga club's players can all read DEN5)
STAFF_PEER_SKIP = STAFF_BOARD | {"manager"}  # not counted in the peer check: the board is not staff to hire, the manager is the user


def staff_peer_short(save_dir, managed, reps, me):
    """The managed club's staff count per FM job against its peers', from the latest world/*_staff.csv.gz (employed staff by club, all of a club's
    teams together: the file has no team slot for other clubs). Peers = the other clubs of its division code when that is 4-40 clubs, else the
    STAFF_PEERS clubs of its nation closest to it in reputation (`reps` = {club: (reputation, division)}, `me` = the managed club's). Per job
    (every FM job in the file bar STAFF_PEER_SKIP, scored by this tool or not), the median over the peers counting a club without that job as 0.
    Returns {"peers": label, "n": peers, "jobs": [(FM job, club's count, median)] where the club has fewer than the median} or None."""
    files = sorted(save_dir.glob("world/*_staff.csv.gz"))
    if not files or not me:
        return None
    import gzip
    from statistics import median
    cnt = {}
    with gzip.open(files[-1], "rt", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, [])
        i_club, i_job, i_status = header.index("club"), header.index("job"), header.index("status")
        for row in reader:
            if row and row[i_status] == "employed" and row[i_club] and row[i_job] and row[i_job].lower() not in STAFF_PEER_SKIP:
                c = cnt.setdefault(row[i_club], {})
                c[row[i_job]] = c.get(row[i_job], 0) + 1
    others = [c for c in cnt if c != managed and c in reps]
    same = [c for c in others if me[1] and reps[c][1] == me[1]]
    if 4 <= len(same) <= 40:
        peers, label = same, f"{me[1]} clubs"
    else:
        nat = div_parts(me[1])[0]
        near = sorted((c for c in others if nat and div_parts(reps[c][1])[0] == nat), key=lambda c: abs(reps[c][0] - me[0]))[:STAFF_PEERS]
        if len(near) < 4:
            return None
        peers, label = near, f"the {len(near)} {nat} clubs closest in reputation"
    mine = cnt.get(managed, {})
    short = []
    for job in sorted({j for c in [*peers, managed] for j in cnt.get(c, {})}):
        med = median(cnt.get(c, {}).get(job, 0) for c in peers)
        if mine.get(job, 0) < med:
            short.append((job, mine.get(job, 0), med))
    return {"peers": label, "n": len(peers), "jobs": short, "mine": {j: mine.get(j, 0) for j in mine}}


def staff_vacancy_map(tile):
    """{(team slot, FM job lower case): "vacant" | "open" | "short"} from the Vacancies tile (`staff_vacancies()[0]`); slot 0 = the first team / club-wide.
    "vacant" = nobody holds the job (first team: nobody at the club; other team: nobody registered to it), "open" = under its `staff_limits` limit,
    "short" = fewer than the median of its peers."""
    return {(v["slot"], j): v["kind"] for v in tile.get("rows", []) for j in v["jobs"]}


def staff_vacancies(save_dir, cfg, w, club_staff, managed):
    """The staff page's Vacancies tile (a list of one tile; fmsave holds no staff limits and no advertised vacancies for the club, see AGENTS.md).
    Rows, hard vacancies first (kind "vacant": `staff_vacancy_jobs`), then jobs the club is short in against its peers (kind "short":
    `staff_peer_short`, club-wide, first team), each with the top STAFF_SIGNINGS in the game by the job's role score (for a shared job each person's
    best of its roles; same pool as `staff_signings`, tagged free agent / likely), the stand-in (`staff_bar`: the weakest holder a short job's new
    hire sits beside, else the club's best at the role) and each candidate's gain over him. A job this tool has no role for (Chief Doctor, Loan
    Manager...) has `roles` [] and no candidates. Each row carries `slot`, `kind`, `why` and `jobs` (FM jobs, lower case); the tile's `vacant` is
    the same as a list of {slot, job, kind} (`staff_vacancy_map`). With none: rows [] and a one-line note. [] without the staff world file."""
    roles, words = {k: v for k, v in w.get("staff", {}).items() if k != STAFF_USER}, w.get("staff_words", {})
    vac = staff_vacancy_jobs(club_staff, roles, cfg)
    all_limits = staff_limits(cfg, club_staff, list(roles))
    limits = [l for l in all_limits if l["open"]]
    covered = {j for l in all_limits for j in l["jobs"]}
    note = ("open: places left under the board's limits (save.toml `staff_limits`, from FM's staff screen; first team and club-wide staff); " if all_limits else "") + "vacant: jobs nobody at the club holds (first team) or nobody in a non-first team holds (assistant manager, coach, fitness coach, goalkeeping coach, physio); short: jobs where the club has fewer staff than its peers' median" + (" (only for jobs without a limit)" if covered else " (the save has no staff limits)")
    pool = staff_pool(save_dir, cfg, w, managed)
    if not pool:
        return []
    header, keep, game, reps, me = pool
    peer = staff_peer_short(save_dir, managed, reps, me)
    held_jobs = {j.lower() for _, job, _, _, slot in vac if slot == 0 for j in job.split(" / ")} | covered
    jobs_roles = lambda job: [r for r in roles if job.lower() in STAFF_JOBS.get(r, ())]
    first = [r for r in club_staff if not r.get("tslot")]
    todo = [(None, l["label"], l["roles"], first, 0, "open", f"{l['open']} open ({l['employed']}/{l['max']})" + (f"; FM counts {l['extra']} more than the staff file shows" if l["extra"] else ""), l)
            for l in limits]
    todo += [(team, job, rs, ts, slot, "vacant", None, None) for team, job, rs, ts, slot in vac]
    todo += [(None, job, jobs_roles(job), club_staff, 0, "short", f"fewer than most {peer['peers']} (you {n} vs median {m:g})", None)
             for job, n, m in (peer["jobs"] if peer else []) if job.lower() not in held_jobs]
    if not todo:
        return [{"kind": "vacancies", "pos": "Vacancies", "rows": [], "vacant": [], "peers": peer and peer["peers"],
                 "sub": "no vacancies: every staff job has someone at the club" + (f" and none is short against {peer['peers']}" if peer else "")}]
    i_club = header.index("club")
    cols = [(k, i) for i, k in enumerate(header) if k not in ("job", "club", "name", "nat", "status")]
    names = w.get("staff_names", {})
    out = []
    for team, job, rs, team_staff, slot, kind, why, lim in todo:
        bars = {role: staff_bar(role, team_staff)[0] for role in rs}
        if lim:  # an open place: gain is over the weakest holder of the limit's jobs (the pooled group, or the one job), who he'd sit beside
            for role in rs:
                held = [r for r in team_staff if r.get(role) is not None and (r.get("job") or "").lower() in lim["jobs"]]
                if held:
                    low = min(held, key=lambda r: r[role])
                    bars[role] = (low[role], low["name"], low.get("job"))
        found = []
        for row, wage in (keep if rs else []):
            scores = weighted({k: words[row[i]] for k, i in cols if row[i] in words}, {r: roles[r] for r in rs})
            role = max(scores, key=scores.get)
            found.append((scores[role], role, row, wage))
        found.sort(key=lambda t: -t[0])

        def cand(t):
            score, role, row, wage = t
            return staff_cand_row(header, row, wage, score, game, staff_interest(row, i_club, reps, me), role, score - bars[role][0] if bars[role] else None)
        lists = staff_filtered(found, lambda t: staff_interest(t[2], i_club, reps, me), cand)
        rows = lists["rows"]
        best_likely = lists["likely"][0] if lists["likely"] else None
        standin = max((b for b in bars.values() if b), default=None, key=lambda b: b[0])
        out.append({"job": job, "team": team, "slot": slot, "kind": kind, "why": why, "jobs": lim["jobs"] if lim else sorted(j.lower() for j in job.split(" / ")),
                    **({"open": lim["open"], "employed": lim["employed"], "max": lim["max"]} if lim else {}),
                    "roles": [{"role": r, "title": names.get(r)} for r in rs], "n": len(found),
                    "standin": {"name": standin[1], "job": standin[2], "score": standin[0]} if standin else None,
                    "rows": rows, "free": lists["free"], "likely": lists["likely"], "willing": lists["willing"], "nFree": lists["nFree"],
                    "nLikely": lists["nLikely"], "nWilling": lists["nWilling"],
                    "bestLikely": best_likely if best_likely and best_likely["name"] not in {r["name"] for r in rows} else None})
    tile = {"kind": "vacancies", "pos": "Vacancies", "rows": out, "sub": note, "peers": peer and peer["peers"]}
    labels = {(v["slot"], j): f"{v['open']} open place{'s' if v['open'] != 1 else ''}" for v in out if v["kind"] == "open" for j in v["jobs"]}
    tile["vacant"] = [{"slot": s, "job": j, "kind": k, **({"label": labels[s, j]} if (s, j) in labels else {})} for (s, j), k in staff_vacancy_map(tile).items()]
    return [tile]


def staff_coverage(club_staff, signings, roles, names, limits=None):
    """The staff page's "Staffing" tile: one row per role (not the manager's): who holds that job now and his score, the club's best scorer at the
    role (flagged when it's someone else, e.g. an analyst who'd make the best fitness coach), and the best realistic signing with his gain."""
    shorts = {t["pos"]: t.get("short") for t in signings}  # first-team roles short against peers (staff_signings)

    def rows_for(staff, role_list, sign):
        out = []
        for role in role_list:
            if role == STAFF_USER:
                continue
            best, held = staff_bar(role, staff)  # held: best = the weakest holder (whom a signing replaces); else the vacancy's stand-in
            mine = max((r for r in staff if r.get(role) is not None), key=lambda r: r[role], default=None)
            n, top_h, weak = staff_holders(role, staff)
            top = sign.get(role)
            bar = best[0] if best else None
            pr = lambda x: {"name": x[1], "job": x[2], "score": x[0]} if x else None
            out.append({"role": role, "title": names.get(role), "n": n, "vacancy": not held, "short": shorts.get(role) if staff is club_staff else None,
                        "holder": pr(top_h), "weakest": pr(weak), "open": staff_open_label(limits, role) if staff is club_staff and limits else None,
                        "mine": {"name": mine["name"], "job": mine.get("job"), "score": mine[role]} if mine else None,
                        "elsewhere": bool(mine and held and (mine.get("job") or "").lower() not in STAFF_JOBS.get(role, ()) and mine[role] > weak[0]),
                        "sign": {"name": top["name"], "club": top["club"], "free": top["free"], "score": top["score"],
                                 "gain": top["score"] - bar if bar is not None else None} if top else None})
        return out
    out = rows_for(club_staff, roles, {t["pos"]: t["rows"][0] for t in signings if t["rows"]})
    # per team (the staff page's pills): the holder, your best and the best signing judged inside that team, and only the roles it staffs
    teams = {str(slot): rows_for(rs, rl, {t["pos"]: t["teams"][str(slot)]["rows"][0] for t in signings if str(slot) in t.get("teams", {}) and t["teams"][str(slot)]["rows"]})
             for slot, (rs, rl) in staff_team_views(club_staff, roles).items()}
    return [{"kind": "staffing", "pos": "Staffing", "rows": out, **({"teams": teams} if teams else {}),
             "sub": "per role: how many hold that job at the club now (by FM job) and the best and weakest of them, your best scorer at it, and the best signing you could get; gain is over the weakest holder, whom he'd replace (a job nobody holds is a vacancy: the gain is over your best at the role)"}] if out else []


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
TACTICS_RECENT = 8                        # the recent-matches table: rows
TACTICS_PERF_MIN = 450                    # the over/under-performers tile: minutes (the same as TACTICS_RELIABLE, which the expected-rating fit uses)
TACTICS_RELIABLE = 450                    # ratings and per-90s from fewer minutes are dimmed on the page
TACTICS_WORLD_LAG = 60                    # a season's expected rating uses a world file from within it or this many days after its end
# Possession-adjusted per 90 (per 50% possession): actions without the ball × 50 / the opponents' possession %,
# volume actions on the ball × 50 / the team's own. Headers won are left alone: aerials come in both phases.
TACTICS_POSS_ADJ = {"tkl": "opp", "int": "opp", "clr": "opp", "won": "opp",
                    "prog": "own", "kp": "own", "cross": "own", "drb": "own", "shots": "own", "xg": "own", "xa": "own"}
# Team metrics, per match: (key, label, tooltip, better, decimals); better is "hi" / "lo" (None: a style, not good or bad)
TEAM_METRICS = [
    ("xgf", "xG for", "Expected goals for per match: the quality of the chances created (0.1 = scores 1 time in 10).", "hi", 2),
    ("xga", "xG against", "Expected goals against: the quality of the chances the team allowed, per match. Lower is better.", "lo", 2),
    ("xgd", "xG diff", "xG for minus xG against, per match: the best single guide to how good a team really is.", "hi", 2),
    ("gf", "Goals for", "Goals scored per match.", "hi", 2),
    ("ga", "Goals against", "Goals conceded per match. Lower is better.", "lo", 2),
    ("gxg", "Goals - xG", "Goals minus xG for, per match. Above 0 = finishing better than the chances deserved (often luck).", "hi", 2),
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
    "xgp": ("xG prevented", "Expected goals prevented per 90: goals saved above what the shots faced should score. Above 0 = good", "hi", 2),
    "ga": ("Goals allowed", "Goals conceded per 90 while in goal. Lower is better", "lo", 2), "sv": ("Save %", "Shots on target saved, %", "hi", 1),
}
PLAYER_GROUPS = {"GK": ["xgp", "sv", "ga"], "CB": ["clr", "int", "hdr", "prog", "tkl"], "FB": ["cross", "kp", "prog", "drb"],
                 "DM": ["int", "tkl", "prog", "pass"], "CM": ["prog", "kp", "tkl", "won"], "W": ["shots", "xg", "drb", "kp", "xa"],
                 "AM": ["kp", "xa", "xg", "prog", "drb"], "ST": ["gls", "xg", "xa", "kp", "hdr"]}
GROUP_NAMES = {"GK": "Goalkeepers", "CB": "Centre-backs", "FB": "Full-backs and wing-backs", "DM": "Defensive midfielders", "CM": "Central midfielders",
               "W": "Wingers and inside forwards", "AM": "Attacking midfielders", "ST": "Strikers"}
SLOT_GROUP = {"GK": "GK", "CB": "CB", "FB": "FB", "WB": "FB", "DM": "DM", "CM": "CM", "W": "W", "AM": "AM", "ST": "ST"}  # the XI's score position -> group
FM_GROUP = {"gk": "GK", "dc": "CB", "sw": "CB", "dl": "FB", "dr": "FB", "wbl": "FB", "wbr": "FB", "dm": "DM", "mc": "CM", "ml": "W", "mr": "W",
            "aml": "W", "amr": "W", "amc": "AM", "stc": "ST"}  # a player's group = where FM rates them highest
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


def player_stat(a, key, poss=None):
    """One PLAYER_STATS value from a summed season row (per 90, or a % for `pass` and `sv`); None if not recorded.
    With `poss` (their team's possession %), a TACTICS_POSS_ADJ stat is per 50% possession."""
    v = _player_stat(a, key)
    side = TACTICS_POSS_ADJ.get(key)
    if v is None or not poss or not side or not 0 < poss < 100:
        return v
    return v * 50 / (100 - poss if side == "opp" else poss)


def _player_stat(a, key):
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
    player_season_stats rows at `league_clubs`. A player who moved within the league has the stints added together
    (`clubs`: their minutes at each club, for their team's possession)."""
    out = {}
    for r in rows:
        if r.get("kind") != "league":
            continue
        if comp is not None and r.get("competition_reference") != comp:
            continue
        if comp is None and r.get("club_uid") not in league_clubs:
            continue
        a = out.setdefault(r["player_uid"], {"name": r["player_name"], "w": 0, "rw": 0.0, "clubs": Counter(), **{c: None for c in SUM_COLS}})
        a["clubs"][r.get("club_uid")] += fnum(r.get("minutes")) or 0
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


def poisson_xpts(xh, xa, cap=12):
    """Expected points (home, away) of a match in which the teams score Poisson(xG) goals independently: 3 x P(win) + P(draw)."""
    def pmf(m):
        out, p = [], math.exp(-max(m, 1e-9))
        for k in range(cap + 1):
            out.append(p)
            p *= m / (k + 1)
        return out
    ph, pa = pmf(xh), pmf(xa)
    win = sum(ph[i] * pa[j] for i in range(cap + 1) for j in range(i))
    lose = sum(ph[i] * pa[j] for j in range(cap + 1) for i in range(j))
    draw = max(0.0, 1 - win - lose)  # the mass beyond `cap` goals counts as a draw: negligible
    return 3 * win + draw, 3 * lose + draw


def team_form(my_matches, standings, acc, me):
    """One club's season for the tactics page (the managed club's, or an opponent's for the next-opponent report): its league matches
    with stats in date order (`form`; copies, `my_matches` is left as it was), the league averages per team per match (`lg`) and the
    splits (home / away, and by the opponent's place in the final table: top, middle, bottom third; `me` is left out of the thirds)."""
    my_matches = [dict(m) for m in sorted(my_matches, key=lambda m: m["date"])]
    rank = {t["uid"]: i for i, t in enumerate(standings, 1)}
    others = [t["uid"] for t in standings if t["uid"] != me]
    k = len(others)
    tier = {u: i * 3 // k for i, u in enumerate(others)} if k >= 3 else {}
    for m in my_matches:
        m["tier"] = tier.get(m["opp_uid"])
        m["opp_rank"] = rank.get(m["opp_uid"])
        del m["opp_uid"]

    def line(label, ms, tip=""):
        n = len(ms)
        if not n:
            return None
        avg = lambda key: sum(m[key] for m in ms) / n
        return {"label": label, "tip": tip, "n": n, "ppg": avg("pts"), "xpts": avg("xpts"), "xgf": avg("xgf"), "xga": avg("xga"), "gf": avg("gf"), "ga": avg("ga")}

    def span(i):
        rs = sorted(rank[u] for u in others if tier[u] == i)
        return f"{ordinal(rs[0])}-{ordinal(rs[-1])}" if rs else ""
    splits = [line("Home", [m for m in my_matches if m["home"]]), line("Away", [m for m in my_matches if not m["home"]])]
    if tier:
        splits += [line(f"{name} third", [m for m in my_matches if m["tier"] == i], f"opponents placed {span(i)} in the table (you excluded)")
                   for i, name in enumerate(("Top", "Middle", "Bottom"))]
    nt = sum(c["n"] for c in acc.values())
    lg = {"xg": sum(c["xgf"] for c in acc.values()) / nt, "gf": sum(c["gf"] for c in acc.values()) / nt,
          "poss": sum(c["poss"] for c in acc.values()) / max(1, sum(c["pn"] for c in acc.values())),
          "ppg": sum(c["ptss"] for c in acc.values()) / nt} if nt else None
    return {"form": my_matches, "lg": lg, "splits": [x for x in splits if x]}


def opponent_report(top, me, mine, comp, played, pool, groups, poss_map, minutes, game_date=None, kind_of=None, off_season=False, numbers_from=None, new_clubs=None):
    """The next-opponent tile's data for the latest season shown (`top`): per club of that season its last 5 league results, its home and away
    lines (`team_form`, the same code as the managed club's), the earlier meetings with the managed club, its 3 main threats (xG + xA per 90) and 2 best
    defenders (possession-adjusted tackles + interceptions per 90) among players with `minutes`+ (TACTICS_POOL) whose most-played club it is.
    `mine` = the first team's fixtures (league, playoff, cup). The default opponent is the managed club's next unplayed fixture in any competition
    (from `game_date`) against a club of this league's table (`mode` 'fixture'). Otherwise the club above in the table, said to be a comparison and not a
    fixture: `mode` 'other' when the next match is against a club with no data here, 'none' when nothing is scheduled (season over; `off_season`: it is
    past 1 July, so the next season's fixtures are not out yet). `numbers_from` = the label of `top` when the fixtures are of a later season (the
    numbers shown are still `top`'s). `new_clubs` = {uid: name} of the later season's league clubs, given with `numbers_from` (that season has no table yet):
    the dropdown (`list`) then holds those clubs, not `top`'s: relegated ones are gone; a club with `top` numbers shows them (`prev` = its place in `top`),
    a promoted one (no row in `top`, `prev` None) has only its next fixture and earlier meetings with the managed club (`clubs[uid].promoted`). `head` = the tile's title."""
    by_club, played_by, acc, standings = top["_by_club"], top["_played"], top["_acc"], top["table"]
    in_league = {c["uid"] for c in top["clubs"] if c["now"]}
    if new_clubs:
        in_league = set(new_clubs) - {me}
    kind_of = kind_of or (lambda f: "cup" if f["competition_id"] != comp else "league")
    upcoming = sorted((f for f in mine if not played(f) and (not game_date or f["date"][:10] >= game_date)), key=lambda f: (f["date"], f["home_club_uid"]))
    nxt = {}
    for f in upcoming:
        home = f["home_club_uid"] == me
        opp = f["away_club_uid" if home else "home_club_uid"]
        if opp != me:
            nxt.setdefault(opp, {"date": f["date"], "home": home, "cup": kind_of(f) != "league", "kind": kind_of(f)})
    default, rule, mode, head = None, "", "none", "Next opponent"
    first = None  # the very next match, whoever it is against
    for f in upcoming:
        home = f["home_club_uid"] == me
        opp = f["away_club_uid" if home else "home_club_uid"]
        if opp == me:
            continue
        n = nxt[opp]
        desc = f"{n['kind']}, {short_date(n['date'])}, {'home' if n['home'] else 'away'}"
        oname = f["away_club_short_name" if home else "home_club_short_name"]
        if first is None:
            first = (oname, desc)
        if opp in in_league:
            default, mode = opp, "fixture"
            rule = f"next match: {desc}" if first[0] == oname else f"next match with data in this season: {desc} (the very next, {first[1]} v {first[0]}, has none here)"
            break
    if default is None:
        order = [t["uid"] for t in standings if t["uid"] in in_league]
        if me in order:
            i = order.index(me)
            default = order[i - 1] if i > 0 else order[1] if len(order) > 1 else None
            side = "above" if i > 0 else "below"
        else:
            default, side = (order[0] if order else None), "leader"
        cmp_ = f"comparison, not a fixture: the club {side} in the table" if side != "leader" else "comparison, not a fixture: the table leader"
        if first:
            mode, head = "other", "Comparison"
            rule = f"next match: {first[1]} v {first[0]}, who have no data in {top['label']}; {cmp_}"
        else:
            mode, head = "none", "No fixtures scheduled — season over"
            rule = ("No fixtures scheduled — season over" + (" (next season's fixtures not released yet)" if off_season else "")) + f"; {cmp_}"
    if numbers_from and mode in ("fixture", "other"):
        rule += f"; the numbers below are {numbers_from}'s, the latest season with a table"
    uid_in = lambda f, u: u in (f["home_club_uid"], f["away_club_uid"])
    clubs = {}
    listing = None
    if new_clubs:  # this season's clubs: last season's table order first, then the promoted ones by name
        place = {t["uid"]: i for i, t in enumerate(standings, 1)}
        have = {c["uid"] for c in top["clubs"]}
        listing = sorted(({"uid": u, "name": n, "prev": place.get(u) if u in have else None} for u, n in new_clubs.items() if u != me),
                         key=lambda x: (x["prev"] is None, x["prev"] or 0, x["name"]))
        for x in listing:
            if x["prev"] is None:
                meet = sorted((f for f in mine if played(f) and uid_in(f, x["uid"])), key=lambda f: f["date"])
                clubs[x["uid"]] = {"promoted": True, "last5": [], "home": None, "away": None, "threats": [], "defs": [], "poss": None,
                                   "h2h": [{"date": f["date"][:10], "home": f["home_club_uid"] == me, "opp": x["name"], "kind": kind_of(f),
                                            "gf": int(f["home_goals"] if f["home_club_uid"] == me else f["away_goals"]),
                                            "ga": int(f["away_goals"] if f["home_club_uid"] == me else f["home_goals"]), "xgf": None, "xga": None} for f in meet]}
    for c in top["clubs"]:
        uid = c["uid"]
        sp = {x["label"]: x for x in team_form(by_club.get(uid, []), standings, acc, uid)["splits"] if x["label"] in ("Home", "Away")}
        keep = lambda x: {k: round(x[k], 3) for k in ("ppg", "xpts", "xgf", "xga", "gf", "ga")} | {"n": x["n"]} if x else None
        last = sorted(played_by.get(uid, []), key=lambda m: m["date"])[-5:]
        poss = poss_map.get(uid)
        mates = [(u, a) for u, a in pool.items() if a["clubs"] and a["clubs"].most_common(1)[0][0] == uid and groups.get(u) not in (None, "GK")
                 and (a["minutes"] or 0) >= minutes]
        threats, defs = [], []
        for u, a in mates:
            m = a["minutes"]
            xg, xa = a["expected_goals"], a["expected_assists"]
            if xg is not None and xa is not None:
                threats.append({"name": a["name"], "min": int(m), "goals": int(a["goals"] or 0), "assists": int(a["assists"] or 0),
                                "xg90": round(xg / m * 90, 2), "xa90": round(xa / m * 90, 2), "s": (xg + xa) / m * 90})
            t, i = player_stat(a, "tkl", poss), player_stat(a, "int", poss)
            if t is not None and i is not None:
                defs.append({"name": a["name"], "min": int(m), "tkl": round(t, 2), "int": round(i, 2), "s": t + i})
        for lst in (threats, defs):
            lst.sort(key=lambda x: -x["s"])
        clubs[uid] = {"last5": [{k: v for k, v in m.items() if k != "opp_uid"} for m in last],
                      "home": keep(sp.get("Home")), "away": keep(sp.get("Away")),
                      "h2h": [{k: v for k, v in m.items() if k != "opp_uid"} for m in played_by.get(me, []) if m["opp_uid"] == uid] if uid != me else [],
                      "threats": [{k: v for k, v in x.items() if k != "s"} for x in threats[:3]],
                      "defs": [{k: v for k, v in x.items() if k != "s"} for x in defs[:2]], "poss": None if poss is None else round(poss, 1)}
    return {"label": top["label"], "default": default, "rule": rule, "mode": mode, "head": head, "next": nxt, "minutes": minutes, "clubs": clubs,
            **({"list": listing} if listing is not None else {})}


PROJ_SIMS = 10000      # season projection: simulated rest-of-season runs
PROJ_SHRINK_K = 6      # attack / defence strength = (n x raw + K) / (n + K): a club's xG numbers count as n matches against K matches of an average club
PROJ_CAP = 10          # goals per team in a simulated match: the Poisson mass above it (about 1 in 10,000) is dropped


LEAGUE_SPLITS = {  # leagues that split after the regular rounds: the top group plays for the title, the rest below it; points carry over in full
    # Danish Superliga: 12 clubs, 22 rounds, then each plays the other 5 in its group home and away. After the season the highest-placed championship-group club
    # without a direct European place plays the relegation group's top club in one match, hosted by the championship-group club: the winner takes the last
    # European place (`playoff`). `europe_direct` = the places that qualify without it (they depend on Denmark's UEFA coefficient and on the cup winner;
    # 3 is what the save shows; the cup winner is not modelled). `relegated` = the bottom places that go down.
    "DEN1": {"after": 22, "groups": (6, 6), "legs": 2, "europe_direct": 3, "playoff": True, "relegated": 2},
    "SCO1": {"after": 33, "groups": (6, 6), "legs": 1},  # Scottish Premiership: 12 clubs, 33 rounds, then each plays the other 5 in its group once
}


def split_state(rule, cur, played):
    """Where a split league stands, from the season's league fixtures `cur` (dicts with date, home_club_uid, away_club_uid, home_goals, away_goals):
    a club's matches after its `after`-th by date are group-phase. None of them in the data: phase 'pre', no groups. Otherwise phase 'post' and the
    groups = the connected sets of clubs the group-phase fixtures pair up (valid when their sizes are the rule's, listed best regular-season points first);
    failing that, the regular-season table cut at the group sizes (needs every club's `after` matches played); failing that groups None (a straight table).
    Also: `seen` = {(home, away): group-phase fixtures in the data, played or not}, `home_n` = each club's regular-phase home matches (played or not)."""
    after, sizes = rule["after"], rule["groups"]
    cnt, reg, seen, home_n = Counter(), {}, Counter(), Counter()
    for f in sorted(cur, key=lambda f: (f["date"], f["home_club_uid"])):
        h, a = f["home_club_uid"], f["away_club_uid"]
        ih, ia = cnt[h], cnt[a]
        cnt[h] += 1
        cnt[a] += 1
        if ih >= after and ia >= after:
            seen[(h, a)] += 1
            continue
        home_n[h] += 1
        if played(f) and ih < after and ia < after:
            hg, ag = int(f["home_goals"]), int(f["away_goals"])
            for u, gf, ga in ((h, hg, ag), (a, ag, hg)):
                r = reg.setdefault(u, [0, 0, 0])
                r[0] += 3 if gf > ga else 1 if gf == ga else 0
                r[1] += gf - ga
                r[2] += gf
    out = {"after": after, "legs": rule["legs"], "sizes": list(sizes), "phase": "post" if seen else "pre", "groups": None, "seen": dict(seen), "home_n": dict(home_n)}
    if not seen:
        return out
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for h, a in seen:
        parent[find(h)] = find(a)
    comps = {}
    for u in list(parent):
        comps.setdefault(find(u), []).append(u)
    key = lambda u: tuple(reg.get(u, [0, 0, 0]))
    order = sorted(comps.values(), key=lambda c: tuple(-sum(key(u)[k] for u in c) for k in range(3)))
    if [len(c) for c in order] == list(sizes):
        out["groups"] = [sorted(c) for c in order]
    elif reg and all(cnt[u] >= after for u in reg) and sum(sizes) == len(reg):
        rank = sorted(reg, key=lambda u: tuple(-x for x in key(u)))
        out["groups"], i = [], 0
        for z in sizes:
            out["groups"].append(sorted(rank[i:i + z]))
            i += z
    return out


def _group_pairs(members, legs, home_n, seen=None):
    """The group-phase matches (home index, away index) a group still needs: every pair `legs` times in all, less the meetings in `seen`
    ({(home, away): n}). Two legs: both venues. Otherwise the venue alternates, starting with the club that has fewer regular-season home
    matches (`home_n`, a static approximation: the real draw balances home games, which isn't in the data), ties to the lower index."""
    out = []
    for x, y in itertools.combinations(sorted(members), 2):
        nxy, nyx = (seen or {}).get((x, y), 0), (seen or {}).get((y, x), 0)
        first = (x, y) if (home_n[x], x) <= (home_n[y], y) else (y, x)  # who hosts the first meeting
        for m in range(legs):
            hm = first if m % 2 == 0 else first[::-1]
            if hm == (x, y) and nxy > 0:  # this meeting is already in the data
                nxy -= 1
            elif hm == (y, x) and nyx > 0:
                nyx -= 1
            else:
                out.append(hm)
    return out


def season_projection(uids, names, base, strength, mean_h, mean_a, fixtures, date, me, sims=PROJ_SIMS, k=PROJ_SHRINK_K, split=None, playoff=None, prior=None):
    """The league season's rest, simulated `sims` times. `uids` = the league's clubs; `base` = {uid: (played, points, gd, gf)} from the table;
    `strength` = {uid: (matches with xG, xG for, xG against)}; `prior` = {uid: (attack, defence)} the strength a club is pulled toward instead of 1
    (a club with no matches with xG gets it as it is; no entry = 1, an average club: the pre-season projection passes last season's); `mean_h` / `mean_a` = the league's mean home / away xG per match; `fixtures` =
    [(home uid, away uid)] still to play. A club's attack and defence = its xG for / against per match over the league's mean per team-match,
    pulled toward 1 by `k`; lambda_home = mean_h x attack_home x defence_away, lambda_away = mean_a x attack_away x defence_home. Each match's
    score is drawn from the joint independent-Poisson table (one inverse-CDF lookup per match); table order: points, goal difference, goals for.
    The random seed comes from the game date, so the same save gives the same numbers. Returns the tile's data (clubs by mean final place).
    `split` (from `split_state`: a league that splits into groups after the regular rounds): before the split, each simulation plays the
    regular fixtures, cuts the table into the groups, plays each group's round robin (`legs` times, points carried over) and ranks within the group;
    the final place = the group's offset + the rank in it. After it, the groups are fixed (`split['groups']`) and the group matches missing from
    the fixtures are added. Groups unknown after the split: a straight table. Pre-split every club is assumed to end in a group of `sizes[0]`.
    `playoff` ({'direct': places that qualify for Europe outright, 'fixture': None or {home, away, played, winner}}; needs a split): after the final
    places one playoff match is played: the title group's club in place direct+1 (hosts) against the other group's top club, from the same
    Poisson tables, a draw going 50/50 (extra time, penalties); a fixture in the data fixes the pairing, and a played one its winner. Each club's
    `europe` = simulations in places 1..direct plus those where it won the playoff."""
    n = len(uids)
    idx = {u: i for i, u in enumerate(uids)}
    mu = (mean_h + mean_a) / 2
    att, dfn = [1.0] * n, [1.0] * n
    for u, i in idx.items():
        pa, pd = (prior or {}).get(u, (1.0, 1.0))
        m, xf, xa = strength.get(u, (0, 0, 0))
        if m and mu > 0:
            att[i] = (m * (xf / m / mu) + k * pa) / (m + k)
            dfn[i] = (m * (xa / m / mu) + k * pd) / (m + k)
        else:  # no xG yet (a new season's first rounds): the prior alone
            att[i], dfn[i] = pa, pd
    side = PROJ_CAP + 1
    hk, ak = [], []  # the table order's key (points x 1e6 + goal difference x 1e3 + goals for) a scoreline gives each side, by scoreline i * side + j
    for i in range(side):
        for j in range(side):
            hk.append((3 if i > j else 1 if i == j else 0) * 1_000_000 + (i - j) * 1000 + i)
            ak.append((3 if j > i else 1 if i == j else 0) * 1_000_000 + (j - i) * 1000 + j)
    left = [0] * n
    pmf = lambda m: [math.exp(-m) * m ** x / math.factorial(x) for x in range(side)]
    memo = {}

    def table(hi, ai):  # cumulative scoreline weights (and their sum) of club hi at home to ai
        t = memo.get((hi, ai))
        if t is None:
            ph, pa = pmf(max(mean_h * att[hi] * dfn[ai], 1e-6)), pmf(max(mean_a * att[ai] * dfn[hi], 1e-6))
            cum = list(itertools.accumulate(p * q for p in ph for q in pa))
            t = memo[(hi, ai)] = (cum, cum[-1])
        return t
    tables = []  # per match: (home, away, cumulative scoreline weights, their sum)
    for h, a in fixtures:
        hi, ai = idx[h], idx[a]
        left[hi] += 1
        left[ai] += 1
        tables.append((hi, ai, *table(hi, ai)))
    sizes = home_n = None
    groups, extra, synth = None, 0, 0  # post-split: the group matches the data lacks; pre-split: the matches played per simulation
    if split and split["phase"] == "post" and not split["groups"]:
        split = None  # the groups can't be told: a straight table
    if split:
        sizes = split["sizes"]
        home_n = {i: split["home_n"].get(u, 0) for u, i in idx.items()}
        if split["phase"] == "post":
            groups = [[idx[u] for u in g] for g in split["groups"]]
            seen = {(idx[h], idx[a]): c for (h, a), c in split["seen"].items()}
            for g in groups:
                for hi, ai in _group_pairs(g, split["legs"], home_n, seen):
                    left[hi] += 1
                    left[ai] += 1
                    tables.append((hi, ai, *table(hi, ai)))
                    extra += 1
        else:
            synth = sum(z * (z - 1) // 2 * split["legs"] for z in sizes)
            for i in range(n):
                left[i] += split["legs"] * (sizes[0] - 1)
            for hi in range(n):  # every ordered pair's table, once: the groups differ each simulation
                for ai in range(n):
                    if hi != ai:
                        table(hi, ai)
    start = [0] * n
    for u, i in idx.items():
        p, pts, gd, gf = base.get(u, (0, 0, 0, 0))
        start[i] = pts * 1_000_000 + gd * 1000 + gf
    rnd = random.Random(int(date.replace("-", ""))).random
    cut = bisect.bisect_right
    pos = [[0] * n for _ in range(n)]
    hist = [Counter() for _ in range(n)]
    total = [0] * n
    pre = bool(split) and split["phase"] == "pre"
    legs = split["legs"] if split else 0
    po_d = playoff["direct"] if playoff and split and 0 < playoff["direct"] < sizes[0] else 0
    pfx = (playoff or {}).get("fixture") if po_d else None
    pfix = (idx[pfx["home"]], idx[pfx["away"]], idx.get(pfx["winner"]) if pfx["played"] else None) if pfx and pfx["home"] in idx and pfx["away"] in idx else None
    pplayed = bool(pfix and pfx["played"])
    europe = [0] * n
    for _ in range(sims):
        tot = start[:]
        for hi, ai, cum, wt in tables:
            s = cut(cum, rnd() * wt)
            tot[hi] += hk[s]
            tot[ai] += ak[s]
        if pre:
            order = sorted(range(n), key=lambda i: (-tot[i], i))
            gl, off = [], 0
            for z in sizes:
                gl.append(order[off:off + z])
                off += z
            for g in gl:
                for hi, ai in _group_pairs(g, legs, home_n):
                    cum, wt = memo[(hi, ai)]
                    s = cut(cum, rnd() * wt)
                    tot[hi] += hk[s]
                    tot[ai] += ak[s]
            final = [i for g in gl for i in sorted(g, key=lambda i: (-tot[i], i))]
        elif groups:
            final = [i for g in groups for i in sorted(g, key=lambda i: (-tot[i], i))]
        else:
            final = sorted(range(n), key=lambda i: (-tot[i], i))
        for r, i in enumerate(final):
            pos[i][r] += 1
        if po_d:
            got = set(final[:po_d])
            hi, ai = pfix[:2] if pfix else (final[po_d], final[sizes[0]])  # the first title-group club without a direct place hosts the other group's top club
            win = pfix[2] if pfix and pplayed else None
            if win is None:
                cum, wt = table(hi, ai)
                gh, ga_ = divmod(cut(cum, rnd() * wt), side)
                win = hi if gh > ga_ else ai if ga_ > gh else hi if rnd() < 0.5 else ai
            got.add(win)  # a set: a club that has a direct place and also wins the playoff (a table with odd data) still counts once
            for i in got:
                europe[i] += 1
        for i in range(n):
            pts = (tot[i] + 500_000) // 1_000_000
            hist[i][pts] += 1
            total[i] += pts

    def quant(c, q):  # the smallest value whose cumulative share reaches q
        run = 0
        for v in sorted(c):
            run += c[v]
            if run >= q * sims:
                return v
    assert all(e <= sims for e in europe) and sum(europe) <= ((po_d + 1) * sims if po_d else 0), "europe count above 100% or above (direct + 1) places"
    clubs = []
    for u, i in idx.items():
        pcount = Counter({r + 1: c for r, c in enumerate(pos[i]) if c})
        p, pts, gd, gf = base.get(u, (0, 0, 0, 0))
        clubs.append({"uid": u, "name": names.get(u, u), "me": u == me, "p": p, "pts": pts, "left": left[i], "mean": round(total[i] / sims, 2),
                      "lo": quant(hist[i], 0.1), "hi": quant(hist[i], 0.9), "plo": quant(pcount, 0.1), "pmed": quant(pcount, 0.5), "phi": quant(pcount, 0.9),
                      "pos": pos[i], **({"champ": sum(pos[i][:sizes[0]])} if split else {}), **({"europe": europe[i]} if po_d else {})})
    clubs.sort(key=lambda c: (sum(r * x for r, x in enumerate(c["pos"], 1)) / sims, -c["mean"], c["name"]))  # by expected final place, so a lower group never shows above the title group
    out = {"sims": sims, "k": k, "left": len(fixtures) + extra + synth + (1 if po_d and not pplayed else 0), "leagueLeft": len(fixtures) + extra + synth, "clubs": clubs}
    if po_d:
        out["playoff"] = {"direct": po_d, "fixed": bool(pfix)}
    if split:
        out["split"] = {"after": split["after"], "groups": list(sizes), "legs": split["legs"], "phase": split["phase"]}
    return out


def projection_note(proj, managed):
    """The managed club's projection in one plain sentence (None when it isn't in the league)."""
    c = next((c for c in proj["clubs"] if c["me"]), None)
    if not c:
        return None
    s = proj["sims"]
    sp = proj.get("split")

    def pct(count):
        x = 100 * count / s
        return "under 1%" if 0 < x < 0.5 else "over 99%" if 99.5 < x < 100 else f"{x:.0f}%"
    po = "europe" in c
    eur = f"{pct(c['europe'])} chance of Europe (places 1–{proj['playoff']['direct']} plus the playoff)" if po else f"{pct(sum(c['pos'][:3]))} chance of the top 3"
    if not c["left"]:
        return f"{managed}: {c['pts']} points, no league matches left in the data (finished {ordinal(c['pmed'])})" + (f"; {eur}." if po else ".")
    title = f"{pct(c['pos'][0])} chance of the title, " if c["pos"][0] / s >= 0.01 else ""
    tail = f"{eur}, {pct(sum(c['pos'][-2:]))} of the bottom two."
    if sp and sp["phase"] == "pre":
        tail = f"{pct(c['champ'])} chance of the championship group, " + tail
    rng = f" (likely {ordinal(c['plo'])}–{ordinal(c['phi'])})" if c["plo"] != c["phi"] else ""
    return (f"{managed}: projected {ordinal(c['pmed'])}{rng}, {c['mean']:.0f} points ({c['lo']}–{c['hi']}); "
            f"{title}{tail}")


def playoff_stages(league):
    """{(season, stage_id)} of the league competition's stages that are not the league proper: a stage with fewer fixtures in its season than half the
    season's club count (a Superliga European playoff: 1 match; a League One playoff: 2-4). Their matches are not league matches: they stay out of
    the table, xG / xPts, form, splits and the projection. The regular stage (132 fixtures for 12 clubs) and a split's group stages (30) are far above it."""
    clubs, per = {}, Counter()
    for f in league:
        clubs.setdefault(f["season_start_year"], set()).update((f["home_club_uid"], f["away_club_uid"]))
        per[f["season_start_year"], f.get("stage_id", "")] += 1
    return {k for k, n in per.items() if n < len(clubs[k[0]]) / 2}


def league_incomplete(fixtures, year):
    """True when the league fixtures of season `year` can't be the whole league: a club has under half as many fixtures as the one with most (an import that
    kept only the managed club's own league fixtures leaves every other club with 2-4, and a finished season would show one club on 32 matches and the rest on 2-4)."""
    per = Counter(u for f in fixtures if int(f["season_start_year"]) == year for u in (f["home_club_uid"], f["away_club_uid"]))
    return bool(per) and min(per.values()) * 2 < max(per.values())


def short_date(d):
    """'2031-06-13' -> '13 Jun'."""
    x = datetime.date.fromisoformat(d[:10])
    return f"{x.day} {x:%b}"


def european_playoff(rule, standings, fixture, names, finished):
    """The post-season European playoff of a split league (`rule['playoff']`): one match between the highest-placed title-group club without a direct European
    place (place `europe_direct` + 1 or lower; hosts) and the other group's top club. From the playoff fixture when the data has one, else from the final
    `standings` (dicts with uid, grp, in table order) once the league `finished`. Returns {home, away (uids), date, played, hg, ag, winner (uid or None: not
    played, or level after 90 minutes), line} or None when it can't be told."""
    if not rule.get("playoff"):
        return None
    if fixture:
        h, a = fixture["home_club_uid"], fixture["away_club_uid"]
        date = fixture["date"][:10]
        done = fixture["played"] == "true" and fixture["home_goals"] != ""
    else:
        top = [t["uid"] for t in standings if t.get("grp") == 0]
        low = [t["uid"] for t in standings if t.get("grp") == 1]
        if not finished or len(top) <= rule["europe_direct"] or not low:
            return None
        h, a, date, done = top[rule["europe_direct"]], low[0], None, False
    out = {"home": h, "away": a, "date": date, "played": done, "hg": None, "ag": None, "winner": None}
    hn, an = names.get(h, h), names.get(a, a)
    when = f" ({short_date(date)})" if date else ""
    if done:
        hg, ag = int(fixture["home_goals"]), int(fixture["away_goals"])
        out |= {"hg": hg, "ag": ag, "winner": h if hg > ag else a if ag > hg else None}
        out["line"] = (f"European playoff: {hn} {hg}–{ag} {an}{when}: " + (f"{names.get(out['winner'])} to Europe" if out["winner"] else "level after 90 minutes, decided in extra time or on penalties"))
    else:
        out["line"] = f"European playoff: {hn} v {an}, " + (f"to be played {short_date(date)}" if date else "date not in the data yet") + " (the winner takes the last European place)"
    return out


def season_outcome(rule, standings, po, names):
    """One line for a finished season's table: champion, European places, the playoff, relegated. Only what `rule` and the data tell."""
    if not standings:
        return None
    parts = [f"Champion: {standings[0]['name']}."]
    d = rule.get("europe_direct")
    if d:
        direct = ", ".join(t["name"] for t in standings[:d])
        extra = ""
        if po and po["winner"]:
            extra = f", plus {names.get(po['winner'])} through the playoff"
        elif po and po["played"]:
            extra = ", plus the playoff winner"
        parts.append(f"Europe: {direct}{extra}.")
    r = rule.get("relegated")
    if r:
        parts.append("Relegated: " + ", ".join(t["name"] for t in standings[-r:]) + ".")
    return " ".join(parts)


PROJ_MEANS_DEFAULT = (1.5, 1.2)  # a pre-season projection with no xG anywhere (nor last season's): the league's home / away goals per match
PROJ_PROMOTED_FALLBACK = 2       # a promoted club's prior = the mean of the clubs relegated last season; none relegated in the data: last season's bottom this many
PROJ_OWN_MEANS_MIN = 30          # a new season's own home / away xG means replace last season's once this many of its matches have stats


def projection_inputs(league, played, match_stats, year, clubs, prev, label):
    """What `season_projection` needs besides the fixtures, for season `year` (shared by the in-season projection and `next_season`): `strength`
    {uid: (matches with xG, xG for, xG against)} from the season's played matches with stats; `prior` {uid: (attack, defence)} = each club's strength
    in `prev` (the season before: dict with year, label, `_acc`; None when there is none) shrunk toward average like any strength (`PROJ_SHRINK_K`),
    a club not in it (promoted) gets the mean prior of the clubs relegated from it (`PROJ_PROMOTED_FALLBACK`: its bottom clubs when none left); the league's `mean_h` / `mean_a` = `prev`'s until this season has PROJ_OWN_MEANS_MIN matches
    with stats (its own when `prev` has none), PROJ_MEANS_DEFAULT with neither; `means` says which; `own_n` = this season's matches with stats.
    Returns (strength, prior, mean_h, mean_a, means, own_n, basis): `basis` = one line saying what the strengths and means are."""
    strength, own, last = {}, [0.0, 0.0, 0], [0.0, 0.0, 0]
    for f in league:
        y = int(f["season_start_year"])
        if y not in (year, prev["year"] if prev else None) or not played(f):
            continue
        ms = match_stats(f)
        if not ms:
            continue
        xh, xa = fnum(ms[0]["expected_goals"]), fnum(ms[1]["expected_goals"])
        acc = own if y == year else last
        acc[0] += xh
        acc[1] += xa
        acc[2] += 1
        if y == year:
            for uid, a, b in ((f["home_club_uid"], xh, xa), (f["away_club_uid"], xa, xh)):
                m, xf, xg = strength.get(uid, (0, 0.0, 0.0))
                strength[uid] = (m + 1, xf + a, xg + b)
    prior, promoted = {}, []
    if prev and last[2] and last[0] + last[1] > 0:
        mu = (last[0] + last[1]) / 2 / last[2]
        shrunk = {uid: tuple((c["n"] * (c[k] / c["n"] / mu) + PROJ_SHRINK_K) / (c["n"] + PROJ_SHRINK_K) for k in ("xgf", "xga"))
                  for uid, c in prev["_acc"].items() if c["n"]}
        for uid in clubs:
            if uid in shrunk:
                prior[uid] = shrunk[uid]
        # Promoted-club rule: a club not in the season before starts at the mean (attack, defence) of the clubs relegated from the league
        # (in `prev`, not in `clubs`), each shrunk as above; with none relegated, last season's bottom `PROJ_PROMOTED_FALLBACK` by the final table.
        down = [u for u in shrunk if u not in clubs] or [t["uid"] for t in prev["table"][-PROJ_PROMOTED_FALLBACK:] if t["uid"] in shrunk]
        promoted = [u for u in clubs if u not in prior] if down else []
        if promoted:
            promoted_prior = tuple(sum(shrunk[u][i] for u in down) / len(down) for i in (0, 1))
            for u in clubs:
                prior.setdefault(u, promoted_prior)
    if own[2] >= PROJ_OWN_MEANS_MIN or (own[2] and not last[2]):
        mean_h, mean_a, means = own[0] / own[2], own[1] / own[2], f"{label}'s own"
    elif last[2]:
        mean_h, mean_a, means = last[0] / last[2], last[1] / last[2], f"{prev['label']}'s"
    else:
        (mean_h, mean_a), means = PROJ_MEANS_DEFAULT, None
    mw = lambda n: f"{n} match{'' if n == 1 else 'es'}"
    have = f"{mw(own[2])} with xG in {label}" if own[2] else f"No {label} match has xG yet"
    if prior:
        basis = (f"{have}: each club's attack and defence start from its {prev['label']} xG numbers (themselves pulled toward average) and move toward its "
                 f"{label} numbers as matches are played" + (f"; {len(promoted)} promoted club{'' if len(promoted) == 1 else 's'} start{'s' if len(promoted) == 1 else ''} at the level of {prev['label']}'s relegated clubs" if promoted else "") +
                 f". League scoring and home advantage from {means} numbers.")
    else:
        basis = (f"{have} and no earlier xG to lean on: " + ("clubs are pulled toward average" if own[2] else "every club is treated as average")) + \
                (f"; league scoring {PROJ_MEANS_DEFAULT[0]} home / {PROJ_MEANS_DEFAULT[1]} away goals a match (a default)." if means is None else f"; league scoring and home advantage from {means} numbers.")
    return strength, prior, mean_h, mean_a, means, own[2], basis


def next_season(league, played, match_stats, names, me, game_date, top, split_rule, po_fx):
    """The tile for the season after the latest one shown (`top`), or None. `top` must be over. Fixtures of a later season in the data (FM
    releases them around the 1 July rollover), none or fewer than TACTICS_MIN_MATCHES of the managed club's played so it has no table yet:
    its projection from where it stands. No such fixtures, past 1 July: only a message that they are not out. No xG yet (or little): each club
    is pulled toward its `top` strengths (`PROJ_SHRINK_K`, as in-season; `prior` of `season_projection`) when `top` is the season before, toward
    an average club (1) when it was not in it (promoted). League scoring and home advantage: `top`'s until the new season has PROJ_OWN_MEANS_MIN
    matches with stats, PROJ_MEANS_DEFAULT with neither. `basis` says which in a line."""
    if not top["finished"]:
        return None
    year = max(int(f["season_start_year"]) for f in league)
    if year <= top["year"]:
        if game_date >= f"{top['year'] + 1}-07-01":
            label = season_label(top["year"] + 1)
            return {"label": label, "released": False, "msg": f"{label}: the fixtures are not released yet ({top['label']} is over). The projection appears here once they are."}
        return None
    fx = [f for f in league if int(f["season_start_year"]) == year]
    label = season_label(year)
    if league_incomplete(league, year):
        return {"label": label, "released": False, "msg": f"{label}: league data incomplete in this import (some clubs' fixtures are missing); re-import to fix."}
    clubs = sorted({u for f in fx for u in (f["home_club_uid"], f["away_club_uid"])})
    base, plays = {}, Counter()
    tab = {u: {"p": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0} for u in clubs}  # the season's table so far (every club listed, 0 played at first)
    for f in fx:
        if not played(f):
            continue
        hg, ag = int(f["home_goals"]), int(f["away_goals"])
        for uid, gf, gaa in ((f["home_club_uid"], hg, ag), (f["away_club_uid"], ag, hg)):
            p, pts, gd, gfor = base.get(uid, (0, 0, 0, 0))
            base[uid] = (p + 1, pts + (3 if gf > gaa else 1 if gf == gaa else 0), gd + gf - gaa, gfor + gf)
            plays[uid] += 1
            t = tab[uid]
            t["p"] += 1
            t["gf"] += gf
            t["ga"] += gaa
            t["w" if gf > gaa else "l" if gf < gaa else "d"] += 1
    strength, prior, mean_h, mean_a, means, _, basis = projection_inputs(league, played, match_stats, year, clubs, top if top["year"] == year - 1 else None, label)
    todo = [(f["home_club_uid"], f["away_club_uid"]) for f in sorted(fx, key=lambda f: (f["date"], f["home_club_uid"])) if not played(f) and f["date"][:10] >= game_date]
    sstate = split_state(split_rule, fx, played) if split_rule and len(clubs) == sum(split_rule["groups"]) else None
    pl = {"direct": split_rule["europe_direct"], "fixture": None} if sstate and split_rule.get("playoff") else None
    out = {"label": label, "year": year, "released": True, "date": game_date, "nPlayed": sum(plays.values()) // 2, "nFixtures": len(fx),
           "rounds": [min((plays[u] for u in clubs), default=0), max((plays[u] for u in clubs), default=0)], "inLeague": me in clubs, "basis": basis,
           "last": {t["uid"]: i for i, t in enumerate(top["table"], 1)}, "proj": None,
           "table": sorted(({"uid": u, "name": names.get(u, u), "me": u == me, **t, "pts": 3 * t["w"] + t["d"]} for u, t in tab.items()),
                           key=lambda t: (-t["pts"], -(t["gf"] - t["ga"]), -t["gf"], t["name"]))}
    nm = next((f for f in sorted(fx, key=lambda f: (f["date"], f["home_club_uid"])) if not played(f) and f["date"][:10] >= game_date
               and me in (f["home_club_uid"], f["away_club_uid"])), None)
    if nm:
        home = nm["home_club_uid"] == me
        out["nextMatch"] = {"date": nm["date"][:10], "home": home, "opp": names.get(nm["away_club_uid" if home else "home_club_uid"])}
    if not todo and not sstate:
        out["msg"] = f"{label}: no league fixtures left to project."
        return out
    proj = season_projection(clubs, names, base, strength, mean_h, mean_a, todo, game_date, me, split=sstate, playoff=pl, prior=prior)
    per = Counter(u for f in fx for u in (f["home_club_uid"], f["away_club_uid"]))
    proj |= {"label": label, "date": game_date, "perClub": [min(per.values()), max(per.values())], "n": len(clubs), "split": proj.get("split"),
             "note": projection_note(proj, names.get(me, me)) if me in clubs else None, "prior": bool(prior), "meansFrom": means}
    out["proj"] = proj
    return out


# --- European competitions: the league-phase table, a simulation of what is left, the knockout tie and the next opponent ---

EURO_NAMES = {637: "Champions League", 2945: "Conference League"}  # competition names are empty in the save. 637 is verified (Kolding IF's Champions League
# qualifying, 2032: the league phase of 2031 is stage 4109, 144 fixtures, 36 clubs x 8); the Europa League id has not appeared (fmsave_read keeps only
# competitions the first team plays in): add it here when seen. A competition not listed still gets a league-phase tile (generic name) but no qualifying tile
EURO_FORMAT = {  # the UEFA format since 2024-25, applied to any competition whose league phase is detected (EURO_FORMATS has per-id overrides)
    "clubs": 36,      # one table of 36 clubs
    "direct": 8,      # 1-8 go straight to the round of 16
    "playoff": 24,    # 9-24 play the two-legged knockout playoff (seeded 9-16 against unseeded 17-24, the unseeded club hosts the first leg); 25-36 are out
    "pots": [(9, 10, 23, 24), (11, 12, 21, 22), (13, 14, 19, 20), (15, 16, 17, 18)],  # the playoff draw is within these pots: two seeded places against two unseeded
    "tiebreak": "points, goal difference, goals scored, away goals scored, wins, away wins, then club id"}
# How it was found: the league phase of competition 2945 is ONE stage (4111) of 36 clubs with 6 matches each (108 fixtures over 6 match days; no
# groups, no split), which the data shows. The cut lines (8, 24), the playoff pots and the tiebreaks are UEFA's rules and are NOT in the save
# (fixtures carry no table or progression rule): unverified. The league phase is detected as the stage of the competition with the most fixtures
# when 24+ clubs play in it, all the same number of matches (euro_league_phase), so a Champions League or Europa League league phase is found too.
EURO_FORMATS = {2945: EURO_FORMAT, 637: {**EURO_FORMAT, "matches": 8}}
EURO_SIMS = 10000
EURO_SHRINK_K = 6  # a club's own European xG counts as n matches against K matches of its CA rating (the same shrink as PROJ_SHRINK_K)
EURO_SHRINK_K_EST = 2  # the same for a club with no CA rating of its own (too few players in the world file): its results count for more
EURO_FALLBACK_SLOPE = 0.02  # xG difference per CA point, used only when the fit has too little data or a nonsense sign
EURO_XI = 11
EURO_MIN_MATCHES = 4  # a league phase has every club playing at least this many matches (a cup round has 1)


def euro_league_phase(fx, comp, year):
    """(stage id, fixtures) of the league phase of competition `comp` in season `year`: the stage with the most fixtures, if 24+ clubs play in
    it, all play the same number of matches and each plays at least EURO_MIN_MATCHES. None otherwise."""
    stages = {}
    for f in fx:
        if f["competition_id"] == comp and f["season_start_year"] == year:
            stages.setdefault(f["stage_id"], []).append(f)
    if not stages:
        return None
    sid, fs = max(stages.items(), key=lambda kv: len(kv[1]))
    n = Counter(u for f in fs for u in (f["home_club_uid"], f["away_club_uid"]))
    # a real league phase: every club plays several matches (a domestic cup's first round has 1 each)
    return (sid, fs) if len(n) >= 24 and len(set(n.values())) == 1 and min(n.values()) >= EURO_MIN_MATCHES else None


def _pmf(m, cap=PROJ_CAP):
    out, p = [], math.exp(-max(m, 1e-9))
    for k in range(cap + 1):
        out.append(p)
        p *= m / (k + 1)
    return out


def tie_through(la, lb, ga=0, gb=0):
    """P(club A goes through) over a tie whose remaining legs give A and B Poisson goals with the total means la, lb (ga, gb: goals already
    scored in the legs played): the aggregate decides, a draw goes 50/50 (extra time and penalties; there are no away goals)."""
    pa, pb = _pmf(la, 14), _pmf(lb, 14)
    win = sum(pa[i] * pb[j] for i in range(15) for j in range(15) if ga + i > gb + j)
    draw = sum(pa[i] * pb[j] for i in range(15) for j in range(15) if ga + i == gb + j)
    return win + draw / 2


def _euro_model(mdir, fx, names, wrows, comp, cur_year, lp_names):
    """What the Europe tile's numbers rest on, shared by the league phase and the qualifying tie: club ratings (mean CA of the best EURO_XI
    first-team players in the latest world file; a club with fewer than 8 players there starts at the mean rating of the rated clubs among
    `lp_names` and is in `est`), the xG fit over every first-team match with stats, and `lam(home, away)`, the expected goals of a match."""
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    # ratings: mean CA of the best EURO_XI first-team players of every club (the fit below uses every club in a kept match)
    cas, rep = {}, {}
    for r in wrows:
        if r.get("team_slot", "") in ("", "0") and r.get("ca"):
            cas.setdefault(r["club"], []).append(int(r["ca"]))
        if r.get("club_rep") and r["club"] not in rep:
            rep[r["club"]] = float(r["club_rep"])
    rate, est = {}, set()
    for c, v in cas.items():
        v.sort(reverse=True)
        if len(v) >= 8:  # a club the save holds fewer players of is padded with its weakest present player
            rate[c] = (sum(v[:EURO_XI]) + v[min(len(v), EURO_XI) - 1] * max(0, EURO_XI - len(v))) / EURO_XI
    # a club with too few players in the world file (foreign clubs outside the loaded leagues) starts at the mean rating of the rated clubs in this
    # league phase, and its own European xG moves it with a lighter shrink (EURO_SHRINK_K_EST). A line from club reputation was tried: fitted on the
    # loaded leagues it extrapolated badly (a club that finished 15th of 36 rated like a third-tier side), so reputation isn't used.
    rated = [rate[c] for c in lp_names if c in rate]
    field = sum(rated) / len(rated) if rated else None
    if field is not None:
        for c in lp_names:
            if c not in rate:
                rate[c] = field
                est.add(c)
    xg = {}  # {(competition, home team, away team, date): {team id: xG}}
    for r in read_gz_rows(mdir / "team_match_stats.csv.gz", ["competition_id", "home_team_id", "away_team_id", "date", "team_id", "expected_goals"]):
        xg.setdefault((r["competition_id"], r["home_team_id"], r["away_team_id"], r["date"]), {})[r["team_id"]] = fnum(r["expected_goals"])

    def mxg(f):  # (home xG, away xG) of a match, or None
        d = xg.get((f["competition_id"], f["home_team_id"], f["away_team_id"], f["date"]), {})
        h, a = d.get(f["home_team_id"]), d.get(f["away_team_id"])
        return (h, a) if h is not None and a is not None else None
    nm = lambda u: names.get(u, u)
    avg_rate = sum(rate.values()) / len(rate) if rate else 100.0
    rt = lambda u: rate.get(nm(u), avg_rate)
    # fit: xG difference (home minus away) on CA difference over every first-team v first-team match with stats and ratings (league, cup, Europe)
    xy, tot = [], []
    for f in fx:
        if not played(f) or f["home_team_slot"] != "0" or f["away_team_slot"] != "0":
            continue
        s, h, a = mxg(f), rate.get(nm(f["home_club_uid"])), rate.get(nm(f["away_club_uid"]))
        if s and h is not None and a is not None:
            xy.append((h - a, s[0] - s[1]))
            tot.append(s[0] + s[1])
    n = len(xy)
    slope, icept, r2 = EURO_FALLBACK_SLOPE, 0.3, None
    if n >= 30:
        mx, my = sum(x for x, _ in xy) / n, sum(y for _, y in xy) / n
        sxx = sum((x - mx) ** 2 for x, _ in xy)
        sxy = sum((x - mx) * (y - my) for x, y in xy)
        syy = sum((y - my) ** 2 for _, y in xy)
        if sxx > 0 and sxy / sxx > 0.002:
            slope = sxy / sxx
            icept = my - slope * mx
            r2 = sxy * sxy / (sxx * syy) if syy else None
    total = sum(tot) / len(tot) if tot else 2.7
    fit = {"n": n, "slope": round(slope, 4), "home": round(icept, 3), "r2": None if r2 is None else round(r2, 3), "total": round(total, 2)}
    # a club's own xG in this competition: its residual against what its CA predicts, shrunk like the projection's strengths
    resid = {}
    for f in fx:
        if f["competition_id"] != comp or f["season_start_year"] != str(cur_year) or not played(f):
            continue
        s = mxg(f)
        if not s:
            continue
        pred = icept + slope * (rt(f["home_club_uid"]) - rt(f["away_club_uid"]))
        for u, sign in ((f["home_club_uid"], 1), (f["away_club_uid"], -1)):
            resid.setdefault(u, []).append(sign * ((s[0] - s[1]) - pred))
    shift = {u: sum(v) / (len(v) + (EURO_SHRINK_K_EST if nm(u) in est else EURO_SHRINK_K)) for u, v in resid.items()}  # n/(n+K) x the mean residual

    def lam(h, a):  # expected goals (home, away)
        d = icept + slope * (rt(h) - rt(a)) + shift.get(h, 0) - shift.get(a, 0)
        d = max(0.4 - total, min(total - 0.4, d))
        return max(0.2, (total + d) / 2), max(0.2, (total - d) / 2)
    return {"rate": rate, "est": est, "mxg": mxg, "nm": nm, "rt": rt, "lam": lam, "fit": fit, "n": n, "icept": icept, "slope": slope, "r2": r2, "total": total}


def _euro_tie(ko_fx, me, nm, lam, played):
    """The managed club's tie in a European competition from its fixtures there (one or two legs per opponent, in date order): (the tile's
    `ko` dict: opponent, chance to go through, earlier ties as results, the legs; the opponent's uid; the tie's fixtures). The tie shown is the
    first with a leg still to play, else the last one. The chance is tie_through() over the legs left, goals already scored counted."""
    # one tie per opponent, in date order; the tie shown is the first with a leg still to play (else the last one), earlier ties are results
    ties = {}
    for f in ko_fx:
        ties.setdefault(f["away_club_uid" if f["home_club_uid"] == me else "home_club_uid"], []).append(f)
    order = list(ties)
    opp = next((o for o in order if any(not played(f) for f in ties[o])), order[-1])
    legs = ties[opp]
    past = []
    for o in order[:order.index(opp)]:
        pf = sum(int(f["home_goals" if f["home_club_uid"] == me else "away_goals"]) for f in ties[o] if played(f))
        pa = sum(int(f["away_goals" if f["home_club_uid"] == me else "home_goals"]) for f in ties[o] if played(f))
        past.append({"opp": nm(o), "gf": pf, "ga": pa})
    pl_ = [f for f in legs if played(f)]
    ga = sum(int(f["home_goals" if f["home_club_uid"] == me else "away_goals"]) for f in pl_)
    gb = sum(int(f["away_goals" if f["home_club_uid"] == me else "home_goals"]) for f in pl_)
    la = sum(lam(me, opp)[0] if f["home_club_uid"] == me else lam(opp, me)[1] for f in legs if not played(f))
    lb = sum(lam(me, opp)[1] if f["home_club_uid"] == me else lam(opp, me)[0] for f in legs if not played(f))
    thru = tie_through(la, lb, ga, gb) if len(pl_) < len(legs) else (1.0 if ga > gb else 0.0 if ga < gb else None)
    ko = {"kind": "tie", "opp": nm(opp), "through": None if thru is None else round(100 * thru, 1), "past": past,
          "legs": [{"date": f["date"][:10], "home": f["home_club_uid"] == me, "played": played(f),
                    "gf": int(f["home_goals" if f["home_club_uid"] == me else "away_goals"]) if played(f) else None,
                    "ga": int(f["away_goals" if f["home_club_uid"] == me else "home_goals"]) if played(f) else None} for f in legs]}
    return ko, opp, legs


def europe_report(mdir, fx, me, managed, names, wrows, game_date, league_comp, cur_year, upcoming):
    """The Europe tile's data (None when the first team plays no competition with a league phase this season). `fx` = every fixture of
    match/<date>/ (dicts), `wrows` = the latest world file's rows, `upcoming` = the first team's unplayed fixtures from the game date, in order.
    League-phase table (tiebreaks: EURO_FORMAT), the managed club's place, a simulation of the matches left (Poisson goals; club strength = mean CA
    of its best 11 first-team players, turned into expected goals by a fit on every first-team match with stats in the data, moved toward the club's
    own European xG as matches come in), what the next match decides, the knockout tie when it is scheduled, and the next opponent scouted."""
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    mine_comps = {f["competition_id"] for f in fx if f["season_start_year"] == str(cur_year) and f["competition_id"] != league_comp
                  and me in (f["home_club_uid"], f["away_club_uid"])}
    found = [(c, euro_league_phase(fx, c, str(cur_year))) for c in sorted(mine_comps)]
    found = [(c, lp) for c, lp in found if lp and me in {u for f in lp[1] for u in (f["home_club_uid"], f["away_club_uid"])}]
    if not found:
        return None
    # several candidates: a known European format first, then the biggest league phase (not the lowest id as a string)
    found.sort(key=lambda cl: (not (cl[0].isdigit() and int(cl[0]) in EURO_FORMATS), -len(cl[1][1])))
    comp, (lp_stage, lp) = found[0]
    cid = int(comp) if comp.isdigit() else comp
    rule = EURO_FORMATS.get(cid, EURO_FORMAT)
    cname = EURO_NAMES.get(cid, f"European competition {comp}")
    clubs = sorted({u for f in lp for u in (f["home_club_uid"], f["away_club_uid"])})
    N = len(clubs)
    lp_names = {c for f in lp for c in (f["home_club_short_name"], f["away_club_short_name"])}
    M = _euro_model(mdir, fx, names, wrows, comp, cur_year, lp_names)
    rate, est, mxg, nm, rt, lam, fit, n, icept, slope, r2, total = (M[k] for k in ("rate", "est", "mxg", "nm", "rt", "lam", "fit", "n", "icept", "slope", "r2", "total"))

    # the table as it stands: points, goal difference, goals for, away goals, wins, away wins, played
    base = {u: [0, 0, 0, 0, 0, 0, 0] for u in clubs}
    wdl = {u: [0, 0, 0] for u in clubs}
    conc = {u: 0 for u in clubs}
    for f in lp:
        if played(f):
            hg, ag = int(f["home_goals"]), int(f["away_goals"])
            for u, gf, gaa, away in ((f["home_club_uid"], hg, ag, 0), (f["away_club_uid"], ag, hg, 1)):
                b = base[u]
                b[0] += 3 if gf > gaa else 1 if gf == gaa else 0
                b[1] += gf - gaa
                b[2] += gf
                b[3] += gf * away
                b[4] += gf > gaa
                b[5] += (gf > gaa) * away
                b[6] += 1
                wdl[u][0 if gf > gaa else 1 if gf == gaa else 2] += 1
                conc[u] += gaa
    ukey = lambda u: int(u) if str(u).isdigit() else 0
    order_key = lambda u, b: (-b[0], -b[1], -b[2], -b[3], -b[4], -b[5], ukey(u))
    left = sorted((f for f in lp if not played(f)), key=lambda f: (f["date"], f["home_club_uid"]))
    direct, cut = rule["direct"], rule["playoff"]
    ncol = {u: [0, 0, 0] for u in clubs}  # simulations ending in the direct places, the playoff places, out
    msum = {u: 0 for u in clubs}
    sims, need = 0, None
    nxt = next((f for f in left if me in (f["home_club_uid"], f["away_club_uid"])), None)
    cond = {"W": [0, 0, 0], "D": [0, 0, 0], "L": [0, 0, 0]}  # by the managed club's next result: simulations, in the top 8, in the top 24
    if left:
        rng = random.Random(int(game_date.replace("-", "")))
        sims = EURO_SIMS
        cum = []
        for f in left:
            lh, la = lam(f["home_club_uid"], f["away_club_uid"])
            cum.append((f["home_club_uid"], f["away_club_uid"], list(itertools.accumulate(_pmf(lh))), list(itertools.accumulate(_pmf(la)))))
        for _ in range(sims):
            st = {u: b[:] for u, b in base.items()}
            res = None
            for hu, au, ch, ca in cum:
                hg = min(bisect.bisect_left(ch, rng.random()), len(ch) - 1)
                ag = min(bisect.bisect_left(ca, rng.random()), len(ca) - 1)
                for u, gf, gaa, away in ((hu, hg, ag, 0), (au, ag, hg, 1)):
                    b = st[u]
                    b[0] += 3 if gf > gaa else 1 if gf == gaa else 0
                    b[1] += gf - gaa
                    b[2] += gf
                    b[3] += gf * away
                    b[4] += gf > gaa
                    b[5] += (gf > gaa) * away
                if nxt is not None and (hu, au) == (nxt["home_club_uid"], nxt["away_club_uid"]):
                    mg, og = (hg, ag) if hu == me else (ag, hg)
                    res = "W" if mg > og else "L" if mg < og else "D"
            ranked = sorted(clubs, key=lambda u: order_key(u, st[u]))
            for i, u in enumerate(ranked):
                ncol[u][0 if i < direct else 1 if i < cut else 2] += 1
                msum[u] += st[u][0]
            if res:
                pl = ranked.index(me)
                c = cond[res]
                c[0] += 1
                c[1] += pl < direct
                c[2] += pl < cut
        if nxt is not None:
            home = nxt["home_club_uid"] == me
            tot_n = sum(c[0] for c in cond.values())
            pct = lambda x, n_: None if not n_ else round(100 * x / n_, 1)
            need = {"opp": nm(nxt["away_club_uid" if home else "home_club_uid"]), "date": nxt["date"][:10], "home": home, "left": sum(1 for f in left if me in (f["home_club_uid"], f["away_club_uid"])),
                    "p": {k: pct(c[0], tot_n) for k, c in cond.items()},
                    "top8": {k: pct(c[1], c[0]) for k, c in cond.items()}, "top24": {k: pct(c[2], c[0]) for k, c in cond.items()},
                    "now": {"top8": round(100 * ncol[me][0] / sims, 1), "top24": round(100 * (ncol[me][0] + ncol[me][1]) / sims, 1)}}
    stats_by = {}
    for f in lp:
        s = mxg(f) if played(f) else None
        if s:
            for u, a_, b_ in ((f["home_club_uid"], s[0], s[1]), (f["away_club_uid"], s[1], s[0])):
                z = stats_by.setdefault(u, [0, 0.0, 0.0])
                z[0] += 1
                z[1] += a_
                z[2] += b_
    table = []
    for u in sorted(clubs, key=lambda u: order_key(u, base[u])):
        b, z = base[u], stats_by.get(u)
        row = {"uid": u, "name": nm(u), "me": u == me, "p": b[6], "w": wdl[u][0], "d": wdl[u][1], "l": wdl[u][2], "gf": b[2], "ga": conc[u], "gd": b[1], "pts": b[0],
               "xgd": round((z[1] - z[2]) / z[0], 2) if z else None, "ca": round(rate[nm(u)], 1) if nm(u) in rate else None, "est": nm(u) in est}
        if sims:
            row |= {"top8": round(100 * ncol[u][0] / sims, 1), "po": round(100 * ncol[u][1] / sims, 1), "out": round(100 * ncol[u][2] / sims, 1), "mean": round(msum[u] / sims, 2)}
        table.append(row)
    place = next(i for i, r in enumerate(table, 1) if r["me"])
    done = not left
    # the knockout: the managed club's fixtures in this competition after the league phase
    lp_end = max(f["date"] for f in lp)
    ko_fx = sorted((f for f in fx if f["competition_id"] == comp and f["season_start_year"] == str(cur_year) and f["stage_id"] != lp_stage and f["date"] > lp_end
                    and me in (f["home_club_uid"], f["away_club_uid"]) and f["home_team_slot"] == "0" and f["away_team_slot"] == "0"), key=lambda f: f["date"])
    ko = None
    if ko_fx:
        ko = _euro_tie(ko_fx, me, nm, lam, played)[0]
    elif done:
        if place <= direct:
            ko = {"kind": "direct", "text": f"{ordinal(place)}: straight to the round of 16."}
        elif place <= cut:
            seeded = place <= direct + (cut - direct) // 2
            pot = next(p for p in rule["pots"] if place in p)
            cands = []
            for q in (pot[2:] if seeded else pot[:2]):
                o = table[q - 1]
                # the unseeded club hosts the first leg, the seeded club the second: A = the managed club
                (a1, b1), (a2, b2) = (lam(o["uid"], me), lam(me, o["uid"])) if seeded else (lam(me, o["uid"]), lam(o["uid"], me))
                la_, lb_ = (b1 + a2, a1 + b2) if seeded else (a1 + b2, b1 + a2)
                cands.append({"place": q, "name": o["name"], "through": round(100 * tie_through(la_, lb_), 1)})
            ko = {"kind": "draw", "seeded": seeded, "cands": cands}
        else:
            ko = {"kind": "out", "text": f"{ordinal(place)}: out of the competition."}
    scout = None
    nf = next((f for f in upcoming if f["competition_id"] == comp and f["season_start_year"] == str(cur_year)), None)
    if nf is not None:
        home = nf["home_club_uid"] == me
        scout = euro_scout(nf["away_club_uid" if home else "home_club_uid"], me, managed, names, wrows, fx, comp, cur_year, mxg, lam,
                           {"date": nf["date"][:10], "home": home, "first": upcoming[0] is nf})
    method = (f"Club strength = the mean CA of its best {EURO_XI} first-team players (latest world file). Expected goals come from a fit over {n} first-team matches with stats "
              f"(xG difference = {icept:+.2f} home edge + {slope:.3f} per CA point{'' if r2 is None else f', r² {r2:.2f}'}), moved toward each club's own {cname} xG as its matches "
              f"come in ({EURO_SHRINK_K} matches' worth of shrink, as in the league projection); goals Poisson" + (f", {sims:,} simulations of the {len(left)} matches left." if left else "."))
    return {"comp": comp, "name": cname, "label": season_label(cur_year), "date": game_date, "n": N, "direct": direct, "cut": cut, "matches": len(lp) * 2 // N, "noRating": sorted(nm(u) for u in clubs if nm(u) not in rate),
            "left": len(left), "done": done, "sims": sims, "place": place, "table": table, "need": need, "ko": ko, "scout": scout, "fit": fit, "method": method,
            "tiebreak": rule["tiebreak"], "pots": rule["pots"]}


def _date_span(dates):
    """['2031-08-05', '2031-08-06'] -> '5–6 Aug'; across months '30 Jul – 2 Aug'; one date '5 Aug'."""
    lo, hi = min(dates), max(dates)
    if lo == hi:
        return _brief_date(lo)
    (dl, ml), (dh, mh) = _brief_date(lo).split(), _brief_date(hi).split()
    return f"{dl}–{dh} {ml}" if ml == mh else f"{dl} {ml} – {dh} {mh}"


def euro_next(fx, comp, year, stages):
    """What comes after a European qualifying tie, read from LAST season's data of the same stages (stage ids repeat every season: the 2031 and
    2032 fixtures of competition 637 share 4112-4119). Last season's ties of `stages` are decided on the aggregate of their played legs (a tie
    level on aggregate went to extra time or penalties, which the save does not hold: counted apart, followed nowhere). Each winner's first later
    fixture in a European competition (EURO_NAMES) is the next step (the stage most winners went to; its partner leg is the stage with the same
    club pairs), followed on until a league phase (euro_league_phase) or until the data stops; each loser's first later fixture is where it
    dropped to (a European competition the first team does not play in is not in the save: those losers read 'not found'). None without last season's stages.
    Returns {year, ties, level, win: [step], lose: [group], loseNone, nWin, nLose, rounds, lines}: a step is {comp, name, kind, stages, first, second, ties, n}."""
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    prev = str(int(year) - 1)
    euro = {str(k) for k in EURO_NAMES}
    fy = [f for f in fx if f["season_start_year"] == prev and f["competition_id"] in euro]
    by_stage = {}
    for f in fy:
        by_stage.setdefault((f["competition_id"], f["stage_id"]), []).append(f)
    start = [(comp, str(s)) for s in sorted(stages)]
    if not any(k in by_stage for k in start):
        return None
    phases = {}  # competition -> the stage id of its league phase last season

    def lp_stage(c):
        if c not in phases:
            lp = euro_league_phase(fy, c, prev)
            phases[c] = lp[0] if lp else None
        return phases[c]

    def outcome(keys):  # (winners, losers, level count, last date) over the stages' ties
        d = {}
        for k in keys:
            for f in by_stage.get(k, []):
                d.setdefault(frozenset((f["home_club_uid"], f["away_club_uid"])), []).append(f)
        win, lose, level, last = [], [], 0, ""
        for pair, fs in d.items():
            if not all(played(f) for f in fs):
                continue
            g = Counter()
            for f in fs:
                g[f["home_club_uid"]] += int(f["home_goals"])
                g[f["away_club_uid"]] += int(f["away_goals"])
            a, b = sorted(pair)
            last = max([last] + [f["date"][:10] for f in fs])
            if g[a] == g[b]:
                level += 1
            else:
                win.append(a if g[a] > g[b] else b)
                lose.append(b if g[a] > g[b] else a)
        return win, lose, level, last

    def first_after(u, after):  # the club's first European fixture after `after`: (competition, stage)
        best = None
        for f in fy:
            if u in (f["home_club_uid"], f["away_club_uid"]) and f["date"][:10] > after and (best is None or f["date"] < best["date"]):
                best = f
        return (best["competition_id"], best["stage_id"]) if best else None

    def pair_keys(key):  # the stage and its other leg (the stage with the same club pairs), else just the stage
        pairs = {frozenset((f["home_club_uid"], f["away_club_uid"])) for f in by_stage[key]}
        for k, fs in by_stage.items():
            if k != key and k[0] == key[0] and {frozenset((f["home_club_uid"], f["away_club_uid"])) for f in fs} == pairs:
                return sorted([key, k], key=lambda kk: min(f["date"] for f in by_stage[kk]))
        return [key]

    def describe(key, n):  # one step: where `n` clubs went
        c = key[0]
        if lp_stage(c) == key[1]:
            return {"comp": c, "name": EURO_NAMES.get(int(c), f"European competition {c}"), "kind": "league phase", "stages": [key[1]],
                    "first": _brief_date(min(f["date"] for f in by_stage[key])), "second": None, "ties": None, "n": n}
        ks = pair_keys(key)
        ds = [[f["date"][:10] for f in by_stage[k]] for k in ks]
        return {"comp": c, "name": EURO_NAMES.get(int(c), f"European competition {c}"), "kind": "qualifying", "stages": [k[1] for k in ks],
                "first": _date_span(ds[0]), "second": _date_span(ds[1]) if len(ds) > 1 else None,
                "ties": len(by_stage[ks[0]]), "n": n}

    win, lose, level, last = outcome(start)
    if not win and not lose:
        return None
    steps, cur, cur_last, cur_win = [], start, last, win
    for _ in range(5):
        nxt = Counter(first_after(u, cur_last) for u in cur_win)
        nxt.pop(None, None)
        if not nxt:
            break
        key, n = nxt.most_common(1)[0]
        step = describe(key, n)
        step["of"] = len(cur_win)
        steps.append(step)
        if step["kind"] == "league phase":
            break
        cur = pair_keys(key)
        cur_win, _, _, cur_last = outcome(cur)
        if not cur_win:
            break
    drops = Counter(first_after(u, last) for u in lose)
    none = drops.pop(None, 0)
    lose_groups = [describe(k, n) for k, n in sorted(drops.items(), key=lambda kv: (-kv[1], kv[0]))]
    reached = bool(steps) and steps[-1]["kind"] == "league phase"
    n_after = len(steps) - 1 if reached else None  # qualifying ties left after this one on the win path (the league phase is the last step)
    label = season_label(int(prev))
    where = lambda g: (f"{g['name']} {'league phase (from ' + g['first'] + ')' if g['kind'] == 'league phase' else 'qualifying, stages ' + '/'.join(g['stages']) + ' (' + g['first'] + (' / ' + g['second'] if g['second'] else '') + ')'}")
    lines = []
    if steps:
        parts = [("the league phase of " + s["name"] + " (from " + s["first"] + ")") if s["kind"] == "league phase" else
                 f"stages {'/'.join(s['stages'])} ({s['first']}{' / ' + s['second'] if s['second'] else ''}; {s['n']} of {s['of']} winners went there)" for s in steps]
        lines.append("Win: next a " + ("qualifying tie, " if steps[0]["kind"] == "qualifying" else "") + ", then ".join(parts)
                     + (f". That makes this tie the {ordinal(n_after + 1)}-last qualifying tie before the league phase." if reached and n_after is not None else ". The data stops there: what follows is unknown."))
    else:
        lines.append(f"Win: no later European fixture of last season's winners is in the data, so what follows is unknown.")
    if lose_groups or none:
        parts = [f"{g['n']} into {where(g)}" for g in lose_groups] + ([f"{none} not found in the data" ] if none else [])
        lines.append(f"Lose: of last season's {len(lose)} losers, " + "; ".join(parts) + ".")
    else:
        lines.append("Lose: no loser of last season's tie is found anywhere later in the data.")
    lines.append(f"From {label}'s ties in the same stages ({'/'.join(str(s) for s in sorted(stages))}); dates are last season's, this season's later rounds are not in the data yet."
                 + (f" {level} tie{'s' if level != 1 else ''} ended level on aggregate (shootout not in the save) and {'is' if level == 1 else 'are'} left out." if level else ""))
    return {"year": label, "ties": len(win) + len(lose) + level, "level": level, "win": steps, "lose": lose_groups, "loseNone": none, "nWin": len(win), "nLose": len(lose),
            "after": n_after, "lines": lines}


def europe_qualifying(mdir, fx, me, managed, names, wrows, game_date, league_comp, cur_year, upcoming):
    """The Europe tile for a qualifying tie (None unless the first team has a European tie with a leg left in the season `cur_year` and no league
    phase of that competition to show): the opponent, both legs, both clubs' strength (best-11 and depth CA), the chance to go through (tie_through()
    over the legs left with the shared xG model of _euro_model), what comes next from last season's same stages (euro_next) and the opponent scouted."""
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    year = str(cur_year)
    mine = {}
    for f in fx:
        if (f["season_start_year"] == year and str(f["competition_id"]) in {str(k) for k in EURO_NAMES} and f["competition_id"] != league_comp
                and me in (f["home_club_uid"], f["away_club_uid"]) and f["home_team_slot"] == "0" and f["away_team_slot"] == "0"):
            mine.setdefault(f["competition_id"], []).append(f)
    pending = {c: min(f["date"] for f in fs if not played(f)) for c, fs in mine.items() if any(not played(f) for f in fs)}
    if not pending:
        return None
    comp = min(pending, key=lambda c: (pending[c], c))
    cid = int(comp)
    cname = EURO_NAMES.get(cid, f"European competition {comp}")
    nm = lambda u: names.get(u, u)
    fs = sorted(mine[comp], key=lambda f: f["date"])
    stages = {f["stage_id"] for f in fs}
    # the clubs of the tie's stages set the field mean for a club the world file has too few players of
    field = {nm(u) for f in fx if f["competition_id"] == comp and f["season_start_year"] == year and f["stage_id"] in stages for u in (f["home_club_uid"], f["away_club_uid"])}
    M = _euro_model(mdir, fx, names, wrows, comp, cur_year, field)
    est, lam, mxg = M["est"], M["lam"], M["mxg"]
    ko, opp, legs = _euro_tie(fs, me, nm, lam, played)
    on = nm(opp)
    first_team = lambda club: sorted((r for r in wrows if r["club"] == club and r.get("team_slot", "") in ("", "0") and r.get("ca")), key=lambda r: -int(r["ca"]))
    o, m = first_team(on), first_team(managed)
    xi = lambda ps: round(sum(int(p["ca"]) for p in ps[:EURO_XI]) / len(ps[:EURO_XI]), 1) if ps else None
    depth = lambda ps: round(sum(int(p["ca"]) for p in ps[EURO_XI:18]) / len(ps[EURO_XI:18]), 1) if len(ps) > EURO_XI else None
    xgs = []
    for f in legs:
        home = f["home_club_uid"] == me
        lh, la = lam(me, opp) if home else lam(opp, me)
        xgs.append({"date": f["date"][:10], "home": home, "played": played(f), "mine": round(lh if home else la, 2), "theirs": round(la if home else lh, 2)})
    scout = None
    nf = next((f for f in upcoming if f["competition_id"] == comp and f["season_start_year"] == year and opp in (f["home_club_uid"], f["away_club_uid"])), None)
    if nf is not None:
        home = nf["home_club_uid"] == me
        scout = euro_scout(opp, me, managed, names, wrows, fx, comp, cur_year, mxg, lam, {"date": nf["date"][:10], "home": home, "first": upcoming[0] is nf}, est=est)
    fit = M["fit"]
    method = (f"Club strength = the mean CA of its best {EURO_XI} first-team players (latest world file). Expected goals per leg come from a fit over {fit['n']} first-team matches "
              f"with stats (xG difference = {M['icept']:+.2f} home edge + {M['slope']:.3f} per CA point{'' if M['r2'] is None else ', r² ' + format(M['r2'], '.2f')}); goals Poisson over "
              f"the legs left, goals already scored counted, a tie level on aggregate goes 50/50 (extra time, penalties; no away goals). Clubs' own {cname} results move the strength only "
              f"once they have played in it this season.")
    return {"mode": "qualifying", "comp": comp, "name": cname, "label": season_label(cur_year), "date": game_date, "tie": ko, "opp": on, "oppEst": on in est,
            "mineEst": managed in est, "xi": xi(o), "xiMine": xi(m), "depth": depth(o), "depthMine": depth(m), "xg": xgs, "fit": fit, "method": method,
            "next": euro_next(fx, comp, cur_year, stages), "scout": scout}


def europe_last_text(E):
    """One line on a finished European run (the season before the one the tile is about): where the club ended and, in a knockout, against whom."""
    me = E["table"][E["place"] - 1]
    out = f"finished {ordinal(E['place'])} of {E['n']} in the league phase ({me['pts']} points)"
    K = E.get("ko")
    if K and K["kind"] == "tie":
        for t in K.get("past") or []:
            out += f", {'beat' if t['gf'] > t['ga'] else 'lost to' if t['gf'] < t['ga'] else 'level with'} {t['opp']} {t['gf']}–{t['ga']}"
        played_ = [l for l in K["legs"] if l["played"]]
        gf, ga = sum(l["gf"] for l in played_), sum(l["ga"] for l in played_)
        if played_ and len(played_) == len(K["legs"]):
            out += f", then {'went through against' if K['through'] == 100 else 'out against' if K['through'] == 0 else 'level with'} {K['opp']} {gf}–{ga} on aggregate"
    elif K and K["kind"] in ("direct", "out"):
        out += f": {K['text']}"
    return out


def euro_scout(opp, me, managed, names, wrows, fx, comp, cur_year, mxg, lam, nxt, est=None):
    """The next European opponent against the managed club: best-11 CA each and the depth (CA of players 12-18), the opponent's results and
    xG in this competition, its three highest-CA attackers (a natural 18+ at AML / AMC / AMR / STC by the world file's position ratings), notes."""
    on = names.get(opp, opp)
    first_team = lambda club: sorted((r for r in wrows if r["club"] == club and r.get("team_slot", "") in ("", "0") and r.get("ca")), key=lambda r: -int(r["ca"]))
    o, m = first_team(on), first_team(managed)
    xi = lambda ps: round(sum(int(p["ca"]) for p in ps[:EURO_XI]) / len(ps[:EURO_XI]), 1) if ps else None
    depth = lambda ps: round(sum(int(p["ca"]) for p in ps[EURO_XI:18]) / len(ps[EURO_XI:18]), 1) if len(ps) > EURO_XI else None
    rated = lambda p: dict(zip(FM_POSITIONS, (ord(ch) - 64 for ch in p.get("positions", "")))) if len(p.get("positions", "")) == len(FM_POSITIONS) else {}
    att = [p for p in o if any(rated(p).get(k, 0) >= 18 for k in ("aml", "amc", "amr", "stc"))][:3]
    res = []
    for f in sorted(fx, key=lambda f: f["date"]):
        if f["competition_id"] == comp and f["season_start_year"] == str(cur_year) and f["played"] == "true" and f["home_goals"] != "" and opp in (f["home_club_uid"], f["away_club_uid"]):
            home = f["home_club_uid"] == opp
            s = mxg(f)
            res.append({"date": f["date"][:10], "home": home, "opp": names.get(f["away_club_uid" if home else "home_club_uid"]),
                        "gf": int(f["home_goals" if home else "away_goals"]), "ga": int(f["away_goals" if home else "home_goals"]),
                        "xgf": None if not s else round(s[0 if home else 1], 2), "xga": None if not s else round(s[1 if home else 0], 2)})
    xs = [r for r in res if r["xgf"] is not None]
    lh, la = lam(me, opp) if nxt["home"] else lam(opp, me)
    mine_xg, theirs_xg = (lh, la) if nxt["home"] else (la, lh)
    xo, xm, do, dm = xi(o), xi(m), depth(o), depth(m)
    notes = []
    if xo is not None and xm is not None:
        notes.append(f"Their best {EURO_XI} average CA {xo:g} against your {xm:g} ({xo - xm:+.1f})." if abs(xo - xm) >= 0.5 else f"Their best {EURO_XI} match yours on CA ({xo:g} against {xm:g}).")
    if do is not None and dm is not None:
        notes.append(f"Depth (players 12–18): CA {do:g} against your {dm:g}.")
    if res:
        notes.append(f"In this competition they have played {len(res)}: {sum(r['gf'] > r['ga'] for r in res)} won, {sum(r['gf'] == r['ga'] for r in res)} drawn, "
                     f"{sum(r['gf'] < r['ga'] for r in res)} lost, {sum(r['gf'] for r in res)}–{sum(r['ga'] for r in res)} goals"
                     + (f", xG {sum(r['xgf'] for r in xs) / len(xs):.2f}–{sum(r['xga'] for r in xs) / len(xs):.2f} a match." if xs else "."))
    notes.append(f"The model expects {mine_xg:.2f}–{theirs_xg:.2f} xG ({'home' if nxt['home'] else 'away'}).")
    return {"uid": opp, "name": on, "date": nxt["date"], "home": nxt["home"], "first": nxt["first"], "xi": xo, "xiMine": xm, "depth": do, "depthMine": dm,
            **({} if est is None else {"est": on in est}), "threats": [{"name": p["name"], "ca": int(p["ca"]), "pa": int(p["pa"]) if p.get("pa") else None, "age": int(p["age"]) if p.get("age") else None} for p in att],
            "results": res[-6:], "notes": notes}


def cup_report(mine, kinds, names, match_stats, me, game_date, seasons):
    """The cup tile's data: the first team's matches in this season's domestic cup (competition kind "cup": the Danish cup, 645), None when the cup has
    no fixtures in the season. `mine` = the first team's fixtures (dicts), `kinds` = competition_kinds(), `match_stats(f)` = (home row, away row) of
    team_match_stats or None, `seasons` = the seasons to try in order (the game date's season, then the latest played league season). Rows per match:
    date, round, leg (1 / 2 of a two-leg tie), home, opp, played, gf, ga, xgf, xga (None without stats), agg (the tie's aggregate on its last
    leg). fmsave gives only stage ids and a round word (`third_round`, `quarter_final`, `final`), so a round is that word with spaces; a round with
    no word (`unknown` / empty) is "Round n" by order. Extra time and penalties are not in the data. `state`: won (the final won), lost (the final
    lost), in (a fixture is left, or the last tie was won and no later round is in the data), out (the last tie lost), level (level on aggregate: the
    shootout is not in the data). `status` is one plain sentence; `next` the first unplayed fixture from the game date."""
    for year in seasons:
        fs = sorted((f for f in mine if kinds.get(f["competition_id"]) == "cup" and f["season_start_year"] == str(year)), key=lambda f: (f["date"], f["home_club_uid"]))
        if fs:
            break
    else:
        return None
    comp = Counter(f["competition_id"] for f in fs).most_common(1)[0][0]
    fs = [f for f in fs if f["competition_id"] == comp]
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    per_round = Counter(f["round"] for f in fs)
    seen, order = Counter(), {}
    for f in fs:
        order.setdefault(f["round"], len(order) + 1)
    rows, ties = [], {}
    for f in fs:
        home = f["home_club_uid"] == me
        opp = f["away_club_uid"] if home else f["home_club_uid"]
        r = f["round"] if f["round"] not in ("", "unknown") else ""
        seen[f["round"]] += 1
        row = {"date": f["date"][:10], "round": r.replace("_", " ") if r else f"Round {order[f['round']]}", "leg": seen[f["round"]] if per_round[f["round"]] > 1 else None,
               "home": home, "opp": names.get(opp, opp), "played": played(f), "gf": None, "ga": None, "xgf": None, "xga": None, "agg": None}
        if row["played"]:
            hg, ag = int(f["home_goals"]), int(f["away_goals"])
            row["gf"], row["ga"] = (hg, ag) if home else (ag, hg)
            ms = match_stats(f)
            if ms:
                row["xgf"], row["xga"] = (round(fnum(ms[0 if home else 1]["expected_goals"]), 2), round(fnum(ms[1 if home else 0]["expected_goals"]), 2))
        rows.append(row)
        ties.setdefault(f["round"], []).append(row)
    for legs in ties.values():  # the aggregate shows on the last leg of a two-leg tie once both are played
        if len(legs) > 1 and all(l["played"] for l in legs):
            legs[-1]["agg"] = f"{sum(l['gf'] for l in legs)}\u2013{sum(l['ga'] for l in legs)}"
    nxt = next((r for r in rows if not r["played"] and r["date"] >= game_date), None)
    last = [r for r in rows if r["played"]]
    state, status = "in", ""
    if last:
        tie = ties[next(f["round"] for f in reversed(fs) if played(f))]
        done = all(l["played"] for l in tie)
        gf, ga = sum(l["gf"] for l in tie if l["played"]), sum(l["ga"] for l in tie if l["played"])
        rname, opp = tie[-1]["round"], tie[-1]["opp"]
        score = f"{gf}\u2013{ga}" + (" on aggregate" if len(tie) > 1 else "")
        if nxt:
            status = f"Still in: next is the {nxt['round']}{' (leg ' + str(nxt['leg']) + ')' if nxt['leg'] else ''} against {nxt['opp']}, {'home' if nxt['home'] else 'away'}, {nxt['date']}."
        elif not done:
            status = f"The {rname} against {opp} is not finished: {score} so far."
        elif gf > ga:
            state = "won" if rname == "final" else "in"
            status = f"Won the cup: beat {opp} {score} in the final." if state == "won" else f"Through the {rname} against {opp} ({score}); the next round is not in the data yet."
        elif gf < ga:
            state = "lost" if rname == "final" else "out"
            status = f"Lost the final to {opp} ({score})." if state == "lost" else f"Out in the {rname}: lost to {opp} ({score})."
        else:
            state = "level"
            status = f"Level against {opp} in the {rname} ({score}); extra time and penalties are not in the data."
    elif nxt:
        status = f"No cup match played yet; the first is the {nxt['round']} against {nxt['opp']}, {'home' if nxt['home'] else 'away'}, {nxt['date']}."
    return {"name": ROT_COMP_NAMES.get(comp, "Cup"), "label": season_label(year), "year": year, "rows": rows, "state": state, "status": status, "next": nxt}


def match_today(match_date, world_date):
    """The date to treat as "today" for match-folder data (fixtures, results, tables): the match folder's own date. A partial import (the fixtures
    unit failed) leaves the newest match/<date>/ older than the latest world file; fixtures between the two are neither played nor to come, so
    the world file's date would skip them. In a normal import the two are the same day. Never later than the world file's date."""
    return min(match_date, world_date)


def day_label(d):
    """'2034-08-04' -> '4 Aug 2034'."""
    return f"{int(d[8:10])} {datetime.date.fromisoformat(d):%b} {d[:4]}"


def match_stale(match_date, world_date):
    """None when the match data is as new as the world file; else {"asOf": match date, "game": world date, "text": 'as of 4 Aug 2034 (fixtures not read since)'}."""
    if match_date >= world_date:
        return None
    return {"asOf": match_date, "game": world_date, "text": f"as of {day_label(match_date)} (fixtures not read since)"}


def tactics_page(save_dir, w, cfg, managed, xi_tiles=None):
    """The tactics page's data: how the managed club's team and starters compare with its league, from the latest
    match/<date>/ (written by `import`). None without it."""
    dirs = sorted(d for d in (save_dir / "match").glob("*") if (d / "team_match_stats.csv.gz").exists() and (d / "fixtures.csv.gz").exists()) \
        if (save_dir / "match").is_dir() else []
    files = world_files(save_dir)
    if not dirs or not files:
        return None
    mdir = dirs[-1]
    fx = list(read_gz_rows(mdir / "fixtures.csv.gz", ["competition_id", "stage_id", "date", "season_start_year", "home_team_id", "away_team_id", "home_club_uid",
                                                      "away_club_uid", "home_club_short_name", "away_club_short_name", "home_goals", "away_goals", "played",
                                                      "home_team_slot", "away_team_slot", "round"]))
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
    # Only the first team's matches count: league, playoff, the Danish cup and European competitions are all played under its team id.
    # What a reserve team plays under another id, e.g. the Danish second-team cup (competition 6946: slot 1 of each club, squads of CA ~45),
    # is not the club's, though it sits in fixtures.csv.gz beside the first team's.
    names = {}
    for f in fx:
        names[f["home_club_uid"]], names[f["away_club_uid"]] = f["home_club_short_name"], f["away_club_short_name"]
    played = lambda f: f["played"] == "true" and f["home_goals"] != ""
    league_all = [f for f in fx if f["competition_id"] == comp]
    po_stages = playoff_stages(league_all)
    is_po = lambda f: f["competition_id"] == comp and (f["season_start_year"], f.get("stage_id", "")) in po_stages
    league = [f for f in league_all if not is_po(f)]  # the league proper: not its playoff stage(s)
    po_fx = {}  # {season: the playoff match of the league competition}
    for f in sorted((f for f in league_all if is_po(f)), key=lambda f: f["date"]):
        po_fx[int(f["season_start_year"])] = f
    kind_of = lambda f: ("playoff" if is_po(f) else "league" if f["competition_id"] == comp
                         else "Europe" if f["competition_id"].isdigit() and int(f["competition_id"]) in EURO_NAMES else "cup")  # a display word
    cur_year = max((int(f["season_start_year"]) for f in league if played(f)), default=None)
    if cur_year is None:
        return None
    if all(league_incomplete(league, y) for y in {int(f["season_start_year"]) for f in league if played(f)}):  # nothing usable: say so (below)
        return {"incomplete": [season_label(y) for y in sorted({int(f["season_start_year"]) for f in league if played(f)}, reverse=True)],
                "managed": managed, "date": mdir.name}
    cur_clubs = {u for f in league if int(f["season_start_year"]) == cur_year for u in (f["home_club_uid"], f["away_club_uid"])}

    # Team stats: one row per team per match, joined to fixtures on competition + both teams + date
    team_cols = ["competition_id", "home_team_id", "away_team_id", "date", "team_id", "expected_goals", "shots", "shots_on_target",
                 "possession_percent", "passes_attempted", "passes_completed", "crosses_attempted", "tackles_completed", "corners"]
    stats = {}
    for r in read_gz_rows(mdir / "team_match_stats.csv.gz", team_cols):
        stats.setdefault((r["competition_id"], r["home_team_id"], r["away_team_id"], r["date"]), {})[r["team_id"]] = r

    def match_stats(f):  # (home row, away row), or None when the match's stats weren't kept
        rows = stats.get((f["competition_id"], f["home_team_id"], f["away_team_id"], f["date"]))
        if rows and f["home_team_id"] in rows and f["away_team_id"] in rows and fnum(rows[f["home_team_id"]].get("expected_goals")) is not None and fnum(rows[f["away_team_id"]].get("expected_goals")) is not None:
            return rows[f["home_team_id"]], rows[f["away_team_id"]]
        return None

    _, wrows = read_world(files[-1])
    by_uid = {r["uid"]: r for r in wrows}
    squad = [r for r in wrows if r["club"] == managed]
    # A league that splits into groups (LEAGUE_SPLITS), by the division code the managed club's players carry in the latest world file
    div_code = Counter(r["div"] for r in squad if r.get("div")).most_common(1)
    split_rule = LEAGUE_SPLITS.get(div_code[0][0]) if div_code else None
    split_by_year = {}  # {season: split_state}, for the seasons whose league has the rule's number of clubs
    world_date = files[-1].name[:10]
    game_date = match_today(mdir.name, world_date)  # "today" for the fixtures / results / tables (the match folder's own date when a partial import left it older than the world file)
    stale = match_stale(mdir.name, world_date)

    seasons, poss_by_year, incomplete = [], {}, []  # poss_by_year: {season: {club uid: mean league possession %}}; incomplete: labels of seasons left out
    for year in sorted({int(f["season_start_year"]) for f in league if played(f)}, reverse=True)[:3]:
        if league_incomplete(league, year):  # never show a table built from part of the league
            incomplete.append(season_label(year))
            continue
        acc, table, by_club, played_by = {}, {}, {}, {}  # by_club / played_by: {club uid: its league matches with stats / all played}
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
            for uid, gf, gaa, home in ((f["home_club_uid"], hg, ag, True), (f["away_club_uid"], ag, hg, False)):
                opp = f["away_club_uid" if home else "home_club_uid"]
                x = ms[0 if home else 1] if ms else None
                o = ms[1 if home else 0] if ms else None
                played_by.setdefault(uid, []).append({"date": f["date"], "home": home, "opp_uid": opp, "opp": names.get(opp, opp), "gf": gf, "ga": gaa,
                                                      "xgf": round(fnum(x["expected_goals"]), 2) if x else None, "xga": round(fnum(o["expected_goals"]), 2) if o else None})
            if not ms:
                continue
            h, a = ms
            xph, xpa = poisson_xpts(fnum(h["expected_goals"]), fnum(a["expected_goals"]))
            for uid, gf, gaa, x, o, xp in ((f["home_club_uid"], hg, ag, h, a, xph), (f["away_club_uid"], ag, hg, a, h, xpa)):
                c = acc.setdefault(uid, Counter())
                pts_m = 3 if gf > gaa else 1 if gf == gaa else 0
                opp = f["away_club_uid" if uid == f["home_club_uid"] else "home_club_uid"]
                by_club.setdefault(uid, []).append({"date": f["date"], "home": uid == f["home_club_uid"], "opp_uid": opp, "opp": names.get(opp, opp), "gf": gf, "ga": gaa,
                                                    "xgf": round(fnum(x["expected_goals"]), 2), "xga": round(fnum(o["expected_goals"]), 2),
                                                    "poss": fnum(x["possession_percent"]), "pts": pts_m, "xpts": round(xp, 3)})
                for k, v in (("xpts", xp), ("ptss", pts_m), ("n", 1), ("gf", gf), ("ga", gaa), ("xgf", fnum(x["expected_goals"])), ("xga", fnum(o["expected_goals"])),
                             ("sh", fnum(x["shots"])), ("sha", fnum(o["shots"])), ("sot", fnum(x["shots_on_target"])), ("poss", fnum(x["possession_percent"])),
                             ("pc", fnum(x["passes_completed"])), ("pa", fnum(x["passes_attempted"])), ("cross", fnum(x["crosses_attempted"])),
                             ("tkl", fnum(x["tackles_completed"])), ("corn", fnum(x["corners"])), ("pn", fnum(x["possession_percent"]) is not None)):
                    c[k] += v or 0
        poss_by_year[year] = {uid: c["poss"] / c["pn"] for uid, c in acc.items() if c["pn"]}
        if me not in acc or acc[me]["n"] < TACTICS_MIN_MATCHES:
            continue
        clubs = []
        for uid, c in acc.items():
            n = c["n"]
            vals = {"xgf": c["xgf"] / n, "xga": c["xga"] / n, "xgd": (c["xgf"] - c["xga"]) / n, "gf": c["gf"] / n, "ga": c["ga"] / n,
                    "gxg": (c["gf"] - c["xgf"]) / n, "sh": c["sh"] / n, "sha": c["sha"] / n, "sot": c["sot"] / n, "xgs": c["xgf"] / c["sh"] if c["sh"] else None,
                    "poss": c["poss"] / n, "pass": 100 * c["pc"] / c["pa"] if c["pa"] else None, "cross": c["cross"] / n, "tkl": c["tkl"] / n, "corn": c["corn"] / n}
            clubs.append({"uid": uid, "name": names.get(uid, uid), "n": n, "now": uid in cur_clubs, "me": uid == me,
                          "vals": {k: None if v is None else round(v, 4) for k, v in vals.items()}, "tot": {"gf": c["gf"], "xgf": round(c["xgf"], 2), "xpts": round(c["xpts"], 2), "pts": c["ptss"]}})
        # After a split (LEAGUE_SPLITS) the table is shown by group, as FM does: the title group first, then points, goal difference, goals for within each
        grp, split_info = {}, None
        if split_rule:
            fy = [f for f in league if int(f["season_start_year"]) == year]
            if len({u for f in fy for u in (f["home_club_uid"], f["away_club_uid"])}) == sum(split_rule["groups"]):
                st = split_by_year[year] = split_state(split_rule, fy, played)
                if st["phase"] == "post" and st["groups"]:
                    grp = {u: gi for gi, g in enumerate(st["groups"]) for u in g}
                    split_info = {"after": st["after"], "groups": st["sizes"]}
        standings = sorted(({"uid": u, "name": names.get(u, u), "me": u == me, **t, "pts": 3 * t["w"] + t["d"], **({"grp": grp.get(u, 0)} if grp else {})}
                            for u, t in table.items()), key=lambda t: (t.get("grp", 0), -t["pts"], -(t["gf"] - t["ga"]), -t["gf"]))
        # Post-season: the European playoff (LEAGUE_SPLITS) and, once nothing is left to play, a one-line outcome. `finished` = no league fixture left
        # (the season shown is an older one, or the latest with none unplayed from the game date on) and the playoff, where the league has one, played.
        pending = [f for f in league if int(f["season_start_year"]) == year and not played(f) and f["date"][:10] >= game_date] if year == cur_year else []
        complete = len({t["p"] for t in standings}) == 1  # every club has the same number of matches (an older season may be only partly in the data)
        rule = split_rule if split_info else {}
        po = european_playoff(rule, standings, po_fx.get(year), names, not pending and complete) if rule and complete else None
        finished = complete and not pending and (po is None or po["played"])
        extra = {"finished": finished}
        if po:
            extra["playoff"] = {k: po[k] for k in ("line", "played", "date")} | {"home": names.get(po["home"]), "away": names.get(po["away"]), "winner": names.get(po["winner"])}
        if finished:
            extra["outcome"] = season_outcome(rule, standings, po, names)
        seasons.append({"year": year, "label": season_label(year), "clubs": clubs, "table": standings, **({"split": split_info} if split_info else {}), **extra,
                        **team_form(by_club.get(me, []), standings, acc, me), "_by_club": by_club, "_played": played_by, "_acc": acc})
    if not seasons:
        return {"incomplete": incomplete, "managed": managed, "date": mdir.name} if incomplete else None

    # The match log: the club's latest played matches (league and cup), with xG and possession when the stats were kept
    recent = []
    for f in sorted((f for f in mine if played(f)), key=lambda f: f["date"], reverse=True)[:TACTICS_RECENT]:
        home = f["home_club_uid"] == me
        ms = match_stats(f)
        mx, ox = (ms if home else ms[::-1]) if ms else (None, None)
        hg, ag = int(f["home_goals"]), int(f["away_goals"])
        gf, ga = (hg, ag) if home else (ag, hg)
        xp = poisson_xpts(fnum(mx["expected_goals"]), fnum(ox["expected_goals"]))[0] if ms and kind_of(f) == "league" else None  # the club's expected points from this match's xG
        recent.append({"date": f["date"], "opp": names.get(f["away_club_uid" if home else "home_club_uid"]), "home": home,
                       "gf": gf, "ga": ga, "cup": kind_of(f) != "league", "kind": kind_of(f),
                       "xgf": fnum(mx["expected_goals"]) if mx else None, "xga": fnum(ox["expected_goals"]) if ox else None,
                       "poss": fnum(mx["possession_percent"]) if mx else None,
                       "pts": 3 if gf > ga else 1 if gf == ga else 0, "xpts": None if xp is None else round(xp, 3)})

    # Players: the world file gives each uid's positions and attributes; season rows come from last seasons' history and this season's stats
    # Past the season's 1 July FM has rolled over: player_season_stats then holds the NEW season (nobody has minutes), and the season just played is in the history
    rolled = game_date >= f"{cur_year + 1}-07-01"
    years = {cur_year - 1, *(s["year"] for s in seasons)} - (set() if rolled else {cur_year})
    hist = [r for r in read_gz_rows(mdir / "player_season_history.csv.gz",
                                    ["player_uid", "player_name", "kind", "club_uid", "competition_reference", "season_year", "average_rating",
                                     "rated_appearances", *SUM_COLS])
            if r["season_year"] in {str(y) for y in years}]
    pools = {y: season_pool((r for r in hist if r["season_year"] == str(y)), comp=comp) for y in years}
    if not rolled:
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

    def team_poss(a, year):  # their team's league possession % that season (minutes-weighted over their clubs); None if unknown
        pm = poss_by_year.get(year, {})
        known = [(m, pm[c]) for c, m in a["clubs"].items() if c in pm and m > 0]
        return sum(m * p for m, p in known) / sum(m for m, _ in known) if known else None

    def average(year, group, minutes):  # per stat: (mean, sd, n) over the group's players with the minutes; none under 5 players
        out = {}
        peers = [a for u, a in pools.get(year, {}).items() if groups.get(u) == group and (a["minutes"] or 0) >= minutes]
        for k in PLAYER_GROUPS[group]:
            vs = [v for a in peers if (v := player_stat(a, k, team_poss(a, year))) is not None]
            if len(vs) >= 5:
                m = sum(vs) / len(vs)
                out[k] = (m, math.sqrt(sum((v - m) ** 2 for v in vs) / len(vs)), len(vs))
        return out

    # Starters: the filters page's XI, each with last season's and this season's numbers against their group's league average
    xi = next((t for t in (xi_tiles if xi_tiles is not None else xi_page(save_dir, w, cfg, managed) or []) if t.get("xi")), None)
    avgs = {g: {"last": average(cur_year - 1, g, TACTICS_POOL["last"]), "now": average(cur_year, g, TACTICS_POOL["now"])} for g in PLAYER_GROUPS}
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
            poss = team_poss(a, year) if a else None
            vals = {}
            for k in PLAYER_GROUPS[g]:
                v = player_stat(a, k, poss) if a and mins >= 90 else None
                av = avgs[g][when].get(k)
                z = None
                if v is not None and av and av[1] and mins >= TACTICS_MIN[when]:
                    z = (v - av[0]) / av[1] * (1 if PLAYER_STATS[k][2] == "hi" else -1)
                vals[k] = None if v is None else [round(v, 3), round(av[0], 3) if av else None, None if z is None else round(z, 2)]
            cells[when] = {"min": mins, "vals": vals, "poss": None if poss is None else round(poss, 1)}
        starters.append({"slot": s["slot"], "name": s["player"]["name"], "group": g, "role": (s["roles"] or [""])[0],
                        "ca": int(r["ca"]) if r.get("ca") else None, "pa": int(r["pa"]) if r.get("pa") else None, **cells})

    # Over and under-performers: goals vs xG, assists vs xA, rating vs what a player with the same attribute score usually got,
    # scored on the attributes of that season (the world file nearest its end), not today's
    def best_score(r, attrs):
        sc = weighted({k: int(r[k]) for k in attrs if r.get(k)}, {"GK": w["gk"]} if r["keeper"] else w["outfield"])
        return playable_score(sc, r.get("positions"))[1] if sc else None

    def season_world(year):  # the world file nearest the season's end, from within it or TACTICS_WORLD_LAG days after; None if none
        ds = [f["date"] for f in league if f["season_start_year"] == str(year)]
        nxt = [f["date"] for f in league if f["season_start_year"] == str(year + 1)]
        if not ds and not nxt:
            return None
        end = datetime.date.fromisoformat(max(ds) if ds else min(nxt))
        lo = datetime.date.fromisoformat(min(ds)) if ds else end - datetime.timedelta(days=365)
        dated = [(datetime.date.fromisoformat(p.name[:10]), p) for p in files]
        cands = [(d, p) for d, p in dated if lo <= d <= end + datetime.timedelta(days=TACTICS_WORLD_LAG)]
        return min(cands, key=lambda dp: abs((dp[0] - end).days))[1] if cands else None

    perf, perf_src = {}, {}
    for s in seasons:
        pool = pools.get(s["year"], {})
        wf = season_world(s["year"])
        perf_src[s["year"]] = wf.name[:10] if wf else None
        y_attrs, y_rows = ([], []) if not wf else read_world(wf) if wf == files[-1] else read_world_uids(wf, pool)  # an older file: only this season's players
        y_uid = by_uid if wf == files[-1] else {r["uid"]: r for r in y_rows}
        pts = [(best_score(y_uid[u], y_attrs), a["rating"], bool(y_uid[u]["keeper"])) for u, a in pool.items()
               if u in y_uid and a["rating"] and (a["minutes"] or 0) >= TACTICS_RELIABLE]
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
            k, then = bool(r["keeper"]), y_uid.get(r["uid"])
            score = best_score(then, y_attrs) if then else None
            rows.append({"name": r["name"], "keeper": k, "min": int(a["minutes"]), "goals": a["goals"], "xg": a["expected_goals"],
                         "assists": a["assists"], "xa": a["expected_assists"], "rating": a["rating"], "score": score,
                         "exp": fits[k][0] + fits[k][1] * score if score is not None and k in fits else None,
                         "ca": int(r["ca"]) if r.get("ca") else None, "pa": int(r["pa"]) if r.get("pa") else None})
        perf[s["year"]] = rows

    top = seasons[0]
    last_year = max(int(f["season_start_year"]) for f in league)
    new_clubs = ({u: names.get(u, u) for f in league if int(f["season_start_year"]) == last_year for u in (f["home_club_uid"], f["away_club_uid"])}
                 if last_year > top["year"] else None)
    opponents = opponent_report(top, me, mine, comp, played, pools.get(top["year"], {}), groups, poss_by_year.get(top["year"], {}),
                                TACTICS_POOL["now" if top["year"] == cur_year else "last"], game_date, kind_of,
                                off_season=game_date >= f"{top['year'] + 1}-07-01",
                                numbers_from=top["label"] if max(int(f["season_start_year"]) for f in league) > top["year"] else None,
                                new_clubs=new_clubs)
    # Europe: the league-phase table and its simulation, the knockout tie, the next European opponent (europe_report); the opponent tile shows him
    # when the very next match is European
    upcoming = sorted((f for f in mine if not played(f) and f["date"][:10] >= game_date), key=lambda f: (f["date"], f["home_club_uid"]))
    # the game date's season (July start) when the European competition has fixtures in it (July qualifiers come before any league match), else
    # the latest played league season
    gy = int(game_date[:4]) if int(game_date[5:7]) >= 7 else int(game_date[:4]) - 1
    # In a new season (game date past 1 July, the league's last played season older) only the new season's Europe counts: its league phase, else a
    # qualifying tie. A finished European run of the season before is then a one-line note (`old`), never the main tile.
    ey = max(gy, cur_year)
    europe = (europe_report(mdir, fx, me, managed, names, wrows, game_date, comp, ey, upcoming)
              or europe_qualifying(mdir, fx, me, managed, names, wrows, game_date, comp, ey, upcoming))
    if europe is None and ey > cur_year:
        last = europe_report(mdir, fx, me, managed, names, wrows, game_date, comp, cur_year, upcoming)
        if last:
            europe = {"mode": "old", "name": last["name"], "label": last["label"], "text": europe_last_text(last)}
    if europe and europe.get("scout") and europe["scout"]["first"]:
        opponents["euro"] = europe["scout"]
    # Competitions: each match's kind (league / europe / cup), the next fixture of each kind from the game date, and the cup tile (cup_report)
    kinds = competition_kinds(fx, mine, comp)
    _LP_CACHE.clear()
    comps = {}
    for f in upcoming:
        k = kinds.get(f["competition_id"])
        if k and k not in comps:
            home = f["home_club_uid"] == me
            opp = f["away_club_uid"] if home else f["home_club_uid"]
            comps[k] = {"kind": k, "ko": k == "europe" and europe_ko(fx, kinds, f), "comp": ROT_COMP_NAMES.get(f["competition_id"], COMP_KIND_NAMES[k]) if k != "league" else "League", "date": f["date"][:10], "home": home,
                        "opp": names.get(opp, opp), "round": f["round"].replace("_", " ") if f["round"] not in ("", "unknown") else ""}
    cup = cup_report(mine, kinds, names, match_stats, me, game_date, [gy, cur_year] if gy > cur_year else [cur_year])
    # Season projection: the rest of this season's league fixtures, simulated (see season_projection). None once the season is over
    # (no league fixture left and the playoff, if the league has one, played): the table then carries the outcome line instead.
    proj = None
    if top["year"] == cur_year and not top["finished"]:
        cur = [f for f in league if int(f["season_start_year"]) == cur_year]
        todo = [(f["home_club_uid"], f["away_club_uid"]) for f in sorted(cur, key=lambda f: (f["date"], f["home_club_uid"]))
                if not played(f) and f["date"][:10] >= game_date and f["home_club_uid"] in cur_clubs and f["away_club_uid"] in cur_clubs]
        strength, prior, mean_h, mean_a, means, own_n, _ = projection_inputs(league, played, match_stats, cur_year, cur_clubs,
                                                                           next((x for x in seasons if x["year"] == cur_year - 1), None), top["label"])
        sstate = split_by_year.get(cur_year)
        pl = None  # the European playoff, where the league has one: places 1..direct qualify, plus the playoff winner
        if sstate and split_rule and split_rule.get("playoff"):
            pf = po_fx.get(cur_year)
            pl = {"direct": split_rule["europe_direct"], "fixture": None}
            if pf:
                pl["fixture"] = {"home": pf["home_club_uid"], "away": pf["away_club_uid"], "played": played(pf),
                                 "winner": (pf["home_club_uid"] if int(pf["home_goals"]) > int(pf["away_goals"]) else pf["away_club_uid"] if int(pf["home_goals"]) < int(pf["away_goals"]) else None) if played(pf) else None}
        if (todo or sstate) and own_n:
            per_club = Counter(u for f in cur for u in (f["home_club_uid"], f["away_club_uid"]))
            proj = season_projection(sorted(cur_clubs), names, {t["uid"]: (t["p"], t["pts"], t["gf"] - t["ga"], t["gf"]) for t in top["table"]},
                                     strength, mean_h, mean_a, todo, game_date, me, split=sstate, playoff=pl, prior=prior)
            if proj["left"]:
                proj |= {"label": top["label"], "date": game_date, "perClub": [min(per_club.values()), max(per_club.values())], "n": len(cur_clubs),
                         "split": proj.get("split"), "note": projection_note(proj, managed),
                         "prior": bool(prior), "meansFrom": means}
                if sstate and not proj["split"]:
                    proj["caveat"] = "The league has split into groups but the groups could not be told from the data, so this is a straight table."
            else:
                proj = None
    # The season after the one shown (fixtures released, or not yet), once that one is over; see next_season
    nxt = next_season(league, played, match_stats, names, me, game_date, top, split_rule, po_fx)
    if stale and nxt and nxt.get("basis"):  # the new-season tab shows `basis` where the at-a-glance notes are not
        nxt["basis"] = f"Match data {stale['text']}. " + nxt["basis"]
    for s in seasons:  # the per-club working tables are not for the page
        for k in ("_by_club", "_played", "_acc"):
            s.pop(k, None)

    # Three plain-English observations about the latest season shown (more is on the page's other tiles)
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
    gx = mec["tot"]["gf"] - mec["tot"]["xgf"]
    notes.append(f"{mec['tot']['gf']} goals scored from {mec['tot']['xgf']:.1f} xG ({gx:+.1f} over {mec['n']} matches). " +
                 ("Finishing is above the chances created, which often fades." if gx >= 3 else "Finishing is below the chances created: some goals may be due." if gx <= -3
                  else "Finishing is in line with the chances created."))
    pos_in_table = next(i for i, t in enumerate(top["table"], 1) if t["me"])
    rd, _ = rank("xgd")
    notes.append(f"Table position {ordinal(pos_in_table)} of {len(top['table'])}; {ordinal(rd)} of {n} on xG difference, so " +
                 ("results are better than the chances suggest." if pos_in_table < rd - 1 else "results are worse than the chances suggest." if pos_in_table > rd + 1
                  else "results match the chances."))
    tac = None
    if (mdir / "tactics.json").exists():
        mine_t = [t for t in json.loads((mdir / "tactics.json").read_text(encoding="utf-8")) if t.get("club_uid") == me]
        tused = cfg.get("tactic_used")  # the tactic the XI is built from (apply_tactic); else the club's first stored one
        tac = next((t for t in mine_t if tused and t["name"] == tused and str(t.get("team_slot", "0")) == "0"), None) or next(iter(mine_t), None)
    if stale:  # the tactics page's at-a-glance list opens with it
        notes.insert(0, f"Match data {stale['text']}: the tables, projection and next matches are from then, not from the game date ({day_label(stale['game'])}).")
    return {"managed": managed, "date": mdir.name, **({"stale": stale} if stale else {}), "curLabel": season_label(cur_year), "lastLabel": season_label(cur_year - 1),
            "curN": sum(1 for f in league if played(f) and int(f["season_start_year"]) == cur_year and me in (f["home_club_uid"], f["away_club_uid"])),
            "tactic": {"name": tac["name"], "style": tac["style"], "mentality": tac["mentality"]} if tac else None,
            "metrics": [{"key": k, "label": l, "tip": t, "better": b, "dec": d} for k, l, t, b, d in TEAM_METRICS],
            "stats": {k: {"label": l, "tip": t, "better": b, "dec": d} for k, (l, t, b, d) in PLAYER_STATS.items()},
            "groups": {g: {"name": GROUP_NAMES[g], "stats": ks} for g, ks in PLAYER_GROUPS.items()},
            "min": TACTICS_MIN, "pool": TACTICS_POOL, "perfMin": TACTICS_PERF_MIN, "reliable": TACTICS_RELIABLE, "possAdj": list(TACTICS_POSS_ADJ),
            "perfSrc": {str(y): d for y, d in perf_src.items()}, "incomplete": incomplete,
            "opp": opponents, "europe": europe, "cup": cup, "comps": comps, "priority": competition_priority(cfg), "proj": proj, "next": nxt, "seasons": seasons, "recent": recent, "starters": starters, "perf": {str(y): v for y, v in perf.items()}, "notes": notes}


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


CONTRACT_ALERT_DAYS = 366  # the squad's contract alerts: contracts ending within a year of the latest world file


def contract_alerts(save_dir, managed, squad_rows, xi=None):
    """Squad page, extras.squad.top: one tile of the club's own players (out on loan too; loan-ins have their parent club's contract)
    whose contract ends within a year, soonest first, with a short hint. [] = none."""
    scores = sorted(r["score"] for r in squad_rows if r.get("score") is not None)
    median = scores[len(scores) // 2] if scores else None
    bar = squad_bar(squad_rows, xi)  # the best XI's weakest starter's CA
    out = []
    for r in squad_rows:
        days = r.get("cdays")
        if days is None or days > CONTRACT_ALERT_DAYS or r.get("loan") == "in" or r.get("leaving"):
            continue
        age, ca, pa = r["age"], r.get("ca"), r.get("pa")
        hint = None
        sc = r.get("score")
        if r.get("loan") == "out":
            where, order = (f"on loan at {r['at']}" if r.get("at") else "on loan"), 1
        elif r.get("team") or (r.get("tslot") or 0) > 0 or STATUS_GROUP.get(r.get("wstatus"), "") == "young":
            where, order = "youth / reserves", 2
        else:
            where, order = "first team", 0
        if age >= 29 and median is not None and sc is not None:
            hint = "let go?" if sc < median else "renew short"
        elif bar is not None and ca is not None and pa is not None:
            hint = ("renew: could start" if ca >= bar - 3 else "renew: top prospect" if pa >= bar + 15
                    else "renew if cheap" if pa >= bar else "let go")
        out.append({"name": r["name"], "age": age, "ca": ca, "pa": pa, "best": r.get("best"), "score": r.get("score"), "end": r["cend"],
                    "months": round(max(days, 0) / 30.4375, 1), "hint": hint, "where": where, "order": order})
    if not out:
        return []
    out.sort(key=lambda x: (x["order"], x["months"], x["name"]))  # first team, then out on loan, then youth / reserves; the most urgent first within each
    return [{"kind": "contracts", "pos": "Contracts running out", "n": len(out), "rows": out, "soon": sum(1 for x in out if x["months"] <= 6),
             "sub": f"contracts ending within 12 months of the latest save: first team, then out on loan, then youth / reserves, soonest first in each; hints against the XI's CA bar" + (f" ({bar})" if bar is not None else "")}]


def squad_world_info(save_dir, managed, rows):
    """Sets cend (contract end date), contract (months left), cdays (days from the latest world file's date), ca, pa, at (the club a loaned-out player is at),
    wstatus / status (the label) / statusRank, and warn (warnings()) on the squad's rows from the latest world file, matched like world_positions (name and club; a player out on loan: loan_from)."""
    files = world_files(save_dir)
    if not files or not rows:
        return None
    game = files[-1].name[:10]
    names = {r["name"] for r in rows}
    found = {}
    named = read_world_named(files[-1], names)
    for x in (read_world(files[-1])[1] if named is None else named):
        if x["name"] in names:
            if x["club"] == managed:
                found[x["name"], managed] = x
            elif x.get("loan_from") == managed:
                found.setdefault((x["name"], "loan"), x)
    for r in rows:
        x = found.get((r["name"], managed)) if r.get("loan") != "out" else found.get((r["name"], "loan"))
        x = x or found.get((r["name"], managed)) or found.get((r["name"], "loan"))
        if x is None:
            continue
        r["cend"], r["cdays"] = x.get("contract_end") or None, days_left(x, game)
        r["contract"] = None if r["cdays"] is None else round(r["cdays"] / 30.4375, 1)  # months left: the Contract column's value
        r["ca"], r["pa"] = (int(x["ca"]) if x.get("ca") else None), (int(x["pa"]) if x.get("pa") else None)
        r["at"], r["wstatus"] = (x["club"] if x["club"] != managed else None), x.get("status")
        r["status"] = STATUS_LABELS.get(x.get("status"))
        r["statusRank"] = STATUS_ORDER.index(r["status"]) if r["status"] else None
        r["warn"] = warnings(x)  # hidden-attribute flags (injury-prone / inconsistent), shown by the name
        r.update(foot_fields(x))  # preferred foot pill (fcode, ftip)
        lv = leaving(x, game) if x["club"] == managed else None  # (a loan-in too: his own agreed move, from the contract chain, to a club other than yours)
        if lv and lv[0] == managed:
            lv = None
        r["leaving"] = f"{lv[0]}, {lv[1]}" if lv else None  # sold, the move has not started: shown with a "leaving" tag, left out of the XI, cover, alerts and plans
        r["uid"] = int(x["uid"])  # the history overlay's shard and season stats are keyed by it
        r["_grow"] = (x.get("professionalism"), x.get("ambition"))  # for squad_projections (taken off again there)
        # team_slot: his registered team in the club's team list (0 first team); out on loan: the borrower's team, so -1 (not the club's own)
        r["tslot"] = -1 if x["club"] != managed else int(x["team_slot"]) if x.get("team_slot", "") != "" else None
    return None


def squad_teams(cfg, rows, noun="players", first_note=""):
    """The squad page's team selector: [{slot, label, title, n}] for the first team, each other team the squad holds players in
    (named by save.toml's `team_names`, a table of slot -> name, else "Team <slot+1>"), then out on loan (slot -1); [] when the
    latest world file has no team_slot (before the first import with it) or the squad is all in one team. Also puts a non-first
    team's label on each row as `team` (the green tag by the name) unless a youth screen already tagged him. The staff page uses it too
    (`noun="staff"`: its rows are the club's staff with a `tslot`; `first_note` explains what slot 0 holds)."""
    names = {}
    for k, v in (cfg.get("team_names") or {}).items():
        try:
            names[int(k)] = v
        except (TypeError, ValueError):
            print(f"warning: save.toml team_names key {k!r} is not a whole number (the team's slot): skipped")
    held = {}
    for r in rows:
        if r.get("tslot") is not None:
            held.setdefault(r["tslot"], []).append(r)
    if len(held) < 2:
        return []
    out = []
    for slot in sorted(held, key=lambda k: (k == -1, k)):
        label = "Out on loan" if slot == -1 else names.get(slot, "First team" if slot == 0 else f"Team {slot + 1}")
        ages = [int(r["age"]) for r in held[slot] if r.get("age") not in (None, "")]
        title = ("players out on loan (their team at the lending club isn't in the save)" if slot == -1
                 else f"{label}: {len(held[slot])} {noun}" + (f" ({first_note})" if slot == 0 and first_note else "") + (f", aged {min(ages)}-{max(ages)}" if ages else "")
                 + ("" if slot == 0 or slot in names else f". Name it with team_names = {{ {slot} = \"U19\" }} in save.toml"))
        out.append({"slot": slot, "label": label, "title": title, "n": len(held[slot])})
        if slot > 0:
            for r in held[slot]:
                r["team"] = r.get("team") or label
    return out


def season_end(game):
    """The 30 June that ends the season `game` (YYYY-MM-DD) is in: this year's up to June, next year's from July."""
    d = datetime.date.fromisoformat(game)
    return f"{d.year + (d.month > 6)}-06-30"


def loan_tiles(save_dir, managed):
    """Plan page: a tile of the club's players out on loan (how they're doing). [] with none."""
    files = world_files(save_dir)
    if not files:
        return []
    num = lambda v: int(v) if v not in (None, "") else None
    attrs, rows = read_world(files[-1])
    game = files[-1].name[:10]
    end = season_end(game)
    out = [r for r in rows if r.get("loan_from") == managed and r.get("club") != managed]
    since = {}  # uid -> (date of the earliest file with him on this loan, his CA then, whether it started before the first file)
    pending = {r["uid"]: r["club"] for r in out}
    for i in range(len(files) - 2, -1, -1):  # newest to oldest: walk back while he's still on the same loan
        if not pending:
            break
        here = {r["uid"]: r for r in read_world_uids_shared(files[i], pending)[1]}  # the rows asked for stay, never a whole file: only the latest file stays in memory
        for uid, club in list(pending.items()):
            o = here.get(uid)
            if o is not None and o.get("loan_from") == managed and o.get("club") == club:
                c0 = num(o.get("ca"))  # files before 2030-08-23 have no CA: the earliest one that does
                since[uid] = (files[i].name[:10], c0 if c0 is not None else since.get(uid, (0, None))[1], i == 0)
            else:
                del pending[uid]
    tile_rows = []
    for r in out:
        ca, pa, mins = num(r.get("ca")), num(r.get("pa")), num(r.get("minutes"))
        start, ca0, first = since.get(r["uid"], (game, ca, False))
        change = ca - ca0 if ca is not None and ca0 is not None else None
        if (mins or 0) >= YOUTH_LOAN_MINUTES or (change is not None and change >= 2):
            verdict = "working"
        elif (mins or 0) < 270:
            verdict = "few minutes"
        else:
            verdict = "check"
        cend = r.get("contract_end") or None
        tile_rows.append({"name": r["name"], "age": num(r.get("age")), "ca": ca, "pa": pa, "club": r["club"], "div": r.get("div") or "",
                          "mins": mins, "rating": float(r["rating"]) if r.get("rating") else None, "change": change,
                          "since": f"at least since {start}" if first else f"since {start}" if start != game else "this import", "cend": cend,
                          "early": bool(cend and cend < end),  # ends before the season does (the world file has no separate loan end: this is the end it holds)
                          "verdict": verdict})
    tile_rows.sort(key=lambda x: -(x["pa"] or 0))
    if not tile_rows:
        return []
    return [{"kind": "loans", "pos": "Out on loan", "n": len(tile_rows), "rows": tile_rows, "seasonEnd": end,
             "sub": "your players on loan elsewhere, from the latest save: minutes and rating this season, and how his current ability (CA) has changed since the loan began "
                    "(working: 450+ minutes or CA up 2+; few minutes: under 270; check: in between)"}]


TREND_WINDOWS = (90, 365)  # days: the trend tile compares the latest world file with the one nearest each of these before it
TREND_RISERS = 8  # risers shown (by best-score change over the longest window, then CA change)
TREND_FALLERS = 5  # fallers shown
TREND_CHANGES = 3  # attributes named in a row's Changes text, biggest moves first (the history overlay has the full list)
TREND_MIN_SPAN = 180  # days: when even the longest window reaches back less than this, the windows would repeat each other: only the longest shows
DECLINE_AGE = 29  # decline watch: players this old or older...
DECLINE_CA = -2  # ...whose CA changed by this much or more (down) over the longest window...
DECLINE_SCORE = -0.2  # ...or whose best score did
DECLINE_SELL_MONTHS = 12  # more than this left on the contract: sell while the value holds; else let it run down
_TREND_CACHE = {}  # one entry: (key, result). The key holds every world file's name, size and checksum, so `watch` rebuilds after an import


def _world_has_ca(path):
    """True if world file `path` has a `ca` column (files from before 2030-08-23 don't)."""
    import gzip
    with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        return "ca" in next(csv.reader(f), [])


def _trend_rows(save_dir, w, managed, squad):
    """(windows, rows) for trend_tiles / decline_tiles, or None with fewer than 2 world files. windows: [{"key", "date", "days",
    "label", "short", "caDate"}], oldest-reaching last, one per distinct reference file. rows: the managed club's players (its squad by name,
    plus its own out on loan; loan-ins flagged) with CA, best position and score now, and per window dCA / dScore; "chg" over the longest.
    dCA is against caDate: the window's file, or when that has no CA the oldest file after it that has."""
    files = world_files(save_dir)
    key = (str(save_dir), managed, tuple(tuple(file_fp(p)) for p in files),
           tuple(sorted(r["name"] for r in squad)), repr(w.get("outfield")), repr(w.get("gk")))
    if _TREND_CACHE.get("key") == key:
        return _TREND_CACHE["res"]
    _TREND_CACHE.clear()
    if len(files) < 2:
        _TREND_CACHE.update(key=key, res=None)
        return None
    when = lambda p: datetime.date.fromisoformat(p.name[:10])
    now = when(files[-1])
    windows, refs, ca_refs = [], {}, {}
    for days in TREND_WINDOWS:  # the newest file at least `days` old; else the oldest (said so in the label)
        ref = next((p for p in reversed(files[:-1]) if (now - when(p)).days >= days), files[0])
        if ref in refs:
            continue
        span = (now - when(ref)).days
        refs[ref] = f"w{len(windows)}"
        ca_ref = ref if _world_has_ca(ref) else next((p for p in files[files.index(ref) + 1:-1] if _world_has_ca(p)), None)
        ca_refs[refs[ref]] = ca_ref
        windows.append({"key": refs[ref], "date": when(ref).isoformat(), "days": span, "caDate": when(ca_ref).isoformat() if ca_ref else None,
                        "short": f"{span}d" if span < 60 else f"{span / 30.4375:.0f}mo" if span < 700 else f"{span / 365.25:.1f}y",
                        "label": f"since {when(ref).isoformat()} ({span} days" + ("" if span >= days else f"; no import {days} days back yet") + ")"})
    if len(windows) > 1 and windows[-1]["days"] < TREND_MIN_SPAN:  # e.g. 95 and 143 days: near-identical columns, so just the longest
        windows = windows[-1:]
        refs = {p: k for p, k in refs.items() if k == windows[0]["key"]}
        ca_refs = {k: v for k, v in ca_refs.items() if k == windows[0]["key"]}
    attrs_now, latest = read_world(files[-1])
    names = {r["name"] for r in squad}
    mine = [r for r in latest if (r["club"] == managed and (not names or r["name"] in names)) or r.get("loan_from") == managed]
    uids = {r["uid"] for r in mine}

    def scored(r, attrs, pos):  # (ca, best position, score): score as set_best does (raw × familiarity, playable positions only)
        a = {k: int(r[k]) for k in attrs if r.get(k)}
        groups = {"GK": w["gk"]} if r.get("keeper") else w["outfield"]
        s = weighted(a, groups)
        best, top = (playable_score(s, pos)[:2] if s else (None, None))
        return (int(r["ca"]) if r.get("ca") else None), best, top, a

    out = {}
    for r in mine:
        ca, best, s, a = scored(r, attrs_now, r.get("positions") or None)
        out[r["uid"]] = {"name": r["name"], "age": int(r["age"]), "ca": ca, "pa": int(r["pa"]) if r.get("pa") else None, "best": best,
                         "score": s, "loanIn": bool(r.get("loan_from")) and r["club"] == managed,
                         "loanOut": r.get("loan_from") == managed, "at": r["club"] if r.get("loan_from") == managed else None,
                         "value": float(r["value"]) if r.get("value") else None, "cend": r.get("contract_end") or None,
                         "cdays": (datetime.date.fromisoformat(r["contract_end"]) - now).days if r.get("contract_end") else None,
                         "_pos": r.get("positions") or None, "_a": a}
    for ref, k in refs.items():
        attrs_old, old = read_world_uids_shared(ref, uids)
        for r in old:
            o = out.get(r["uid"])
            if o is None:
                continue
            ca, _, s, a = scored(r, attrs_old, o["_pos"])  # his current positions, so only attributes move the score
            o[k] = {"ca": None if ca is None or o["ca"] is None or ca_refs[k] != ref else o["ca"] - ca,
                    "score": None if s is None or o["score"] is None else o["score"] - s}
            if k == windows[-1]["key"]:
                d = sorted(((n, o["_a"][n] - v) for n, v in a.items() if n in o["_a"] and o["_a"][n] != v),
                           key=lambda kv: (-abs(kv[1]), -kv[1], kv[0]))
                o["chg"] = " ".join(f"{'+' if v > 0 else '−'}{abs(v)} {n}" for n, v in d[:TREND_CHANGES]) + \
                    (f" (+{len(d) - TREND_CHANGES} more)" if len(d) > TREND_CHANGES else "")
    ref_of = {k: p for p, k in refs.items()}
    for k, ca_ref in ca_refs.items():  # the window's file has no CA: CA from the oldest later file that has (read_world_uids_shared reuses rows already read)
        if ca_ref is None or ca_ref == ref_of.get(k):
            continue
        for r in read_world_uids_shared(ca_ref, uids)[1]:
            o = out.get(r["uid"])
            if o is not None and o.get(k) and r.get("ca") and o["ca"] is not None:
                o[k]["ca"] = o["ca"] - int(r["ca"])
    rows = []
    for o in out.values():
        o.pop("_pos"), o.pop("_a")
        o.setdefault("chg", None)
        rows.append(o)
    res = (windows, rows)
    _TREND_CACHE.update(key=key, res=res)
    return res


def _trend_key(win):
    """Sort key over window `win`: best-score change, then CA change (missing = 0)."""
    return lambda o: ((o.get(win) or {}).get("score") or 0, (o.get(win) or {}).get("ca") or 0)


def trend_tiles(save_dir, w, managed, squad):
    """Plan page: risers and fallers among the managed club's players (squad + own out on loan), CA and best-score change
    against the world files nearest TREND_WINDOWS days before the latest, ranked over the longest window. [tile]"""
    res = _trend_rows(save_dir, w, managed, squad)
    if res is None:
        return [{"kind": "trends", "pos": "Risers and fallers", "windows": [], "risers": [], "fallers": [],
                 "note": "Trends appear after more imports: they compare the latest import with earlier ones."}]
    windows, rows = res
    long = windows[-1]["key"]
    has = [o for o in rows if o.get(long)]
    ranked = sorted(has, key=_trend_key(long), reverse=True)
    risers = [o for o in ranked if _trend_key(long)(o) > (0, 0)][:TREND_RISERS]

    def fell(o):  # an actual drop: CA down 1+, or best score down 0.2+ with CA not up (a teenager whose CA rose isn't falling)
        d = o[long]
        return (d["ca"] is not None and d["ca"] <= -1) or (d["score"] is not None and d["score"] <= -0.2 and not (d["ca"] or 0) > 0)
    fallers = [o for o in reversed(ranked) if fell(o) and o not in risers][:TREND_FALLERS]
    ca_note = [f"CA change since {x['caDate']} (the {x['date']} import has no CA)" if x["caDate"] else f"no CA in the {x['date']} import"
               for x in windows if x["caDate"] != x["date"]]
    return [{"kind": "trends", "pos": "Risers and fallers", "windows": windows, "risers": risers, "fallers": fallers, "n": len(has),
             "sub": "; ".join(x["label"] for x in windows) + ". Score: best position (playable), FM's 1–20 scale; ranked on the longest window"
                    + "".join(f". {t}" for t in ca_note)}]


def decline_tiles(save_dir, w, managed, squad):
    """Plan page: own players aged DECLINE_AGE+ whose CA or best score fell (DECLINE_CA / DECLINE_SCORE) over the longest
    window, with contract and a hint. [] if none."""
    res = _trend_rows(save_dir, w, managed, squad)
    if res is None:
        return []
    windows, rows = res
    win = windows[-1]
    gm = growth_model(save_dir)
    out = []
    for o in rows:
        d = o.get(win["key"])
        if o["loanIn"] or o["age"] < DECLINE_AGE or not d:
            continue
        if not ((d["ca"] is not None and d["ca"] <= DECLINE_CA) or (d["score"] is not None and d["score"] <= DECLINE_SCORE)):
            continue
        months = None if o["cdays"] is None else o["cdays"] / 30.4375
        hint = ("let contract run down" if months is not None and months <= DECLINE_SELL_MONTHS
                else "sell while value holds" if o["value"] and months is not None else None)
        pr = project_ca({"age": o["age"], "ca": o["ca"], "pa": o["pa"], "prof": None, "amb": None, "mom": None}, gm, 12) if o.get("ca") and o.get("pa") else None
        out.append({**o, "dca": d["ca"], "dscore": d["score"], "hint": hint, "exp": pr and {"ca": pr[1], "lo": pr[0], "hi": pr[2]}})
    out.sort(key=lambda o: (o["dscore"] or 0, o["dca"] or 0))
    return [{"kind": "decline", "pos": "Decline watch", "rows": out, "window": win, "falls": [],
             "empty": f"No one {DECLINE_AGE}+ declining since {win['date']}",
             "sub": f"aged {DECLINE_AGE}+, CA {DECLINE_CA} or worse or best score {DECLINE_SCORE} or worse, {win['label']}; Next 12m: the CA the growth model expects "
                    f"(10th percentile on hover)"}]


FALL_AGE = 30  # expected falls: starters this old or older...
FALL_MONTHS = 12  # ...whose median projected CA this many months ahead is below their cover's or the XI's weakest other starter's


def _plus_months(iso, months):
    """'2032-01-08' + 12 months = '2033-01-08' (a 29 Feb falls back to 28 Feb)."""
    d = datetime.date.fromisoformat(iso)
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    day = d.day
    while True:
        try:
            return datetime.date(y, m + 1, day).isoformat()
        except ValueError:
            day -= 1


def squad_projections(rows, gm):
    """Puts `proj` ({"12": [p10, p50, p90], "24": [...]}: project_ca) on each squad row that has an age, CA and PA, for the history overlay's Ability
    chart, and takes the `_grow` helper off every row."""
    for r in rows:
        pa_, am_ = r.pop("_grow", (None, None))
        if r.get("uid") is None or not r.get("age") or r.get("ca") is None or r.get("pa") is None:
            continue
        inp = {"age": int(r["age"]), "ca": r["ca"], "pa": r["pa"], "prof": int(pa_) if pa_ else None, "amb": int(am_) if am_ else None, "mom": gm["mom"].get(str(r["uid"]))}
        r["proj"] = {str(m): list(project_ca(inp, gm, m)) for m in (12, 24)}


def expected_falls(trends, xi, gm, game):
    """Puts `falls` on the decline watch tile: the best XI's starters aged FALL_AGE+ whose median CA FALL_MONTHS ahead (project_ca) is below
    their cover's (projected the same way) or below the CA now of the XI's weakest other starter, before any actual drop shows. Rows: name,
    age, slot, ca, exp (p50), lo (p10), why, date. Returns `trends` (the tile changed in place); a no-op without a decline tile or an XI."""
    tile = next((t for t in trends or [] if t.get("kind") == "decline"), None)
    xt = next((t for t in xi or [] if t.get("xi")), None)
    if tile is None or xt is None or not gm or not game:
        return trends
    inp = lambda p: {"age": p["age"], "ca": p["ca"], "pa": p["pa"], "prof": None, "amb": None, "mom": None} if p and p.get("age") and p.get("ca") and p.get("pa") else None
    starters = [s for s in xt["slots"] if s.get("player")]
    falls = []
    for s in starters:
        p = s["player"]
        if p.get("age") is None or p["age"] < FALL_AGE or not inp(p):
            continue
        lo, mid, hi = project_ca(inp(p), gm, FALL_MONTHS)
        others = [o["player"]["ca"] for o in starters if o is not s and o["player"].get("ca") is not None]
        why = None
        b = s.get("backup")
        bp = project_ca(inp(b), gm, FALL_MONTHS) if b and inp(b) else None
        if bp and mid < bp[1]:
            why = f"below his cover {b['name']} (CA {bp[1]} by then)"
        elif others and mid < min(others):
            why = f"below the XI's weakest other starter (CA {min(others)} now)"
        if why:
            falls.append({"name": p["name"], "age": p["age"], "slot": s["slot"], "ca": p["ca"], "pa": p["pa"], "exp": mid, "lo": lo, "why": why,
                          "date": _plus_months(game, FALL_MONTHS)})
    falls.sort(key=lambda f: (f["exp"] - f["ca"], f["name"]))
    tile["falls"] = falls
    return trends


def decision_strip(tiles):
    """The plan page's top strip: how many of the youth pathway are ready to promote, close, or for a loan, how many loans are
    working, how many players are declining, each linking to its tile. [] without a youth tile (no XI): the other tiles then stand alone."""
    youth = next((t for t in tiles if t.get("youth")), None)
    if youth is None:
        return []
    loans = next((t for t in tiles if t.get("kind") == "loans"), None)
    decline = next((t for t in tiles if t.get("kind") == "decline"), None)
    c = youth.get("counts") or {}
    items = [{"n": c.get("ready", 0), "text": "ready to promote", "to": "youth"}, {"n": c.get("likely", 0), "text": "likely within 2 years", "to": "youth"},
             {"n": c.get("cover", 0), "text": "cover now (no path)", "to": "youth"}, {"n": c.get("loan", 0), "text": "no first-team path for 2 years", "to": "youth"},
             {"n": sum(r["verdict"] == "working" for r in loans["rows"]) if loans else 0, "text": "loans working", "to": "loans" if loans else None},
             {"n": len(decline["rows"]) if decline else 0, "text": "declining", "to": "decline" if decline else None}]
    return [{"kind": "decision", "items": items}]


# --- the decision brief: the squad page's first tile ("what should I do now?"), made only from tiles the build already has ---

BRIEF_MIN_GAIN = 0.5  # a signing is worth a line when he beats the weakest starter of his slot group by this much
BRIEF_LINES = 7  # at most this many lines
BRIEF_LINKS = {  # where each line's evidence is (page, tile id); the one place to change when pages move
    "money": "finance.html", "contracts": "plan.html", "signings": "signings.html", "summer": "signings.html#t-summer", "youth": "plan.html#t-youth",
    "decline": "plan.html#t-decline", "staff": "staff.html#t-vacancies", "league": "tactics.html#league", "europe": "tactics.html#europe", "cup": "tactics.html#cup",
    "next": "tactics.html#opp"}

BRIEF_LABELS = {"money": "wage room", "contracts": "best XI", "signings": "signings", "summer": "window plan", "youth": "youth pathway", "decline": "decline watch",
                "staff": "vacancies", "league": "league", "europe": "Europe", "cup": "cup", "next": "opponent"}  # the link's text


def europe_qualifier_line(eu):
    """The brief's Europe line for a qualifying tie: '<competition> qualifier v <club> (21 / 28 Jul): 58% to go through; ...' and the two clubs' best-11 CA."""
    t = eu["tie"]
    ds = [l["date"] for l in t["legs"]]
    first, rest = _brief_date(ds[0]).split(), [_brief_date(d).split() for d in ds[1:]]
    if rest and all(r[1] == first[1] for r in rest):
        when = " / ".join([first[0]] + [r[0] for r in rest]) + " " + first[1]
    else:
        when = " / ".join(_brief_date(d) for d in ds)
    out = f"{eu['name']} qualifier v {t['opp']} ({when})"
    done = [l for l in t["legs"] if l["played"]]
    if done:
        out += f", first leg {done[0]['gf']}–{done[0]['ga']}" if len(done) == 1 else ""
    out += f": {t['through']:.0f}% to go through" if t.get("through") is not None else ": level on aggregate"
    if eu.get("xi") is not None and eu.get("xiMine") is not None:
        out += f"; best 11 CA {eu['xi']:g}{'~' if eu.get('oppEst') else ''} v your {eu['xiMine']:g}"
    return out


def _brief_date(iso, year=False):
    """'2031-06-30' -> '30 Jun' (with the year: '30 Jun 2031')."""
    try:
        y, m, d = (int(x) for x in iso[:10].split("-"))
        return f"{d} {'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()[m - 1]}" + (f" {y}" if year else "")
    except (ValueError, IndexError, AttributeError):
        return iso or ""


def competition_lines(tactics, priority=None):
    """The brief's competition lines: [(kind, text)], at most one per kind (league, europe, cup), only for a competition with a match to come (the
    tactics page's `comps`; Europe also while its knockout draw is pending), ordered by `priority` (competition_priority(): highest first) then the
    next match's date. League: the next match, the table place and the season projection. Europe: what the next league-phase match decides, the
    knockout tie, or the playoff draw, else the next fixture. Cup: the round, the opponent and the venue."""
    if not isinstance(tactics, dict):
        return []
    priority = priority or COMP_PRIORITY
    comps = tactics.get("comps") or {}
    venue = lambda c: f"{'home' if c['home'] else 'away'}, {_brief_date(c['date'])}"
    lines = []
    lg = comps.get("league")
    if lg:
        text = f"League: {lg['opp']} next ({venue(lg)})"
        seasons = tactics.get("seasons") or []
        season = max(seasons, key=lambda s: s.get("year", 0)) if seasons else {}
        table = season.get("table") or []
        place = next((i for i, t in enumerate(table, 1) if t.get("me")), None)
        if place and not season.get("finished"):
            text += f"; you are {ordinal(place)} of {len(table)}"
        pj = tactics.get("proj") or (tactics.get("next") or {}).get("proj")
        mc = next((c for c in (pj or {}).get("clubs", []) if c.get("me")), None)
        if mc and mc.get("left", 1):
            text += f", projected {ordinal(mc['pmed'])} on {mc['mean']:.0f} points"
        lines.append(("league", lg["date"], text))
    eu = tactics.get("europe")
    if eu and eu.get("mode") == "old":  # last season's finished run: no decision in it
        eu = None
    eun = comps.get("europe")
    if eu or eun:
        nd, ko, text = (eu or {}).get("need"), (eu or {}).get("ko"), None
        f_ = lambda v: "–" if v is None else f"{v:.0f}"
        if eu and eu.get("mode") == "qualifying":
            text, ko = europe_qualifier_line(eu), {"kind": "tie"}
        elif nd:
            k = "top24" if nd["now"]["top24"] < 99.5 else "top8"
            text = (f"Win vs {nd['opp']} ({'home' if nd['home'] else 'away'}, {_brief_date(nd['date'])}): {eu['name']} {'top-24' if k == 'top24' else 'top-8'} chance "
                    f"{f_(nd['now'][k])}% → {f_(nd[k]['W'])}% (draw {f_(nd[k]['D'])}%, loss {f_(nd[k]['L'])}%)")
        elif ko and ko["kind"] == "tie" and not all(l["played"] for l in ko["legs"]):
            prev = ko.get("past") or []
            after = f" (after beating {prev[-1]['opp']} {prev[-1]['gf']}–{prev[-1]['ga']})" if prev and prev[-1]["gf"] > prev[-1]["ga"] else ""
            text = (f"{eu['name']} tie vs {ko['opp']}: {ko['through']:.0f}% to go through" if ko.get("through") is not None else f"{eu['name']} tie vs {ko['opp']}") + after
        elif ko and ko["kind"] == "draw":
            c = ko["cands"]
            text = f"{eu['name']}: {ordinal(eu['place'])}, knockout playoff next vs {' or '.join(x['name'] for x in c)} ({' / '.join(str(round(x['through'])) + '%' for x in c)} to go through)"
        elif eun:
            text = f"{eun['comp']}: {eun['opp']} next ({venue(eun)})"
        if text:
            ko_ = (eun or {}).get("ko") or bool(ko and ko.get("kind") in ("tie", "draw"))
            lines.append(("europe_ko" if ko_ else "europe", (eun or {}).get("date") or (eu or {}).get("date") or "9999", text))
    cp = comps.get("cup")
    if cp:
        cup = tactics.get("cup") or {}
        rnd = cp["round"].capitalize() if cp.get("round") else "next round"
        lines.append(("cup", cp["date"], f"{cup.get('name') or cp['comp']}: {rnd} vs {cp['opp']} ({venue(cp)})"))
    mark = f" [{tactics['stale']['text']}]" if tactics.get("stale") else ""  # the match data is older than the game date (a partial import)
    return [("europe" if k == "europe_ko" else k, t + mark) for k, d_, t in sorted(lines, key=lambda x: (priority_rank(x[0], priority), x[1]))]


def decision_brief(currency, game, xi, fin, youth, trends, vac, tactics, priority=None):
    """The squad page's first tile, kind "brief": at most BRIEF_LINES lines, each one decision with the number behind it and a link (BRIEF_LINKS).
    Fixed order, no common score: money (over the wage budget), contracts (best-XI starters and cover with a year or less), signings
    (BRIEF_MIN_GAIN+), youth, decline, staff, then one line per competition with a match to come (competition_lines, by `priority` then date). Every number is read from what the stages already made: `xi` (xi_page's tiles),
    `fin` (finance_page's dict), `youth` (its youth tile), `trends` (the decline tile among them), `vac` (staff_vacancies' tiles) and
    `tactics` (tactics_page's dict); a source that is None or empty gives no line. Each category's first line goes in first, then the extra
    lines in category order up to the cap, which leaves room for the competition lines (they sit last and are never cut). [] when there is nothing to say."""
    cats = []  # (category, [lines])

    def add(cat, lines):
        if lines:
            cats.append((cat, [{"text": t, "to": BRIEF_LINKS[cat], "label": BRIEF_LABELS[cat]} for t in lines]))

    money = lambda v: fin_money(v, currency)
    # 1. money
    room = fin.get("wageRoom") if isinstance(fin, dict) else None
    if room and room.get("over"):
        gap, sug = room["gap"], room.get("suggest")
        head = f"{money(gap)}/wk over the wage budget"
        if sug and sug["enough"]:
            names = sug["names"]
            head += f": selling {', '.join(names) if len(names) <= 3 else ', '.join(names[:2]) + f' and {len(names) - 2} more'} (in no XI slot or cover) covers it"
        elif sug:
            head += (f": the surplus players (no XI slot, no cover; prospects kept) earn only {money(sug['total'])}/wk, so the saving has to come from the first team"
                     + (f", e.g. cover {sug['cover']['name']} ({money(sug['cover']['wage'])}/wk)" if sug.get("cover") else ""))
        if sug and sug.get("ending"):
            head += f"; {money(sug['ending'])}/wk of contracts end within 6 months anyway"
        add("money", [head])
    # 2. contracts: starters and cover with a year or less left; the ones who can sign a pre-contract elsewhere (PRE_CONTRACT_DAYS) first
    tile = next((t for t in xi or [] if t.get("xi")), None)
    ends = {}
    for s in (tile["slots"] if tile else []):
        for key, role in (("player", "starter"), ("backup", "cover")):
            p = s.get(key)
            if p and p.get("cdays") is not None and p["cdays"] <= CONTRACT_ALERT_DAYS and p["name"] not in ends:
                ends[p["name"]] = (p["cdays"] > PRE_CONTRACT_DAYS, role != "starter", p["cdays"], p["name"], role, s["slot"], p.get("cend"))
    lines = []
    for _, _, cd, name, role, slot, cend in sorted(ends.values())[:2]:
        lines.append(f"Renew {name} ({role} at {slot}, ends {_brief_date(cend)})"
                     + ("; under 6 months left, he can agree a pre-contract elsewhere now" if cd <= PRE_CONTRACT_DAYS else ""))
    if len(ends) > 2:
        lines[0] += f"; {len(ends) - 2} more first-team contracts end within a year"
    add("contracts", lines)
    # 3. signings
    groups = [t for t in xi or [] if t.get("xiCands")]
    ssum = next((t for t in xi or [] if t.get("kind") == "signsum"), None)
    win = ssum.get("window") if ssum else None
    shut = bool(win and not win["open"])  # window shut: only free agents can join now
    room = (ssum.get("bud") or {}).get("room") if ssum else None
    if groups:
        best = []
        for g in groups:
            c = max(g["free"] if shut else g["rows"], key=lambda c: (c["gain"], c["name"]), default=None)
            if c and c["gain"] >= BRIEF_MIN_GAIN:
                best.append((c["gain"], c["name"], g["pos"], c))
        best.sort(key=lambda b: (-b[0], b[1]))
        lines = []
        for gain, name, pos, c in best[:2]:
            how = ("free agent" if c["club"] == "Free agent" else f"pre-contract, no fee, from {c['club']}" if c["pre"]
                   else f"{money(c['value'])}, from {c['club']}" if c.get("value") else f"from {c['club']}")
            out_w = c["ask"] - room if room is not None and c.get("ask") is not None and c["ask"] > room else 0
            lines.append(f"Sign {name} ({how}): +{gain:.1f} at {pos}" + (f"; needs {money(out_w)}/wk of wages out first" if out_w else ""))
        if shut and lines:
            lines[0] += f" (window shut until {_brief_date(win['date'])}: free agents only)"
        add("signings", lines or [f"No signing improves the XI by {BRIEF_MIN_GAIN:.1f}+ within the budget"
                                  + (f" (window shut until {_brief_date(win['date'])}: free agents only)" if shut else "")])
    # 3b. the window plan (summer_plan(): one line, sell / let go and sign)
    plan = next((t for t in xi or [] if t.get("kind") == "summer"), None)
    add("summer", [plan["brief"]] if plan and plan.get("brief") else [])
    # 4. youth: the development page's youth verdicts
    rows = youth.get("rows", []) if youth else []
    lines = [f"Recall {r['name']} from loan (ready at {r['slot']})" if r["loan"] else f"Promote {r['name']} (ready at {r['slot']})" for r in rows if r["verdict"] == "ready"]
    def path(r):  # "CA 52 in 2 years (90th percentile 61) against the starter's 70"
        p, sp = (r.get("proj") or {}).get("24"), ((r.get("starter") or {}).get("proj") or {}).get("24")
        return f": CA {p[1]} in 2 years (90th percentile {p[2]})" + (f" against the starter's {sp}" if sp else "") if p else ""
    lines += [f"Loan out or sell {r['name']} ({r['age']}): no first-team path for 2 years{path(r)}" for r in rows if r["verdict"] == "loan" and not r["loan"]]
    add("youth", lines)
    # 5. decline watch
    dec = next((t for t in trends or [] if t.get("kind") == "decline"), None)
    lines = []
    for r in (dec["rows"] if dec else [])[:2]:
        since = _brief_date(dec["window"]["date"], year=True).split(" ", 1)[1]
        what = (f"CA {r['dca']:+d}" if r.get("dca") is not None else f"score {r['dscore']:+.1f}").replace("-", "−")
        lines.append(f"Let {r['name']}'s contract run down ({r['age']}, {what} since {since})" if r.get("hint") == "let contract run down"
                     else f"Sell {r['name']} ({r['age']}, {what} since {since}) while his value holds")
    for f in (dec["falls"] if dec else [])[:2]:
        lines.append(f"{f['name']} ({f['age']}) is expected to fall to CA {f['exp']} by {_brief_date(f['date'], year=True)}, {f['why']}")
    add("decline", lines[:2])
    # 6. staff: vacant and open jobs
    vt = next((t for t in vac or [] if t.get("kind") == "vacancies"), None)
    rows = [v for v in (vt["rows"] if vt else []) if v.get("kind") in ("vacant", "open")]
    lines = [f"Hire a {v['job'].lower()} ({v['employed']}/{v['max']} places used)" if v["kind"] == "open" and v.get("max")
             else f"Hire a {v['job'].lower()}" + (f" for {v['team']}" if v.get("team") else "") + " (nobody holds the job)" for v in rows[:2]]
    if len(rows) > 2 and lines:
        lines[0] += f"; {len(rows) - 2} more staff jobs open"
    add("staff", lines)
    # 7. competitions: at most one line each (league, Europe, cup) for those with a match to come, ordered by priority then date, kept after the other lines
    comp_lines = competition_lines(tactics, priority)
    picked = [(i, 0, ls[0]) for i, (c, ls) in enumerate(cats)]
    cap = BRIEF_LINES - len(comp_lines)
    spare = cap - len(picked)
    for i, (c, ls) in enumerate(cats):
        for j, extra in enumerate(ls[1:], 1):
            if spare > 0:
                picked.append((i, j, extra))
                spare -= 1
    out = [x[2] for x in sorted(picked, key=lambda x: x[:2])][:cap] + [{"text": t, "to": BRIEF_LINKS[k], "label": BRIEF_LABELS[k]} for k, t in comp_lines]
    if not out:
        return []
    return [{"kind": "brief", "pos": "What to do now" + (f" · {_brief_date(game, year=True)}" if game else ""), "lines": out}]


def development_page(save_dir, w, cfg, managed, xi, squad=()):
    """The plan page's tiles: the youth pathway tile (from xi_page's output `xi`), then loans, trends, declines.
    `squad` = the managed club's rows (build()'s signed_up). (build() runs the loans and the trends as separate stages.)"""
    youth = next((t for t in xi if t.get("youth")), None)
    tiles = [*([youth] if youth else []), *_dev_loans(save_dir, managed, xi), *_dev_trends(save_dir, w, managed, squad)]
    return [*decision_strip(tiles), *tiles]


# --- fixture congestion & rotation (plan page, after the best XI): the first team's coming matches, each starter's recent load, who can be rested ---

ROT_WEEKS = 6            # the schedule shows the next 6 weeks of matches
ROT_CONGEST_REST = 3     # fewer days of rest than this is congested
ROT_CONGEST_SPAN = 8     # 3 matches within this many days is congested
ROT_BREAK_DAYS = 14      # a gap this long after the last match shown is a break: the next match is named
ROT_FREE_GAP, ROT_CARE_GAP = 0.5, 1.5  # cover within 0.5 of the starter: rotate freely; up to 1.5: with care; beyond (or no cover): don't
ROT_HEAVY = 0.85         # a starter who played this share of the possible minutes since the previous import is flagged heavy
ROT_COMP_NAMES = {"645": "Danish cup", "8203": "Friendly", **{str(k): v for k, v in EURO_NAMES.items()}}  # competitions fixtures.csv.gz names only by FM database id


COMP_KINDS = ("europe_ko", "league", "europe", "cup")  # the kinds that carry a priority; anything else ("other": friendlies) ranks last
# default priority, highest first; save.toml `competition_priority` overrides. europe_ko = a European match outside the league phase (qualifier,
# playoff, knockout round): one tie decides the season's European run (and its money), so it outranks a league match; a league-phase match doesn't
COMP_PRIORITY = ["europe_ko", "league", "europe", "cup"]
COMP_KIND_NAMES = {"league": "League", "europe": "Europe", "europe_ko": "Europe", "cup": "Cup", "other": "Other"}
kind_word = lambda k: k.replace("_ko", " knockout")  # how a kind reads on the page
COMP_CUP_IDS = {"645"}  # the Danish cup (a reserve cup, 6946, is another team's)
COMP_OTHER_IDS = {"8203"}  # friendlies


def competition_priority(cfg):
    """The competition kinds, highest priority first: save.toml `competition_priority` (any order of "league", "europe", "cup"; unknown words and
    repeats are dropped, kinds left out go after the listed ones in the default order), else COMP_PRIORITY."""
    given = [k for k in ((cfg or {}).get("competition_priority") or []) if k in COMP_KINDS]
    out = list(dict.fromkeys(given))
    if "europe" in out and "europe_ko" not in out:  # an older list without europe_ko: knockout ties sit just above Europe's league phase
        out.insert(out.index("europe"), "europe_ko")
    return out + [k for k in COMP_PRIORITY if k not in out]


def europe_ko(fx, kinds, f):
    """True when fixture `f` is a European match outside its competition's league phase that season (qualifier, playoff, knockout round)."""
    if kinds.get(f["competition_id"]) != "europe":
        return False
    key = (f["competition_id"], f["season_start_year"])
    if key not in _LP_CACHE:
        lp = euro_league_phase(fx, *key)
        _LP_CACHE[key] = lp[0] if lp else None
    return f.get("stage_id") != _LP_CACHE[key]


_LP_CACHE = {}


def priority_rank(kind, priority):
    """1 = the highest priority; a kind with none (friendlies) ranks after all of them."""
    return priority.index(kind) + 1 if kind in priority else len(priority) + 1


def competition_kinds(fx, mine, league):
    """{competition id: "league" | "europe" | "cup" | "other"} for the competitions the first team plays. `fx` = every fixture of match/<date>/ (dicts
    with competition_id, stage_id, season_start_year, club uids), `mine` = the first team's fixtures (with `round`), `league` = the league's
    competition id. A competition is Europe when its id is in EURO_NAMES, it has a league phase (euro_league_phase), or all the first team's
    fixtures in it have round "unknown" / empty (qualifying rounds: the domestic cup's rounds are named, e.g. third_round). The Danish cup
    (COMP_CUP_IDS) is a cup; friendlies (COMP_OTHER_IDS) are "other"; any other competition counts as a cup."""
    out = {}
    for c in {f["competition_id"] for f in mine}:
        years = {f["season_start_year"] for f in fx if f["competition_id"] == c}
        if c == league:
            out[c] = "league"
        elif c in COMP_OTHER_IDS:
            out[c] = "other"
        elif c in COMP_CUP_IDS:
            out[c] = "cup"
        elif (c.isdigit() and int(c) in EURO_NAMES) or any(euro_league_phase(fx, c, y) for y in years) \
                or all(f.get("round", "") in ("", "unknown") for f in mine if f["competition_id"] == c):
            out[c] = "europe"
        else:
            out[c] = "cup"
    return out


def first_team_fixtures(save_dir, managed, cfg=None):
    """The first team's fixtures [{date, comp, kind, prio, home, opp, round, played}] sorted by date, from the latest match/<date>/fixtures.csv.gz; None
    without it. The first team is the club's team id with the most fixtures (as tactics_page), so a reserve team's competitions (e.g. the
    second-team cup) don't count. `kind` is league / europe / cup / other (competition_kinds), `prio` its rank in competition_priority(cfg) (1 = highest)."""
    dirs = sorted(d for d in (save_dir / "match").glob("*") if (d / "fixtures.csv.gz").exists()) if (save_dir / "match").is_dir() else []
    if not dirs:
        return None
    fx = list(read_gz_rows(dirs[-1] / "fixtures.csv.gz", ["competition_id", "stage_id", "season_start_year", "date", "home_team_id", "away_team_id", "home_club_uid", "away_club_uid",
                                                          "home_club_short_name", "away_club_short_name", "round", "played", "home_goals"]))
    me = next((f["home_club_uid"] for f in fx if f["home_club_short_name"] == managed), None) or next((f["away_club_uid"] for f in fx if f["away_club_short_name"] == managed), None)
    if not me:
        return None
    mine = [f for f in fx if me in (f["home_club_uid"], f["away_club_uid"])]
    n = Counter(f["home_team_id"] if f["home_club_uid"] == me else f["away_team_id"] for f in mine)
    team = min(n, key=lambda t: (-n[t], int(t) if t.isdigit() else 0))
    mine = [f for f in mine if team in (f["home_team_id"], f["away_team_id"]) and f["date"]]
    league = Counter(f["competition_id"] for f in mine).most_common(1)[0][0]
    kinds = competition_kinds(fx, mine, league)
    prio = competition_priority(cfg)
    _LP_CACHE.clear()
    kind = lambda f: "europe_ko" if europe_ko(fx, kinds, f) else kinds[f["competition_id"]]
    out = [{"date": f["date"], "comp": "League" if f["competition_id"] == league else ROT_COMP_NAMES.get(f["competition_id"], COMP_KIND_NAMES[kinds[f["competition_id"]]]),
            "kind": kind(f), "prio": priority_rank(kind(f), prio),
            "home": f["home_club_uid"] == me, "opp": f["away_club_short_name"] if f["home_club_uid"] == me else f["home_club_short_name"],
            "round": f["round"].replace("_", " "), "played": f["played"] == "true" and f["home_goals"] != ""} for f in mine]
    out.sort(key=lambda f: (f["date"], f["comp"], f["opp"]))
    return out


def rotation_schedule(fixtures, game, priority=None):
    """The next ROT_WEEKS weeks of unplayed matches from the game date (rows: date, comp, kind, prio, round, opp, home, rest days since the previous match,
    why, rotate), congested ones flagged (rest under ROT_CONGEST_REST days, or 3 matches within ROT_CONGEST_SPAN days, counting the last matches played),
    and a plain `note` (the next match when none is in the window; a break after the last one shown). The matches a flag involves (the two on a short rest,
    or the three in the span) form a window; an unplayed match in it whose competition ranks below the best one in the window (`priority`,
    competition_priority(); `prio` 1 = highest) is the one to rest starters in: `rotate` = {"vs": the competition it gives way to, "kind", "date", "when":
    "before" / "after" it}, the nearest match of the best rank. Equal ranks mark nothing. `rest` is one line saying where to rest starters. {rows, note,
    congested, rest, priority}."""
    priority = priority or COMP_PRIORITY
    g = datetime.date.fromisoformat(game)
    d = datetime.date.fromisoformat
    allf = sorted((f for f in fixtures if f["played"] or d(f["date"]) >= g), key=lambda f: f["date"])
    prio = lambda f: priority_rank(f.get("kind", "cup"), priority)  # from the kind, so a priority passed here always wins
    flags, give = [], {}  # give: index -> the match it gives way to
    for i, f in enumerate(allf):
        rest = (d(f["date"]) - d(allf[i - 1]["date"])).days if i else None
        why, win = [], set()
        if rest is not None and rest < ROT_CONGEST_REST:
            why.append("same day" if not rest else f"{rest} {'day' if rest == 1 else 'days'} rest")
            win |= {i - 1, i}
        if i >= 2 and (span := (d(f["date"]) - d(allf[i - 2]["date"])).days + 1) <= ROT_CONGEST_SPAN:
            why.append(f"3 matches in {span} days")
            win |= {i - 2, i - 1, i}
        flags.append((rest, why))
        if win:
            best = min(prio(allf[j]) for j in win)
            for j in win:
                if not allf[j]["played"] and prio(allf[j]) > best:
                    anchor = min((k for k in win if prio(allf[k]) == best), key=lambda k: (abs((d(allf[k]["date"]) - d(allf[j]["date"])).days), k))
                    if j not in give or (prio(allf[anchor]), abs((d(allf[anchor]["date"]) - d(allf[j]["date"])).days)) < (prio(allf[give[j]]), abs((d(allf[give[j]]["date"]) - d(allf[j]["date"])).days)):
                        give[j] = anchor
    end = g + datetime.timedelta(weeks=ROT_WEEKS)
    rows = []
    for i, f in enumerate(allf):
        if f["played"] or not g <= d(f["date"]) <= end:
            continue
        a = allf[give[i]] if i in give else None
        rows.append({"date": f["date"], "comp": f["comp"], "kind": f.get("kind", "cup"), "prio": prio(f), "round": f["round"], "opp": f["opp"], "home": f["home"],
                     "rest": flags[i][0], "why": flags[i][1],
                     "rotate": {"vs": a["comp"], "kind": a.get("kind", "cup"), "date": a["date"], "when": "before" if d(a["date"]) > d(f["date"]) else "after"} if a else None})
    later = [f for f in allf if not f["played"] and d(f["date"]) > end]
    note = None
    if not rows and later:
        note = f"No match for {(d(later[0]['date']) - g).days} days: the next is {later[0]['date']} ({later[0]['comp']}, {'home' if later[0]['home'] else 'away'} v {later[0]['opp']})."
    elif not rows:
        note = "No match left on the calendar."
    elif (nxt := next((f for f in allf if not f["played"] and d(f["date"]) > d(rows[-1]["date"])), None)) and (d(nxt["date"]) - d(rows[-1]["date"])).days >= ROT_BREAK_DAYS:
        note = f"Then a break: after {rows[-1]['date']} the next match is {nxt['date']}, {(d(nxt['date']) - d(rows[-1]['date'])).days} days later."
    marked = [r for r in rows if r["rotate"]]
    congested = sum(1 for r in rows if r["why"])
    if marked:
        parts = [f"{r['comp']} on {_brief_date(r['date'])} ({r['rotate']['when']} {r['rotate']['vs']} on {_brief_date(r['rotate']['date'])})" for r in marked[:3]]
        rest_line = "Rest starters in: " + "; ".join(parts) + (f"; and {len(marked) - 3} more" if len(marked) > 3 else "") \
            + f". Priority: {' > '.join(map(kind_word, priority))}."
    elif congested:
        rest_line = "Matches are bunched but the competitions involved rank equal (" + " > ".join(map(kind_word, priority)) + "): use the slot verdicts below."
    elif rows:
        rest_line = f"No bunched matches in the next {ROT_WEEKS} weeks: nothing to rest for. Priority: {' > '.join(map(kind_word, priority))}."
    else:
        rest_line = ""
    return {"rows": rows, "note": note, "congested": congested, "rest": rest_line, "priority": priority}


def rotation_tile(save_dir, managed, game, files, xi, mine, picks, cfg=None):
    """The plan page's fixture congestion and rotation tile: the schedule (rotation_schedule), per XI slot the starter's load, the cover, the score
    gap and a verdict (rotate freely / with care / don't). Load = minutes since the previous world file (the import before the latest) against the
    90-minute matches the first team played in that span: fmsave gives no per-match player minutes, so this is the difference of two season totals,
    an average over the span and not the last few matches; None when the season rolled over between the files or there is no earlier file.
    `xi`: xi_page's slots, `mine` the squad's world rows, `picks` the starter's index in `mine` per slot. None without fixtures."""
    fixtures = first_team_fixtures(save_dir, managed, cfg)
    if not fixtures:
        return None
    fdirs = sorted(d.name for d in (save_dir / "match").glob("*") if (d / "fixtures.csv.gz").exists())
    stale = match_stale(fdirs[-1], game)
    if stale:  # rest and rotation advice from fixtures that old is useless: one line instead of the table
        return {"kind": "rotation", "pos": "Fixture congestion & rotation",
                "summary": "fixtures out of date", "stale": stale["asOf"],
                "schedule": {"rows": [], "note": f"Fixtures not read since {day_label(stale['asOf'])} (fmsave can't read this FM build's fixtures yet)", "rest": None, "congested": 0, "priority": []},
                "slots": [], "free": 0, "n": 0, "heavy": ROT_HEAVY, "load": None}
    since = possible = days = prev = None
    if len(files) > 1:
        prev = files[-2]
        names = {r["name"] for r in mine}
        old = read_world_named(prev, names)
        if old is None:
            old = [r for r in read_world(prev)[1] if r["name"] in names]
        was = {r["uid"]: (int(r["minutes"]) if r.get("minutes") else 0) for r in old if r["club"] == managed}  # a player who joined since has the minutes of his old club there
        now = {r["uid"]: (int(r["minutes"]) if r.get("minutes") else 0) for r in mine}
        if all(now[u] >= was[u] for u in now if u in was):  # a total that fell: a new season began in between
            since = {u: now[u] - was[u] for u in now if u in was}
            p, g = datetime.date.fromisoformat(prev.name[:10]), datetime.date.fromisoformat(game)
            days = (g - p).days
            possible = 90 * sum(1 for f in fixtures if f["played"] and p <= datetime.date.fromisoformat(f["date"]) < g)  # an import is taken before that day's match
    slots, free, thin = [], 0, []
    for s, j in zip(xi, picks):
        pl, bk = s["player"], s["backup"]
        gap = round(pl["score"] - bk["score"], 2) if pl and bk else None
        verdict = None if not pl else "don't rotate" if gap is None or gap > ROT_CARE_GAP else "rotate with care" if gap > ROT_FREE_GAP else "rotate freely"
        if verdict == "rotate freely":
            free += 1
        elif verdict == "don't rotate":
            thin.append(s["slot"])
        mn = since.get(mine[j]["uid"]) if since is not None and j is not None else None
        slots.append({"slot": s["slot"], "starter": pl["name"] if pl else None, "since": mn, "share": round(min(1.0, mn / possible), 3) if mn is not None and possible else None,
                      "mins": pl["mins"] if pl else None, "cover": bk["name"] if bk else None, "coverMins": bk["mins"] if bk else None, "gap": gap, "verdict": verdict})
    n = sum(1 for s in slots if s["verdict"])
    summary = f"{free} of {n} slots can rotate freely" + (f"; thin at {', '.join(thin)}" if thin else "") if n else "No best XI to rotate."
    return {"kind": "rotation", "pos": "Fixture congestion & rotation", "schedule": rotation_schedule(fixtures, game, competition_priority(cfg)), "slots": slots, "summary": summary,
            "free": free, "n": n, "heavy": ROT_HEAVY, "load": {"from": prev.name[:10], "days": days, "possible": possible} if since is not None else None}


# --- the finance page: the managed club's money against its division, from finance/<date>/ ---

FIN_WAGE_PCT = 70  # note: wages above this share of income (excluding transfers), over the last FIN_WAGE_MONTHS
FIN_WAGE_MONTHS = 12  # the wages-to-income window: rolling, to the latest month (a season's income is lumpy)
FIN_NET_MONTHS = 6  # note: the net of this many latest months
FIN_FALL_MONTHS = 3  # note: balance down this many months running
FIN_EXPIRY_DAYS = 365  # note: sponsorships ending within this many days of the game date
FIN_SIMILAR = 10  # sponsorship income against the median of this many clubs nearest the club's reputation
FIN_ROLL = 12  # the income and expenditure chart plots rolling sums of this many months
FIN_MIN_PEERS = 4  # a division needs this many clubs with finance data to be the comparison; else every club with a series


def fin_money(v, currency):
    """-1234567 -> -£1.23M (a rounded sum, not FM's step rounding: these are totals, not wages or values)."""
    if v is None:
        return "–"
    a = abs(v)
    text = f"{a / 1e6:.2f}".rstrip("0").rstrip(".") + "M" if a >= 999950 else f"{a / 1e3:.1f}".rstrip("0").rstrip(".") + "K" if a >= 1e3 else f"{a:.0f}"
    return ("-" if v < 0 else "") + currency + text


def finance_page(save_dir, managed, currency="£", w=None, cfg=None):
    """The finance page's data, from the latest finance/<date>/ (written by `import`), the managed club's division from the latest world file.
    None without finance data. Fields fmsave labels verified: balance, net, budgets, payroll; unconfirmed: income, expenditure, net transfers
    (which doesn't always reconcile with income and expenditure). The wage bill is total wage costs (players + staff, incl. bonuses; not just
    player wages), inferred from FM's wage screen and the staff wages, not checked line by line. The last row of a club's series is the month before the game date's month.
    `w` and `cfg` (weights, save.toml) give the wage-room tile its best XI (xi_page core mode); without them it has no roles or suggestion."""
    import gzip
    from datetime import date as Date
    from statistics import median
    dirs = finance_dirs(save_dir)
    if not dirs:
        return None
    fdir, game = dirs[-1], dirs[-1].name
    gdate = Date.fromisoformat(game)
    num = fin_num

    fin = gz_rows(fdir / "finance.csv.gz")
    byclub = {}
    for r in fin:
        byclub.setdefault(r["club"], []).append(r)
    for rows in byclub.values():
        rows.sort(key=lambda r: r["month"])
    if managed not in byclub:
        return {"error": f"No finance series for {managed} in finance/{game} (fmsave only keeps one for the league nations the save tracks)."}
    sponsors = {}
    if (fdir / "sponsorships.csv.gz").exists():
        for r in gz_rows(fdir / "sponsorships.csv.gz"):
            sponsors.setdefault(r["club"], []).append(r)

    # division and reputation: the latest world file
    div, rep = "", {}
    files = world_files(save_dir)
    if files:
        _, wrows = read_world(files[-1])
        for r in wrows:
            if r["club"] and r["club"] not in rep:
                rep[r["club"]] = (r["div"], fnum(r["club_rep"]))
        div = rep.get(managed, ("", None))[0]
    same = [c for c in byclub if div and rep.get(c, ("",))[0] == div]
    peers = same if len(same) >= FIN_MIN_PEERS and managed in same else list(byclub)
    peer_label = f"{div} ({len(peers)} clubs)" if peers is same else f"all {len(peers)} clubs with finance data" + (f" (fewer than {FIN_MIN_PEERS} in {div})" if div else "")

    season_of = lambda m: int(m[:4]) if int(m[5:7]) >= 7 else int(m[:4]) - 1
    last_month = byclub[managed][-1]["month"]
    cur = season_of(last_month)  # the season of the latest row: so far
    sums = {}  # club -> season -> totals

    def season_sums(club):
        out = sums.setdefault(club, {})
        if not out:
            for r in byclub[club]:
                t = out.setdefault(season_of(r["month"]), Counter())
                t["n"] += 1
                for k in ("income_excluding_transfers", "expenditure_excluding_transfers", "total_income", "total_expenditure", "wage_bill", "net_transfers", "net"):
                    t[k] += num(r[k]) or 0
        return out

    def row_of(t):
        inc = t["income_excluding_transfers"]
        return {"n": t["n"], "income": inc, "expenditure": t["expenditure_excluding_transfers"], "totalIncome": t["total_income"],
                "totalExpenditure": t["total_expenditure"], "wages": t["wage_bill"], "transfers": t["net_transfers"], "net": t["net"],
                "wagePct": t["wage_bill"] / inc * 100 if inc > 0 else None}

    seasons = []
    for y in (cur, cur - 1):
        mine = season_sums(managed).get(y)
        if not mine:
            continue
        full = mine["n"] >= 12
        seasons.append({"label": f"{y}/{str(y + 1)[2:]}" + ("" if full else f" so far ({mine['n']} months)" if y == cur else f" ({mine['n']} months in the data)"), "year": y, **row_of(mine), "partial": not full})

    # wages as a share of income over the last FIN_WAGE_MONTHS months to the latest month: the club's and every peer's (only clubs with all the months)
    ly, lm = int(last_month[:4]), int(last_month[5:7])
    window = []
    for i in range(FIN_WAGE_MONTHS):
        window.append(f"{ly:04d}-{lm:02d}")
        lm -= 1
        if lm == 0:
            ly, lm = ly - 1, 12
    window_set = set(window)

    def wage12(club):
        rows = [r for r in byclub[club] if r["month"][:7] in window_set]
        if len(rows) < FIN_WAGE_MONTHS:
            return None
        inc = sum(num(r["income_excluding_transfers"]) or 0 for r in rows)
        wag = sum(num(r["wage_bill"]) or 0 for r in rows)
        return {"income": inc, "wages": wag, "pct": wag / inc * 100 if inc > 0 else None}

    w12 = {c: wage12(c) for c in peers}
    p12 = {c: v["pct"] for c, v in w12.items() if v and v["pct"] is not None}
    me12 = w12.get(managed)
    wage12_info = None
    if me12 and me12["pct"] is not None:
        wage12_info = {"from": min(window), "to": max(window), "pct": me12["pct"], "wages": me12["wages"], "income": me12["income"],
                       "median": median(p12.values()), "rank": 1 + sum(v < me12["pct"] for v in p12.values()), "n": len(p12)}

    # monthly lines: the balance and net, and income / expenditure (excluding transfers) as rolling FIN_ROLL-month sums (a month's
    # figures are lumpy: prize money, sponsorship): the club's and the peers' median of the same sum
    def rolling(club, key):
        rows = byclub[club]
        vals = [num(r[key]) for r in rows]
        return {r["month"][:7]: (sum(vals[i - FIN_ROLL + 1:i + 1]) if i >= FIN_ROLL - 1 and None not in vals[i - FIN_ROLL + 1:i + 1] else None) for i, r in enumerate(rows)}

    keys = (("inc", "income_excluding_transfers"), ("exp", "expenditure_excluding_transfers"))
    roll = {k: {c: rolling(c, key) for c in peers if c != managed} for k, key in keys}
    roll_me = {k: rolling(managed, key) for k, key in keys}
    months = []
    for r in byclub[managed]:
        mo = r["month"][:7]
        pi = [v for v in (roll["inc"][c].get(mo) for c in roll["inc"]) if v is not None]
        pe = [v for v in (roll["exp"][c].get(mo) for c in roll["exp"]) if v is not None]
        months.append({"m": mo, "inc": roll_me["inc"].get(mo), "exp": roll_me["exp"].get(mo), "bal": num(r["balance"]), "net": num(r["net"]),
                       "pinc": median(pi) if pi else None, "pexp": median(pe) if pe else None})
    last = byclub[managed][-1]
    budget = {"wageBudget": num(last["wage_budget_weekly"]), "payroll": num(last["wage_payroll_weekly"]),
              "transferRemaining": num(last["transfer_budget_remaining"]), "balance": num(last["balance"])}
    budget["headroom"] = budget["wageBudget"] - budget["payroll"] if None not in (budget["wageBudget"], budget["payroll"]) else None

    # sponsorships: running contracts (end on or after the game date); an ended one can keep a non-zero annual value
    running = lambda c: [r for r in sponsors.get(c, []) if r["end"] and r["end"] >= game and num(r["annual_value"])]
    sp_total = lambda c: sum(num(r["annual_value"]) for r in running(c))
    mine_sp = sorted(running(managed), key=lambda r: r["end"])
    def sp_kind(k):  # fmsave doesn't name every sponsorship kind: import writes those as "Type <n>"
        mt = re.fullmatch(r"Type (\d+)", k)
        return (f"Other (type {mt.group(1)})", True) if mt else (k, False)
    sp_rows = [{"kind": sp_kind(r["kind"])[0], "unnamed": sp_kind(r["kind"])[1], "annual": num(r["annual_value"]), "total": num(r["total_value"]), "start": r["start"], "end": r["end"],
                "days": (Date.fromisoformat(r["end"]) - gdate).days} for r in mine_sp]
    for r in sp_rows:
        r["expiring"] = r["days"] <= FIN_EXPIRY_DAYS
    my_sp = sp_total(managed)
    sp_peers = [sp_total(c) for c in peers if c != managed and c in sponsors]
    sp_med = median(sp_peers) if sp_peers else None
    my_rep = rep.get(managed, ("", None))[1]
    near = sorted((c for c in sponsors if c != managed and rep.get(c, ("", None))[1] is not None), key=lambda c: abs(rep[c][1] - my_rep))[:FIN_SIMILAR] if my_rep is not None else []
    sp_sim = median(sp_total(c) for c in near) if len(near) >= 3 else None

    # the league comparison table: each peer's latest season so far
    table = []
    for c in peers:
        t = season_sums(c).get(cur)
        if not t:
            continue
        lc = byclub[c][-1]
        table.append({"club": c, "me": c == managed, **row_of(t), "balance": num(lc["balance"]), "wageBudget": num(lc["wage_budget_weekly"]),
                      "payroll": num(lc["wage_payroll_weekly"]), "sponsors": sp_total(c) if c in sponsors else None})
        table[-1]["wagePct"] = (w12.get(c) or {}).get("pct")  # the 12-month basis, not the season's
    table.sort(key=lambda r: (r["wagePct"] is None, r["wagePct"] or 0))

    m = lambda v: fin_money(v, currency)
    soon = [r for r in sp_rows if r["expiring"]]
    sp_soon = sum(r["annual"] for r in soon)
    bals = [x["bal"] for x in months if x["bal"] is not None]
    run = 0
    while bals and run < len(bals) - 1 and bals[-1 - run] < bals[-2 - run]:
        run += 1
    rec = byclub[managed][-FIN_NET_MONTHS:]
    tot = sum(num(r["net"]) or 0 for r in rec)
    # notes: at most 5, short, the worst first; only problems (a clean bill is one line)
    notes = []
    if bals and bals[-1] < 0:
        notes.append({"level": "warn", "text": f"Balance is {m(bals[-1])}" + (f" and has fallen {run} months running." if run >= FIN_FALL_MONTHS else ".")})
    elif bals and run >= FIN_FALL_MONTHS:
        notes.append({"level": "warn", "text": f"Balance {m(bals[-1])} has fallen {run} months running."})
    if budget["headroom"] is not None and budget["headroom"] < 0:
        notes.append({"level": "warn", "text": f"Payroll is {m(-budget['headroom'])} a week over the wage budget: see wage room."})
    if wage12_info and wage12_info["pct"] > FIN_WAGE_PCT:
        notes.append({"level": "warn", "text": f"Wages take {wage12_info['pct']:.0f}% of income; division median {wage12_info['median']:.0f}%."})
    if tot < 0:
        notes.append({"level": "warn", "text": f"Net {m(tot)} over the last {len(rec)} months, transfers included."})
    if not sp_rows:
        notes.append({"level": "warn", "text": "No running sponsorship contracts."})
    elif soon and my_sp and sp_soon / my_sp >= 0.25:
        notes.append({"level": "warn", "text": f"{sp_soon / my_sp * 100:.0f}% of sponsorship money ({m(sp_soon)} a year) ends within a year."})
    if (budget["transferRemaining"] or 0) <= 0:
        notes.append({"level": "warn", "text": "Transfer budget is used up."})
    notes = notes[:5] or [{"level": "ok", "text": "No money problems flagged."}]
    room = wage_room(save_dir, w, cfg, managed, budget["payroll"], budget["wageBudget"]) if w is not None and cfg is not None else None
    wage_explain = None
    if wage12_info and budget["payroll"] is not None:
        wage_explain = {"bill": wage12_info["wages"], "payWeek": budget["payroll"], "payYear": budget["payroll"] * 52}
    return {"managed": managed, "date": game, "div": div, "peerLabel": peer_label, "lastMonth": last_month[:7], "months": months, "seasons": seasons, "wage12": wage12_info, "wagePctMax": FIN_WAGE_PCT,
            "budget": budget, "sponsors": sp_rows, "spTotal": my_sp, "spExpiring": sp_soon, "spExpiringN": len(soon), "table": table,
            "wageRoom": room, "wageExplain": wage_explain, "net6": tot, "notes": notes, "roll": FIN_ROLL}


def wage_room(save_dir, w, cfg, managed, payroll, wage_budget):
    """The finance page's wage-room tile: the managed club's players (loan-ins left out) by weekly wage, highest first, with their role in the
    best XI (xi_page's core tiles: starter / first reserve / not in the XI), CA, age and contract end. `gap` = payroll - wage budget (> 0: over).
    Over budget: the fewest players in no slot's XI nor first reserve whose wages cover the overrun, highest wage first (a greedy pick is the
    fewest); one whose contract ends within PRE_CONTRACT_DAYS saves the money anyway (`soon`). Without a best XI there are no roles and no suggestion."""
    files = world_files(save_dir)
    if not files or payroll is None or wage_budget is None:
        return None
    _, wrows = read_world(files[-1])
    game = files[-1].name[:10]
    tile = next((t for t in (xi_page(save_dir, w, cfg, managed, core=True, youth=False) or []) if t.get("xi")), None)
    starters = {s["player"]["name"] for s in tile["slots"] if s["player"]} if tile else set()
    reserves = {s["backup"]["name"] for s in tile["slots"] if s["backup"]} - starters if tile else set()
    rows = []
    for r in wrows:
        if r["club"] != managed or r.get("loan"):
            continue
        cd = days_left(r, game)
        rows.append({"name": r["name"], "wage": int(r["wage"]) if r["wage"] else 0, "age": int(r["age"]) if r["age"] else None,
                     "ca": int(r["ca"]) if r.get("ca") else None, "cend": r.get("contract_end") or None, "cdays": cd,
                     "soon": cd is not None and cd <= PRE_CONTRACT_DAYS,
                     "role": "sold" if leaving(r, game) else None if not tile else "starter" if r["name"] in starters else "first reserve" if r["name"] in reserves else "not in XI",
                     "to": leaving(r, game)[0] if leaving(r, game) else None})
    rows.sort(key=lambda x: (-x["wage"], x["name"]))
    sold_w = sum(x["wage"] for x in rows if x["role"] == "sold")  # sold, move not started: still in the payroll, already freed
    gap = payroll - wage_budget - sold_w
    out = {"payroll": payroll, "budget": wage_budget, "gap": gap, "over": gap > 0, "rows": rows, "sum": sum(x["wage"] for x in rows), "date": game, "suggest": None, "soldWage": sold_w}
    if gap > 0 and tile:
        # the same players as the plan page's sell list: in no XI slot nor cover, minus the young ones (YOUNG_AGE or less) whose PA reaches
        # the XI's median CA (prospects are kept, never sold for wages)
        xi_ca = sorted(s["player"]["ca"] for s in tile["slots"] if s["player"] and s["player"].get("ca"))
        bar = xi_ca[len(xi_ca) // 2] if xi_ca else None
        pa = {r["name"]: int(r["pa"]) for r in wrows if r["club"] == managed and r.get("pa")}
        kept = lambda x: x["age"] is not None and x["age"] <= YOUNG_AGE and bar is not None and pa.get(x["name"], 0) >= bar
        picks, total = [], 0
        for x in (x for x in rows if x["role"] == "not in XI" and x["wage"] > 0 and not kept(x)):
            if total >= gap:
                break
            picks.append(x["name"])
            total += x["wage"]
        # not enough: the cheapest first reserve (cover) whose wage closes what is left, so the advice names one real first-team saving
        cover = min((x for x in rows if x["role"] == "first reserve" and x["wage"] >= gap - total), key=lambda x: (x["wage"], x["name"]), default=None)             if total < gap else None
        out["suggest"] = {"names": picks, "total": total, "enough": total >= gap,
                          "cover": {"name": cover["name"], "wage": cover["wage"]} if cover else None,
                          "ending": sum(x["wage"] for x in rows if x["soon"])}  # wages whose contracts end within PRE_CONTRACT_DAYS (they go anyway)
    return out


# --- build stages in worker processes ---

def _workers_wanted():
    """Worker processes for the build's stages: not with FM_SCORE_SERIAL=1 or on fewer than 4 CPUs."""
    return (os.cpu_count() or 1) >= 4 and os.environ.get("FM_SCORE_SERIAL") != "1"


class _Job:
    """One build stage: run in a worker process (`pool`), or in this one when there is no pool or the worker failed (the same call,
    so a real error then surfaces here as it always did). result() hands back the value and replays what the stage printed."""
    def __init__(self, fn, args, future=None):
        self.fn, self.args, self.future = fn, args, future

    def result(self):
        if self.future is not None:
            try:
                value, out, err, secs = self.future.result()
            except Exception:  # a worker that died, an argument or result that didn't pickle, the stage's own error: run it here
                self.future = None
            else:
                sys.stdout.write(out)
                sys.stderr.write(err)
                STAGE_TIMES.append((self.fn.__name__, secs))
                return value
        t0 = time.perf_counter()
        value = self.fn(*self.args)
        STAGE_TIMES.append((self.fn.__name__, time.perf_counter() - t0))
        return value


STAGE_TIMES = []  # (stage, seconds) of this process's build stages, for the timing line at the end of a run
PHASES = []  # (phase, seconds) of this run, for the timing line at the end (`phase` below)


_STATUS = {}  # what status.js says now: {"save", "state", "started", "step", ...} (empty: not writing one)


def write_status(save, **fields):
    """out/<save>/status.js: `window.FM_STATUS = {...}`, which every page polls (a <script> reload every few seconds, so it works from
    file://) to show "updating... (started 22:15, reading the save)" while an import runs, then "updated 22:17 · reload" once new pages
    are there. Fields given are merged into the last ones written by this run; written through a temp file so a page never reads half."""
    _STATUS.update(fields)
    out = out_root() / save
    try:
        out.mkdir(parents=True, exist_ok=True)
        tmp = out / "status.js.tmp"
        tmp.write_text("window.FM_STATUS=" + json.dumps(_STATUS) + ";", encoding="utf-8")
        os.replace(tmp, out / "status.js")
    except OSError:  # a page that can't read it just shows nothing
        pass


def status_begin(save):
    """An update starts: the pages show it. Keeps the last build id and update time, so a page of that build isn't told to reload."""
    _STATUS.update({"save": save, "state": "updating", "started": time.strftime("%H:%M"), "step": "starting", "msg": ""})
    write_status(save)


def status_error(save, msg):
    write_status(save, state="error", msg=str(getattr(msg, "short", None) or msg)[:300])  # an error with a `short` text shows that on the pages' chip, not its console detail


class phase:
    """`with phase("name"):` adds (name, seconds) to PHASES, and (while an update runs) the step the pages show."""
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.t0 = time.perf_counter()
        if _STATUS.get("state") == "updating":
            write_status(_STATUS["save"], step=self.name)

    def __exit__(self, *exc):
        PHASES.append((self.name, time.perf_counter() - self.t0))


def print_timing():
    """One line with where the time went (phases, then the build stages' own seconds), and clears both."""
    if PHASES:
        line = "Timing: " + " | ".join(f"{n} {s:.0f}s" for n, s in PHASES) + f" | total {sum(s for _, s in PHASES):.0f}s"
        slow = [(n, s) for n, s in sorted(STAGE_TIMES, key=lambda x: -x[1]) if s >= 1]
        if slow:
            line += "\n  stages (in parallel): " + ", ".join(f"{n.lstrip('_')} {s:.0f}s" for n, s in slow)
        print(line)
    PHASES.clear()
    STAGE_TIMES.clear()


def _in_worker(fn, args):
    import contextlib, io
    out, err = io.StringIO(), io.StringIO()
    t0 = time.perf_counter()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        value = fn(*args)
    return value, out.getvalue(), err.getvalue(), time.perf_counter() - t0


class _Stages:
    """The build's independent stages (the best XI and the players page, the charts, the finance page, ...) in worker processes: each
    reads the world file it needs itself, so the build takes about the longest stage instead of the sum. Serial (workers = 0) with
    FM_SCORE_SERIAL=1 or fewer than 4 CPUs, and for any stage a worker can't run (see _Job). Use as a context manager: the workers end with it."""
    def __init__(self):
        self.pool = None
        if _workers_wanted():
            try:
                from concurrent.futures import ProcessPoolExecutor
                self.pool = ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 1))
            except (ImportError, OSError, ValueError):
                self.pool = None

    def submit(self, fn, *args):
        if self.pool is not None:
            try:
                return _Job(fn, args, self.pool.submit(_in_worker, fn, args))
            except Exception:  # a pool that broke: the rest runs here
                self.pool = None
        return _Job(fn, args)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.pool is not None:
            # every result is in (or the build failed): end the workers now. Left to exit by themselves each spends ~1 s freeing its
            # 128k-row world file first, and the build waits for the slowest
            try:
                for p in list(self.pool._processes.values()):
                    p.terminate()
            except Exception:  # the pool's internals differ between Pythons: then they exit the slow way
                pass
            self.pool.shutdown(wait=True, cancel_futures=True)


def _stage_growth(save_dir):
    """Fits the growth model (growth_model writes it to out/<save>/.cache/growth.json for the other stages)."""
    growth_model(save_dir)


def _dev_prep(save_dir, managed):
    """The uids the plan page's older-file reads are asked about (the club's players and its loans out): the first read of an older
    file takes them all, so each file is read once for the loan walk and the trends together. Sets them (and drops the rows held for others)."""
    files = world_files(save_dir)
    hint = {r["uid"] for r in read_world(files[-1])[1] if r["club"] == managed or r.get("loan_from") == managed} if files else set()
    if hint != _UID_HINT:
        _UID_ROWS.clear()
        _UID_HINT.clear()
        _UID_HINT.update(hint)


def _dev_loans(save_dir, managed, xi):
    """The plan page's loan tile (`xi` is unused: it keeps the stage's signature)."""
    _dev_prep(save_dir, managed)
    return loan_tiles(save_dir, managed)


def _dev_trends(save_dir, w, managed, squad):
    """The plan page's risers and fallers, then the decline watch."""
    _dev_prep(save_dir, managed)
    return [*trend_tiles(save_dir, w, managed, squad), *decline_tiles(save_dir, w, managed, squad)]


def _stage_players(save_dir, w, cfg, managed):
    """(the players page, the loan tiles, the tactics page): they need only the first two tiles of xi_page (the best XI, the youth
    pathway), so they don't wait for the signings."""
    xi = xi_page(save_dir, w, cfg, managed, core=True, youth=False) or []
    # the players page needs the growth model (another stage fits it, ~10 s), the other two don't: they go first, so the wait is hidden
    loans = _dev_loans(save_dir, managed, xi)
    tactics = tactics_page(save_dir, w, cfg, managed, xi)
    return world_page(save_dir, w, managed, xi, cfg), loans, tactics


def build(save):
    """Every page's (columns, data), and the pages' extra tiles: (cfg, pages, extras), extras = {page: {"top": [...], "bottom": [...]}}."""
    with _Stages() as stages:
        return _build(save, stages)


def _build(save, stages):
    save_dir = ROOT / "saves" / save
    if not (save_dir / "save.toml").exists():
        raise SystemExit(f"No saves/{save}/save.toml: run `python3 score.py init` to set up a save")
    cfg = load_save_toml(save_dir / "save.toml")
    w = load_weights(cfg["weights"])
    managed = cfg["managed_club"]
    cfg = apply_tactic(save_dir, cfg, w, managed)  # the XI from the tactic the user plays (save.toml's hand-written xi when there is none)
    # the stages that need nothing from the observations start first, in worker processes (see _Stages)
    job_xi = stages.submit(xi_page, save_dir, w, cfg, managed)
    job_growth = stages.submit(_stage_growth, save_dir)  # fits the growth model first: the stages below ask for it (they wait for its file)
    job_players = stages.submit(_stage_players, save_dir, w, cfg, managed)  # the players page and the loan tiles
    job_chart = stages.submit(world_charts, save_dir, w, managed)
    job_fin = stages.submit(finance_page, save_dir, managed, load_config().get("currency", "£"), w, cfg)

    players, obs_files = load_players(save_dir / "obs", cfg.get("aliases"))
    rows = [player_row(n, p, w) for n, p in players.items()]
    positions = world_positions(save_dir, managed, {(r["name"], r["club"]) for r in rows})
    for r in rows:
        r["pos"] = positions.get((r["name"], r["club"]))
        set_best(r, w)  # Best counts only positions he can play (competent / unconvincing at a small discount)
    squad_world_info(save_dir, managed, [r for r in rows if r["club"] == managed])  # contract, ca, pa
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
    stay = [r for r in signed_up if not r.get("leaving")]  # a sold player (move not started) has no replacement to find and no trend to watch; the squad page still lists him
    jobs_sim = [stages.submit(similar_players, save_dir, w, cfg, managed, stay, (i, SIMILAR_PARTS)) for i in range(SIMILAR_PARTS)]  # not a page: write_pages puts it in history/similar.js
    job_trends = stages.submit(_dev_trends, save_dir, w, managed, stay)  # the plan page's risers, fallers and decline watch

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
    staff_extras(save_dir, staff_rows, roles, managed)  # merged coach columns, job score, wage / contract / CA / PA
    for r in staff_rows:
        if r["club"] != managed:
            r["tslot"] = None  # only the club's own staff have a team
    staff_teams = squad_teams(cfg, club_staff, noun="staff", first_note="first team and club-wide staff (scouts, medical, analysts: FM gives them no team of their own)")
    job_ss = stages.submit(staff_signings, save_dir, cfg, w, club_staff, managed)
    job_vac = stages.submit(staff_vacancies, save_dir, cfg, w, club_staff, managed)

    chart = job_chart.result() or charts(rows, signed_up, w, cfg)  # from the save, else searches
    last_batches = recent_batches(save, cfg, "last_batch", "last_names")
    staff_batches = recent_batches(save, cfg, "last_staff_batch", "last_staff_names")
    xi = job_xi.result() or []
    world, loans, tactics = job_players.result()
    fin, trends, vac = job_fin.result(), job_trends.result(), job_vac.result()  # each stage's result is read once (a replayed print otherwise)
    job_growth.result()
    gm = growth_model(save_dir)
    squad_projections(rows, gm)
    latest = world_files(save_dir)
    trends = expected_falls(trends, xi, gm, latest[-1].name[:10] if latest else None)
    pages = {
        "squad": (squad_cols(w), signed_up),
        # every player in the save (world/, from `import`), else every other player observed
        "players": world or (player_cols(w, True), [r for r in rows if r["club"] != managed]),
        # a screenshot of just names (e.g. a shortlist) picks players already observed; otherwise the batch's files
        # with no screenshot batch: just a note (squad_changes is for the plan page's trends)
        "last": (player_cols(w, True, with_rating=False), *batched(rows, last_batches,
                                                lambda r, files, names: r["name"] in names if names
                                                else bool(players[r["name"]]["files"] & files)))
                if last_batches else (player_cols(w, True, with_rating=False), [], ["No screenshots yet: this page shows your latest set of FM screenshots."]),
        "staff": (staff_cols(roles, w.get("staff_names", {})), staff_rows),
        # the batch's files, plus anyone named in last_staff_names
        "last_staff": (staff_cols(roles, w.get("staff_names", {})), *batched(staff_rows, staff_batches,
                                                   lambda r, files, names: bool(staff[r["name"]]["files"] & files) or r["name"] in names))
                      if staff_batches else (staff_cols(roles, w.get("staff_names", {})), [], ["No screenshots yet: this page shows your latest set of FM staff screenshots."]),
        "charts": ([], chart),
        # plan: the best XI, then the development tiles (decision strip, youth pathway, loans, risers / fallers, decline watch), then the sell list last
        # (the best XI as a pitch with the decision strip beside it, the youth pathway, then rotation, loans, trends, the sell list)
        "plan": ([], (lambda dev: [*[t for t in xi if t.get("xi")], *[t for t in dev if t.get("kind") == "decision" or t.get("youth")], *[t for t in xi if t.get("kind") == "rotation"],
                                   *[t for t in dev if not (t.get("kind") == "decision" or t.get("youth"))], *[t for t in xi if t.get("sell") and t.get("kind") != "signsum"]])(
                      (lambda tiles: [*decision_strip(tiles), *tiles])([*([t for t in xi if t.get("youth")][:1]), *loans, *trends]))
                 or [{"note": "No plan yet: it needs the save file (import) and an `xi` list in save.toml (the tactic's slots)."}]),
        # who'd improve the XI, then young talents
        "signings": ([], [*([*(t for t in xi if t.get("kind") == "summer"), {"section": "Players who'd improve your XI", "xi": True}, *(t for t in xi if t.get("kind") == "signsum"), *(t for t in xi if t.get("xiCands")), *(t for t in xi if t.get("young"))]
                            if any(t.get("xiCands") for t in xi) else [{"note": "No signings yet: they need the save file (import) and an `xi` list in save.toml."}])]),
        "tactics": ([], tactics),  # the team and starters against the league, from the match data
        "finance": ([], fin),  # the club's money against its division, from finance/<date>/
    }
    ss = job_ss.result()
    wf = world_files(save_dir)
    brief = decision_brief(load_config().get("currency", "£"), wf[-1].name[:10] if wf else None, xi, fin, next((t for t in xi if t.get("youth")), None), trends, vac, tactics, competition_priority(cfg))
    extras = {
        "squad": {"top": [*brief, *contract_alerts(save_dir, managed, signed_up, xi)], "teams": squad_teams(cfg, signed_up),
                  # the stat strip's numbers that need Python: the club's money (the rest is counted in the page)
                  "stats": {**{k: club_budgets(save_dir, cfg, managed)[k] for k in ("transfer", "room", "wageBudget", "payroll")},
                            "youthReady": ((next((t for t in xi if t.get("youth")), None) or {}).get("counts") or {}).get("ready")}},
        "similar": merge_similar([j.result() for j in jobs_sim]),  # not a page: write_pages puts it in history/similar.js
        # the divisions' medians of the charts page's attributes, then players' search minimums per position
        "players": {"bottom": [{"section": "FM search helpers", "collapsed": True}, *filter(None, [division_medians(chart)]),
                               *filters(signed_up, w)]},
        # staff who'd beat the club's, then staff search minimums per role
        "staff": {"teams": staff_teams, "top": [*vac, *staff_coverage(club_staff, ss, roles, w.get("staff_names", {}), staff_limits(cfg, club_staff, list(roles))), *([{"kind": "staffBeat", "pos": "Staff who'd beat yours", "roles": ss}] if ss else [])],
                  "bottom": [{"section": "FM staff search minimums", "collapsed": True},
                             *staff_filters(club_staff, roles, w.get("staff_words", {}), w.get("staff_names", {}))]},
    }
    return cfg, pages, extras


# --- the build cache: out/<save>/.cache/build.json.gz ---

BUILD_CACHE_VERSION = "1"  # bump when the cache file's layout changes


def clear_memory_caches():
    """Drop the in-process caches (the world files' rows, the wage fits, the signing pools, the trend rows). A build starts and ends with
    this, so `watch` keeps no 128k-row world file between builds and never serves one from before a same-date re-import."""
    for fn in (read_world, world_strings, wage_fit):
        fn.cache_clear()
    _POOLS.clear()
    _BUDGETS.clear()
    _TREND_CACHE.clear()
    _GROWTH.clear()
    _growth_fp.cache_clear()
    _history_fp.cache_clear()
    # the speed memos: keyed on id() of dicts they hold, or on small values; cleared so `watch` doesn't grow over imports
    for memo in (_WEIGHTED_PLANS, _CURVE_MEMO, _LEVEL_TABLES, _POS_ZONE, _FP_MEMO, _UID_ROWS, _WAGE_EST, _STAFF_WORDS):
        memo.clear()
    _UID_HINT.clear()
    for fn in (zone_band,):
        fn.cache_clear()


def build_key(save):
    """Hash of everything build() reads: score.py's source (any code change misses), the Python's major.minor, the currency
    (config.toml's other settings only matter to import), every file under saves/<save>/ (save.toml, obs, staff, world, match, finance:
    path, size, content checksum), weights/*.toml and leagues/*. NOT the templates, theme.css, sort.js or headers.js: write_pages reads those
    afresh on every run. Raises OSError when a file can't be read (no caching then)."""
    parts = [BUILD_CACHE_VERSION, list(sys.version_info[:2]), file_fp(Path(__file__).resolve())[1:], load_config().get("currency", "£")]
    try:  # recent_batches() reads the saves/ repo's history, so a new commit there changes the pages
        parts.append(subprocess.run(["git", "-C", str(ROOT / "saves"), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        parts.append("no-saves-git")
    for base, pattern in ((ROOT / "saves" / save, "*"), (ROOT / "weights", "*.toml"), (LEAGUES, "*")):
        for p in sorted(base.rglob(pattern)):
            if p.is_file():
                parts.append([p.relative_to(ROOT).as_posix(), *file_fp(p)[1:]])
    return hashlib.blake2b(json.dumps(parts).encode("utf-8"), digest_size=20).hexdigest()


class _Tee:
    """Passes writes on to a stream and keeps them: the build's messages (warnings, timings) are replayed on a cache hit."""
    def __init__(self, real):
        self.real, self.parts = real, []

    def write(self, text):
        self.parts.append(text)
        return self.real.write(text)

    def __getattr__(self, name):
        return getattr(self.real, name)


_TIMING_LINE = re.compile(r"\d+(\.\d+)?s\b")  # a timing from the run that made the cache: stale on a hit


def build_cached(save):
    """build(save), from out/<save>/.cache/build.json.gz when nothing it reads has changed (build_key), else built and stored
    (the stored copy must dump to the same JSON as the original, else it isn't kept). The cache is JSON, so it syncs between computers."""
    path = out_root() / save / ".cache" / "build.json.gz"
    try:
        key = build_key(save)
    except OSError:
        return build(save)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            if not f.read(len(key) + 20).startswith('{"key":"' + key + '"'):  # the key leads the file (_write_cache): a stale one isn't parsed
                raise ValueError("stale")
            f.seek(0)
            c = json.load(f)
        if c.get("key") == key:
            for line in c["log"].splitlines():
                if not _TIMING_LINE.search(line):
                    print(line)
            print(f"[{save}] built pages loaded from out/{save}/.cache (nothing they read has changed)")
            return c["cfg"], c["pages"], c["extras"]
    except (OSError, EOFError, ValueError, KeyError, TypeError):  # none yet, or half-synced by OneDrive: build
        pass
    out, err = _Tee(sys.stdout), _Tee(sys.stderr)
    sys.stdout, sys.stderr = out, err
    try:
        result = build(save)
    finally:
        sys.stdout, sys.stderr = out.real, err.real
    log = "".join(out.parts + err.parts)
    if not _store_in_worker(path, key, log, result):
        _write_cache(path, key, log, result)
    return result


def _write_cache(path, key, log, result):
    """Stores a build's result as the cache file, unless it doesn't survive JSON unchanged or the folder isn't writable. True if stored."""
    try:
        payload = {"key": key, "log": log, "cfg": result[0], "pages": result[1], "extras": result[2]}
        blob = dumps(payload)
        if dumps(json.loads(blob)) != blob:  # a type JSON doesn't keep (a set, a tuple key): don't cache
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=1) as f:
            f.write(blob)
        os.replace(tmp, path)
        return True
    except (TypeError, ValueError, OSError):  # not serialisable, or the folder isn't writable: just no cache
        return False


def _write_cache_pickled(path, key, log, pickled):
    import pickle
    return _write_cache(path, key, log, pickle.loads(pickled))


_PENDING_STORE = []  # (the worker pool, its future, the arguments to store in this process if it fails)


def _store_in_worker(path, key, log, result):
    """Starts storing the cache in a worker process (the JSON, its check and the compression take ~2 s, and write_pages can run
    meanwhile); finish_cache() waits for it. False when workers aren't used or the result won't pickle: the caller stores it itself."""
    if not _workers_wanted():
        return False
    try:
        import pickle
        from concurrent.futures import ProcessPoolExecutor
        pickled = pickle.dumps(result, protocol=pickle.HIGHEST_PROTOCOL)
        pool = ProcessPoolExecutor(max_workers=1)
        _PENDING_STORE.append((pool, pool.submit(_write_cache_pickled, path, key, log, pickled), (path, key, log, result)))
        return True
    except Exception:
        return False


def finish_cache():
    """Waits for the cache store started by build_cached (storing it here if the worker failed)."""
    while _PENDING_STORE:
        pool, future, args = _PENDING_STORE.pop()
        try:
            future.result()
        except Exception:
            _write_cache(*args)
        pool.shutdown(wait=True)


def build_and_write(save, config):
    """build_cached + write_pages, with the in-process caches cleared before and after. Returns out/<save>. The history shards
    (write_world_history: a few seconds after an import, which adds a world file) are made in a worker process meanwhile."""
    clear_memory_caches()
    out = out_root() / save
    try:
        with _Stages() as stages:
            out.mkdir(parents=True, exist_ok=True)
            history = stages.submit(write_world_history, save, out)
            with phase("build"):
                cfg, pages, extras = build_cached(save)
            try:
                with phase("write pages"):
                    return write_pages(save, config, cfg, pages, extras, history)
            finally:
                finish_cache()
    finally:
        clear_memory_caches()


def dumps(data):
    """Compact JSON for the pages' data (no spaces after , and :)."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def round_chart(data):
    """The charts page's data with each player's scores to 2 decimals and %win / GKpts to 1 (output only: the filters page's
    medians and mark_core already used the full values), and keys that are None or False dropped. A copy."""
    r1 = lambda v: None if v is None else round(v, 1)
    # None and False are left out too (the page reads them all as missing: `== null`, truthiness, `??`): ~1 MB of "ref":false, "pts":null …
    return {**data, "players": [{k: v for k, v in {**p, "scores": {k: round(v, 2) for k, v in p["scores"].items()}, "win": r1(p["win"]),
                                                   "pts": r1(p.get("pts"))}.items() if v is not None and v is not False}
                                for p in data["players"]]}


def split_chart(data, out):
    """The charts page's data split by division, so the page embeds only the managed club's squad and loads a division when it is picked
    (a file:// page can load scripts, not fetch files): `data` (already round_chart'd) -> the page's inline data, and out/<save>/charts/<n>.js
    (`CHARTDIV(n,[players])`, n = the division's place in sorted order) per division with players other than the squad. The inline data
    carries `divisions` (code -> player count: what makes a division, MIN_DIVISION in the page), `files` (code -> n), `shared` (codes
    from leagues/) and `axis` (the axes span every division, so they can't depend on which are loaded: [min, max] of the role score of the
    first-team players in their best role, and of %win against minutes and against rating)."""
    players = data["players"]
    counts = {}
    for p in players:
        if p.get("division"):
            counts[p["division"]] = counts.get(p["division"], 0) + 1
    big = {d for d, n in counts.items() if n >= MIN_DIVISION}
    pool = [p for p in players if not p.get("squad") and p.get("division") in big]
    rng = lambda vs: [min(vs), max(vs)] if vs else None
    axis = {"score": rng([p["scores"][p["best"]] for p in pool if p.get("core") and p.get("best") in p["scores"]]),
            "winMinutes": rng([p["win"] for p in pool if p.get("win") is not None and p.get("minutes") is not None]),
            "winRating": rng([p["win"] for p in pool if p.get("win") is not None and p.get("rating") is not None and 5.8 <= p["rating"] <= 7.6])}
    codes = sorted(d for d in counts)
    files = {d: n for n, d in enumerate(codes)}
    folder = out / "charts"
    folder.mkdir(exist_ok=True)
    for d, n in files.items():
        ps = [p for p in players if p.get("division") == d and not p.get("squad")]
        (folder / f"{n}.js").write_text(f"CHARTDIV({n},{dumps(ps)});".replace("</", "<\\/"), encoding="utf-8")
    return {**data, "players": [p for p in players if p.get("squad") or not p.get("division")], "divisions": counts, "files": files,
            "shared": sorted({p["division"] for p in players if p.get("ref") and p.get("division")}), "axis": axis}


STATUS_SNIPPET = """<!--status--><div id="fmstatus" hidden></div><style>#fmstatus{position:fixed;right:12px;bottom:10px;z-index:50;font:12px system-ui,sans-serif;color:var(--fg2);background:var(--surface);border:1px solid var(--line);border-radius:999px;padding:4px 12px}#fmstatus a{color:var(--accent);cursor:pointer;text-decoration:underline}#fmstatus.err{color:var(--red)}</style><script>(function(){var B="__BUILD__",el=document.getElementById("fmstatus");
function show(){var st=window.FM_STATUS;if(!st)return;el.className="";
if(st.state==="updating"){el.hidden=false;el.textContent="updating\u2026 (started "+st.started+(st.step?", "+st.step:"")+")"}
else if(st.state==="error"){el.hidden=false;el.className="err";el.textContent="update failed: "+(st.msg||"see the console window")}
else if(st.build&&st.build!==B){el.hidden=false;el.innerHTML="updated "+st.updated+" \u00b7 <a>reload</a>";el.querySelector("a").onclick=function(){location.reload()}}
else el.hidden=true}
function poll(){if(document.hidden)return;var o=document.getElementById("fmst");if(o)o.remove();var s=document.createElement("script");s.id="fmst";s.src="status.js?"+Date.now();s.onload=show;document.head.appendChild(s)}
setInterval(poll,4000);poll()})()</script><!--/status-->"""


def build_warning(save_dir):
    """The page-header note for an FM build fmsave hasn't verified: from the newest world/<date>_import.json (written by import), else ''.
    Imports from before that file existed have none: nothing is shown."""
    files = sorted((save_dir / "world").glob("*_import.json"))
    try:
        info = json.loads(files[-1].read_text(encoding="utf-8")) if files else {}
    except (OSError, ValueError):
        return ""
    if not isinstance(info, dict) or not info:
        return ""
    parts = []
    if not info.get("known_build", True):
        parts.append(f"FM build {html.escape(str(info.get('build') or 'unknown'))} not verified by fmsave" + ("" if info.get("partial") else ": check a few values against FM"))
    if isinstance(info.get("partial"), list) and info["partial"]:
        try:
            parts.append(html.escape("partial import: " + partial_text(info["partial"], info.get("match_from"), info.get("finance_from"))))
        except (ValueError, TypeError):
            parts.append("partial import")
    if not parts:
        return ""
    text = " \u00b7 ".join(parts)
    title = "fmsave reads this build with its nearest known layout, so some values could be wrong"
    if info.get("partial"):
        title += "; a partial import keeps the older fixtures, league tables and match data"
    return f' <span class="xtag red" style="white-space: normal; height: auto; line-height: 1.4; padding: 2px 8px; border-radius: 12px" title="{title}">{text}</span>'


def write_pages(save, config, cfg, pages, extras=None, history=None):
    out = out_root() / save
    build_id = str(int(time.time()))  # this set of pages: the status line tells an open page when a newer one is there
    out.mkdir(parents=True, exist_ok=True)
    home = html.escape(cfg["short_name"])
    extras = extras or {}
    labels = {p: PAGE_LABELS.get(p, p.capitalize()) for p in (*PAGES, *EXTRA_PAGES)}  # nav labels and page titles: "Squad", "Plan", ...
    keys = {p: str(i) for i, p in enumerate(PAGES, 1)}  # 1-8; the extra pages have no key
    pagelist = " | ".join(f"{area}: " + " · ".join(f"{keys[p]} {labels[p]}" for p in ps) for area, ps in PAGE_AREAS)
    shown = [p for p in EXTRA_PAGES if len(pages[p]) > 2 and pages[p][2] and pages[p][1]]  # extra pages with screenshot batches
    for old in ("filters", "search"):  # pages since split or renamed: no stale copy left in out/
        (out / f"{old}.html").unlink(missing_ok=True)
    for old, new in PAGE_ALIASES.items():  # merged or renamed pages: a tiny redirect so old bookmarks work
        (out / f"{old}.html").write_text(f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="0; url={new}.html">'
                                          f'<title>moved to {new}</title></head><body><p>This page is now <a href="{new}.html">{new}</a>.</p></body></html>\n', encoding="utf-8")
    dates = [f.name[:10] for d in ("obs", "staff") for f in (ROOT / "saves" / save / d).glob("*.csv")]
    game_date = ""
    if dates:
        y, m, d = max(dates).split("-")
        game_date = f"{int(d)} {MONTHS_EN[int(m) - 1]} {y}"
    site = dumps({"pages": {keys[p]: p for p in PAGES}, "tiles": list(TILE_PAGES), "currency": config.get("currency", "£"),
                  "gameDate": max(dates, default=None), "shards": WORLD_SHARDS})  # the latest game date: the history overlay's "years ago"
    theme = (ROOT / "theme.css").read_text(encoding="utf-8")
    sort_js = "<script>\n" + (ROOT / "sort.js").read_text(encoding="utf-8") + (ROOT / "headers.js").read_text(encoding="utf-8") + "</script>"  # click-a-header sorting and header hover text, every page
    w = load_weights(cfg["weights"])
    weights = dumps({"GK": w["gk"], **w["outfield"], **w.get("staff", {})})  # for the history overlay
    win = dumps({a: [round(curve_value(pts, x), 2) for x in range(1, 19)]  # %win by level 1–18: the overlay's breakdown
                      for a, pts in w.get("win", {}).items()})
    pts = dumps({a: [round(pts_value(v, x), 2) for x in range(1, 21)]  # keeper pts by level 1–20: the overlay's breakdown
                      for a, v in w.get("gk_pts", {}).items()})
    warn = build_warning(ROOT / "saves" / save)
    for page, (columns, data, *batches) in pages.items():  # last pages: + their recent batches' labels
        on = ' class="on"'  # a backslash inside an f-string's braces needs Python 3.12
        nav = "".join(f'<span class="ngrp" role="group" aria-label="{area}">' + "".join(f'<a href="{p}.html"{on if p == page else ""} title="{labels[p]} (key {keys[p]})"><i>{keys[p]}</i> {labels[p]}</a>' for p in ps) + '</span>'
                      for area, ps in PAGE_AREAS)
        nav += "".join(f'<a class="extra" href="{p}.html"{on if p == page else ""}>{labels[p]}</a>' for p in EXTRA_PAGES if p in shown or p == page)
        head = f'<div class="head"><h1>{labels[page]}</h1><span class="sub">{home}{" · " + game_date if game_date else ""}{warn}</span></div>'  # page title; club · game date
        if isinstance(data, dict) and data.get("world"):
            data = write_world_more(data, out)
        data = dumps(split_chart(round_chart(data), out) if page == "charts" else data).replace("</", "<\\/")  # a "</script>" in a name can't end the script
        template = (ROOT / {"charts": "charts.html", "tactics": "tactics.html", "finance": "finance.html"}.get(page, "template.html")).read_text(encoding="utf-8")
        page_html = (template.replace("__THEME__", theme).replace("__SORT__", sort_js).replace("__NAV__", nav)
                     .replace("__HEAD__", head).replace("__TITLE__", f"{home} · {labels[page]}").replace("__SAVE__", save)
                     .replace("__HOME__", home).replace("__PAGE__", page).replace("__SITE__", site)
                     .replace("__BATCHES__", dumps(batches[0] if batches else []))
                     .replace("__PAGELIST__", pagelist)  # labels are escaped already
                     .replace("__EXTRAS__", dumps(extras.get(page, {})).replace("</", "<\\/"))
                     .replace("__COLS__", dumps(columns)).replace("__WEIGHTS__", weights).replace("__WIN__", win).replace("__PTS__", pts).replace("__DATA__", data))
        (out / f"{page}.html").write_text(page_html.replace("</body>", STATUS_SNIPPET.replace("__BUILD__", build_id) + "</body>"), encoding="utf-8")
    if history is not None:  # started by build_and_write, in a worker process
        history.result()
    else:
        write_world_history(save, out)
    write_player_stats(save, out)
    write_similar(out, extras.get("similar"))
    write_status(save, state="idle", build=build_id, updated=time.strftime("%H:%M"), step="", msg="")  # last: pages and history are all there now
    print(f"[{save}] out/{save}/: " + ", ".join(f"{p} ({world_count(d) if isinstance(d, dict) and 'total' in d else len(d['rows']) if isinstance(d, dict) else sum(0 in r.get('batches', [0]) for r in d)})" for p, (_, d, *_) in pages.items()
                                                 if p not in (*TILE_PAGES, "charts", "tactics", "finance")))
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

FMSAVE_PYTHON = ["uvx", "--python", "3.14", "--with", "fmsave>=0.18.2", "python"]  # uv fetches fmsave and Python 3.14 itself (~12% faster than 3.12 on the save); 0.18.2 = first to read FM 27.2 whole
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
              "ambition", "team_slot", "right_foot", "future_club", "future_date", "future_wage"]  # then attributes (older files end at rating, loan, positions or loan_from)
# contract_end: YYYY-MM-DD or empty. ca / pa: FM's current and potential ability, 1–200 (true values; FM shows stars). pa_range: fmsave's
# `ability_potential_range_code` for a potential FM stores as a range (empty in every player of the one save checked: pa is then the number).
# consistency, important_matches, injury_proneness: FM's hidden attributes, 1–20; professionalism, ambition: personality, 1–20.
# team_slot (from 2030-11-28): the player's registered team's place in his club's team list, 0 for the first team (fmsave's `team_slot`,
# unconfirmed; which side each other slot is isn't stored, so save.toml's `team_names` names them). Empty when unresolved. On loan: the lending side's team isn't kept.
# right_foot: fmsave's `right_foot`, 1-20 like `foot` (the left foot); files from before it was imported lack it, and the foot pills then show only a strong left foot.
# future_club / future_date / future_wage (from 2032-07-14): an agreed move that has not started: fmsave's contract chain holds a record starting after the game date at another club
# (a pre-contract, or a completed transfer whose window has not opened); the club's short name, the start date (YYYY-MM-DD) and the new weekly wage. Empty for everyone else.
# `leaving()` reads it: a managed-club player with a future_date after the world file's date is treated as gone.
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


def _dbkey(comp_db, cid):
    """A competition's key in divisions.toml: its database id; a competition fmsave gives none (the Belgian Pro League before fmsave 0.18.1) gets
    "c<save's competition id>", which auto-coding can use but divisions.toml can't pin (the id is the save's own)."""
    db = comp_db.get(cid)
    return db if db else (f"c{cid}" if cid is not None else None)


def _dbnum(db):
    return int(db) if str(db).isdigit() else 0


def auto_league_codes(cand, clubs, nations, coded, div):
    """Codes for the one-nation leagues that are loaded but not in divisions.toml: {database id: (code, club uids)}. `cand`: {database id:
    {"uids": first teams, "per": {uid: matches}}} (a table's clubs, or a competition's shape from the fixtures); `coded` = divisions.toml's
    [divisions]; `div` = each club's code so far (a club already in a coded league is left there). A league needs 8+ men's first teams
    from one nation (a continental competition has several nations). A club in several candidates (a Brazilian state championship beside
    the national league) belongs to the one where it plays most matches, then the higher-reputation one; a league left with under 8
    clubs goes. Tier = a number the nation's coded leagues don't use, the highest mean club reputation first (ESP1, ESP2 ...; FRA with
    FRA2 and FRA3 coded gets FRA1). Only a guess at the real league: pin it by adding the printed `id = "code"` line to divisions.toml."""
    rep = lambda u: int(clubs[u]["reputation"] or 0)
    taken = {u for u, d in div.items() if re.search(r"\d$", d)}  # already in a coded league
    live = {}
    for db, c in cand.items():
        uids = {u for u in c["uids"] if u in clubs and clubs[u].get("gender") != "women" and u not in taken}
        if len(uids) >= 8 and len({clubs[u]["nation_id"] for u in uids}) == 1:
            live[db] = {"uids": uids, "per": c["per"]}
    members = {}
    for _ in range(3):  # a league that falls under 8 clubs frees its clubs for the others
        members = {}
        mean = {db: sum(rep(u) for u in c["uids"]) / len(c["uids"]) for db, c in live.items()}
        for u in sorted({u for c in live.values() for u in c["uids"]}):
            best = max((db for db, c in live.items() if u in c["uids"]), key=lambda db: (live[db]["per"].get(u, 0), mean[db], -_dbnum(db)))
            members.setdefault(best, []).append(u)
        small = [db for db in live if len(members.get(db, ())) < 8]
        if not small:
            break
        for db in small:
            del live[db]
    members = {db: us for db, us in members.items() if db in live and len(us) >= 8}
    used = {}  # nation code -> tiers of its coded leagues
    for code in coded.values():
        m = re.match(r"([A-Z]{3})(\d+)", code)
        used.setdefault(m.group(1), set()).add(int(m.group(2)))
    out = {}
    by_nation = {}
    for db, us in members.items():
        nat = nations.get(clubs[us[0]]["nation_id"])
        if nat:
            by_nation.setdefault(nat, []).append((-sum(rep(u) for u in us) / len(us), _dbnum(db), db))
    for nat, leagues in by_nation.items():
        tier = 0
        for _, _, db in sorted(leagues):
            tier += 1
            while tier in used.get(nat, ()):
                tier += 1
            out[db] = (f"{nat}{tier}", sorted(members[db]))
    return out


def club_divisions(tmp, clubs):
    """Each club's division code: its first team's league (ENG3), else its nation's code (ESP); plus the leagues given a code here
    (`unnamed`: (database id, code, club names)). A league loaded in the save but not in divisions.toml is coded by `auto_league_codes`."""
    codes = load_toml(DIVISIONS)
    nations = {n["nation_id"]: codes["nations"].get(n["database_id"], "") for n in read_csv(tmp / "nations.csv")}
    comp_db = {c["id"]: c["database_id"] for c in read_csv(tmp / "competitions.csv")}
    div = {uid: nations.get(c["nation_id"], "") for uid, c in clubs.items()}
    comps = {}  # competition -> its tables' teams (a split league or a cup's groups has several tables)
    lt = tmp / "league_tables.json"  # missing when the leagues unit was skipped (partial import): then only the nation's code is known here
    for t in (json.loads(lt.read_text(encoding="utf-8")) if lt.exists() else []):
        comps.setdefault(_dbkey(comp_db, str(t["competition_id"])), []).append([x for x in t["teams"] if x["club_uid"] is not None])
    cand = {}  # leagues with no code yet: database id -> {"uids": first teams, "per": {uid: matches this season}}
    for db, tables in comps.items():
        tables = [teams for teams in tables if len(teams) >= 8]  # not cup groups or play-offs (the Premier League has a 2-team table)
        if not tables or any(x["team_slot"] != 0 for teams in tables for x in teams):  # nor youth or reserve leagues
            continue
        uids = [str(x["club_uid"]) for teams in tables for x in teams]
        if db in codes["divisions"]:
            div.update({u: codes["divisions"][db] for u in uids})
        else:
            cand[db] = {"uids": set(uids), "per": {}, "table": True}
    # a coded league with no qualifying table (its season is over: FM drops or resets the table in the off-season) is read from its
    # fixtures: the club set of its latest season in the data (the next season's once FM has made them: promotion and relegation
    # are then applied). Only coded leagues, so a cup or a reserve competition is never read as a division.
    tabled = {db for db, tables in comps.items() if db in codes["divisions"]
              and any(len(t) >= 8 for t in tables) and not any(x["team_slot"] != 0 for t in tables for x in t if len(t) >= 8)}
    lc = tmp / "league_clubs.json"  # older imports of fmsave_read lack it
    for cid, years in (json.loads(lc.read_text(encoding="utf-8")) if lc.exists() else {}).items():
        db = _dbkey(comp_db, cid)
        if db in codes["divisions"] and db not in tabled and years:
            div.update({u: codes["divisions"][db] for u in map(str, years[max(years, key=int)]) if u in div})
    # leagues in no table (FM keeps none for many leagues, and drops them in the off-season) are found from the fixtures' shape
    # (fmsave_read's league_shape.json: competitions where about every pair of 8-40 first teams meets, so not cups)
    ls = tmp / "league_shape.json"
    for cid, years in (json.loads(ls.read_text(encoding="utf-8")) if ls.exists() else {}).items():
        db = _dbkey(comp_db, cid)
        if db is not None and db not in codes["divisions"] and years:
            per = {str(u): n for u, n in years[max(years, key=int)]["per"].items()}
            cand[db] = {"uids": set(per), "per": per}
    # a table is authoritative: a fixtures-shaped candidate whose clubs all sit in another competition's table (an 8-club championship group
    # beside the 20-club league) would otherwise win the clubs they share, as a table candidate has no match counts
    tabled_sets = [c["uids"] for c in cand.values() if c.get("table")]
    for db in [db for db, c in cand.items() if not c.get("table") and any(c["uids"] < t for t in tabled_sets)]:
        del cand[db]
    skip = {str(i) for i in codes.get("not_leagues", {}).get("ids", [])}  # league-shaped but not a national tier (Brazil's state championships)
    auto = auto_league_codes({db: c for db, c in cand.items() if db not in skip}, clubs, nations, codes["divisions"], div)
    for db, (code, uids) in auto.items():
        div.update({u: code for u in uids})
    unnamed = [(db, code, [clubs[u]["short_name"] for u in uids[:4]]) for db, (code, uids) in sorted(auto.items(), key=lambda x: x[1][0])]
    # a nation with coded leagues: its clubs in none of them are below them all (ENG7: English clubs below step 6), unless
    # their reputation is above every club's in its lowest coded league: then a league the save has no table for (a top
    # league, or a club in European competition), so the nation's code alone
    bottom = {}
    for code in [*codes["divisions"].values(), *(c for c, _ in auto.values())]:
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


MATCH_UNITS = ("leagues", "tmstats", "lineups", "history", "tactics")  # fmsave_read units that feed match/<date>/: one failed = no new match folder
PARTIAL_WHAT = "fixtures, league tables and match data"


def read_failed_units(tmp):
    """{unit: one-line error} of the fmsave_read units skipped for a layout error (failed_units.json); {} when none, or an older reader."""
    try:
        got = json.loads((tmp / "failed_units.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in got.items()} if isinstance(got, dict) else {}


def prior_world_divs(save_dir):
    """{club name: {nation code: division code}} from the newest world/<date>.csv.gz (not the staff file), names as that file stores them; {} if
    there is none. The nation is the code's first three letters (BEL of BEL1); a name shared by clubs of one nation gets its most common code there."""
    import gzip
    files = sorted(f for f in (save_dir / "world").glob("*.csv.gz") if not f.name.endswith("_staff.csv.gz"))
    if not files:
        return {}
    seen = {}
    csv.field_size_limit(2**30)
    with gzip.open(files[-1], "rt", newline="", encoding="utf-8") as g:
        rd = csv.DictReader(g)
        for r in rd:
            if r.get("club") and r.get("div"):
                seen.setdefault(r["club"], {}).setdefault(r["div"][:3], Counter())[r["div"]] += 1
    return {name: {nat: c.most_common(1)[0][0] for nat, c in by.items()} for name, by in seen.items()}


def club_nation_codes(tmp, clubs):
    """{club uid: nation code (ESP)} from clubs.csv's nation_id through nations.csv and divisions.toml's [nations]; '' where unknown."""
    codes = load_toml(DIVISIONS)
    nations = {n["nation_id"]: codes["nations"].get(n["database_id"], "") for n in read_csv(tmp / "nations.csv")}
    return {uid: nations.get(c["nation_id"], "") for uid, c in clubs.items()}


def carry_divisions(divs, clubs, uid, managed, prior, nat):
    """(divs, n): `divs` (club uid -> code, from club_divisions) with the code of every club named in `prior` (prior_world_divs: name -> {nation: code},
    the world file's names: the managed club under `managed`, the rest by short name) put over it; n = clubs carried. `nat` = club uid -> nation code
    (club_nation_codes): a club only takes the code its name had in its own nation, so two clubs of one name in different nations don't swap divisions.
    A club not in `prior`, or with no entry for its nation, keeps its own."""
    out, n = {}, 0
    for u, d in divs.items():
        name = managed if u == uid else clubs[u]["short_name"] if u in clubs else ""
        code = prior.get(name, {}).get(nat.get(u) or "\0")
        if code:
            out[u], n = code, n + 1
        else:
            out[u] = d
    return out, n


def partial_text(partial, match_from=None, finance_from=None):
    """What a partial import left out, for the pages' header note: 'fixtures, league tables and match data from 4 Aug 2034; finance from ...'."""
    day = lambda d: f"{int(d[8:10])} {datetime.date.fromisoformat(d):%b} {d[:4]}"
    parts = []
    if any(u in MATCH_UNITS for u in partial):
        parts.append(PARTIAL_WHAT + (f" from {day(match_from)}" if match_from else " not read"))
    if "finance" in partial:
        parts.append("finance" + (f" from {day(finance_from)}" if finance_from else " not read"))
    return "; ".join(parts)


CANDIDATES_EVERY_DAYS = 30  # fmsave's staff_candidates (~33,500 unemployed people, 15 s of CPU and a process of their own) are re-read only every this many game days, or with --full


def write_staff_world(tmp, save_dir, date, clubs, nations, rate, words):
    """world/<date>_staff.csv.gz: every staff member in the game, employed (staff.csv) and the rest of fmsave's candidates
    (free agents, and people with no club known: `status` says which). Attributes as FM's words, like staff/*.csv. Wage ×
    money_rate, in fmsave's unit (per week for players: staff not checked against FM)."""
    import gzip
    fresh = (tmp / "staff_candidates.csv").exists()  # not read this time (CANDIDATES_EVERY_DAYS): the last import's unemployed carry over
    staff, cands = read_csv(tmp / "staff.csv"), read_csv(tmp / "staff_candidates.csv") if fresh else []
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
    header = ["uid", "name", "age", "club", "job", "nat", "wage", "contract_end", "status", "ca", "pa", *map(fm_name, keys)]
    carried = 0
    if not fresh:  # the people with no club, as the last import left them (anyone hired since is in staff.csv: `seen`)
        prior = sorted(save_dir.glob("world/*_staff.csv.gz"))  # the same date's file, when re-importing, is read before it is replaced
        if not prior:
            raise SystemExit("No earlier world/*_staff.csv.gz to carry the unemployed staff over from: import with --full")
        with gzip.open(prior[-1], "rt", newline="", encoding="utf-8") as g:
            rd = csv.reader(g)
            if next(rd) != header:
                raise SystemExit(f"{prior[-1].name}'s columns differ from this save's: import with --full")
            for r in rd:
                if r[8] != "employed" and r[0] not in seen:
                    rows.append(r)
                    carried += 1
    with gzip.open(out, "wt", newline="", encoding="utf-8", compresslevel=6) as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow(header)
        wr.writerows(rows)
    if fresh:
        (save_dir / "world" / "staff_candidates.txt").write_text(date, encoding="utf-8")
    return f"world/{out.name} ({len(rows)}{'' if fresh else f', {carried} unemployed carried over'})"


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
        # also whole: every competition the first team (slot 0) plays in (European competitions, the cup); fmsave_read.py wrote them whole
        first = {r[h["competition_id"]] for r in fx[1:] if (r[h["home_club_uid"]] == uid and r[h["home_team_slot"]] == "0")
                 or (r[h["away_club_uid"]] == uid and r[h["away_team_slot"]] == "0")}
        fixture_ok = lambda r, _h: r[h["competition_id"]] == comp or r[h["competition_id"]] in first             or uid in (r[h["home_club_uid"]], r[h["away_club_uid"]])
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
    if (m / "lineups.csv").exists():  # the managed club's recent starters' positions: which stored tactic is in use (active_tactic)
        gz(m / "lineups.csv", "lineups")
    return f"match/{date} ({', '.join(counts)})"


def write_finance(tmp, save_dir, date, clubs, uid, managed, rate):
    """finance/<date>/: every club's monthly money rows (finance.csv.gz) and sponsorship contracts (sponsorships.csv.gz), with the club's
    short name (the managed club under save.toml's name, as in world/) and money x money_rate; stadium.json: the managed club's home
    ground, when fmsave_read.py found one. fmsave only keeps a series for the clubs of the league nations the save tracks."""
    import gzip
    f = tmp / "finance"
    if not (f / "finance.csv").exists():
        return ""
    out = save_dir / "finance" / date
    out.mkdir(parents=True, exist_ok=True)
    name = lambda r: managed if r["club_uid"] == uid else clubs[r["club_uid"]]["short_name"] if r["club_uid"] in clubs else r["club_name"]
    money_cols = ["balance", "transfer_budget_remaining", "wage_budget_weekly", "wage_payroll_weekly", "income_excluding_transfers", "net_transfers",
                  "wage_bill", "net", "expenditure_excluding_transfers", "total_income", "total_expenditure"]
    conv = lambda v: round(float(v) * rate) if v not in ("", None) else ""
    fin = read_csv(f / "finance.csv")
    with gzip.open(out / "finance.csv.gz", "wt", newline="", encoding="utf-8", compresslevel=6) as g:
        wr = csv.writer(g, lineterminator="\n")
        wr.writerow(["club_uid", "club", "month", *money_cols])
        wr.writerows([r["club_uid"], name(r), r["month"], *(conv(r[c]) for c in money_cols)] for r in fin)
    sp = read_csv(f / "sponsorships.csv") if (f / "sponsorships.csv").exists() else []
    with gzip.open(out / "sponsorships.csv.gz", "wt", newline="", encoding="utf-8", compresslevel=6) as g:
        wr = csv.writer(g, lineterminator="\n")
        wr.writerow(["club_uid", "club", "kind", "start", "end", "total_value", "annual_value"])
        wr.writerows([r["club_uid"], name(r), f"Type {r['kind_raw']}" if r["kind"] == "UNKNOWN" else r["kind"].replace("_", " ").capitalize(),
                      r["start"], r["end"], conv(r["total_value"]), conv(r["annual_value"])] for r in sp)
    ground = next((r for r in read_csv(f / "stadium.csv") if r["club_uid"] == uid), None) if (f / "stadium.csv").exists() else None
    stadium = out / "stadium.json"
    if ground:
        stadium.write_text(json.dumps({"capacity": int(ground["total_capacity"] or 0), "seated": int(ground["seated_capacity"] or 0)}), encoding="utf-8")
    else:
        stadium.unlink(missing_ok=True)
    return f"finance/{date} ({len(fin)} months, {len(sp)} sponsorships{', ground' if ground else ''})"


def _write_match_finance(tmp, save_dir, date, divs, uid, reuse, match, finance, clubs, managed, rate):
    """The match/ and finance/ write-ups of an import (a worker process runs this beside the players' world file): (match note, finance note)."""
    return (write_match(tmp, save_dir, date, [], divs, uid, reuse) if match else "",
            write_finance(tmp, save_dir, date, clubs, uid, managed, rate) if finance else "")


def candidates_since(save_dir):
    """The game date the staff candidates (the people with no club) were last read, or None (never, or no staff world file to carry on from)."""
    try:
        marker = (save_dir / "world" / "staff_candidates.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return marker if re.fullmatch(r"\d{4}-\d{2}-\d{2}", marker) and any(save_dir.glob("world/*_staff.csv.gz")) else None


FMSAVE_MIN_FILE = "fmsave_min.txt"  # in out_root()/.cache: the newest fmsave version a partial import found; the default uvx command then requires at least it


def fmsave_min_version():
    """The version stored in out_root()/.cache/fmsave_min.txt, or '' (no file, unreadable, not a version)."""
    try:
        v = (out_root() / ".cache" / FMSAVE_MIN_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return v if version_tuple(v) and re.fullmatch(r"\d+(?:\.\d+)*", v) else ""


def store_fmsave_min(version):
    """Remember `version` as the least fmsave the default uvx command may resolve (plain uvx can keep an old cached environment). Never lowers it."""
    cur = fmsave_min_version()
    if not version_tuple(version) or (cur and version_tuple(cur) >= version_tuple(version)):
        return
    try:
        d = out_root() / ".cache"
        d.mkdir(parents=True, exist_ok=True)
        (d / FMSAVE_MIN_FILE).write_text(str(version).strip(), encoding="utf-8")
    except OSError:
        pass


def default_fmsave_cmd():
    """FMSAVE_PYTHON, with `fmsave>=<stored version>` in place of the built-in minimum when fmsave_min.txt holds a higher one."""
    v = fmsave_min_version()
    if v and version_tuple(v) > version_tuple(FMSAVE_PYTHON[4][len("fmsave>="):]):
        return [*FMSAVE_PYTHON[:4], f"fmsave>={v}", *FMSAVE_PYTHON[5:]]
    return list(FMSAVE_PYTHON)


def is_default_cmd(cmd):
    """True for the default uvx command, with whichever fmsave minimum it carries."""
    return (len(cmd) == len(FMSAVE_PYTHON) and cmd[0] == "uvx" and cmd[:4] == FMSAVE_PYTHON[:4] and cmd[4].startswith("fmsave>=")
            and cmd[5:] == FMSAVE_PYTHON[5:])


def refresh_cmd(cmd, stderr):
    """The default uvx command with `--refresh-package fmsave` right after uvx, when stderr is a layout error; else None. Only on a failure:
    the retry only runs after a layout error."""
    return [cmd[0], "--refresh-package", "fmsave", *cmd[1:]] if is_default_cmd(cmd) and layout_error(stderr) else None


VERSION_CHECK_SECS = 60
VERSION_CODE = "import importlib.metadata as m; print(m.version('fmsave'))"


def version_check_cmd(cmd):
    """The command that prints the newest fmsave uvx resolves (cache refreshed) for the default uvx command: same flags, a one-line script."""
    return [cmd[0], "--refresh-package", "fmsave", *cmd[1:], "-I", "-c", VERSION_CODE]


def needs_version_check(cmd, failed):
    """True when a partial import (units in failed) ran with the default uvx command: only then is a newer fmsave worth asking for."""
    return bool(failed) and is_default_cmd(cmd)


def version_tuple(v):
    parts = re.match(r"\d+(?:\.\d+)*", str(v or "").strip())
    return tuple(int(x) for x in parts.group(0).split(".")) if parts else None


def partial_decision(cmd, failed, ran, latest):
    """"rerun" when a partial import on the default uvx command should be read again with a refreshed fmsave (the newest version is higher
    than the one the import ran with), else "keep". `latest` None = the check failed (offline, timeout); a version it can't compare = keep."""
    if not needs_version_check(cmd, failed):
        return "keep"
    a, b = version_tuple(ran), version_tuple(latest)
    return "rerun" if a and b and b > a else "keep"


def latest_fmsave_version(cmd):
    """The newest fmsave version uvx resolves with a refreshed cache, or None (offline, no answer within VERSION_CHECK_SECS, odd output)."""
    try:
        r = subprocess.run(version_check_cmd(cmd), capture_output=True, text=True, encoding="utf-8", timeout=VERSION_CHECK_SECS)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip().splitlines()
    return out[-1].strip() if r.returncode == 0 and out and version_tuple(out[-1]) else None


class ReadSaveFailed(SystemExit):
    """fmsave_read.py failed: the message is the console text, `short` the one or two lines the pages' status chip shows."""
    def __init__(self, short, detail):
        super().__init__(f"Reading the save failed: {short}\n{detail}")
        self.short = short


_EXC_LINE = re.compile(r"(?:[\w.]*(?:Error|Exception)(?::|\s|$)|error:)")  # a Python exception line, or uv's lowercase `error: ...`
LAYOUT_ERROR_WORDS = ("layout differs", "save layout", "known build")  # fmsave can't read this FM build (yet); not its general ReaderCheckError
CHIP_MAX = 290  # status_error cuts the chip text at 300
LAYOUT_HINT = "fmsave can't read this FM build yet (FM was probably updated): wait for a new fmsave release, then run update again"
LAYOUT_HINT_RETRIED = "no newer fmsave can read it yet (FM was probably updated): wait for a new fmsave release, then run update again"


def layout_error(stderr):
    """True if fmsave_read's stderr says fmsave doesn't know this save's layout (an FM build newer than the installed fmsave)."""
    return any(w in stderr for w in LAYOUT_ERROR_WORDS)


def exception_line(stderr, limit=170):
    """The last line of stderr that looks like an exception (module prefix and fmsave's report-it URL dropped), cut to `limit` characters."""
    lines = [l.strip() for l in stderr.strip().splitlines() if l.strip()]
    exc = next((l for l in reversed(lines) if _EXC_LINE.match(l)), lines[-1] if lines else "no error text")
    exc = re.sub(r"^(?:\w+\.)+(?=\w*(?:Error|Exception))", "", exc)
    exc = re.sub(r"\s*Please report it at \S+", "", exc)
    return exc if len(exc) <= limit else exc[:limit - 1] + "\u2026"


def read_failure(stderr, hint=LAYOUT_HINT):
    """(short, detail) for a failed fmsave_read.py run: short = the exception line, then a plain hint when it is a layout error (FM updated,
    fmsave not yet), at most CHIP_MAX characters (the exception part is cut to leave room for the hint); detail = the stderr's last ~1500
    characters, for the console only."""
    suffix = f" | {hint}" if layout_error(stderr) else ""
    exc = exception_line(stderr, min(170, CHIP_MAX - len(suffix)))
    return exc + suffix, stderr.strip()[-1500:]


def retry_failure(first_stderr, retry_stderr):
    """(short, detail) once the refreshed run failed too. The first run's error is what the user needs: a retry that failed for another reason
    (offline, uv) is only a console note; a retry that hit the layout error again means no newer fmsave reads the save yet."""
    if layout_error(retry_stderr):
        return read_failure(first_stderr, LAYOUT_HINT_RETRIED)
    short, detail = read_failure(first_stderr)
    first = next((l.strip() for l in retry_stderr.splitlines() if l.strip()), "no error text")
    return short, f"(checking for a newer fmsave failed: {first[:200]})\n{detail}"


def import_save(save, config, save_file=None, match=True, finance=True, full=False):
    """Read the FM save file with fmsave. The managed club's players and staff become a squad screen and a staff screen
    would (obs/<date>_<club>-save_{outfield,gk}.csv, staff/<date>_<club>-save.csv); every player in the game goes to
    world/<date>.csv.gz for the players page. All dated the game date."""
    import gzip
    import shlex
    import shutil
    import tempfile
    save_dir = ROOT / "saves" / save
    cfg = load_save_toml(save_dir / "save.toml")
    path = Path(save_file or cfg.get("save_file") or "").expanduser()
    if not (save_file or cfg.get("save_file")):
        raise SystemExit(f'saves/{save}/save.toml has no save_file: add save_file = "<path to the .fm file>", or pass --file')
    if not path.is_file():
        raise SystemExit(f"Save file not found: {path}")
    cmd = shlex.split(config["fmsave_python"]) if config.get("fmsave_python") else default_fmsave_cmd()
    if is_default_cmd(cmd) and not shutil.which("uvx"):
        raise SystemExit("Reading the save needs uv (https://docs.astral.sh/uv/), or a Python 3.12+ with fmsave installed "
                         '(`pip install fmsave`) named in config.toml: fmsave_python = "<command>"')
    managed, currency, rate = cfg["managed_club"], config.get("currency", "£"), float(config.get("money_rate", 1))
    words = load_weights(cfg["weights"]).get("staff_words", {})

    tmp_dir = tempfile.TemporaryDirectory()
    stages = _Stages()  # the staff / match / finance write-ups run in worker processes beside the players' world file
    try:
        tmp = Path(tmp_dir.name)
        t0 = time.time()
        copy = tmp / "save.fm"  # FM may be writing the real one
        with phase("copy save"):
            before = path.stat()
            shutil.copyfile(path, copy)
            after = path.stat()
        if (before.st_mtime, before.st_size) != (after.st_mtime, after.st_size):
            raise SystemExit(f"{path.name} changed while it was being copied (FM is saving): try again in a few seconds")
        def has_rows(f):  # an empty history (an import that came out empty) must not be reused
            if not f.exists():
                return False
            with gzip.open(f, "rt", encoding="utf-8") as g:
                return sum(1 for _ in zip(g, range(2))) > 1
        prior = sorted(d for d in (save_dir / "match").glob("*") if has_rows(d / "player_season_history.csv.gz")) if (save_dir / "match").is_dir() else []
        flags = ["--no-match"] if not match else [f"--reuse-history={prior[-1].name}"] if prior else []  # last season's history doesn't change
        if not finance:
            flags.append("--no-finance")
        since = None if full else candidates_since(save_dir)
        if since:
            flags.append(f"--candidates-since={since}")  # fmsave_read skips the unemployed staff while they are under CANDIDATES_EVERY_DAYS old
        with phase("fmsave"):
            args = ["-I", str(ROOT / "fmsave_read.py"), str(copy), str(tmp), *flags, f"--candidates-every={CANDIDATES_EVERY_DAYS}"]
            r = subprocess.run([*cmd, *args], capture_output=True, text=True, encoding="utf-8")
            failure = read_failure(r.stderr) if r.returncode else None
            refreshed = refresh_cmd(cmd, r.stderr) if r.returncode else None
            if refreshed:  # uvx reuses its cached fmsave: after a layout error ask once for a newer one
                print("fmsave can't read this save: checking for a newer fmsave\u2026")
                first_stderr = r.stderr
                r = subprocess.run([*refreshed, *args], capture_output=True, text=True, encoding="utf-8")
                failure = retry_failure(first_stderr, r.stderr) if r.returncode else None
        if failure:
            raise ReadSaveFailed(*failure)
        read_secs = time.time() - t0
        post_t0 = time.perf_counter()
        if r.stdout.strip():
            print(r.stdout.strip())  # fmsave_read's per-task seconds: the slowest one is what the import waits for
        info = json.loads((tmp / "info.json").read_text(encoding="utf-8"))
        if needs_version_check(cmd, read_failed_units(tmp)):  # a partial import never fails, so ask here whether a newer fmsave is out (once)
            ran, latest = info.get("fmsave_version", ""), latest_fmsave_version(cmd)
            if partial_decision(cmd, read_failed_units(tmp), ran, latest) == "rerun":
                print(f"a newer fmsave ({latest}) is out: reading the save again with it")
                store_fmsave_min(latest)  # later updates ask uvx for at least this version
                tmp2 = Path(tempfile.mkdtemp(dir=tmp_dir.name))
                r2 = subprocess.run([cmd[0], "--refresh-package", "fmsave", *cmd[1:], *args[:3], str(tmp2), *args[4:]],
                                    capture_output=True, text=True, encoding="utf-8")
                if r2.returncode:  # the newer fmsave failed: the first (partial) result is still good
                    err = next((l.strip() for l in r2.stderr.splitlines() if l.strip()), "no error text")
                    print(f"reading with the newer fmsave failed ({err[:200]}): keeping the partial import")
                else:
                    r, tmp = r2, tmp2
                    if r.stdout.strip():
                        print(r.stdout.strip())
                    info = json.loads((tmp / "info.json").read_text(encoding="utf-8"))
            else:
                print(f"fmsave {ran or '?'} is the newest available" if latest else "could not check for a newer fmsave: keeping the partial import")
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
        uid = club["club_uid"]
        failed = read_failed_units(tmp)  # units fmsave_read skipped for a layout error (this FM build's fixtures / stadiums): a partial import
        partial, match_from, finance_from = sorted(failed), None, None
        if failed:
            for u, msg in failed.items():
                print(f"Not read: {u} ({msg})")
            if "leagues" in failed:  # no league tables or fixtures: each club keeps the division the last import gave it
                divs, carried = carry_divisions(divs, clubs, uid, managed, prior_world_divs(save_dir), club_nation_codes(tmp, clubs))
                print(f"Divisions carried over from the last import for {carried} of {len(divs)} clubs (the rest by nation only)")
            old = sorted(d.name for d in (save_dir / "match").glob("*") if (d / "fixtures.csv.gz").is_file()) if (save_dir / "match").is_dir() else []
            if any(u in MATCH_UNITS for u in failed):
                match_from = old[-1] if old else None  # the tactics page stays at the last whole match folder (also with --no-match)
            if match and any(u in MATCH_UNITS for u in failed):  # a partly new match folder would mislead the tactics page: keep the last whole one
                match = False
            if finance and "finance" in failed:
                finance = False
                old = sorted(d.name for d in (save_dir / "finance").glob("*")) if (save_dir / "finance").is_dir() else []
                finance_from = old[-1] if old else None
        (save_dir / "world").mkdir(exist_ok=True)
        slim = {u: {"gender": c["gender"], "short_name": c["short_name"]} for u, c in clubs.items()}  # all the workers read of a club
        reuse_dir = prior[-1] if prior and json.loads((tmp / "reused_history.json").read_text()) else None
        job_staff = stages.submit(write_staff_world, tmp, save_dir, date, slim, nations, rate, words)
        job_mf = stages.submit(_write_match_finance, tmp, save_dir, date, divs, uid, reuse_dir, match, finance, slim, managed, rate)
        players, staff = read_csv(tmp / "players.csv"), read_csv(tmp / "staff.csv")
        future = {r["player_uid"]: r for r in read_csv(tmp / "future.csv")} if (tmp / "future.csv").exists() else {}  # agreed moves not started yet
        season = {}  # this season's minutes and average rating, all competitive matches ("overall"), over all of a player's teams
        with open(tmp / "player_season_stats.csv", newline="", encoding="utf-8") as f:
            rd = csv.reader(f)  # (not DictReader: 430k rows, twice as fast by position)
            head = next(rd)
            i_kind, i_uid, i_apps, i_min, i_rating = (head.index(c) for c in ("kind", "player_uid", "rated_appearances", "minutes", "average_rating"))
            for s in rd:
                if s[i_kind] == "overall":
                    m = season.setdefault(s[i_uid], [0, 0, 0.0])
                    n = int(s[i_apps] or 0)
                    m[0] += int(s[i_min] or 0)
                    m[1] += n
                    m[2] += float(s[i_rating]) * n if n and s[i_rating] else 0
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
        rows = [[s["name"], managed, s["age"], "" if s["job"] in ("", "unknown") else fm_name(s["job"]), "", s.get("team_slot", ""),  # an older fmsave has no team_slot
                 *(staff_word(k, int(s[f"attributes_{k}"]), words) if s[f"attributes_{k}"] else "" for k in staff_keys)]
                for s in sorted(staff, key=lambda s: s["name"]) if s["club_uid"] == uid
                if s["is_human_manager"] != "true" and s["job"] not in BOARD_JOBS and any(s[f"attributes_{k}"] for k in staff_keys)]
        if rows:
            out = save_dir / "staff" / f"{date}_{slug}.csv"
            with open(out, "w", newline="", encoding="utf-8") as f:
                wr = csv.writer(f, lineterminator="\n")
                wr.writerow(["Name", "Club", "Age", "Job", "Personality", "Team Slot", *map(fm_name, staff_keys)])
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
                         p["attributes_injury_proneness"], p["personality_professionalism"], p["personality_ambition"], p.get("team_slot", ""),  # an older fmsave has no team_slot
                         p.get("right_foot", ""),
                         *((clubs[f["club_uid"]]["short_name"] if f["club_uid"] in clubs else f["club_name"], f["start"], round(float(f["wage"]) * rate) if f["wage"] else "")
                           if (f := future.get(p["uid"])) else ("", "", "")),
                         *(p[f"attributes_{k}"] for k in attrs)])
        (save_dir / "world").mkdir(exist_ok=True)
        out = save_dir / "world" / f"{date}.csv.gz"
        with gzip.open(out, "wt", newline="", encoding="utf-8", compresslevel=6) as f:
            wr = csv.writer(f, lineterminator="\n")
            wr.writerow([*WORLD_META, *map(fm_name, attrs)])
            wr.writerows(rows)
        written.append(f"world/{out.name} ({len(rows)}{f'; {nameless} without a name left out' if nameless else ''})")
        staff_note = job_staff.result()
        match_note, finance_note = job_mf.result()
        written += [x for x in (staff_note, match_note, finance_note) if x]
        mark = save_dir / "world" / f"{date}_import.json"  # what the build reads to warn on every page about an unverified FM build; last, so a failed import leaves none
        mark_tmp = mark.with_name(mark.name + ".tmp")
        marker = {"build": info.get("build"), "known_build": bool(info.get("known_build"))}
        if failed:
            marker["partial"] = partial
            if match_from:
                marker["match_from"] = match_from
            if finance_from:
                marker["finance_from"] = finance_from
        mark_tmp.write_text(json.dumps(marker), encoding="utf-8")
        os.replace(mark_tmp, mark)
        for db, code, names in unnamed:
            print(f"League {db} ({', '.join(names)}, …) is not in leagues/divisions.toml: coded {code} by mean club reputation; "
                      + (f"to fix it, add `{db} = \"{code}\"` to [divisions]" if str(db).isdigit() else "it has no database id, so it can't be pinned (coded on every import)"))

        # a new squad screen and staff screen: whoever's gone, joined or come back since the last one is now in the files
        text = (save_dir / "save.toml").read_text(encoding="utf-8")
        for key in ("released", "signed", "recalled", "staff_released"):
            text = set_toml_key(text, key, "[]")
        (save_dir / "save.toml").write_text(text, encoding="utf-8")
        PHASES.append(("import post", time.perf_counter() - post_t0))
        if failed:
            print(f"Partial import: {partial_text(partial)} (fmsave can't read this FM build's fixtures yet)"
                  + (f"; the tactics page stays at {match_from}" if match_from else "") + (f"; finance stays at {finance_from}" if finance_from else ""))
        print(f"[{save}] {date}, from {path.name}: " + ", ".join(written) + f" (reading the save {read_secs:.0f}s, all {time.time() - t0:.0f}s)")
    finally:
        stages.__exit__(None, None, None)
        tmp_dir.cleanup()


WATCH_POLL, WATCH_STABLE = 1.0, 3.0  # seconds: how often the save file is looked at, and how long it must stay unchanged before it is read


def watch(save, config, args):
    """Look at the save file every WATCH_POLL s; when it changes and then stays the same for WATCH_STABLE s (FM has finished saving), import and
    rebuild. A save read half-written fails in fmsave (or changes while it is copied), so it is simply tried again at the next change."""
    sys.stdout.reconfigure(line_buffering=True)  # show each message as it happens, even into a pipe
    cfg = load_save_toml(ROOT / "saves" / save / "save.toml")
    path = Path(args.file or cfg.get("save_file") or "").expanduser()
    if not (args.file or cfg.get("save_file")) or not path.is_file():
        raise SystemExit(f"Can't find the save file ({path}). Set save_file in saves/{save}/save.toml, or pass --file.")
    stamp = lambda: (path.stat().st_mtime, path.stat().st_size)
    last, failed = stamp(), None  # the import runs on a change, not for the file as it is now
    print(f"Watching {path.name} for [{save}]: save in Football Manager and the pages update by themselves. Ctrl+C to stop.")
    try:
        while True:
            time.sleep(WATCH_POLL)
            try:
                now = stamp()
            except OSError:
                continue  # FM is replacing the file
            if now == last or now == failed:
                continue
            quiet = time.time()  # changed: wait until it has stayed the same for WATCH_STABLE s
            while time.time() - quiet < WATCH_STABLE:
                time.sleep(WATCH_POLL)
                try:
                    cur = stamp()
                except OSError:
                    quiet = time.time()
                    continue
                if cur != now:
                    now, quiet = cur, time.time()
            print(f"{time.strftime('%H:%M:%S')}  {path.name} changed: updating\u2026")
            status_begin(save)
            try:
                import_save(save, config, args.file, not args.no_match, not args.no_finance, args.full)
                out = build_and_write(save, config)
                print_timing()
                print(f"{time.strftime('%H:%M:%S')}  Done: {out}. Watching again.")
                last = now
            except SystemExit as e:  # a message for people (wrong save, FM still writing\u2026): keep watching
                print(f"{time.strftime('%H:%M:%S')}  Not updated: {e}\nWatching again.")
                status_error(save, e)
                PHASES.clear()
                STAGE_TIMES.clear()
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
    ap.add_argument("--open", nargs="?", const="last", type=lambda p: PAGE_ALIASES.get(p, p), choices=[*PAGES, *EXTRA_PAGES], metavar="PAGE",
                    help=f"open a page afterwards (default: last): {', '.join([*PAGES, *EXTRA_PAGES])} (old names xi, development, targets also work)")
    sub = ap.add_subparsers(dest="command")
    sub.add_parser("init", help="first-time setup: config.toml and a save")
    sp = sub.add_parser("screenshots", help="list the newest screenshots in screenshots_dir")
    sp.add_argument("--minutes", type=float, default=10, help="how far back to look (default 10)")
    sub.add_parser("share-leagues", help="copy the save's latest league searches to leagues/, names anonymised")
    ip = sub.add_parser("import", help="read the managed club's players and staff from the save file with fmsave, then score")
    ip.add_argument("--file", help="the .fm save file, if not save.toml's save_file")
    ip.add_argument("--no-match", action="store_true", help="skip the match data (match/<date>/): quicker")
    ip.add_argument("--no-finance", action="store_true", help="skip the finance data (finance/<date>/)")
    ip.add_argument("--full", action="store_true", help=f"also re-read the staff candidates (the people with no club; otherwise only every {CANDIDATES_EVERY_DAYS} game days)")
    wp = sub.add_parser("watch", help="keep watching the save file: import and rebuild each time FM saves (Ctrl+C to stop)")
    wp.add_argument("--file", help="the .fm save file, if not save.toml's save_file")
    wp.add_argument("--no-match", action="store_true", help="skip the match data: quicker")
    wp.add_argument("--no-finance", action="store_true", help="skip the finance data")
    wp.add_argument("--full", action="store_true", help=f"also re-read the staff candidates every time (otherwise only every {CANDIDATES_EVERY_DAYS} game days)")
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
        status_begin(save)
        try:
            import_save(save, config, args.file, not args.no_match, not args.no_finance, args.full)
        except SystemExit as e:
            status_error(save, e)
            raise
    out = build_and_write(save, config)
    print_timing()
    if args.open:
        webbrowser.open((out / f"{args.open}.html").resolve().as_uri())


if __name__ == "__main__":
    sys.exit(main())

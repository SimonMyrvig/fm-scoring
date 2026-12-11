"""Read an FM save file with fmsave (https://github.com/rhiever/fmsave) and write the tables `score.py import` uses.

    uvx --python 3.14 --with "fmsave>=0.12.6" python fmsave_read.py SAVE.fm OUT_DIR [--no-match | --match-since=YYYY-MM-DD] [--no-finance]
        [--reuse-history=YYYY-MM-DD] [--candidates-since=YYYY-MM-DD] [--candidates-every=N]

Runs under fmsave's Python (3.12+), not score.py's: score.py stays stdlib-only and runs this as its own program.
Writes OUT_DIR/info.json plus one CSV per table (fmsave's own columns). fmsave parses each table separately (about
15-35 s each for a big save, most of them after the same ~35 s decode of the player records), so the tables are read by
a few processes at once (DEFAULT_GROUPS), each opening the save itself.
Finance (OUT_DIR/finance/: finance.csv, sponsorships.csv, stadium.csv) is read unless --no-finance.
Match data (OUT_DIR/match/) is read only without --no-match, and, with --match-since, only if the game date is 7+ days after it.
"""
import csv
from collections import Counter
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import fmsave

MATCH_EVERY_DAYS = 7
# The only player-stat columns anything reads (score.py: SUM_COLS and what season_pool / import use)
STAT_COLS = ["player_uid", "player_name", "kind", "club_uid", "competition_reference", "season_year", "average_rating", "rated_appearances",
             "minutes", "starts", "goals", "assists", "expected_goals", "expected_assists", "shots", "key_passes", "progressive_passes",
             "crosses_completed", "dribbles", "tackles_completed", "interceptions", "possession_won", "clearances", "headers_won",
             "expected_goals_prevented", "passes_attempted", "passes_completed", "goals_allowed", "shots_on_target_faced"]
TEAM_COLS = ["competition_id", "home_team_id", "away_team_id", "date", "team_id", "expected_goals", "shots", "shots_on_target",
             "possession_percent", "passes_attempted", "passes_completed", "crosses_attempted", "tackles_completed", "corners"]


def write_cols(table, path, cols, test=None):
    """Like table.write_csv, but only `cols` (fmsave's tables have ~100) and only the rows that pass `test`."""
    def cell(v):
        return "" if v is None else ("true" if v else "false") if isinstance(v, bool) else v
    with open(path, "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow(cols)
        for r in table:
            if test is None or test(r):
                wr.writerow([cell(getattr(r, c, None)) for c in cols])

FIN_COLS = ["club_uid", "club_name", "month", "balance", "transfer_budget_remaining", "wage_budget_weekly", "wage_payroll_weekly",
            "income_excluding_transfers", "net_transfers", "wage_bill", "net", "expenditure_excluding_transfers", "total_income",
            "total_expenditure"]  # FinanceMonth without transfer_budget_allocated (not the board's budget)


def open_save(save):
    import warnings
    warnings.simplefilter("ignore")  # fmsave's build warnings: score.py prints its own
    return fmsave.open(save)


# The players.csv columns score.py reads (import_save: the world file, the squad and its staff screens); everything else of fmsave's 221 flat
# columns (name variants, home-grown lists, club and team names, the personality set but two) is left out: a fifth of the bytes
PLAYER_COLS = {"uid", "name", "age", "club_uid", "nation_id", "reputation_current", "left_foot", "contract_wage", "transfer_value",
               "transfer_value_state", "natural_positions", "club_reputation", "contract_squad_status", "on_loan", "loan_parent_club_uid",
               "contract_end", "ability_current", "ability_potential", "ability_potential_range_code", "personality_professionalism",
               "personality_ambition", "team_slot", "right_foot"}


def write_players(table, path):
    """players.csv with only the columns PLAYER_COLS and attributes_* / positions_* name (a third faster to write, a fifth of the size to read).
    fmsave's public write_csv writes all 221; this uses its CSV writer's column choice (private), so any surprise falls back to write_csv."""
    try:
        from fmsave import export
        cols = [c for c in export.column_names(table.record_type) if c in PLAYER_COLS or c.startswith(("attributes_", "positions_"))]
        if not {"uid", "name", "club_uid", "contract_wage", "attributes_crossing"} <= set(cols):
            raise ValueError("unexpected columns")
        export._write_records_csv(table._records, table.record_type, path, columns=cols, operation_name="write_csv")
    except (AttributeError, ImportError, TypeError, ValueError, KeyError):
        table.write_csv(path)


def task_managed(s, out):
    s.managed_clubs().write_csv(out / "managed_clubs.csv")


def task_players(s, out):
    write_players(s.players(), out / "players.csv")
    write_future(s, out / "future.csv")


def write_future(s, path):
    """future.csv: every player with an agreed move that has not started yet (a contract-chain record starting after the game date at another
    club than his contract in effect: a pre-contract, or a completed transfer whose window has not opened, e.g. a sale to a Saudi club).
    One row per player: uid, the new club's uid and name, start, end, weekly wage (the save's base currency). The contracts table shares
    the players' decode, so this is cheap. A missing table or an older fmsave without chain records writes the header only."""
    gd = s.info.game_date
    rows = []
    try:
        for c in s.contracts():
            fut = [e for e in c.chain if e.start and e.start > gd and e.club_uid is not None and e.club_uid != c.club_uid]
            if fut:
                e = min(fut, key=lambda e: e.start)
                rows.append([c.player_uid, e.club_uid, e.club_name or "", e.start.isoformat(), e.end.isoformat() if e.end else "", e.wage or ""])
    except (AttributeError, TypeError):
        rows = []
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["player_uid", "club_uid", "club_name", "start", "end", "wage"])
        w.writerows(rows)


def task_stats(s, out):
    """This season's 'overall' (minutes, rating) and 'league' rows of players who played: all score.py uses."""
    write_cols(s.player_season_stats(), out / "player_season_stats.csv", STAT_COLS, lambda r: r.kind in ("overall", "league") and r.minutes)


def task_staff(s, out, names):
    for name in names:
        getattr(s, name)().write_csv(out / f"{name}.csv")


def task_finance(s, out):
    """Every club's monthly finance rows and sponsorship contracts, raw (score.py applies money_rate and names the clubs),
    and each club's home ground capacity. fmsave only has a series for the clubs of the league nations the save tracks."""
    write_cols(s.finances(), out / "finance" / "finance.csv", FIN_COLS)
    cols = ["club_uid", "club_name", "kind", "kind_raw", "start", "end", "total_value", "annual_value"]
    with open(out / "finance" / "sponsorships.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow(cols)
        for r in s.sponsorships():
            wr.writerow([r.club_uid, r.club_name, r.kind.label.name, r.kind.raw, r.start or "", r.end or "", r.total_value, r.annual_value])
    try:  # optional: the ground its first team plays home matches at, from the fixture calendar; on failure the page leaves it out
        rows = [[u, st.total_capacity, st.seated_capacity] for st in s.stadiums() for u in (st.home_club_uids or ())]
    except Exception:
        return
    with open(out / "finance" / "stadium.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f, lineterminator="\n")
        wr.writerow(["club_uid", "total_capacity", "seated_capacity"])
        wr.writerows(rows)


def task_leagues(s, out, match, cur):
    """League tables (competition -> its clubs' first teams; cups and youth leagues are told apart in score.py) and, for
    match data, fixtures of this season and last in competitions with a table (score.py cuts them to coded leagues)."""
    rows = [{"competition_id": t.competition_id, "teams": [{"club_uid": r.club_uid, "team_slot": r.team_slot} for r in t.rows]}
            for t in s.league_tables()]
    (out / "league_tables.json").write_text(json.dumps(rows), encoding="utf-8")
    fixtures = s.fixtures()
    # Membership that survives the season rollover: a finished league's table is gone (or reset) in the off-season, but its
    # fixtures stay: the club set (first teams) per competition and season, this season and last (the next season's
    # fixtures, once FM has made them, already carry promotions and relegations). score.py reads only the coded leagues.
    seen = {}
    for f in fixtures:
        if f.season_start_year is None or f.season_start_year < cur - 1:
            continue
        for uid, slot in ((f.home_club_uid, f.home_team_slot), (f.away_club_uid, f.away_team_slot)):
            if uid is not None and slot == 0:
                seen.setdefault(f.competition_id, {}).setdefault(f.season_start_year, set()).add(uid)
    (out / "league_clubs.json").write_text(json.dumps({str(c): {str(y): sorted(u) for y, u in ys.items() if len(u) >= 8}
                                                       for c, ys in seen.items()}), encoding="utf-8")
    # The shape of each competition's season, for score.py to tell a league from a cup (no type is stored): first-team matches in all
    # (`m`) and each club's (`per`). A league has about every pair of its clubs meeting (m >= half of n(n-1)/2, 8-40 clubs); a cup's
    # groups or knockout rounds have far fewer. Only those are written.
    shape = {}
    for f in fixtures:
        if f.season_start_year is None or f.season_start_year < cur - 1 or f.home_club_uid is None or f.away_club_uid is None:
            continue
        if f.home_team_slot == 0 and f.away_team_slot == 0:
            e = shape.setdefault(f.competition_id, {}).setdefault(f.season_start_year, {"m": 0, "per": {}})
            e["m"] += 1
            for uid in (f.home_club_uid, f.away_club_uid):
                e["per"][uid] = e["per"].get(uid, 0) + 1
    (out / "league_shape.json").write_text(json.dumps({str(c): {str(y): e for y, e in ys.items()
                                                                if 8 <= len(e["per"]) <= 40 and e["m"] >= len(e["per"]) * (len(e["per"]) - 1) / 4}
                                                       for c, ys in shape.items()}), encoding="utf-8")
    if match:
        comps = {t["competition_id"] for t in rows}
        # cur = the game's season (from the game date), not the latest season of any played fixture: a few played fixtures
        # labelled with next season (2032 in the Danish save) pushed the cut past the league's own season and emptied the output.
        # A knockout cup (the Danish cup) and the European competitions have no league table: also keep every fixture the managed club
        # plays (its first team plays them under its own team id; a reserve / youth competition is only here if the club is in it).
        mine = {m.club_uid for m in s.managed_clubs()}
        # The managed club's own league (the competition its first team, slot 0, plays most fixtures in) is kept whole even when FM
        # has dropped its table (the off-season): without it only the club's own league fixtures survived and every other club
        # looked like it had played 2-4 matches. Found from the fixtures, not the tables.
        n_by = Counter(f.competition_id for f in fixtures if f.season_start_year is not None and f.season_start_year >= cur - 1
                       and ((f.home_club_uid in mine and f.home_team_slot == 0) or (f.away_club_uid in mine and f.away_team_slot == 0)))
        comps = comps | ({n_by.most_common(1)[0][0]} if n_by else set())
        # Every competition the first team plays in (this season or last) is kept whole: the European competitions (all clubs, all
        # stages, for the europe tile) and the domestic cup. A reserve competition has no slot-0 fixture of the club, so it stays out.
        comps = comps | set(n_by)
        fixtures.filter(lambda f: f.season_start_year is not None and f.season_start_year >= cur - 1
                        and (f.competition_id in comps or f.home_club_uid in mine or f.away_club_uid in mine)) \
            .write_csv(out / "match" / "fixtures.csv")


def task_tmstats(s, out):
    write_cols(s.team_match_stats(), out / "match" / "team_match_stats.csv", TEAM_COLS)


def task_tactics(s, out):
    m = out / "match"
    s.tactics().write_csv(m / "tactics_raw.csv")
    tactics = []  # every stored tactic: name, mentality and per slot the positions and roles in and out of possession
    with open(m / "tactics_raw.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            tactics.append({"club_uid": r["club_uid"], "club": r["club_name"], "team_slot": r["team_slot"], "index": r["index"],
                            "name": r["name"], "style": r["style_name"], "mentality": r["mentality"],
                            # raw, unlabelled by fmsave (all unconfirmed): the 19 team-instruction bytes (byte 2 = mentality) and the style code
                            "team_instructions": [int(r.get(f"unknown_team_instruction_{i:02d}") or 0) for i in range(19)],
                            "style_code": int(r.get("unknown_style_code") or 0),
                            "slots": [{"slot": x["number"], "in_positions": x["in_possession_positions"], "in_role": x["in_possession_role"],
                                       "out_positions": x["out_of_possession_positions"], "out_role": x["out_of_possession_role"],
                                       # raw setting units, most likely the player instructions: [first_bits, low, middle, high]
                                       "in_settings": [[u["first_bits"], u["second_bits_low"], u["second_bits_middle"], u["second_bits_high"]]
                                                       for u in x.get("in_possession_settings", [])],
                                       "out_settings": [[u["first_bits"], u["second_bits_low"], u["second_bits_middle"], u["second_bits_high"]]
                                                        for u in x.get("out_of_possession_settings", [])]}
                                      for x in json.loads(r["slots"])]})
    (m / "tactics_raw.csv").unlink()
    (m / "tactics.json").write_text(json.dumps(tactics, ensure_ascii=False, indent=1), encoding="utf-8")


LINEUP_DATES = 10  # the last match dates (before the game date) the lineups file keeps


def task_lineups(s, out):
    """match/lineups.csv: the managed club's players' recent matches, so score.py can tell which stored tactic the first team plays
    (`active_tactic`): date, player_uid, position_raw (the record's position mask: bit n = TacticPosition value n), minutes, started (no
    substitute entry), competition_id. Rows of the last LINEUP_DATES match dates before the game date, matches against a first team only
    (opponent_team_slot 0 or unknown: a reserve match would put a second XI on the same date; the record has no team of its own).
    The players table is decoded already by the other units of this process."""
    gd = s.info.game_date
    mine = set()
    clubs = {m.club_uid for m in s.managed_clubs()}
    if clubs:
        mine = {p.uid for p in s.players() if p.club_uid in clubs}
    rows = []
    for r in s.player_match_stats():
        if r.player_uid in mine and r.has_stats and r.minutes and r.date < gd and r.opponent_team_slot in (0, None) and r.position is not None:
            rows.append((r.date.isoformat(), r.player_uid, r.position.raw, r.minutes, "true" if r.entered_at_minute is None else "false", r.competition_id))
    keep = set(sorted({x[0] for x in rows})[-LINEUP_DATES:])
    with open(out / "match" / "lineups.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["date", "player_uid", "position_raw", "minutes", "started", "competition_id"])
        w.writerows(sorted(x for x in rows if x[0] in keep))


def task_history(s, out, cur):
    """League rows of this season and last (the 'overall' kind doesn't exist here); score.py cuts it to the right players."""
    s.player_season_history().filter(lambda h: h.kind == "league" and h.season_year is not None and h.season_year >= cur - 1) \
        .write_csv(out / "match" / "player_season_history_raw.csv")


# Units whose failure with a layout error (fmsave can't read this FM build's fixtures / stadiums yet) the import tolerates: everything
# else stays mandatory. unit -> the output paths (relative to OUT_DIR) it writes, removed again when it fails part-way.
OPTIONAL_UNITS = {
    "leagues": ["league_tables.json", "league_clubs.json", "league_shape.json", "match/fixtures.csv"],
    "finance": ["finance/finance.csv", "finance/sponsorships.csv", "finance/stadium.csv"],
    "tmstats": ["match/team_match_stats.csv"],
    "lineups": ["match/lineups.csv"],
    "history": ["match/player_season_history_raw.csv"],
    "tactics": ["match/tactics_raw.csv", "match/tactics.json"],
}
LAYOUT_WORDS = ("layout differs", "save layout", "known build")  # keep in step with score.LAYOUT_ERROR_WORDS


def tolerated(unit, exc):
    """True if `exc` from `unit` is a layout error (fmsave doesn't know this save's layout) on an optional unit."""
    return unit in OPTIONAL_UNITS and any(w in str(exc) for w in LAYOUT_WORDS)


def one_line(exc, limit=200):
    """The exception as one short line for failed_units.json (fmsave's report-it URL dropped)."""
    text = " ".join(str(exc).replace("Please report it at https://github.com/rhiever/fmsave/issues", "").split())
    text = f"{type(exc).__name__}: {text}"
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def run_group(save, out, units, ctx):
    """One worker process: open the save once, then run `units` (names of UNITS) one after another. Tables fmsave shares between
    readers (the clubs, the people) are decoded once per process, so units that need the same ones belong in the same group.
    An optional unit (OPTIONAL_UNITS) that fails with a layout error is skipped: its output files are removed and the next unit runs
    (each independently: fmsave may cache the failure in the save's context). Returns ([(unit, seconds)], {unit: one-line error})."""
    csv.field_size_limit(2**30)
    done, failed = [], {}
    with open_save(save) as s:
        for u in units:
            t0 = time.perf_counter()
            try:
                UNITS[u](s, out, ctx)
            except Exception as e:
                if not tolerated(u, e):
                    raise
                for rel in OPTIONAL_UNITS[u]:
                    (out / rel).unlink(missing_ok=True)
                failed[u] = one_line(e)
            done.append((u, time.perf_counter() - t0))
    return done, failed


# unit name -> function(s, out, ctx): the finest pieces a worker can be given (ctx = match, cur)
UNITS = {
    "managed": lambda s, out, ctx: task_managed(s, out),
    "players": lambda s, out, ctx: task_players(s, out),
    "stats": lambda s, out, ctx: task_stats(s, out),
    "staff": lambda s, out, ctx: task_staff(s, out, ("staff", "clubs", "nations", "competitions")),
    "cands": lambda s, out, ctx: task_staff(s, out, ("staff_candidates",)),
    "leagues": lambda s, out, ctx: task_leagues(s, out, ctx["match"], ctx["cur"]),
    "finance": lambda s, out, ctx: task_finance(s, out),
    "tmstats": lambda s, out, ctx: task_tmstats(s, out),
    "tactics": lambda s, out, ctx: task_tactics(s, out),
    "lineups": lambda s, out, ctx: task_lineups(s, out),
    "history": lambda s, out, ctx: task_history(s, out, ctx["cur"]),
}
# Which units go in which worker process ("|" between processes, "," within one). Measured on a 6-core PC: nearly every table (players,
# season stats, staff, tactics) needs the same ~35 s decode of the player records, which each process does for itself, and the
# league tables / fixtures (stadiums too), team match stats and finances do not. So: the longest chain (players) alone, the other
# two that need the player records in one process each, and everything that doesn't in the last.
DEFAULT_GROUPS = "players|managed,stats,tactics,lineups|staff,cands|leagues,finance,tmstats|history"


def fmsave_version():
    """The installed fmsave's version, or "" when it can't be told (score.py compares it with the newest release)."""
    try:
        from importlib.metadata import version
        return version("fmsave")
    except Exception:
        return ""


def main(save, out, *flags):
    csv.field_size_limit(2**30)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with open_save(save) as s:
        info = s.info
        game_date = info.game_date
        (out / "info.json").write_text(json.dumps({"game_date": game_date.isoformat(), "build": info.build,
                                                   "known_build": info.known_build,
                                                   "fmsave_version": fmsave_version()}), encoding="utf-8")
    match = "--no-match" not in flags
    finance = "--no-finance" not in flags
    # --reuse-history=YYYY-MM-DD: the date of an earlier import's match data. Its history (completed seasons: they don't change) is
    # reused, and not read again (the slowest table), when that import was in the same season: score.py then copies the file.
    reuse = next((f.split("=", 1)[1] for f in flags if f.startswith("--reuse-history=")), "")
    since = next((f.split("=", 1)[1] for f in flags if f.startswith("--match-since=")), "")
    if match and since and (game_date - date.fromisoformat(since)).days < MATCH_EVERY_DAYS:
        match = False
    if match:
        (out / "match").mkdir(exist_ok=True)
    if finance:
        (out / "finance").mkdir(exist_ok=True)
    # the game's season: starts in July (FM's player_season_history.season_year is the starting year)
    cur = game_date.year if game_date.month >= 7 else game_date.year - 1
    reused = False
    if match and reuse:
        d = date.fromisoformat(reuse)
        reused = (d.year if d.month >= 7 else d.year - 1) == cur
    (out / "reused_history.json").write_text(json.dumps(reused), encoding="utf-8")
    import os
    # --candidates-since=YYYY-MM-DD: the game date the unemployed staff (staff_candidates: ~33,500 people, a quarter of the work) were last read; they are
    # read again only when that is --candidates-every= (default 30) game days back or more, else score.py carries the earlier ones over
    cand_since = next((f.split("=", 1)[1] for f in flags if f.startswith("--candidates-since=")), "")
    cand_every = int(next((f.split("=", 1)[1] for f in flags if f.startswith("--candidates-every=")), 30))
    skip_cands = bool(cand_since) and (game_date - date.fromisoformat(cand_since)).days < cand_every
    wanted = {"managed", "players", "stats", "staff", "leagues"} | ({"cands"} if not skip_cands else set()) | ({"finance"} if finance else set())         | ({"tmstats", "tactics", "lineups"} | (set() if reused else {"history"}) if match else set())
    groups = [[u for u in g.split(",") if u in wanted] for g in os.environ.get("FM_GROUPS", DEFAULT_GROUPS).split("|")]
    groups = [g for g in groups if g]
    assert sorted(u for g in groups for u in g) == sorted(wanted), (groups, wanted)
    ctx = {"match": match, "cur": cur}
    t0 = time.perf_counter()
    with ProcessPoolExecutor(max_workers=int(os.environ.get("FM_WORKERS", len(groups)))) as ex:
        jobs = [ex.submit(run_group, save, out, g, ctx) for g in groups]
        results = [j.result() for j in jobs]  # raises what a task raised
    times = [t for t, _ in results]
    failed = {u: msg for _, f in results for u, msg in f.items()}
    (out / "failed_units.json").write_text(json.dumps(failed, indent=1), encoding="utf-8")  # {} = nothing skipped; score.py reads it
    print("fmsave (seconds; one line per process, the units it ran in order): "
          + " | ".join(",".join(f"{n} {t:.0f}" for n, t in g) + f" = {sum(t for _, t in g):.0f}" for g in times)
          + f"; wall {time.perf_counter() - t0:.0f}")
    for u, msg in failed.items():
        print(f"skipped {u}: {msg}")


if __name__ == "__main__":
    main(*sys.argv[1:])

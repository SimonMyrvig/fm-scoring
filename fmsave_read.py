"""Read an FM save file with fmsave (https://github.com/rhiever/fmsave) and write the tables `score.py import` uses.

    uvx --python 3.12 --with "fmsave>=0.12.6" python fmsave_read.py SAVE.fm OUT_DIR [--no-match | --match-since=YYYY-MM-DD] [--no-finance]

Runs under fmsave's Python (3.12+), not score.py's: score.py stays stdlib-only and runs this as its own program.
Writes OUT_DIR/info.json plus one CSV per table (fmsave's own columns). fmsave parses each table separately (about
15-35 s each for a big save), so the tables are read by several processes at once, each opening the save itself.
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


def task_players(save, out):
    with open_save(save) as s:
        s.managed_clubs().write_csv(out / "managed_clubs.csv")
        s.players().write_csv(out / "players.csv")


def task_stats(save, out):
    """This season's 'overall' (minutes, rating) and 'league' rows of players who played: all score.py uses."""
    with open_save(save) as s:
        write_cols(s.player_season_stats(), out / "player_season_stats.csv", STAT_COLS, lambda r: r.kind in ("overall", "league") and r.minutes)


def task_staff(save, out, names):
    with open_save(save) as s:
        for name in names:
            getattr(s, name)().write_csv(out / f"{name}.csv")


def task_finance(save, out):
    """Every club's monthly finance rows and sponsorship contracts, raw (score.py applies money_rate and names the clubs),
    and each club's home ground capacity. fmsave only has a series for the clubs of the league nations the save tracks."""
    with open_save(save) as s:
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


def task_leagues(save, out, match, cur):
    """League tables (competition -> its clubs' first teams; cups and youth leagues are told apart in score.py) and, for
    match data, fixtures of this season and last in competitions with a table (score.py cuts them to coded leagues)."""
    with open_save(save) as s:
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


def task_team_stats(save, out):
    with open_save(save) as s:
        write_cols(s.team_match_stats(), out / "match" / "team_match_stats.csv", TEAM_COLS)
        m = out / "match"
        s.tactics().write_csv(m / "tactics_raw.csv")
    tactics = []  # every stored tactic: name, mentality and per slot the positions and roles in and out of possession
    with open(m / "tactics_raw.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            tactics.append({"club_uid": r["club_uid"], "club": r["club_name"], "team_slot": r["team_slot"], "index": r["index"],
                            "name": r["name"], "style": r["style_name"], "mentality": r["mentality"],
                            "slots": [{"slot": x["number"], "in_positions": x["in_possession_positions"], "in_role": x["in_possession_role"],
                                       "out_positions": x["out_of_possession_positions"], "out_role": x["out_of_possession_role"]}
                                      for x in json.loads(r["slots"])]})
    (m / "tactics_raw.csv").unlink()
    (m / "tactics.json").write_text(json.dumps(tactics, ensure_ascii=False, indent=1), encoding="utf-8")


def task_history(save, out, cur):
    """League rows of this season and last (the 'overall' kind doesn't exist here); score.py cuts it to the right players."""
    with open_save(save) as s:
        s.player_season_history().filter(lambda h: h.kind == "league" and h.season_year is not None and h.season_year >= cur - 1) \
            .write_csv(out / "match" / "player_season_history_raw.csv")


def timed(fn, *args):
    """Run one task in its worker process and return (its name, seconds): main() prints them, so the slowest task (the one
    the whole import waits for) shows."""
    t0 = time.perf_counter()
    fn(*args)
    return (f"{fn.__name__}{':' + ','.join(args[2]) if fn is task_staff else ''}", time.perf_counter() - t0)


def main(save, out, *flags):
    csv.field_size_limit(2**30)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with open_save(save) as s:
        info = s.info
        game_date = info.game_date
        (out / "info.json").write_text(json.dumps({"game_date": game_date.isoformat(), "build": info.build,
                                                   "known_build": info.known_build}), encoding="utf-8")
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
    with ProcessPoolExecutor(max_workers=8) as ex:
        jobs = [ex.submit(timed, task_players, save, out), ex.submit(timed, task_stats, save, out),
                ex.submit(timed, task_staff, save, out, ("staff", "clubs", "nations", "competitions")),
                ex.submit(timed, task_staff, save, out, ("staff_candidates",)), ex.submit(timed, task_leagues, save, out, match, cur)]
        if finance:
            jobs.append(ex.submit(timed, task_finance, save, out))
        if match:
            jobs.append(ex.submit(timed, task_team_stats, save, out))
            if not reused:
                jobs.append(ex.submit(timed, task_history, save, out, cur))
        times = [j.result() for j in jobs]  # raises what a task raised
    print("fmsave tasks (seconds, each opens the save itself): " + ", ".join(f"{n} {t:.0f}" for n, t in times))


if __name__ == "__main__":
    main(*sys.argv[1:])

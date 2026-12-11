# Reading the save file, import speed and screenshot workflows

## Reading the save file

The user says something like "update from my save" (they've just saved in FM): run `python3 score.py --open squad import`.
It reads save.toml's `save_file` (or `--file`) with [fmsave](https://github.com/rhiever/fmsave), run as its own program
(`fmsave_read.py` under `uvx`, which fetches fmsave and Python 3.14; or config.toml's `fmsave_python`), so `score.py` stays stdlib-only.
The whole import plus page build takes about 1¾ min on the old PC with FM running (fmsave ~60 s, the CSVs into world / staff / match / finance files ~12 s, the pages ~25 s); a `Timing:` line at the end of every run says where the time went (phases, then each build stage's own seconds).
`python3 score.py watch` (Windows: `watch.bat`) keeps going: it looks at the save file every second (`WATCH_POLL`), and when it has changed and then stayed the same for 3 s (`WATCH_STABLE`; FM has finished saving)
it runs the same import and rebuilds the pages; a save from another club or an older date prints why and carries on. Ctrl+C stops it. A save caught half-written is harmless: `import_save` fails if the file changed while it was copied, fmsave rejects a damaged one, and the next change tries again.
`--full` (import and watch) also re-reads the staff candidates (below).
**Status line.** Every page carries a small chip (`STATUS_SNIPPET`, bottom right, hidden normally) that polls `out/<save>/status.js` (`window.FM_STATUS`, written by `write_status`; the page re-injects the script every 4 s while its tab is visible, so it works from file://). While an import runs it reads "updating… (started 22:15, fmsave)" (the step is the current `phase`), after a failed one "update failed: <message>", and once `write_pages` has written a newer set of pages (the page's build id differs from status.js's `build`) "updated 22:17 · reload". `import` and `watch` call `status_begin` / `status_error`; `write_pages` writes the idle state last.

- It writes the managed club's players as a squad screen would, `obs/<date>_<club>-save_{outfield,gk}.csv`, with every
  visible attribute, full names, this season's minutes and average rating (all competitive matches), and its staff as
  `staff/<date>_<club>-save.csv` (FM's words; no Personality). Dated the game date. It empties `released`, `signed`,
  `recalled` and `staff_released`, and leaves `last_batch` alone (that's for screenshots). Re-importing the same game date
  rewrites its own files only.
- Every player in the game (men's football) goes to `world/<date>.csv.gz`: name, age, club, division code, nationality,
  current reputation (FM's 0–10,000; not shown), foot, wage, value, this season's minutes and rating, their club's
  reputation, squad status and whether they're out on loan (for the maybe toggle), FM's 15 position ratings (`positions`: 1–20, one letter each, `FM_POSITIONS` order; from 2030-03-14), the club they're on loan from (`loan_from`), and every visible attribute. Appended after `loan_from` (from 2030-08-23; older files lack them, the readers go by column name): `contract_end` (YYYY-MM-DD or empty; fmsave's `contract_end`), `ca` / `pa` (FM's current and potential ability, 1–200: the true numbers, FM shows only stars), `pa_range` (fmsave's `ability_potential_range_code`: set when FM stores a potential as a range; empty for every player in the one save checked, so `pa` was always a plain number there), then the hidden attributes `consistency`, `important_matches`, `injury_proneness` and the personality `professionalism`, `ambition` (1–20) and `team_slot` (the registered team's place in the club's team list, 0 = first team, empty when unresolved; from 2030-11-28; and `right_foot` (1–20, fmsave's `right_foot`; `foot` is the left foot; world files from before the import that added it lack it), `future_club` / `future_date` / `future_wage` (from 2032-07-14: an agreed move that has not started, e.g. a sale to a Saudi club whose window opens later; see Sold players), all in `WORLD_META`, so they're not read as visible attributes). Each import adds a file, so history builds up (by fmsave's uid, not by name). Players fmsave
  can't name (~0.6%) are left out.
- Every staff member in the game goes to `world/<date>_staff.csv.gz`: `uid`, `name`, `age`, `club` (empty = no club), `job` (FM's name; empty for people with no job on record), `nat`, `wage` (config currency × `money_rate`, fmsave's unit: per week for players, not checked for staff),
  `contract_end`, `status` (`employed`; `free_agent` for the 85-odd fmsave lists as such; `unknown` for the other ~33,500 people fmsave knows of with no club: they may be retired), `ca`, `pa`, then the 22 staff attributes as FM's words, in the same conversion as `staff/*.csv`
  (the managed club's staff file is still written as before, plus a `Team Slot` column from fmsave's staff `team_slot`: 0 first team, 1 / 2 the other teams as in the players' `team_slot`; older files lack it). Employed staff come from fmsave's `staff`, the rest from `staff_candidates`, which is read only every `CANDIDATES_EVERY_DAYS` (30) game days or with `--full` (a quarter of fmsave's work): `world/staff_candidates.txt` holds the game date they were last read, `fmsave_read.py --candidates-since=<it> --candidates-every=30` skips them, and `write_staff_world` then copies the rows of everyone not employed from the latest earlier `*_staff.csv.gz` (anyone hired since is in `staff` and replaces his row; someone let go since is missing until the next refresh; a changed column layout stops with "import with --full").
- Fixture retention (`task_leagues`): every competition the managed first team (slot 0) plays in this season or last is kept whole (all clubs, all stages: the European competition with its qualifying rounds, the domestic cup; about 20 KB), `write_match` keeps those fixtures and their `team_match_stats`; a reserve competition (slot 1) stays out. Besides competitions with a table, the managed club's own league (the competition its first team, slot 0, plays most fixtures in, this season and last) is kept whole even when FM has dropped its table in the off-season; before, only the club's own league fixtures survived and every other club looked like it had played 2-4 matches. Match data goes to `match/<date>/` (`write_match`; from fmsave, unconfirmed fields as it labels them; `--no-match` skips it), only what the tactics page reads, ~0.2 MB per import (was ~70 MB). It is cut to the managed club's league (the competition its first team plays most) and the club's own matches in other competitions (a league's split stages are in the same competition_id under their own stage_id: the Danish Superliga's regular season is stage 239 and the championship and relegation groups two more, so one competition holds all 32 matches per club): `fixtures.csv.gz` (`season_start_year` is empty for ~19%, left out). fmsave_read.py's fixtures cut keeps the seasons from the game's last one (game date, July start) onwards, not from the latest season of any played fixture: a few played fixtures labelled with the next season once emptied a post-split import. A prior history file is reused only if it has rows,
  `team_match_stats.csv.gz` (one row per team per match, those fixtures only; `TEAM_COLS`), `player_season_stats.csv.gz` (league rows of that league's clubs, minutes > 0; `STAT_COLS`; these league rows do NOT include the European playoff match: checked on a Danish Superliga save against fmsave's `player_match_stats()`, e.g. a reserve's league minutes equal his match-sum without the 2031-06-06 playoff, and a player's league minutes were below his match-sum with it; so no subtraction is needed), `player_season_history.csv.gz` (that league's, this season and last) and `tactics.json` (every stored tactic: club, name, mentality, per slot the positions and roles in and out of possession; the managed club's `3-4-3 counter attacking` is there).
  `league_tables.json` and `selections.csv` are no longer written. `fmsave_read.py` writes only those columns (`write_cols`); `score.py` cuts the rows.
  `fmsave_read.py --reuse-history=<date>`: `score.py` passes the latest earlier import that has a history file. Within the same season the history table isn't read again (finished seasons don't change) and that file is filtered instead; the first import of a season reads it and is slower, ~2 min.
  fmsave can't read FM's own `.fmf` tactic files (they start `afe.`, a save's `fmf.`): tactics come from the save.
  `tactics.json` keeps each tactic's `team_instructions` as 19 raw bytes (fmsave doesn't label them). Partly decoded from three
  tactics of one save (same shape, different instructions) against FM's team-instruction screens, FM 27.2; 3 samples, so treat
  anything but byte 2 as likely, not certain:
  | Byte | Value | Meaning |
  |---|---|---|
  | 2 | 4 / 5 / 6 | mentality balanced / positive / attacking (matches the `mentality` field) |
  | 6 | bit 64 / bit 32 | Pass to Feet / Pass Into Space (a pair; neither = default) |
  | 6 | bit 8 / bit 4 | Keep Ball in Play / Play for Set Pieces (a pair; both tactics with bit 8 show Keep Ball in Play ticked) |
  | 6 | bit 128 | set in all three: Play Through Press, Work Ball Into Box or Low Crosses (all three tactics have them all) |
  | 8 | 3 / 7 | Passing Directness Shorter / More Direct (a slider position) |
  | 11 | bit 4 | Counter-Attack or Distribute Quickly (the two tactics that have it have both) |
  | 14 | bit 128 / bit 64 | Regroup / Counter-Press (defensive transition; neither = flexible) |
  | 13, 15 | | out of possession (line of engagement, defensive line, Step Up More, Get Stuck In): no consistent mapping yet; a tactic with High Press + Higher line and one with the same plus Step Up More and Get Stuck In differ in byte 13 (64 v 34) and 15 (0 v 16), but also in mentality, transition and Pass to Feet; neither has a pressing trap, cross engagement or trigger press other than Standard |
  Tempo Higher, Time Wasting Less Often, width Standard and Goal Kicks Short / to the centre-backs were the same in all three, so
  bytes 3-5, 7, 9-10, 12 and 16-18 are untested. More tactics with single instructions changed would settle the rest.
- Division: a club's first team's league, coded in `leagues/divisions.toml` (`ENG3`); read from fmsave's league tables, and, for a coded league with no qualifying table (FM drops or resets a finished league's table at the season rollover: the English tables are gone from May, the Danish from June, and every club then fell to the tier below, ENG7 / DEN5), from `league_clubs.json` (`task_leagues`: per competition and season, the first teams in its fixtures, this season and last; the latest season in the data wins, so next season's fixtures carry promotion and relegation once FM has made them; coded leagues only, never cups or reserve competitions). Clubs whose league isn't loaded in
  the save show their nation's code alone (`ESP`), or the tier below its coded leagues (`ENG7`: below the National
  League North and South, both `ENG6`), unless their reputation is above its lowest coded league's ceiling (the 2nd-highest club reputation there when it has 4+ clubs, so one outlier doesn't raise it, else the highest; a nation with no table for that league has no ceiling: its clubs get the tier below): the save has no table for
  every league (a Danish save had none for the Premier League, Bundesliga or Ligue 1, nor for some clubs in Europe), so those show the nation's code alone (`ENG`). A one-nation league loaded in the save but absent from
  `[divisions]` is coded by `import` itself (`auto_league_codes`): fmsave_read writes `league_shape.json` (per competition and season the first-team matches and each club's count; a league has about every pair of its 8-40 clubs meeting, a cup does not), score.py takes those and the tables' competitions, a club in several (a Brazilian state championship beside the national league) goes to the one where it plays most, a league under 8 clubs goes, a fixtures-shaped candidate whose clubs are a strict subset of a table competition's clubs is dropped (the table is authoritative: table candidates carry no match counts, so a small championship group would otherwise take clubs from the full league), and the tier is a number the nation's coded leagues leave free, highest mean club reputation first (FRA1 beside coded FRA2 / FRA3; ESP1, ESP2 ...). It is a guess at the real league: `import` prints each one with its database id, add that line to `[divisions]` to pin it. (This is also how a top flight with no table in the save, as Ligue 1 / Bundesliga / Süper Lig in a Danish save, gets its code from the fixtures.)
- Finance goes to `finance/<date>/` (`write_finance`; `--no-finance` skips it): `finance.csv.gz` (every club fmsave keeps a series for, 57–335 clubs on the saves fmsave measured: one row per month: balance, transfer budget remaining, weekly wage budget and payroll, income and expenditure with and without transfers, wage bill, net transfers (positive = net spend), net; not `transfer_budget_allocated`, which isn't the board's budget), `sponsorships.csv.gz` (kind, start, end, total and annual value; an unlabelled kind shows as `Type <n>`; ended ones are left out on the page by `end` ≥ the game date), `stadium.json` (the managed club's home ground capacity, from fmsave's `home_club_uids`, when found). Money is × `money_rate`; clubs are named as in `world/`. A club's last row is the month before the game date's month. fmsave has no income breakdown by source (gate, TV, prize money) and no attendance. `fmsave_read.py` reads it in one task (`task_finance`), in the pool of 8 beside the others. Not yet run on a real save (written 2026-11-27 without one): check the first import's numbers.
- These are every player's true attributes. This user plays with attribute masking off, so that's what FM shows them;
  someone playing with it on would see more here than in FM.
- It stops if the save manages another club or is dated before the save's latest observation.
- Checked on FM 27.1.0 (fmsave 0.12.6): all 44 players' attributes, feet and names matched a same-day squad screen.
  Wages and transfer values are FM's exact numbers, shown rounded as FM does (`WAGE_STEPS`, `VALUE_STEPS` in score.py;
  the pages the same): wages to £10 under £500, £25 to £1K, £100 to £5K, £250 to £20K, £500 to £50K, £1K to £100K, then £5K / £10K
  (172 of 173 same-day search rows matched); values as FM's single number (a selling club's, e.g. listed): £500 under £5K, £1K to £10K,
  £2K to £30K, £5K to £100K, £10K to £250K, £25K to £1M, £0.1M to £10M, £0.5M, then £1M. FM shows anyone else's value as a range
  around it (FM's uncertainty, not computed from it); a few show far above it (one player at £75K vs £12.6K): cause unknown.
  fmsave's `zero` value is FM's £0; a `placeholder` (FM: Not for Sale) is left blank, but FM's Not for Sale can also have a value here.
  Staff 1–100 values become FM's words as ⌈x/5⌉, then the nearest `[staff_words]` word.
- fmsave warns about FM builds it hasn't registered; after a game update, compare one squad screen with an import.
- Commit as for screenshots: `git -C saves add -A && git -C saves commit -m "<save>: import <date>"`.


## Speed (the import, measured on a 6-core / 12-thread PC with FM running)

- The floor is fmsave: nearly every table (players, season stats, staff, tactics) starts with the same ~35 s pure-Python decode of the 130k player records (contracts 40%, persons, the record scan 14 s, the club index 7 s), which every process doing one of them repeats. Alone a table costs: players 36 s decode + 14 s write, stats +10, staff +12, candidates +13, tactics +1 (after the decode; alone 42 s); league tables + fixtures 27 s, team match stats 20 s, finances 7 s, stadiums 22 s unless the fixtures are already decoded in the same process (so `leagues,finance` go together). Several processes slow each other (~1.4x: memory-bound, plus whatever else runs); 8 one-table processes, 4 grouped ones and 3 gave 76 / 57-65 / 90-100 s. `DEFAULT_GROUPS` = `players | managed,stats,tactics | staff,cands | leagues,finance,tmstats | history` (history only when not reused). Python 3.14 decodes ~12% faster than 3.12 (3.13 ~7%).
- Not worth doing: more processes (each repeats the 35 s decode), fewer (the pole gets longer), sharing the decoded records between processes (pickling and re-seeding fmsave's private context cache costs about what it saves), skipping `staff` (the club's own staff change every import).
- score.py after fmsave: the staff / match / finance write-ups run in worker processes (`_Stages`) beside the players' world file; `players.csv` is a fifth of its old size to read; unemployed staff are carried over; one `Timing:` line. A re-import of the same game date (everything cached but the new world file): before 123 s, after ~100 s; the build with nothing changed ~7 s.
- The page build is CPU-bound (~120 CPU-s over the workers, ~21 s wall at 6 cores): `write_world_history` (25 s under load), `xi_page` (17), `stage_players` (14), the two `similar_players` parts (12 each) and `staff_signings` (10) are the big ones; each worker re-reads the world file and rebuilds its own pools, so a faster build means sharing or dropping that work, not more workers.

## Import errors, retry and the FM build note

- **One retry on a layout error.** If `fmsave_read.py` fails with a layout error (stderr contains `layout differs`, `save layout` or `known build`: FM is a build newer than the installed fmsave), and the reader runs through the default `uvx` command, the import runs it once more with `uvx --refresh-package fmsave`, so uvx asks for a newer fmsave instead of reusing its cache. Any other failure is not retried, and a normal import never goes to the network (`refresh_cmd()`).
- **Error message.** A failed read raises `ReadSaveFailed`. The console gets the full text: the exception line, a plain hint when it is a layout error ("fmsave can't read this FM build yet (FM was probably updated): wait for a new fmsave release, then run update again"), and the last ~1500 characters of fmsave's stderr. The status chip on the pages gets only the short form: the exception line plus the hint, at most `CHIP_MAX` (290) characters (`read_failure()`). If the retry also hits the layout error the hint says no newer fmsave can read it yet; if the retry failed for another reason (offline, uv), the first run's error is kept and the retry's problem is only a console note (`retry_failure()`).
- **Import marker.** `world/<date>_import.json` (`{"build": ..., "known_build": ...}`) records the FM build of the import. It is written last, through a temporary file and `os.replace`, so a failed or interrupted import leaves none.
- **Unverified-build note.** `build_warning()` reads the newest `world/*_import.json`; when `known_build` is false every page header gets a red tag "FM build X not verified by fmsave: check a few values against FM" (fmsave reads the build with its nearest known layout, so some values could be wrong). No file, a file that isn't a JSON object, or `known_build` true: no note.
- **Partial import.** When fmsave can't read part of a new FM build, the import continues with what it can read instead of stopping.
  - Units: `fmsave_read.py` runs each unit separately. `leagues`, `finance`, `tmstats`, `lineups`, `history` and `tactics` (`OPTIONAL_UNITS`) may fail with a layout error (`tolerated()`). The rest (players, managed, stats, staff, cands) and any other error still stop the import.
  - A failed unit's output files are deleted and `failed_units.json` (`{unit: one-line error}`) is written.
  - Divisions: with `leagues` failed, `import_save` takes each club's `div` from the newest world file by club name (`carry_divisions`). In the test 100% of 9,302 clubs agreed with the real value; a club not in that file keeps the nation code. A club only takes the code its name had in its own nation (the nation prefix of the old code must match the nation `club_divisions` gives it): a name shared with a club from another nation is not carried across, and a club whose old entry is from another nation stays on the nation code. A promoted or relegated club keeps its old division until a full import. With `leagues` failed the stadium capacity (`stadium.json`) may also be missing from the finance folder.
  - Match data: with any match unit failed, no new `match/<date>/` folder is written, so the tactics page stays at the last whole one. With `finance` failed, no `finance/<date>/`.
  - Record: it prints "Partial import: ... the tactics page stays at <date>" and writes `"partial": [units]`, `"match_from"` (and `"finance_from"`) into `world/<date>_import.json`. `build_warning()` shows them as a red header note on every page ("FM build ... not verified by fmsave · partial import: fixtures, league tables and match data from <date>").
- **Newer-fmsave check after a partial import.** With the default `uvx` command, `score.py` asks uvx (`--refresh-package fmsave`, about 1-5 s, needs network) for the newest fmsave version. If it is newer than the one used (`fmsave_version` in `info.json`), it reads the save once more with it, and a full result replaces the partial one. Offline or same version: the partial result stays. A custom `fmsave_python` skips the check. When a newer version is found it is stored in `<out>/.cache/fmsave_min.txt`, and the default command then asks for `fmsave>=<that version>` (plain uvx can keep resolving its cached old environment, which would make every later update check and read twice); a custom `fmsave_python` is untouched.
- **FM 27.2.0** (Dec 2026): with fmsave 0.18.1 the `leagues` unit failed ("no stadium table found, so the save layout differs"; fmsave issue #172), so imports were partial (real one: game date 2034-11-29, 133,564 players, 6 min 15 s). fmsave 0.18.2 (2026-12-10) reads FM 27.2.0+2531741 whole again: import of 2035-01-03 with every unit, 2 min 9 s. fmsave still marks the build unverified, so the red "not verified" note stays.

## Adding screenshots

The user says something like "new screenshots".

1. **Find them:** `python3 score.py screenshots` lists images from the last 10 minutes in `screenshots_dir`
   (`--minutes N` to look further back). The OS takes a few seconds to write them, so if they're missing wait ~5s and look again.
   Open each and skip any that aren't FM.
2. **Read from each screenshot:**
   - **Game date**, top right, day first: `30/6/2025` → `2025-06-30`.
   - **Managed club**: the crest at FM's far top-left.
   - **View**: if the columns are goalkeeping attributes (Handling, Reflexes…) it's `gk`, otherwise `outfield`.
   - **Club**: on a squad screen, the name above the table; on search results, the Club column
     (`-` = `Free agent`).

   If the date or club isn't visible (cropped), ask; don't guess.
3. **Stop and ask** if the crest doesn't match `managed_club`, or the date is earlier than the latest
   in `obs/`. Either means a different save.
4. **Transcribe** to `obs/<date>_<source>_<view>.csv`, where source is the club slug (`my-club`) or
   `search-<what>` (`search-cb`). Copy the header from an existing file of the same view.
   - Columns: `Name`, `Club`, `Age`, `Left Foot`, `Wage`, `Transfer Value`, `Loan`, then attributes as integers.
     If the view shows `Minutes`, `Rating` (average rating) and `Division`, add them after `Loan`, division in full
     (`Sky Bet League One`); they feed the charts page (without a save file). One file per division: `search-league-one`, `search-championship`.
     Copy `Minutes` exactly as shown, even when it breaks FM's sort order. Ignore `Height`.
   - An attribute you can't read (covered by something): leave it empty; the previous value carries forward.
   - A `gk` file holds only goalkeepers (everyone in one is scored as a keeper). If FM's GK view lists outfielders too, skip them.
     Likewise leave keepers out of an `outfield` file (they show 1–3 for Finishing/Tackling) and ask for the GK view.
   - `Loan` (squad screens): `in` if the name is blue (on loan from another club), `out` if red (out on loan), `trial` if yellow (on trial), else empty.
     Wage and value exactly as shown (`£1.5K p/w`, `N/A`, `£16K - £150K`), empty if not shown.
   - `Left Foot` in full: `Very Weak` … `Very Strong`. Expand truncations (`Rea…` → `Reasonable`);
     `Ve…` is ambiguous, so leave it empty.
   - Names exactly as shown, truncation included (`Antony Papadopoul…`): the name is how a player is
     matched over time. When the full name is known (e.g. from a transfer message), add it to `aliases` in save.toml
     (`"Antony Papadopoul…" = "Antony Papadopoulos"`) and use the full name everywhere else in save.toml. Map truncated headers to full attribute names.
   - Merge scrolled screenshots of one list into one file, de-duplicated. More screenshots of a list
     that already has a file (same date, source, view) merge into it.
   - Spot-check rows against the image; misreads are the main risk.
5. Set `last_batch` in `save.toml` to the file(s) from this update, and remove any `last_names`.
   If the screenshot is just a list of names of players already observed (e.g. a shortlist), set
   `last_names = [...]` instead (names exactly as in the obs files): the last page then shows only them.
6. Run `python3 score.py --open last` and commit the save data: `git -C saves add -A && git -C saves commit -m "<save>: <what> <date>"`.
7. Report notable players: top of the new batch, big changes since a player's previous observation.

## Adding staff screenshots

The user's in-game staff view (`staff_everything`) shows Person, Preferred Job, Club, Personality, then FM's abbreviated
attributes. Same steps as players (date, crest check, `score.py screenshots`), but:

- Write `staff/<date>_search-<job>.csv`: `Name`, `Club` (blank = `Free agent`), `Age` (empty if not shown), `Job`
  (Preferred Job, expanded: `Fitness …` → `Fitness Coach`), `Personality` (expanded: `Fairly Dete…` → `Fairly Determined`),
  then attributes by full name with FM's word in full (`Compe…` → `Competent`, `Very G…` → `Very Good`). Copy the header from an existing file.
- Column map: Det Determination · Mot Motivating · **JCA Judging Player Ability** · Mgm People Management · Auth Authority ·
  TCo Tactical · **JPA Judging Player Potential** · Tec Technical · Yng Working With Youngsters · Pos Possession ·
  Tct Tactical Knowledge · Att Attacking · Def Defending · Phy Physiotherapy · Fit Fitness · SpS Sports Science · Ana D Analysing Data ·
  Set Set Pieces · GK Goalkeeping. The text is small: crop the screenshot to read it, with whatever's installed: `sips -c H W --cropOffset Y X in --out crop.png`
  (macOS), `magick in -crop WxH+X+Y crop.png` (ImageMagick, any OS), or Pillow if it's there. Write crops to a temp folder, not the repo.
- The user saying staff have gone ("released X", "removed all staff except Y"): add them to `staff_released = [...]` in save.toml
  (names as in the staff files); they show as `left <club>` and drop off the staff page's search minimums. Don't edit staff files. Empty it when a new screen of the club's staff comes in.
- Set `last_staff_batch` in `save.toml` and remove any `last_staff_names` (the user's "add X to last staff": names exactly as in the staff files), run `python3 score.py --open last_staff`, commit.
- Scoring: words → range midpoints (`[staff_words]`: Good = 13, Average = 10.5…), role score = Σ(value × weight) / Σ(weights).
  Each `[staff.<label>]` table in the weights file is a role: the label is its column, and `[staff_names]` gives its
  full name (shown in the staff search minimums). A new role needs both.

If FM renames an attribute, use the new name in the CSV header and in the weights file.

# FM player scoring

Scores Football Manager players on weighted attributes and tracks them over game time.
FM has no data export, so the user takes screenshots of in-game player tables and an agent
transcribes them to CSV. The managed club's own squad and staff can instead be read from the save file (`score.py import`). `score.py` turns those into nine numbered pages per save (keys 1–9; `PAGES` in score.py), plus two unnumbered ones:

1. **squad**: the club the user manages. `squad_cols()`: Player (tags: team, loan, and the hidden-attribute warnings injury-prone / inconsistent from `warnings()`) · Age · Status (the save's squad status as star / important / regular / squad / backup / prospect / surplus, `STATUS_LABELS`; sorts best first) · Best · Score (the best position's score; the default sort, descending) · CA · PA (`squad_world_info`; the true numbers, from the latest world file) · Mins · Rating (dim under `TACTICS_RELIABLE` minutes, the column's `dimUnder`) · Contract · Wage · vs Age. `v` shows the rest ("more"): Value, Left, the score at each position, %win, GKpts. Above the table, a collapsed one-line "Contracts running out" summary (count, how many within 6 months, first-team names first) that expands to the tile (see Scoring), and above it a row of team pills (see Squad teams)
2. **xi** (nav label "best XI"; `xi.html`; from the save only): the best XI tile (the squad's best players for the tactic's slots), then the sell list; each starter and next best shows `CA x · PA y`
3. **tactics** (`tactics.html`, `tactics_page()`; from the save's `match/<date>/` data), in this order: notes in plain English, the league table, the next-opponent tile (below), the season projection tile (below), an xG for vs against scatter beside recent matches, the form chart and team analyser (below), splits and results luck,
   the best XI's starters per 90 against the league average at their position, over/under-performers (goals vs xG; rating vs expected from attribute score), and last the league comparison table (per-match team metrics, sortable).
   The first team is the managed club's `team_id` with the most fixtures (a club's reserves and youth teams have their own `team_id`)
   Next-opponent tile (`opponent_report()`, `oppTile()` in tactics.html; latest season): a dropdown of the league's clubs, default the managed club's next unplayed fixture in the league (fixtures.csv.gz holds the season's unplayed fixtures; none later: the club above in the table; the rule is printed on the tile). Beside the managed club's numbers: table place, points, GD, xPts and Pts−xPts, last 5 results and their xG, strengths / weaknesses / style in sd (`standRows()` / `strengthsOf()`, shared with the team analyser; `team_form()` takes any club), home / away lines (this match's venue marked), earlier meetings, top 3 threats (xG + xA per 90) and top 2 defenders (tackles + interceptions per 90, possession-adjusted) among players with `TACTICS_POOL` minutes whose most-played club it is, and plain-English notes. Data for every club is embedded; switching is client-side.
   Projection (`season_projection()`, `projection_note()`, `projTile()`; latest season only, needs unplayed league fixtures): the league's unplayed fixtures dated on / after the latest world file's date, simulated `PROJ_SIMS` (10,000) times. Attack / defence = a club's xG for / against per match over the league's mean per team-match, shrunk toward 1: (n x raw + `PROJ_SHRINK_K` (6)) / (n + K); lambda_home = mean home xG x attack_home x defence_away (and the away one likewise, with the mean away xG: the home advantage). One inverse-CDF draw per match from the joint independent-Poisson scoreline table (goals capped at `PROJ_CAP` = 10); table order points, goal difference, goals for (ties then by uid). Seed = the game date (`random.Random(int(date))`), so builds are deterministic and serial = parallel; runs inside `tactics_page` (about 0.3 s). Per club: points now, left, mean projected points, 10th-90th percentile, P(title / top 3 / bottom 2) and a heat table of P(each place), sortable; the managed club gets a plain sentence in the tile. The fixtures file holds only the regular season (the Superliga save: 12 clubs x 22 matches), so the Superliga's championship / relegation split after 22 matches is not modelled, and the tile says so; top 3 stands in for European places.
   Team analyser (`team_form()`, `poisson_xpts()`): a rolling form chart (last 5 / 10 league matches: xG for/against, points per game, goals, possession; league average dashed), strengths and weaknesses (the 3 best and worst per-match metrics in standard deviations from the league mean; xG diff left out; neutral style metrics listed apart), a rank table for every metric, home / away and top / middle / bottom third of the table splits (the other clubs by the table as it stands), and results luck: xPts = 3 × P(win) + P(draw) per match from independent Poisson goals at each team's xG, for the club and as xPts and Pts−xPts columns in the league table. The starters and over/under-performers rows show `CA x · PA y` (latest world file)
4. **development** (`development.html`, `development_page()`; from the save only): the youth pathway tile, out-on-loan tiles, risers and fallers, and the decline watch
5. **targets** (nav label "signings"; `targets.html`): per slot group, the signings who'd beat the weakest starter; then young talents. `a` shows free agents only, `e` pre-contract and free, `w` ranks by gain per 1M of two-year cost (value for money)
6. **players**: every player in the game but the managed club's, from the save file (`world/`), with toggles, on by default: maybe
   (likely persuadable: ≥ 70% chance they'd consider a transfer to the managed club; where the chance is unknown, no more famous than the club), good enough (`g`: CA within 5 of the best XI's weakest starter, or age ≤ 21 with PA ≥ 5 above it; hidden without a best XI), home (clubs in the managed club's nation's leagues, and its free agents), and the managed club's tier and below (`l`; home is off at first for a top-flight club). Saved toggles carry version `tv: 5`; older saved ones are ignored.
   Columns: Player · Club · Div · Wage · Value · Age · Contract · CA · PA · Best · Score · **Gain** · **Maybe** (when the model is fitted for the save's nation) · Rating (dim under `TACTICS_RELIABLE` minutes) · Mins. Sorted on Gain at first (Score without a best XI). `v` shows the rest: %win, vs Age, Left, the score at each position, GKpts, Pot gap, Nat, and Maybe in a save outside England and Scotland. **Gain** (`xi_bars()`, `gainOf` in template.html): the player's score at the weights position he can play (familiarity bands, as Best) where he beats the weakest XI starter by most, i.e. his score there × familiarity minus `WORLD.bars[pos]`, the weakest starter's plain position score (no slot roles) among the best XI's slots at that position; blank for a position with no slot in the XI, hidden without a best XI. **Maybe** (`maybe`, free agents sort above 100): the persuadable chance, `free` for free agents, `–` unknown; a player out on loan is judged by his parent club's reputation and division (`parent_view`, loan_from) not the loan club's; the column's tooltip says "estimate" where the model wasn't fitted (outside England and Scotland, `covered`). The maybe toggle's unknown-chance branch also needs the club's reputation to be at least `UNKNOWN_CLUB_MIN_RATIO` (0.25) of the managed club's, so academy and college sides don't pass.
   100 rows per page (`n` / `p`); `o` filters by FM position ratings; `v` shows every column (squad page too). Without a save file: every other player they've screenshotted.
   Below the table, a collapsed "FM search helpers" section (what the old search page held): the %win filter (each division's median of the charts page's attributes, its clubs' top 18 outfield, and the squad's), then "Player search minimums" per position (the squad's best players and suggested minimums for FM's player search)
7. **staff**: every staff member observed, scored for each role (manager, coach groups, scout, physio…). Above the table: one collapsed "Staff who'd beat yours" line (roles with a better option and the 3 biggest gains, `TILE_RENDER.staffBeat`); expanded, the per-role signing tiles (the only place they appear). Below the table: a collapsed "FM staff search minimums" per role,
   the club's best staff and suggested minimums (as FM's words) for FM's staff search
8. **charts**: one division at a time (from the save, or league searches): role scores by position, and an attribute
   (a toggle: Acceleration, Pace, Stamina, Strength, Jumping Reach, Anticipation, Concentration) by position, with the squad overlaid;
   then %win vs minutes and vs rating, and %win by club
9. **finance** (`finance.html`, `finance_page()`; from the save only): notes in plain English (each line with its number), income and expenditure per month against the division's median, balance and monthly net, this and last season (income, expenditure, wage bill (all), net transfers, net; wages as % of income over the last 12 months, with the division median and rank, `FIN_WAGE_MONTHS`; the Seasons table shows wages % for complete seasons only), wage budget against payroll (weekly and ×52), transfer budget remaining, running sponsorships (ending within 365 days flagged) against the division and the 10 clubs nearest in reputation, and a league comparison table. The division is the managed club's from the latest world file (all clubs with finance data when it has fewer than 4). fmsave labels income, expenditure and net transfers unconfirmed (net transfers doesn't always reconcile with income and expenditure); the wage bill is total wage costs (players + staff, incl. bonuses, not player wages alone), inferred and not checked line by line. Balance, net, budgets and payroll are checked against FM (payroll and wage budget match FM's wage screen). The page marks the unconfirmed ones and says to check one month against FM's finance screen. Unnamed sponsorship kinds show as "Other (type n)"

Unnumbered (`EXTRA_PAGES`), linked at the end of the nav only when there are screenshot batches:

- **last** (nav label "latest"): just the players from the most recent set of screenshots (e.g. one transfer search); `b` / `B` step back
  through the last 3 sets (earlier `last_batch` / `last_names` values, from the `saves/` repo's history of save.toml).
  With no screenshot batch (everything from the save file) the page holds only a note and is not linked
- **last_staff** (nav label "latest staff"): just the staff from the most recent set of staff screenshots; `b` / `B` likewise for the last 3.
  With no staff screenshot batch it holds only a note and is not linked

Pages xi, targets and development are tile pages (`TILE_PAGES`: `renderTileList` in template.html, no table). `build()` also leaves stale `filters.html` and `search.html` out of `out/`.

Runs on macOS, Windows and Linux: stdlib Python 3.11+ only (`python3` here; on Windows it may be `python` or `py`).

## Files

| Path | Purpose |
|---|---|
| `config.toml` | This computer's settings: `active_save` (the save being worked on; only ever touch that save), `screenshots_dir`, `currency`, optional `money_rate` and `fmsave_python` (for `import`). Gitignored; `python3 score.py init` writes it, `config.example.toml` shows it. |
| `saves/<save>/save.toml` | `weights` (→ `weights/<name>.toml`), `managed_club` (exactly as FM shows it), `short_name` (squad page label), `division` (the managed club's, as FM shows it; the charts page's default without a save file), `save_file` (the `.fm` file `import` reads; optional), `last_batch` (obs files for the last page), `last_staff_batch` (staff files for the last_staff page), `last_staff_names` (staff already observed to add to the last_staff page), `intake_kept` (intake players kept: they join the squad), `released` (players gone since the latest squad screen) `signed` (players joined since) `recalled` (back from loan since), `staff_released` (staff let go since) and `aliases` (a name FM cut off in an obs file → the full name) and `team_names` (slot → name for the squad page's team pills, e.g. `{ 1 = "U19", 2 = "U17" }`). |
| `saves/<save>/obs/*.csv` | Observations: `<YYYY-MM-DD>_<source>_<view>.csv`, one per screenshot set. Append-only. |
| `saves/<save>/staff/*.csv` | Staff observations: `<YYYY-MM-DD>_<source>.csv` (`search-coach`). Append-only. |
| `saves/<save>/world/*.csv.gz` | Every player in the game, one file per `import` (`<YYYY-MM-DD>.csv.gz`): the players page, and its history. `<YYYY-MM-DD>_staff.csv.gz` beside it: every staff member in the game (not read by any page yet). |
| `saves/<save>/match/<date>/` | Match data from each `import` (skip with `--no-match`): only what the tactics page reads: `fixtures.csv.gz`, `team_match_stats.csv.gz`, `player_season_stats.csv.gz`, `player_season_history.csv.gz` (fewer columns), `tactics.json`. Filtered to the managed club's league (the competition its first team plays most) plus the club's own matches elsewhere. ~0.2 MB per import. |
| `saves/<save>/finance/<date>/` | Finance from each `import` (skip with `--no-finance`): `finance.csv.gz`, `sponsorships.csv.gz`, `stadium.json`. See Reading the save file. |
| `leagues/divisions.toml` | FM's database ids → codes: `[divisions]` a league → `ENG3`, `[nations]` a nation → `ESP` (FIFA codes). The same in every save. |
| `fmsave_read.py` | Run by `import` under fmsave's Python 3.12 (via uv): reads the save once and writes its tables as CSV (and the match data, unless `--no-match`; finance, unless `--no-finance`). |
| `update.bat`, `watch.bat` | Windows double-click: `score.py --open squad import`, and `score.py watch`. They fall back from `python` to `py`, and stop with a plain message if neither is there. They set the console to UTF-8 (`chcp 65001`, `PYTHONUTF8=1`); `update.bat` pauses at the end so its output can be read. |
| `weights/<name>.toml` | Position weights (`[outfield.*]`, `[gk]`), the %win and GKpts tests (`[win]`, `[gk_pts]`), age benchmarks, and staff scoring: `[staff_words]` (FM's words → numbers) and `[staff.<role>]` (the role's column label, then attribute weights). |
| `weights/<name>_staff.md` | Notes on the staff weights: sources, FM27 key attributes, calibration. |
| `weights/fm27_positions.xlsx` | Working sheet for the position weights: fm27 (GK, CB, WB/DM, AM, ST) beside fm27v2 (GK, FB, CB, DM, W, AM, ST; the sheet uses the same names), with each %win attribute's value. fm27v2 needs Crossing in the views. |
| `leagues/*.csv` | Shared league searches (public): `<date>_search-<division>_<view>.csv`, names anonymised (`Arsenal 3`), no `Loan`. `python3 score.py share-leagues` writes them from the active save's latest league search per division, replacing that division's older file. |
| `views/`, `player search filters/`, `staff search filters/`, `schedules/` | FM27 views, search filters and training schedules (`.fmf`), named like FM's own folders. |
| `score.py` | `python3 score.py [--save S] [--open PAGE]` → `out/<save>/*.html`. Also `init` (first-time setup), `screenshots` (list new ones) `import` (read the save file) and `watch` (import and rebuild each time FM saves). Stdlib only. |
| `template.html` | Every page but charts and tactics. Its `?` overlay is the reference for keys and filter syntax. Layout: one vertical scroll (the page; an open overlay scrolls instead and locks the body), no nested vertical boxes. A table wider than the page gets `#main.scrolls` and scrolls sideways in its own box; there `syncHead()` keeps the header under the sticky toolbar with a transform (CSS sticky can't, the box is then the sticky container); `--barh` / `--headh` feed `scroll-padding-top`. `moveCursor()` moves the cursor by swapping classes, not re-rendering. `theme.css` reserves the scrollbar gutter (`scrollbar-gutter: stable`). Tile grids (`.tiles`) are two columns, one below 700 px or when `sort.js` `fitGrids()` adds `.one` (see sort.js); `.tile.xi` tiles span the grid (put a tile that is wide by nature, like the division medians, in that class). Side-by-side (non-`.xi`) tiles get tighter cells, and their name column and header labels may wrap (numbers stay `nowrap`), so two fit across a ~1280 px laptop; a new wide column should wrap or be `.xi`. |
| `finance.html` | Page 9 (`finance_page()` in score.py): the managed club's money against its division, from `finance/<date>/`. |
| `tactics.html` | Page 0 (`tactics_page()` in score.py): hand-drawn SVG scatter, sortable tables, from `match/<date>/`. |
| `charts.html` | Page 6 (division dropdown shows league names from an embedded `DIV_NAMES` map: add new codes there too): hand-drawn SVG charts. |
| `sort.js` | Click-to-sort for every table header on every page, inlined by `score.py` at `__SORT__` in each template (like `theme.css`): one delegated click handler. A cell's `data-sort` wins, else its text is parsed (±/−/%/£€$/K/M numbers, ranges and `ca/pa` by the first number, `YYYY-MM-DD` and `D/M/YYYY` dates, else text). Numbers sort descending first, text ascending; empty, `–` and non-numbers go last. Group-heading rows stay put and each run sorts on its own; tables with colspan/rowspan data rows are skipped. Tables that sort themselves carry `data-nosort` (the main table, tactics' `#metrics`). A re-render drops the sort. A second block in the same file, `fitGrids()`, decides the columns of every tile grid (`.tiles` on the tile pages, `.grid` on tactics and finance): the grids are two columns in CSS, it measures them that way and adds `.one` (one column, `theme.css`) to a grid when any non-spanning child would scroll sideways (`scrollWidth > clientWidth`), so a table is only scrolled when one full-width column wouldn't show it either. Measure and decide run in one go (no paint between). It reruns on resize, load, `<details>` toggle and (MutationObserver) any child-list change inside a grid, `#above`, `#below` or `#app`, so the `a` / `e` re-renders re-decide with no call from the page; also `window.fitGrids()`. |
| `headers.js` | Hover text for every table header on every page, appended to the sort.js inline at `__SORT__` in score.py. A `th` that has no `title` gets one the first time the mouse (or a touch) reaches it, so re-rendered tables are covered with no observer. Lookup by the header's text: `page:text@other header in the table`, `page:text`, `text@other header`, `text`, then regex patterns for dynamic headers (player names, divisions `ENG1n=360`, game dates). `page` is the file name without `.html`, or `detail` inside the history / compare overlay; the staff pages read the staff role labels (`Mgr`, `AM`, `PA`…) first. A title written at the source wins, so change a wrong one there. A new column needs an entry here unless it carries its own `title`; `window.__fillHeaderTitles(el)` fills every `th` under `el` (for checking). |
| `theme.css` | Omarchy / Tokyo Night theme, inlined into every page. |
| `out/` | Generated; gitignored. `out/<save>/.cache/build.json.gz` (`build_cached()`): `build()`'s result (cfg, pages, extras, and its printed messages, replayed on a hit minus timings), kept as JSON (portable) and only if it dumps back to identical JSON. Key (`build_key()`, blake2b): score.py's own content, Python major.minor, config.toml's `currency`, every file under `saves/<save>/` (path, size, content crc32), `weights/*.toml`, `leagues/*`. Not the templates / theme.css / sort.js (`write_pages` reads those every run, ~1.5 s). So nothing changed = ~3 s build; any change to a save file, weights or score.py rebuilds everything (no per-function caches). A rebuild (cache miss: every `import`) runs `build()`'s independent stages in worker processes (`_Stages` / `_Job`, stdlib `ProcessPoolExecutor`, up to 8; each worker reads the world file itself, ~0.5 GB each): `xi_page` (full), `_stage_players` (xi_page `core=True`, i.e. just the best XI and youth tiles, then the players page, loan tiles and tactics page, which need only those), `world_charts`, `finance_page`, `staff_signings`, `_dev_trends` (risers, fallers, decline watch) and `similar_players` in `SIMILAR_PARTS` (2) parts by position group (`part=(i, k)`, joined by `merge_similar`); the main process meanwhile loads the observations (`world_positions` / `squad_world_info` read just the squad's lines via `read_world_named`, not all 128k rows). A stage prints into a buffer that `_Job.result()` replays in the old order; a stage a worker can't run (pool failure, unpicklable, exception) is run in the main process instead, so errors surface as before. `FM_SCORE_SERIAL=1` (or under 4 CPUs) runs everything in the main process (output identical, ~23 s). After a miss the cache is written by one more worker (`_store_in_worker`, waited for by `finish_cache()` after `write_pages`). `_Stages.__exit__` terminates the workers once all results are in (they would each spend ~1 s freeing their world file). Output is byte-identical to the serial build: after touching a stage, diff `out/` of a serial and a parallel build (except `.stamp`, `cache.json.gz`, `.cache`). Stamps (`history/.stamp`, `history/cache.json.gz`, `_TREND_CACHE`) key world files on `file_fp()` = name, size, content crc32, **not mtime** (OneDrive rewrites mtimes between computers). `build_and_write()` clears the in-process caches (`read_world`, `world_strings`, `wage_fit`, `_POOLS`, `_TREND_CACHE`) before and after each build, so `watch` neither leaks nor serves a pre-re-import file. |
| `README.md` | For people: what this is and how to set up a new save. |
| `CLAUDE.md` | Just imports this file. |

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

## Reading the save file

The user says something like "update from my save" (they've just saved in FM): run `python3 score.py --open squad import`.
It reads save.toml's `save_file` (or `--file`) with [fmsave](https://github.com/rhiever/fmsave), run as its own program
(`fmsave_read.py` under `uvx`, which fetches fmsave and Python 3.12; or config.toml's `fmsave_python`), so `score.py` stays stdlib-only.
The whole import takes about 1½ minutes (reading the save ~65–80 s, the rest ~20 s), plus ~25 s rebuilding the pages; check the timings printed at the end.
`python3 score.py watch` (Windows: `watch.bat`) keeps going: it checks the save file every 10 s, and when it has changed and then stayed the same for 10 s
(FM has finished saving) it runs the same import and rebuilds the pages; a save from another club or an older date prints why and carries on. Ctrl+C stops it.

- It writes the managed club's players as a squad screen would, `obs/<date>_<club>-save_{outfield,gk}.csv`, with every
  visible attribute, full names, this season's minutes and average rating (all competitive matches), and its staff as
  `staff/<date>_<club>-save.csv` (FM's words; no Personality). Dated the game date. It empties `released`, `signed`,
  `recalled` and `staff_released`, and leaves `last_batch` alone (that's for screenshots). Re-importing the same game date
  rewrites its own files only.
- Every player in the game (men's football) goes to `world/<date>.csv.gz`: name, age, club, division code, nationality,
  current reputation (FM's 0–10,000; not shown), foot, wage, value, this season's minutes and rating, their club's
  reputation, squad status and whether they're out on loan (for the maybe toggle), FM's 15 position ratings (`positions`: 1–20, one letter each, `FM_POSITIONS` order; from 2030-03-14), the club they're on loan from (`loan_from`), and every visible attribute. Appended after `loan_from` (from 2030-08-23; older files lack them, the readers go by column name): `contract_end` (YYYY-MM-DD or empty; fmsave's `contract_end`), `ca` / `pa` (FM's current and potential ability, 1–200: the true numbers, FM shows only stars), `pa_range` (fmsave's `ability_potential_range_code`: set when FM stores a potential as a range; empty for every player in the one save checked, so `pa` was always a plain number there), then the hidden attributes `consistency`, `important_matches`, `injury_proneness` and the personality `professionalism`, `ambition` (1–20) and `team_slot` (the registered team's place in the club's team list, 0 = first team, empty when unresolved; from 2030-11-28; all in `WORLD_META`, so they're not read as visible attributes). Each import adds a file, so history builds up (by fmsave's uid, not by name). Players fmsave
  can't name (~0.6%) are left out.
- Every staff member in the game goes to `world/<date>_staff.csv.gz`: `uid`, `name`, `age`, `club` (empty = no club), `job` (FM's name; empty for people with no job on record), `nat`, `wage` (config currency × `money_rate`, fmsave's unit: per week for players, not checked for staff),
  `contract_end`, `status` (`employed`; `free_agent` for the 85-odd fmsave lists as such; `unknown` for the other ~33,500 people fmsave knows of with no club: they may be retired), `ca`, `pa`, then the 22 staff attributes as FM's words, in the same conversion as `staff/*.csv`
  (the managed club's staff file is still written as before). Employed staff come from fmsave's `staff`, the rest from `staff_candidates`.
- Match data goes to `match/<date>/` (`write_match`; from fmsave, unconfirmed fields as it labels them; `--no-match` skips it), only what the tactics page reads, ~0.2 MB per import (was ~70 MB). It is cut to the managed club's league (the competition its first team plays most) and the club's own matches in other competitions: `fixtures.csv.gz` (`season_start_year` is empty for ~19%, left out),
  `team_match_stats.csv.gz` (one row per team per match, those fixtures only; `TEAM_COLS`), `player_season_stats.csv.gz` (league rows of that league's clubs, minutes > 0; `STAT_COLS`), `player_season_history.csv.gz` (that league's, this season and last) and `tactics.json` (every stored tactic: club, name, mentality, per slot the positions and roles in and out of possession; the managed club's `3-4-3 counter attacking` is there).
  `league_tables.json` and `selections.csv` are no longer written. `fmsave_read.py` writes only those columns (`write_cols`); `score.py` cuts the rows.
  `fmsave_read.py --reuse-history=<date>`: `score.py` passes the latest earlier import that has a history file. Within the same season the history table isn't read again (finished seasons don't change) and that file is filtered instead; the first import of a season reads it and is slower, ~2 min.
  fmsave can't read FM's own `.fmf` tactic files (they start `afe.`, a save's `fmf.`): tactics come from the save.
- Division: a club's first team's league, coded in `leagues/divisions.toml` (`ENG3`); clubs whose league isn't loaded in
  the save show their nation's code alone (`ESP`), or the tier below its coded leagues (`ENG7`: below the National
  League North and South, both `ENG6`), unless their reputation is above its lowest coded league's ceiling (the 2nd-highest club reputation there when it has 4+ clubs, so one outlier doesn't raise it, else the highest; a nation with no table for that league has no ceiling: its clubs get the tier below): the save has no table for
  every league (a Danish save had none for the Premier League, Bundesliga or Ligue 1, nor for some clubs in Europe), so those show the nation's code alone (`ENG`). `import` names any one-nation league it finds with no code: add it to
  `[divisions]` (nation code + tier).
- Finance goes to `finance/<date>/` (`write_finance`; `--no-finance` skips it): `finance.csv.gz` (every club fmsave keeps a series for, 57–335 clubs on the saves fmsave measured: one row per month: balance, transfer budget remaining, weekly wage budget and payroll, income and expenditure with and without transfers, wage bill, net transfers (positive = net spend), net; not `transfer_budget_allocated`, which isn't the board's budget), `sponsorships.csv.gz` (kind, start, end, total and annual value; an unlabelled kind shows as `Type <n>`; ended ones are left out on the page by `end` ≥ the game date), `stadium.json` (the managed club's home ground capacity, from fmsave's `home_club_uids`, when found). Money is × `money_rate`; clubs are named as in `world/`. A club's last row is the month before the game date's month. fmsave has no income breakdown by source (gate, TV, prize money) and no attendance. `fmsave_read.py` reads it in one task (`task_finance`), in the pool of 8 beside the others. Not yet run on a real save (written 2026-11-27 without one): check the first import's numbers.
- These are every player's true attributes. This user plays with attribute masking off, so that's what FM shows them;
  someone playing with it on would see more here than in FM.
- It stops if the save manages another club or is dated before the save's latest observation.
- Checked on FM 27.1.0 (fmsave 0.12.6): all 44 players' attributes, feet and names matched a same-day squad screen.
  Wages and transfer values are FM's exact numbers, shown rounded as FM does (`WAGE_STEPS`, `VALUE_STEPS` in score.py;
  the pages the same): wages to £10 under £500, £25 to £1K, £100 to £5K, £250 to £20K, £500 to £50K, £1K to £100K, then £5K / £10K
  (172 of 173 same-day search rows matched); values as FM's single number (a selling club's, e.g. listed): £500 under £5K, £1K to £10K,
  £2K to £30K, £5K to £100K, £10K to £250K, £25K to £1M, £0.1M to £10M, £0.5M, then £1M. FM shows anyone else's value as a range
  around it (FM's uncertainty, not computed from it); a few show far above it (Ryan Hardie £75K vs £12.6K): cause unknown.
  fmsave's `zero` value is FM's £0; a `placeholder` (FM: Not for Sale) is left blank, but FM's Not for Sale can also have a value here.
  Staff 1–100 values become FM's words as ⌈x/5⌉, then the nearest `[staff_words]` word.
- fmsave warns about FM builds it hasn't registered; after a game update, compare one squad screen with an import.
- Commit as for screenshots: `git -C saves add -A && git -C saves commit -m "<save>: import <date>"`.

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

## Starting a new save

The user says "help me set up a new save", wants another save, or there's no `config.toml` yet: follow
`.claude/skills/new-save/SKILL.md`.

"Switch to my <club> save" = set `active_save`, run `score.py --open squad`.

If FM renames an attribute, use the new name in the CSV header and in the weights file.

## Scoring

- **Position score** = Σ(attribute × weight) / Σ(weights), on FM's 1–20 scale. Outfield players get
  every `[outfield.*]` position, keepers (anyone in a `gk` observation) only `GK`. **Best** = the highest.
- **Curve scores** (e.g. `hgCB`, `hg9`, `hgOther`; outfield only; computed but not shown on the pages, nor used for Best):
  harvestgreen22's FM27 attribute test (`docs/attribute_test_fm27.csv`) as each attribute's win-rate value at its level
  (`[curve]`: straight lines through 1, 6, 12, 18), × the `[curve_scores.<label>]` weight ÷ 5 (default 5 = the test's full value),
  summed and shown as the level at which a player with all of those attributes equal would be worth the same.
- **%win** (column after the positions; outfield only; not used for Best): the same test's raw numbers (`[win]`: each
  attribute's change in team win rate at 1, 6 and 18 against 12, straight lines between, no flattening), summed over the player's observed
  attributes: the win-rate change, in points, if the whole team had their attributes. Unobserved attributes count as 12 (0).
  The spreadsheet's `%win by level` tab shows the same numbers per level, as formulas on Tables 6–8.
  A player's history overlay (Enter) ends with the same table, levels 1–18, their level outlined: the outlined cells sum to their %win. With more than one observation, `s` toggles an orange outline on their levels when first observed
  (and their starting %win in the title): where a newgen started.
- **GKpts** (column after %win; keepers only; not used for Best): Purity's FM27 goalkeeper test (`docs/gk_attribute_test_fm27.csv`,
  `[gk_pts]`: each attribute's change in league points per season against a level-12 keeper at 1, 8, 16 and 20, straight lines
  through 12 = 0), summed over the keeper's observed attributes. On its own scale: don't compare it with %win.
  The history overlay ends with its table, levels 1–20, the same way.
- **vs Age** = best ÷ `age_benchmark` for their age (clamped to the table's ends); 100% = on track.
- **Over time:** each attribute is its latest known value; club, age, wage and value come from the latest
  observation. Enter/double-click a player for their history by date.
- **Left** = yes for Fairly Strong or better (`LEFT_FOOTED` in `score.py`).
- **Left the club:** a managed-club player missing from the latest squad screen (non-`search-` file) moves to
  the players page as `left <club>` (without a save file). A youth, reserve or first-team squad screen (source ending `-u18s`, `-u21s`, `-reserves`, `-first-team`: `PARTIAL_SQUAD`)
  shows only part of the club, so it updates its players but doesn't count as the squad screen. The user saying a player's gone ("sold X", "released X") before the next squad screen: add them
  to `released = [...]` in save.toml (name as in the obs files); don't edit obs files.
  Likewise a signing ("signed X") goes in `signed = [...]`: they count as the managed club's until a newer squad screen. A player back from loan ("recalled X") goes in `recalled = [...]`: clears their `out` flag.
  When a new squad screen comes in, empty `released`, `signed` and `recalled`.
- **Loan** flags show next to names, from the latest observation that has a `Loan` column (players page from the save: `loan in` for anyone on loan, the parent club on hover and in their history). Filter with `loan-in` / `loan-out` / `trial`.
- **Squad teams** (squad page, `squad_teams()`, template.html `TEAMS` / `teamSel` / `pickTeam`): pills above the table (`#toggles` style): "All 72", "First team 41", one per other team the squad has players in, then "Out on loan" (outfield and keepers alike). Source: the world file's `team_slot` (from 2030-11-28; fmsave's `team_slot`, the registered team's place in the club's team list, 0 = first team; unconfirmed, and fmsave doesn't store which side each other slot is), set on squad rows by `squad_world_info` as `tslot` (loaned-out players: -1, since fmsave gives only the borrower's team). Names: `team_names = { 1 = "U19", 2 = "U17" }` in save.toml (slot -> name; unnamed slots show "Team <slot+1>" with the age range in the tooltip, which says how to name it); a non-first team's name also shows as the green tag by each player's name (unless a youth screenshot already tagged him). One team at a time; `t` cycles all, then each team; the choice is saved with the page's other state (`team`). Without `team_slot` in the latest world file (before the first import after this change) or with the squad all in one team, no pills show. The contract tile above the table ignores the selection.
- **Youth team** (`U18`, green, next to the name): the player's latest screen of the club's own squad was a youth team's (source `-u18s`, `-u21s`); `u18` filters for them.
- **History overlay** (Enter / double-click): besides attribute history, a "Similar players you could sign" section on the squad page (the replacement finder, below; **f** jumps to it), an Ability section (CA / PA per import, an SVG line from each history snapshot's `ca` / `pa`, only the one-line title when neither ever moved; snapshots are `[date, age, club, div, foot, attrs, ca, pa]`, `HISTORY_VERSION` 5) and Season stats (the managed club's league only, from the latest `match/<date>/`: `player_stats()` writes `out/<save>/history/stats.js` on every build, loaded lazily with the shard; matched by fmsave uid; others show "no match stats (outside your league)"). Squad rows carry `uid` (`squad_world_info`) so the squad page has both. **d** pins a player (orange "vs Name" chip in the bar, kept in sessionStorage so it follows you between pages); Enter on another player compares both side by side (profile, position scores, %win, CA / PA, season stats, attributes, CA / PA chart; the better value highlighted, a diff column); in the overlay `d` switches between the comparison and one player. Order: the score history (runs of snapshots with the same numbers collapse into one row, "date → date no change"), Attributes, Ability, Season stats, Similar players, and the %win / GKpts level table in a closed `<details>` (`s` opens it).
- **Rating / minutes / division:** from the latest observation only (they're per season); rating and minutes show on the players page.
- **Players page from the save:** only players who could be targets (`world_page`, for page size): CA ≥ the squad bar − `WORLD_CA_MARGIN` (20),
  or age ≤ 21 with PA ≥ bar − `WORLD_PA_MARGIN` (10), or a free agent with CA ≥ bar − `WORLD_FREE_CA_MARGIN` (40); the bar is the best XI's weakest
  starter's CA (`squad_bar`), else the squad's median CA; players without a CA stay. The build line shows `players (kept of all)`. The page holds compact rows (attributes one letter each) and scores them in the browser,
  the same way as `score.py` (`scoreLevels` / `scoreAttrs` in template.html: keep the two in step). Rows score lazily: a row's
  scores are computed the first time anything reads them (`WorldRow` getters, `ensure`), so only rows shown, sorted on or filtered by a score cost anything;
  the filter input waits 60 ms after the last key. The history overlay loads
  `out/<save>/history/<uid % 128>.js`, written from every world file; `history/.stamp` (each world file's name, size and mtime,
  `HISTORY_VERSION` = 5, shard count) lets a build skip rewriting them when nothing changed: bump `HISTORY_VERSION` when their format does. `history/cache.json.gz` (`_history_cache_load`) keeps the per-uid history with the files it covers; when those are an unchanged prefix of the world files (name, size, mtime), only newer files are read. A copy synced from another computer has other mtimes, so the first build there rereads everything (~20 s). Toggles: `m` maybe
  (persuadable chance ≥ 70%, `PERSUADABLE`; free agents: reputation ≤ 1.2× the managed club's), `h` home (the managed club's nation), `a` free agents only (off at first), `l` the managed club's tier and
  below (a code with no tier passes; `>=`, so a top-flight club still sees its own division).
- **Positions** (`o`, players, squad and last pages; from the save only): a pitch of all 15 FM positions (ST; AML AMC AMR; ML MC MR; WBL DM WBR; DL DC DR; SW; GK: `PITCH` in template.html; instruction line on top, a clear (x) link below),
  each clicked (or arrows + enter while it's open; esc closes) off → 18+ (natural) → 13+ (accomplished) → off; players must reach every one set (`x` clears). While any is set a
  **Pos** column shows their naturals (green) then 13–17s (light green). Squad and last rows get their ratings from the latest world file,
  matched on name and club (`world_positions`), so a screenshot-only player, or one whose name or club differs from the save's, has none.
- **Persuadable chance** (the maybe toggle; not shown as a column): the chance a player would consider a transfer to the managed club, FM's
  "Player's interest: Transfer only, Persuadable" (`persuadable()` in score.py). 0% above 1.2× the managed club's reputation
  (`PERSUADE_CAP`: no one above it was persuadable) ; unknown (None, not 0%) at a club outside the managed club's nation (an English save's: England and Scotland, where it was fitted; `home_nations`), and for free agents; else a logistic model on their
  reputation and their club's (each against the managed club's), their club being below it, squad status and being out on
  loan (`PERSUADE_MODEL`). Fitted on one League One save's persuadable search (817 players, 131 persuadable; calibrated);
  one model for every save. To refit: a persuadable search sorted by wage, screenshotted the same game day as an import,
  matched to the save (everyone above the list's lowest wage who isn't on it is a no). The maybe toggle passes an unknown
  chance only if their reputation is within the cap (free agents, and clubs outside the home nations).
- **Charts page:** with a save file, every player in the latest `world/` file at a club in a coded league (`ENG1`–`ENG6`;
  not `ENG7` or a nation's code alone), the managed club's as its squad, default division the managed club's (`ENG3`);
  no searches or `leagues/` needed. Without one: players whose latest observation is a league search (a `Division` column), grouped by best role for the by-position strips.
  A division the save hasn't searched (fewer than 20 players, `MIN_DIVISION`) comes from `leagues/` instead, marked `(shared)` in the dropdown;
  each shared file loads on its own, so its players have no history.
  Dropdowns pick the division (the baseline, blue) and a club to highlight (orange): the managed club's squad
  screen, or any club in that division. Defaults: save.toml's `division` and `managed_club`.
  The two by-position strips take each club's first team only: its top 18 outfield players by %win and top 3 keepers by GKpts
  (`CORE`, `CORE_GK`: `mark_core` in score.py); the scatters and %win-by-club tables still take every player. The attribute
  strip shows each position's median beside its label; %win vs average rating runs 5.8–7.6 in 0.2 steps (players outside it left out).
  r = correlation over the league players; the dashed line is their least-squares fit. The page's data is written with scores to 2 decimals and %win / GKpts to 1 (`round_chart`; output only).
  The %win scatters take every outfield player. **%win by club**: each club's players in
  the division's search, their mean and median %win, **best 10** (the mean of the club's top 10; sorted on it) and the %win of the club's top 12, best on
  the left, coloured by 10-point band (< −50 to ≥ 0). The managed club's row is its whole squad screen (youth included,
  whatever their minutes). Below it, the same table for the 15-, 16- or 17-year-olds (or all three; a toggle) to compare youth
  intakes, on best x (x = the fewest any club has at that age). Minutes and rating charts are left out when no one's rated (the off-season).
- **Youth intake:** players in the newest obs files whose source contains `intake` (e.g. `search-youth-intake`) are
  candidates, not the squad: they show only on last until a squad screen shows them (then they're squad, or gone) or
  they're in `intake_kept` (the user's "keep X").
- **Latest page without screenshots:** with no screenshot batch the last page holds only a note and isn't linked. `squad_changes()` (the squad's attribute changes since their observation at least `CHANGES_DAYS` (28) days before their latest) is still in score.py but no page calls it.
- **FM search helpers** (bottom of the players page): first the %win filter: each division's median of the charts page's 7 attributes over the same
  first-team players as the charts' strips, then the managed club's (`division_medians`). Then "Player search minimums": the squad's top 3 per position (top 1 for GK). **Search ≥** = their rounded average
  for attributes weighted ≥ 2 (`SEARCH_MIN_WEIGHT`), for use as minimums in FM's search.
- **Position familiarity** (`BANDS`, `BAND_NAMES`, `FAMILIARITY`, `FM_NEIGH`, `POS_FM`; FM's 1–20 position ratings in bands, the FM community's reading, not confirmed against FM27's UI; `BANDS` is in step with template.html): natural 18+ (5), accomplished 13–17 (4), competent 10–12 (3), unconvincing 5–9 (2), awkward 2–4 (1), ineffectual 1 (0). A weights position maps to FM positions (`POS_FM`); `pos_band` takes the best band over them, and over `FM_NEIGH`'s neighbours one band lower (a natural MC counts as accomplished at DM). `FAMILIARITY` is the factor on a position score: natural and accomplished 1.0, competent 0.97, unconvincing 0.93 (a judgement call; the page tags them "trainable"), awkward or worse not playable. No ratings: full factor. `playable_score()` gives Best / score: the highest raw × factor over playable positions (an equal natural wins), or the raw top with `bestOff` when none is playable (`set_best()` applies it to the squad rows and their history; score cells stay raw, yellow / orange cells show the factor). XI slots and signings use the same bands (`zone_band` over the slot's `fm`), not a flat 15+.
- **Development page** (`development_page()`; tiles, in order):
  - **Youth pathway** (`youth_tile()`, from `xi_page`): the club's players up to `YOUTH_MAX_AGE` (21), loaned-out ones too, each against the starter of the XI slot he fits best, with a verdict from `YOUTH_VERDICTS`: ready (within `YOUTH_READY_GAP` = 0.3 of the starter and playable), close (within `YOUTH_CLOSE_GAP` = 1.0, and ≤ `YOUTH_CLOSE_AGE` = 19 or PA ≥ the starter's CA), develop, loan (≥ `YOUTH_LOAN_MIN_AGE` = 18, under `YOUTH_LOAN_MINUTES` = 450 minutes, too far off), unlikely. Top `YOUTH_LIST` (25).
  - **Out on loan** (`loan_tiles()`): the club's players on loan elsewhere (`loan_from`), with minutes, rating, CA change since the loan began (walks back through the world files) and a verdict: working (450+ minutes or CA up 2+), few minutes (under 270), check. The same tile then has a "Could go on loan" part (`TILE_RENDER.loans`; one tile, columns shared, "–" where one doesn't apply; "Loan club / fits" and "Verdict / why"): players the youth pathway marks for a loan, or 18+ and still developing with under 450 minutes. Either part alone if the other is empty; no tile if both are.
  - **Risers and fallers** (`trend_tiles()`, `_trend_rows()`): the club's players (loan-ins flagged) with CA and best-score change against the world files nearest each of `TREND_WINDOWS` (90, 365 days) before the latest (the oldest file when none is that old; a window with no CA in its file uses the next file that has one), ranked over the longest: `TREND_RISERS` (8) risers, `TREND_FALLERS` (5) fallers, `TREND_CHANGES` (6) attributes named per row. Needs 2+ world files.
  - **Decline watch** (`decline_tiles()`): players aged `DECLINE_AGE` (29)+ whose CA fell by `DECLINE_CA` (-2) or more, or best score by `DECLINE_SCORE` (-0.2), over the longest window; hint "let contract run down" with `DECLINE_SELL_MONTHS` (12) months or fewer left, else "sell while value holds".
  `_TREND_CACHE` keeps the last result in memory, keyed on every world file's name, size and mtime (so `watch` rebuilds after an import).
- **Replacement finder** ("Similar players you could sign", squad page's history overlay after Season stats; `similar_players()`, `write_similar()`; `build()` puts the result in `extras["similar"]`, `write_pages` writes `out/<save>/history/similar.js`, `SIMILAR({date, drop, players: {uid: {pos, score, ca, pa, rows}}})`, loaded lazily after stats.js on the squad page only; removed without a world file): for each squad player with a uid (loan-ins skipped), the `SIMILAR_LIST` (10) signable players from the latest world file whose attributes are closest to his over his best position's weights (`playable_score`'s position; `[gk]` for keepers): the weighted RMS gap, so what matters for the role dominates, shown as **match %** = 100 × (1 − gap / `SIMILAR_SCALE` (4.0)). The pool is `signing_pool()`, shared with the signings (memoised: not the club's own or its loanees, not Not for Sale unless pre-contract, reputation ≤ `PERSUADE_CAP`, `transfer_budget` / `wage_budget`); candidates also need FM position ratings with at least `SIMILAR_MIN_BAND` (3, competent) at his best position (scored at `FAMILIARITY`'s factor, tagged trainable), a CA from `SIMILAR_CA_BELOW` (12) below to `SIMILAR_CA_ABOVE` (20) above his, and a score no more than `SIMILAR_MAX_DROP` (1.0) under his. Rows carry what the signings rows do (CA / PA, contract and `pre`, wage, Ask, value, Maybe, warnings). Speed: candidates are built once per (kind, best position) over the group's CA range, the gap is expanded (Σw(v−s)² = Σwv² − 2Σws·v + Σws²) and searched nearest score first, stopping when the score gap (a lower bound on the gap) can't beat the 10th (~3 s on a warm build with ~125k players). In the overlay **f** scrolls to the section; again hides or shows it (`similarOpen`, `nosim` class; not in a comparison). The table sorts like any other.
- **Contract alerts** (squad page, `contract_alerts()`; a `<details class="tile collapse">`, closed, in `extras.squad.top`): one tile of the club's own players (loaned out ones too, not loan-ins) whose contract ends within `CONTRACT_ALERT_DAYS` (366) of the latest world file, first team on top, then out on loan, then youth / reserves (the Where column; `order`), soonest first within each (the Left column carries the end date; there is no Ends column), with CA / PA and a hint: aged 29+: "let go?" below the squad's median score, else "renew short"; younger: "renew: could start" (CA ≥ the bar − 3), "renew: top prospect" (PA ≥ bar + 15), "renew if cheap" (PA ≥ bar), else "let go"; the bar is `squad_bar()` (best XI's weakest starter's CA, else the squad's median CA).
- **Tactics page details:** a starter's per-90 numbers are possession-adjusted (`TACTICS_POSS_ADJ`, `player_stat()`): actions without the ball (`tkl`, `int`, `clr`, `won`) × 50 / the opponents' possession %, volume actions on the ball (`prog`, `kp`, `cross`, `drb`, `shots`, `xg`, `xa`) × 50 / the team's own: per 50% possession. Minutes: `TACTICS_MIN` (last 450, now 270) before a starter's numbers are coloured; `TACTICS_POOL` (450 / 180) before a division player counts in the same-position average; `TACTICS_RELIABLE` (450) below which ratings and per-90s are dimmed (and the expected-rating fit uses only players at or above it); `TACTICS_PERF_MIN` (180) for a row in the over/under-performers table. A season's expected rating uses attributes from the world file within that season or up to `TACTICS_WORLD_LAG` (60) days after its end. A season shows with `TACTICS_MIN_MATCHES` (5) league matches.
- **XI and signings** (best XI and signings pages; from the save only): save.toml's `xi` lists the tactic's slots: a label,
  the weights position it's scored on (`score`), FM positions the player must be at least competent in, any one (`fm`; see Position familiarity), and its roles in
  and out of possession (`roles`: the weights file's `[roles]`, the slot's roles add `XI_ROLE_TOTAL` = 9 in all to the position's weights, about a fifth of them so the match-engine-test weights still lead:
  split `XI_IN_POSSESSION` = 2/3 to the in-possession role (the first) and 1/3 to the out-of-possession one, a single role getting all; with more, the rest share the 1/3; then evenly over each role's key attributes, an attribute in two roles getting both shares); optional `xi_name` (the tactic's name, for the tile's title). The squad's best XI (the squad = the managed club's players,
  loan-ins included, not those out on loan) is the exact assignment of players to slots with the highest total score (Hungarian,
  `assign()`; a slot nobody can play shows "no eligible player" and doesn't count towards the group's weakest). The tile spans the page, with each slot's
  next best (best not in the XI) and the Gap between them (red above 1.5: thin cover). Then per group of like slots the players
  in the latest world file who'd beat its weakest starter by `XI_MIN_GAIN`, best first: not the managed club's own (nor those it has loaned out), not Not for Sale (no value),
  reputation ≤ `PERSUADE_CAP` × the club's, value ≤ `transfer_budget` and current wage ≤ `wage_budget` when set, and (unlike the
  squad) with FM's position ratings (a player without them isn't a candidate). The **Maybe** column: the persuadable chance, `free` for free agents, `–` unknown. `a` (or the
  button in the section heading) shows only free agents. The `[roles]` names are FM26/27's; their key attributes come from FM27's in-game role cards
  (7–8 per role; Defensive Midfielder 5, Deep-Lying Forward 6) for the roles screenshotted. Winger, Full-Back, Centre-Back, Covering Centre-Back and Attacking Midfielder
  are still a fan site's 3, unverified: correct them from their cards. FM's cards spell "Center-Back"; the file uses "Centre-Back".
  Candidate and sell-list rows also show:
  - **Contract** (days left from the game date, from `contract_end`) and **CA / PA** (`abil()`; FM shows only stars). A **pre-contract** (`pre`: contract ≤ `PRE_CONTRACT_DAYS` = 183 days left, at a club) costs no fee, so `transfer_budget` doesn't apply and its missing value (Not for Sale) is allowed. `e` shows pre-contract and free agents only.
  - **Ask** (`wage_estimate()`): what he'd ask a club of the managed club's reputation a week, from a least-squares fit of log(wage) on CA, his and his club's reputation, and age (`wage_fit()`, over every player at a club in the latest world file; the fit's R² is shown on the XI tile). The `wage_budget` test uses the larger of his current wage and this estimate.
  - **2y cost** and **Gain/M** (value for money; `signing_cost()`): cost = fee (his value; none for a free agent or pre-contract) + the larger of his wage and the Ask × 52 × `VFM_YEARS` (2); Gain/M = gain ÷ (cost in millions, at least `VFM_MIN_COST` = 50K so a free agent on a tiny wage doesn't explode the ratio). Each group also carries `rowsV` / `freeV` / `preV` (the same lists, top `XI_CANDIDATES` by Gain/M, taken from all candidates, not re-sorted from the by-gain top 10); the `w` key (button "value for money" beside `a` / `e`) shows those, and is remembered in localStorage (`fm:<save>:vfm`). Young talents get the 2y cost column only. All of it is worked out in `xi_page`'s signings loop, so serial and parallel builds match.
  - **Warnings** (`warnings()`): `injury-prone` (hidden injury proneness ≥ `INJURY_PRONE` = 15) and `inconsistent` (consistency ≤ `INCONSISTENT` = 8).
- **Sell list** (best XI page, after the XI tile): squad players in no slot's XI nor its first reserve (loan-ins excluded), by value, top `SELL_LIST` (25). Players up to `YOUNG_AGE` (21) whose PA reaches the XI's median CA are marked keep, younger ones below it sell; 29 and over, older surplus.
- **Young talents** (targets page, after the slot groups): players in the signing pool aged `YOUNG_AGE` or less with PA at least the XI's median CA, highest PA first (`YOUNG_LIST` = 15), with the slot group they score best in.
- **Staff signings** (staff page, "Staff who'd beat yours"; `staff_signings()`): per staff role, the best of the latest `world/*_staff.csv.gz` (employed or free agents; not the club's own, not the board, within `wage_budget`) who'd beat the club's current best at it, top `STAFF_SIGNINGS` (5), with contract, CA / PA and wage. Each role entry carries `best` (the club's best score) for the summary line's gain.
- **Staff search minimums** (staff page): the same per staff role: the top 3 of the managed club's staff (at the club in its latest staff
  screen) by role score. Values and **Search ≥** show as the `[staff_words]` word nearest the value.

## Conventions

- Two git repos. The code repo (this folder) is public on GitHub and ignores `saves/`, `config.toml` and `out/`.
  `saves/` is its own git repo, local only, never pushed: the user's save data stays private. Commit data there
  (`git -C saves …`) and code here, separately. Never add personal details (email, real save names) to the code repo.
- Display: scores `0.0`, vs Age `xx%`.
- Position names are letters only: GK, CB, FB, WB, DM, CM, W (winger), AM, ST (and `WB/DM` in fm27.toml). The old names (`6`, `8`, `10`, `9`, `wing`, `WB/6`) still work in weights files, save.toml `xi` `score` values and page filters: `POS_ALIAS` in score.py renames them as they're read (`load_weights`, `load_save_toml`; template.html's filter `ALIASES`). The staff role `AM` (Assistant Manager) is now `AsstMgr` (`STAFF_ALIAS`), so it doesn't clash with the attacking midfielder in the history overlay's weights.
- In `weights/*.toml`, quote keys with `/` or spaces: `[outfield."WB/DM"]`, `"First Touch" = 1`.
- Stdlib Python, no build step, no dependencies.
- README's schedules download link points to `fm27-training-schedules.zip` on the latest GitHub release. It holds a copy of the test schedules in `schedules/` and an install guide, so when those schedules change, publish a new release with an updated zip of the same name.

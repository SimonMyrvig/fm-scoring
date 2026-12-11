# FM player scoring

Scores Football Manager players on weighted attributes and tracks them over game time. FM has no data export: the user's screenshots of in-game tables are transcribed to CSV by an agent, and the managed club's squad, staff and (via `world/`) every player in the game are read from the save file (`score.py import`). `score.py` turns that into eight numbered pages per save (keys 1-8, `PAGES` in score.py), plus unnumbered "latest" pages for screenshot batches.

Everything about the pages is in `docs/pages.md`. Read the matching section there before changing a page; `docs/scoring.md` before changing scores or models; `docs/import.md` before changing the import or any `world/`, `match/`, `finance/` file; `docs/architecture.md` before changing the build, caches, templates or theme.

## The pages

| Key | Page | Nav area | What it is |
|---|---|---|---|
| 1 | squad | Squad | The managed club: player cards or table, stat strip, "What to do now" decision brief |
| 2 | plan | Squad | Best XI for the tactic, rotation, youth pathway, loans, risers / fallers, decline watch, sell list |
| 3 | tactics | Squad | Team analyser from `match/`: league table and projection, next opponent, Europe, cup, form |
| 4 | signings | Market | Per XI slot, who would beat the starter; window plan; young talents |
| 5 | players | Market | Every player in the game but the managed club's, with toggles, Gain, Maybe, whole-database view |
| 6 | finance | Club | Balance, budgets, wage room, league comparison, sponsorships |
| 7 | staff | Club | Every staff member scored per role, staffing, vacancies, signings |
| 8 | charts | Club | One division: role scores and %win by position and club |

Unnumbered `last` ("latest") and `last_staff` show the most recent screenshot batch; linked only when one exists. `xi.html`, `development.html`, `targets.html` are redirect pages.

## Hard rules

- Runs on Windows and macOS (and Linux): `pathlib`, `encoding="utf-8"` everywhere, LF line endings, no OS-only tools in code. Python 3.11+ (`python3` here; on Windows it may be `python` or `py`).
- Stdlib only, no build step, no dependencies (fmsave runs as its own program via `uvx`).
- One commit per change.
- Never commit `saves/`, `config.toml`, `HANDOFF.md` or `HANDOFF-archive.md` (the last two are local notes, gitignored).
- No personal details in the repo: no real names, emails, user-name paths or real save / club names, in code, docs or commit messages.
- Plan first for anything that changes files; then go.
- Review every worker's diff before merging.
- Check pages in headless Chrome (`tools/pagecheck.py`); don't trust "should work".
- Two git repos: this one is public on GitHub; `saves/` is its own repo, local only, never pushed.
- Never delete files without the user's OK.

## Checks before every commit

1. `python -m unittest discover -s tests`: unit tests of the pure scoring functions, import error handling, and Python / JS parity under node (79 tests).
2. `python tools/golden.py check`: builds the pages into a temp folder and diffs them against `out/.golden/<save>` (the build id is masked). About 1 min; several minutes when the world history must rebuild. After an *intended* output change run `python tools/golden.py ref` to store the new reference.
3. `python tools/pagecheck.py`: headless Chrome over the DevTools protocol; fails on JS errors, console errors or missing resources on all 8 pages. `--shots DIR` saves screenshots.
4. Serial = parallel: a build with `FM_SCORE_SERIAL=1` must be byte-identical to the parallel one (`golden.py check --serial` does the comparison against the same reference).

## File map

Detail for every row: `docs/architecture.md`.

- `score.py`: everything in one stdlib module (CLI: `init`, `screenshots`, `import`, `watch`, `--open PAGE`); builds `out/<save>/*.html`.
- `fmsave_read.py`: run by `import` under fmsave's Python 3.14 (via uvx); writes the save's tables as CSV.
- `template.html`, `tactics.html`, `finance.html`, `charts.html`: page templates (`template.html` serves every page but the other three).
- `theme.css`, `sort.js`, `headers.js`: inlined into every page (theme tokens; click-to-sort and grid fitting; header hover texts).
- `config.toml` (gitignored; `config.example.toml`): this computer's settings (`active_save`, `screenshots_dir`, `currency`, optional `money_rate`, `fmsave_python`, `out_dir`).
- `saves/<save>/` (own git repo): `save.toml`, `obs/`, `staff/`, `world/`, `match/<date>/`, `finance/<date>/`.
- `weights/`: `<name>.toml` position / %win / staff weights, `<name>_staff.md` notes, `fm27_positions.xlsx` working sheet.
- `leagues/`: `divisions.toml` (database ids to codes) and shared league searches (`*.csv`).
- `views/`, `player search filters/`, `staff search filters/`, `schedules/`: FM27 `.fmf` files.
- `tools/`: `golden.py` (golden-output diff), `pagecheck.py` (headless Chrome check).
- `tests/`: unit and parity tests (`python -m unittest discover -s tests`).
- `docs/`: `pages.md`, `scoring.md`, `import.md`, `architecture.md`, `README.md` (reference files: spreadsheets, slides).
- `update.bat`, `watch.bat`: Windows double-click for `score.py --open squad import` and `score.py watch`.
- `out/`: generated, gitignored (or wherever `out_dir` / `FM_OUT_DIR` points).
- `README.md` (for people), `CLAUDE.md` (imports this file), `HANDOFF.md` / `HANDOFF-archive.md` (local notes).

## Workflows

**New screenshots** ("new screenshots"): `python3 score.py screenshots` lists images from the last 10 minutes; read game date, managed club crest and view (`gk` / `outfield`) from each; stop and ask if the crest or date doesn't match the save; transcribe to `saves/<save>/obs/<date>_<source>_<view>.csv`; set `last_batch` in save.toml; run `python3 score.py --open last`; commit in `saves/`; report notable players. Full rules (columns, truncated names, aliases, loan colours): `docs/import.md`, "Adding screenshots".

**Staff screenshots:** same steps, but write `staff/<date>_search-<job>.csv` and set `last_staff_batch`; run `python3 score.py --open last_staff`. Column map and staff scoring: `docs/import.md`, "Adding staff screenshots".

**Reading the save** ("update from my save"): `python3 score.py --open squad import` (Windows: double-click `update.bat`; `watch.bat` / `score.py watch` re-imports on each FM save). Reads the save via fmsave into `obs/`, `staff/`, `world/`, `match/`, `finance/`. Commit with `git -C saves add -A && git -C saves commit -m "<save>: import <date>"`.

**New save:** follow `.claude/skills/new-save/SKILL.md` (also when there is no `config.toml` yet).

**Switching saves:** "Switch to my <club> save" = set `active_save` in config.toml, run `score.py --open squad`.

If FM renames an attribute, use the new name in the CSV header and in the weights file.

## Gotchas

- Python / JS pairs must stay in step: `project_ca` / `projCA` / `projCA24`, `foot_adj` / `footAdj`, `xi_bars` / `gainOf`, Python `round` vs JS `pyRound`, `BANDS` / `SCORE_BANDS`. The parity test (`tests/test_parity.py`, under node) covers `projCA`, `footAdj` and `pyRound`; the rest is on you.
- Build output must be deterministic (seeds from the game date, stable sorts); serial and parallel builds are byte-identical.
- Cache keys: `build_key()` hashes score.py, Python major.minor, `currency`, every file under `saves/<save>/`, `weights/*.toml` and `leagues/*`; not the templates, theme.css or sort.js. `growth.json` and `history/.stamp` are keyed with `code_fp` (a hash of the syntax tree of the producing functions, docstrings and comments ignored): editing those functions rebuilds the world history once (~5 min).
- `out_dir` in config.toml (or env `FM_OUT_DIR`) says where the pages go, e.g. outside OneDrive; code reads it through `out_root()`.
- On a OneDrive folder an inherited "Everyone: deny delete-child" ACL plus read-only folders can make git or `rmtree` deletes fail: clear the read-only flag and retry.
- FM build 27.2.0 (Dec 2026): fmsave 0.18.1 can't read league tables or fixtures (fmsave issue #172). The import is partial: optional units (leagues, finance, match parts) may fail, divisions come from the previous world file, match / finance data stay at the last whole import and every page says so in a red header note. After a partial import on the default uvx command it checks for a newer fmsave and re-reads once (`docs/import.md`).
- Pages show a red header note when the latest import used an FM build fmsave hasn't verified (`world/<date>_import.json`).

## Where things are documented

| File | Holds |
|---|---|
| `docs/pages.md` | Every page in detail: columns, keys, tiles, rules, constants |
| `docs/scoring.md` | Position scores, %win, history overlay, growth projection, development tiles, foot rule, XI from the tactic, signings, budgets, window plan, young talents, staff signings / vacancies / minimums |
| `docs/import.md` | Reading the save, what each file holds, division coding, fixtures retention, finance, validation, import speed, import errors, screenshot workflows |
| `docs/architecture.md` | The full file table (save.toml keys, out/ and the build cache, workers, template.html, theme.css, sort.js, headers.js) and measured speed |
| `docs/README.md` | Reference files: spreadsheets and slides behind the weights |
| `README.md` | For people: what this is, setup, updating, checks |

Position score = Σ(attribute × weight) / Σ(weights) on FM's 1–20 scale; Best = highest playable.

## Conventions

- Two git repos. The code repo (this folder) is public on GitHub and ignores `saves/`, `config.toml` and `out/`. `saves/` is its own git repo, local only, never pushed: the user's save data stays private. Commit data there (`git -C saves …`) and code here, separately. Never add personal details (email, real save names) to the code repo.
- Display: scores `0.0`, vs Age `xx%`.
- Position names are letters only: GK, CB, FB, WB, DM, CM, W (winger), AM, ST (and `WB/DM` in fm27.toml). The old names (`6`, `8`, `10`, `9`, `wing`, `WB/6`) still work in weights files, save.toml `xi` `score` values and page filters: `POS_ALIAS` in score.py renames them as they're read (`load_weights`, `load_save_toml`; template.html's filter `ALIASES`). The staff role `AM` (Assistant Manager) is now `AsstMgr` (`STAFF_ALIAS`), so it doesn't clash with the attacking midfielder in the history overlay's weights.
- In `weights/*.toml`, quote keys with `/` or spaces: `[outfield."WB/DM"]`, `"First Touch" = 1`.
- Stdlib Python, no build step, no dependencies.
- README's schedules download link points to `fm27-training-schedules.zip` on the latest GitHub release. It holds a copy of the test schedules in `schedules/` and an install guide, so when those schedules change, publish a new release with an updated zip of the same name.

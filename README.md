# FM27 scoring

A companion for Football Manager 2027 that reads your save file and turns it into a set of pages in your browser:
who your best XI is, who would actually improve it with the money you have, how your season is likely to end, which
young players are ready, and what your club's finances and staff look like against your division. The squad page
opens with a short list of what to do now.

Every player and staff member gets a score for each position or job, from their attributes and a set of weights you
can change. The save holds every player in the game, so the transfer pages search the whole world, not only the
players your scouts have seen.

It runs on your own computer (Windows, Mac or Linux) with plain Python, and an AI coding assistant (Claude Code or
Codex) handles setup and updates for you.

---

## What you get

Save in FM, run an update, and the pages rebuild. Press 1 to 8 to move between them and **?** for each page's keys.

| Key | Page | What it answers |
|---|---|---|
| 1 | Squad | How good each player is at each position, contracts, status and form, as player cards (**k** switches to the table). On top, "What to do now": wages over budget, contracts to renew, signings worth making, youth to promote, staff to hire, the next match |
| 2 | Plan | Your best XI as a pitch for your tactic with the cover under each slot, the youth pathway as cards by verdict, fixtures and rotation, players out on loan, risers and fallers, who is declining, and a sell list |
| 3 | Tactics | Your team against the league: chances created and allowed, form, home and away, points against expected points, the next opponent, Europe, and the league table with a simulated rest of the season (title, Europe, relegation chances) |
| 4 | Signings | Who would improve each slot in your XI within your real transfer budget and wage room (read from the save), whether the transfer window is open, what more money would buy (free, €250K, €1M, €3M), and what selling your surplus would let you afford (**f**) |
| 5 | Players | Every player in the game, filtered to those you could realistically sign |
| 6 | Finance | Balance, budgets and wages against your division, and how much wage you need to cut if you are over budget |
| 7 | Staff | Every staff member scored for each job, open places in your staff, and staff who would beat yours |
| 8 | Charts | Your squad against a whole division |

Click any column heading to sort. Enter or double-click on a player shows his history (attributes, CA and PA over
time, season stats) and, on the squad page, the most similar players you could sign to replace him. Type in the box at
the top to filter, e.g. `age<=21 best=CB` or `pa>=140`. The pages follow your system's light or dark setting.

---

## What you need

- **Football Manager 2027** on the same computer.
- **An AI coding assistant:** [Claude Code](https://claude.com/claude-code) (paid Claude plan) or
  [Codex](https://developers.openai.com/codex) (paid ChatGPT plan).
- **Python 3.11 or newer** from [python.org/downloads](https://www.python.org/downloads/). On Windows, tick
  **"Add python.exe to PATH"** on the installer's first screen.
- **[uv](https://docs.astral.sh/uv/)**, which fetches the save reader ([fmsave](https://github.com/rhiever/fmsave)) the first time you update.
- **Git**, to download the project: [git-scm.com](https://git-scm.com/downloads) on Windows; a Mac offers to install it the first time.

---

## Setting up (about 10 minutes)

1. **Open a terminal.** Windows: press the Windows key, type **Terminal**, press Enter. Mac: ⌘ Space, **Terminal**, Enter.
2. **Download the project.** Paste these lines one at a time, pressing Enter after each:

   ```
   cd Documents
   git clone https://github.com/SimonMyrvig/fm-scoring.git
   cd fm-scoring
   ```

3. **Start your assistant in that folder:** type `claude` or `codex` and press Enter. The Claude and Codex desktop apps
   work too: open the `fm-scoring` folder in Documents.
4. **Tell it:** *Help me set up a new save.* It checks what's installed and asks for your club and division (exactly as
   FM writes them in its tables, e.g. "Man Utd"), the currency FM shows, and the path to your save file. Saves are in
   FM's `games` folder, e.g. `Documents\Sports Interactive\Football Manager 27\games\My Club.fm` on Windows.
5. **Describe your tactic.** The best XI, signings and youth pages need your formation's slots and roles; the assistant
   asks for them and writes them into your save's settings.

---

## Updating after you play

Save in FM, then either tell your assistant **"update from my save"** or, on Windows, double-click **`update.bat`**.
Reading the save takes about a minute and a half, then your squad page opens. **`watch.bat`** stays open instead and
updates by itself each time FM saves; close its window to stop.

How long an update takes (measured on a 12-thread Windows PC, a save with about 130,000 players):

| Step | Time |
|---|---|
| fmsave reads the save | about 1 min |
| Building the pages | about 20 s |
| Opening the pages again with nothing changed | about 7 s |
| Once a year in game (staff refresh) | up to 6 min in all |
| First update after a code change to the growth model, or a new computer | about 5-9 min (the player history is rebuilt once) |

**FM 27.2 (December 2026): updates are partial for now.** fmsave 0.18.1 can't yet read this build's league tables and
fixtures ([fmsave issue #172](https://github.com/rhiever/fmsave/issues/172)). An update still brings in every player,
your squad, staff, finances and tactics. What stays at the last full update before 27.2: the tactics page, league table,
fixtures and season projection, all labelled "as of <date>". A red note at the top of every page says so. Nothing to
do on your side: each partial update checks for a newer fmsave and uses it as soon as one is out.

Each update is kept, so the pages can show how players develop over the seasons. Your save data stays in the
`saves` folder on your computer and is never uploaded.

The save holds every player's true attributes. That is what FM shows you if you play with attribute masking off; with
it on, these pages know more than your scouts.

### Coming back later

```
cd Documents/fm-scoring
claude
```

(or `codex`). To start another save, say "help me set up a new save" again; to switch, "switch to my <club> save".

---

## Without a save file: screenshots

If you'd rather not point it at your save, the assistant can read FM's player lists from screenshots instead. Take
screenshots of your squad (outfield view, then the goalkeeper view), keep FM's date (top right) and your club's crest
(top left) visible, and tell your assistant **"new screenshots"**. Do the same with transfer searches, shortlists,
staff searches or a whole division (for the charts page). Your screenshots are sent to the AI service (Anthropic or
OpenAI) so it can read them. The tactics, finance, plan and signings pages need a save file.

The screenshots need these views, which come with the project:

| View | Use it on | Columns |
|---|---|---|
| `attribs_outfield` | your squad screen | Name, Age, Left Foot, Wage and the outfield attributes |
| `attribs_gk` | your squad screen | the same with goalkeeping attributes |
| `player_search_outfield` | player search, shortlists | Name, Club, Age, Left Foot, Wage, Transfer Value and the outfield attributes |
| `player_search_gk` | player search, shortlists | the same for goalkeepers |
| `division_outfield` | a whole-league search | the search view plus Division, Minutes and Average Rating |
| `division_gk` | a whole-league search of keepers | the same for goalkeepers |
| `staff_everything` | staff search | Person, Preferred Job, Club, Personality and every staff attribute |

---

## FM views, search filters and training schedules

The `views`, `player search filters`, `staff search filters` and `schedules` folders hold FM files you can use without
the rest of the project. The training schedules also come as a single download from the original project:
**[fm27-training-schedules.zip](https://github.com/jamiebolden/fm-scoring/releases/latest/download/fm27-training-schedules.zip)**
(install steps inside).

To install the folders by hand:

1. Click the green **Code** button at the top of this page, then **Download ZIP**, and unzip it.
2. Quit FM; it only loads new views and filters at start.
3. Open FM's user folder. Windows: paste `%LOCALAPPDATA%\Sports Interactive` into File Explorer's address bar and open
   **Football Manager 27** (if it isn't there, try **Documents → Sports Interactive → Football Manager 27**). Mac: in
   Finder, **Go → Go to Folder…** and paste `~/Library/Application Support/Sports Interactive/Football Manager 27`.
   You're in the right place if you see folders such as `views` and `tactics`.
4. For each of the four folders, copy the files inside it (not the folder itself) into the folder with the same name
   in FM's folder, creating it if it's missing. On a Mac, dragging a whole folder and choosing **Replace** deletes the
   views you already have. If asked about a file with the same name, that's one of yours: choose **Skip** to keep it.
5. Start FM. Views are in the view options above player and staff lists, filters in the search screens, schedules in
   the training screen.

---

## How the scores work

A position score is the weighted average of the attributes that matter there, on FM's 1–20 scale. The weights are in
the `weights` folder; ask your assistant to change what matters for a position. A player only starts in your best XI
at a slot where FM rates him accomplished or natural, and a signing has to beat your weakest starter in that slot.
**vs Age** compares a player's best score with what's typical at his age: 100% means on track to be a high-end
Championship or low-end Premier League player in his prime.

The season projection plays the rest of the league season 10,000 times from each club's expected goals for and
against, so the percentages are chances, not predictions of a single result.

---

## Checks

For anyone changing the code. Run these before a commit:

- `python -m unittest discover -s tests` runs the unit tests and the Python / JavaScript parity tests (JavaScript runs under node).
- `python tools/golden.py check` builds the pages into a temporary folder and compares them with a stored reference (`golden.py ref` stores a new one after an intended change).
- `python tools/pagecheck.py` opens every page in headless Chrome and fails on JavaScript errors, console errors or missing resources.

The code map and the rules for agents are in `AGENTS.md`; the page-by-page detail is in `docs/`.

---

## Credits

Built on Jamie Bolden's [fm-scoring](https://github.com/jamiebolden/fm-scoring) (MIT), which started the screenshot
scoring, the position weights, the FM views and the training schedules. Reading the save file began with
[Max Frericks](https://github.com/MaxFrericks)'s [pull request](https://github.com/jamiebolden/fm-scoring/pull/7) to
that project, and uses [fmsave](https://github.com/rhiever/fmsave), which does the hard work of reading FM's save files.

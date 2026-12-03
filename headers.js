// Hover explanations for table headers. Shared by every page (score.py appends it to the sort.js inline at __SORT__).
// A header that already carries a title keeps it; this fills the rest, lazily: the first time the mouse (or a touch)
// reaches a <th>, so tables the pages re-render are covered without any observer.
// Lookup, first hit wins, for a header's text (sort arrows and the ⁎ mark dropped):
//   "<page>:<text>@<other header in the same table>", "<page>:<text>", "<text>@<other header>", "<text>", then PATTERNS.
// <page> is the file name without .html, or "detail" inside the history / compare overlay.
(() => {
  const POS = {
    GK: "goalkeeper", FB: "full-back", WB: "wing-back", CB: "centre-back",
    6: "defensive midfielder", DM: "defensive midfielder", "WB/6": "wing-back / defensive midfielder", "WB/DM": "wing-back / defensive midfielder",
    8: "central midfielder", CM: "central midfielder", 10: "attacking midfielder", AM: "attacking midfielder",
    9: "striker", ST: "striker", wing: "winger", Wing: "winger", W: "winger",
  };
  const STAFF = {
    Mgr: "Manager", AM: "Assistant Manager", AsstMgr: "Assistant Manager", HoYD: "Head of Youth Development", AttTct: "Coach: Attacking Tactical",
    AttTec: "Coach: Attacking Technical", DefTct: "Coach: Defending Tactical", DefTec: "Coach: Defending Technical",
    PosTct: "Coach: Possession Tactical", PosTec: "Coach: Possession Technical", GKC: "Coach: Goalkeeping", FitC: "Coach: Fitness",
    Att: "Coach: Attacking, the better of Tactical and Technical", Def: "Coach: Defending, the better of Tactical and Technical",
    Pos: "Coach: Possession, the better of Tactical and Technical", SetC: "Coach: Set Pieces", DoF: "Director of Football", Scout: "Scout", PA: "Performance Analyst", Physio: "Physio", SpSci: "Sports Scientist",
  };
  const WIN = "Change in team win rate, in points, if a whole team had his attributes; 0 = average";
  const D = {
    // people and clubs
    "Player": "Player", "Name": "Name", "Club": "Club", "Age": "Age in years", "Job": "Preferred job", "Personality": "FM personality type",
    "Player CA/PA": "Player, with current / potential ability (1–200)",
    "CA": "Current ability, 1–200 (hidden in FM; the true number from the save)",
    "PA": "Potential ability, 1–200 (hidden in FM; the true number from the save)",
    "Pot gap": "Potential minus current ability: room left to grow",
    "Proj": "Projected CA in 12 months (median, capped at PA); hover a cell for the 10th–90th percentile. Growth model fitted on this save, without momentum",
    "Best": "Position where the player scores highest",
    "Best slot": "XI slot where he scores highest",
    "Score": "Position score on FM's 1–20 scale",
    "Value": "Transfer value", "Wage": "Wage per week", "Contract": "Contract end",
    "2y cost": "Two-year cost: fee (none for free agents and pre-contracts) plus two years of the wage he'd ask (the larger of his wage and the estimate)",
    "Gain/M": "Gain per 1M of two-year cost (costs under 50K count as 50K); higher = more improvement for the money",
    "Foot": "Preferred foot: L or R (the stronger), L/R when both feet are Strong (15+). Hover a cell for both feet. Before the right foot is imported only a strong left foot shows",
    "Status": "Squad status in the save: star, important, regular, squad, backup, prospect, surplus (sorts best first)",
    "players:Gain": "Score at the position where he beats your weakest XI starter by most, minus that starter's score there (position scores, no slot roles); the page opens sorted on it",
    "players:Maybe": "Chance he'd consider a transfer to your club (a player on loan: judged by his parent club); free = free agent, – = unknown",
    "Ends": "Contract end date", "Left": "Time left on the contract",
    "Where": "Where he is now: at the club or out on loan", "Hint": "Suggested action",
    "Note": "Sell or keep, and why", "Verdict": "Our call on him, from his ability and minutes",
    "Why": "Why he is a loan candidate", "Loan club": "Club he is on loan at",
    "Best role": "The staff role where he scores highest", "Best score": "His score in that role, FM's 1–20 scale",
    "In job": "His score in the role his current job is (a Coach: the best of the coach roles)",
    "staff:Δ": "Best score minus the score in his current job: how much better another role would suit him",
    "staff:Role": "Staff role", "Holds it now": "The best of your staff whose FM job is this one",
    "Your best at it": "Your best scorer at the role, whatever his job", "Best signing": "The best staff member in the game who beats the holder, within your wage budget and reputation reach",
    "staff:Gain": "His score minus the holder's (a vacancy: minus the stand-in's)", "Gap": "Starter's score minus his",
    "Starter": "Current starter at that slot", "Slot": "Position slot in your tactic",
    "Cover": "Second XI: the best player outside the XI for the slot, found by running the XI assignment again so one player covers one slot",
    "Fee": "Transfer fee: his value (none for free agents and pre-contracts)",
    "Cost/wk": "A week: the larger of his current wage and the wage he'd ask a club of your reputation (~ = the estimate)",
    "signings:Gain": "Score minus your weakest starter in the slot group",
    "signings:Maybe": "Chance he'd consider joining you (a player on loan: judged by his parent club); free = free agent, – = unknown",
    "Maybe": "Chance he'd consider joining you; free = free agent, – = unknown",
    "signings:Ask": "What he'd ask a club of your reputation per week (estimate)",
    "plan:Opponent": "The opponent in the coming match", "plan:Verdict": "From the gap between starter and cover: up to 0.5 rotate freely, up to 1.5 with care, above or no cover don't",
    "plan:Gap": "Starter minus cover; red above 1.5: thin cover",
    "plan:CA +12m": "His projected CA in 12 months: the median, with the 10th and 90th percentile on hover (growth model fitted on this save's world files)",
    "plan:CA +24m": "His projected CA in 24 months: an extrapolation of two 12-month steps",
    "plan:Starter +24m": "The starter's projected CA in 24 months (older players decline)",
    "plan:By": "The season his median (likely) or 90th-percentile (develop) CA reaches the starter's projected CA",
    "plan:Next 12m": "The CA the growth model expects in 12 months (median; 10th and 90th percentile on hover)",
    "plan:Expected CA": "Median CA 12 months ahead; 10th percentile on hover",
    "signings:Proj +24m": "Projected CA in 24 months (median, then 90th percentile on hover); the list is ranked on PA, not on this",
    "Fits": "Slot group where he scores best",
    "Mins": "Minutes played this season", "Rating": "Average match rating this season",
    "Risers": "Players whose ability rose most", "Fallers": "Players whose ability fell most",
    "%win": WIN, "GKpts": "League points a season a keeper like this adds against a level-12 keeper",
    "Gain 2y": "Gain plus the score value of two years of growth: Gain + k x (median CA in 24 months - CA now); young players with room to grow rank above older ones at the same ability",
    "vs Age": "Best score against the benchmark for his age; 100% = on track",
    "Season": "Season", "Date": "Game date", "Position": "Score at each position, 1–20",
    "Attribute": "FM attribute", "Wt": "Attribute's weight in the position score",
    "Search ≥": "Minimum to enter in FM's search: the rounded average of the group",
    "Div": "Division code",
    "Hdr": "Headers won per 90", "diff": "Right minus left",
    // season stats (history overlay and compare)
    "Apps": "Appearances (rated)", "Min": "Minutes played", "Gls": "Goals", "Ast": "Assists",
    "Gls/90": "Goals per 90", "Ast/90": "Assists per 90", "xG/90": "Expected goals per 90", "xA/90": "Expected assists per 90",
    "xG": "Expected goals: the quality of the chances", "xA": "Expected assists: the quality of the chances created",
    // overlay attribute tables
    "detail:weight": "Weight of each attribute in the position's score",
    "detail:growth": "Change in each attribute since the first observation",
    "detail:value": "Attribute value on each game date",
    // tactics
    "tactics:Metric": "Team metric, per match",
    "tactics:League avg": "Average of the clubs in the league",
    "tactics:Split": "Slice of the matches: home, away, or against a third of the table",
    "tactics:M": "Matches with stats",
    "tactics:Pts/game": "Points per game", "tactics:xG for": "Expected goals for, per match", "tactics:xG against": "Expected goals against, per match",
    "tactics:Goals for": "Goals scored, per match", "tactics:Goals against": "Goals conceded, per match",
    "tactics:Date": "Match date", "tactics:Opponent": "Opponent", "tactics:Score": "Goals for – against",
    "tactics:Pts": "Points", "tactics:xPts@Opponent": "Expected points from this match's xG",
    "tactics:Mins": "Minutes played this season", "tactics:Goals": "Goals scored", "tactics:Assists": "Assists",
    "tactics:±": "Rating minus expected rating",
    "tactics:Poss": "Possession, share of the ball in that match", "tactics:G−xG": "Goals minus expected goals",
    "tactics:Rank": "Place among the league's clubs on this number; 1st = best (where neither way is better, 1st = highest)",
    "tactics:vs avg (sd)": "Standard deviations from the league average; positive = better where one way is better",
    "tactics:Style": "Style numbers: neither good nor bad, furthest from the league average first",
    "tactics:Round": "Cup round (FM's own word for it); a two-leg tie shows its legs and the aggregate", "tactics:H/A": "Home or away",
    "tactics:xG": "Expected goals for – against in that match, where the match stats were kept",
    "plan:Priority": "The competition's priority: 1 = the one to protect (save.toml competition_priority)",
    "plan:Rotate": "Where to rest starters: the lower-priority match of a bunch, next to the higher-priority one",
    "tactics:Venue": "Where the match was played, for the managed club", "tactics:xG@Venue": "Expected goals for – against in that match",
    "tactics:Attacking threat": "The club's players with the highest xG + xA per 90",
    "tactics:Defensive player": "The club's players with the most tackles + interceptions per 90",
    "tactics:Sum@Defensive player": "Tackles + interceptions per 90",
    "tactics:Tackles/90⁎": "Tackles per 90, per 50% of the opponents' possession", "tactics:Int/90⁎": "Interceptions per 90, per 50% of the opponents' possession",
    "tactics:Left": "League matches still to play in the save", "tactics:Proj pts": "Mean final points over the simulated rest of the season",
    "tactics:Range": "10th to 90th percentile of the simulated final points", "tactics:Title": "Chance of finishing 1st",
    "tactics:Top 6": "Chance of finishing the regular season in the top 6, the championship group of a split league",
    "tactics:Proj pts@Playoff": "Mean final league-phase points over the simulated rest of the league phase",
    "tactics:Top 8": "Chance of finishing the league phase in the top 8: straight to the round of 16", "tactics:Playoff": "Chance of finishing 9th to 24th: the knockout playoff",
    "tactics:Out": "Chance of finishing 25th or lower: out of the competition", "tactics:CA@Playoff": "Strength rating: mean current ability (CA) of the club's best 11 first-team players; ~ = estimated from the club's reputation",
    "tactics:CA@Top 8": "Strength rating: mean current ability (CA) of the club's best 11 first-team players; ~ = estimated from the club's reputation",
    "tactics:CA@xGD": "Strength rating: mean current ability (CA) of the club's best 11 first-team players; ~ = estimated from the club's reputation",
    "tactics:Leg": "Date of the qualifying leg still to play", "tactics:Your xG": "Expected goals for the managed club in that leg (CA-based model, see the method line)",
    "tactics:Their xG": "Expected goals for the opponent in that leg",
    "tactics:xGD": "xG difference per match (expected goals for minus against) in the matches with stats",
    "tactics:Chance": "Chance the next match ends this way, from the simulation", "tactics:If you": "Result of the next league-phase match",
    "tactics:Top attackers by CA": "The club's three highest-CA players who are natural (18+) at a forward position", "tactics:Age@Top attackers by CA": "Age", "tactics:CA@Top attackers by CA": "Current ability", "tactics:PA@Top attackers by CA": "Potential ability",
    "tactics:Top 3": "Chance of finishing in the top 3", "tactics:Europe": "Chance of a European place: a direct place or the one-match European playoff (the cup winner is not modelled)", "tactics:Bottom 2": "Chance of finishing in the bottom 2",
    "tactics:#": "Position in the league table", "tactics:P": "Matches played", "tactics:W": "Wins", "tactics:D": "Draws", "tactics:L": "Defeats",
    "tactics:GF": "Goals for", "tactics:GA": "Goals against", "tactics:GD": "Goal difference",
    // charts
    "charts:Position": "Position (each player counted in his best role; first-team players only)",
    ...Object.fromEntries(["Acceleration", "Pace", "Stamina", "Strength", "Jumping Reach", "Anticipation", "Concentration"].map(a =>
      ["charts:" + a, a + ": division median / the highlighted club's median; the gap is the club's minus the division's"])),
    "charts:players": "Players counted", "charts:mean": "Mean %win of those players", "charts:median": "Median %win of those players",
    // finance
    "finance:per week": "Weekly figure", "finance:per year (×52)": "Weekly figure × 52, as FM's screen shows it",
    "finance:Kind": "Type of sponsorship", "finance:per year": "Value per year", "finance:start": "Contract start", "finance:end": "Contract end",
    "finance:days left": "Days until the contract ends", "finance:Wage /wk": "Weekly wage (from the save file)",
    "finance:Role": "Best XI role: starter, first reserve (the cover for a slot from the second-XI assignment: the best players outside the XI, one per slot), or not in the XI",
    "finance:Contract ends": "Contract end date; \"under 6 mo\" = 183 days or fewer from the game date, so the wage goes anyway",
    "finance:Cut?": "Suggested to let go: the fewest players outside the XI and first reserves whose wages cover the overrun, highest wage first",
    "finance:income": "Income this season so far, excluding transfers", "finance:expenditure": "Expenditure this season so far, excluding transfers",
    "finance:wage bill (all)": "Total wage costs this season so far: players + staff, incl. bonuses (inferred, not checked line by line)",
    "finance:wages % (12 mo)": "Wage bill (players + staff, incl. bonuses) as a share of income excl. transfers, over the last 12 months",
    "finance:net": "Income minus expenditure this season so far, transfers included", "finance:balance": "Bank balance at the end of the latest month",
    "finance:wage budget /wk": "Weekly wage budget", "finance:payroll /wk": "Weekly wage bill of the current squad",
    "finance:sponsors /yr": "Sponsorship income per year",
  };
  const PATTERNS = [
    [/n=\d+$/, "Median of the division's first-team players; n = players counted"],
    [/^best \d+$/, "Mean %win of the club's best players, that many of them"],
    [/\d+y · [\d.]+$/, "Player, age and best score"],
    [/^\d+(st|nd|rd|th)$/, "Chance of finishing in this place in the simulated season, %"],
    [/^\d{4}-\d\d-\d\d$/, "Attribute values on this game date"],
    [/^ΔCA /, "Change in current ability since that import"],
    [/^Δ \d/, "Change in best-position score since that import"],
    [/^[\d.]+ years$/, "How long before the latest observation"],
  ];
  const page = () => (location.pathname.split("/").pop() || "").replace(/\.html?$/i, "");
  function lookup(th) {
    const text = th.textContent.replace(/[⁎↓↑▲▼]/g, "").replace(/\s+/g, " ").trim();
    if (!text) return null;
    const table = th.closest("table"), p = th.closest("#detailbody") ? "detail" : page();
    const heads = table ? [...table.querySelectorAll("th")].map(h => h.textContent.replace(/[⁎↓↑▲▼]/g, "").replace(/\s+/g, " ").trim()) : [];
    const staff = p === "staff" || p === "last_staff" || (p === "detail" && /staff/.test(page()));
    if (staff && STAFF[text]) return STAFF[text];
    for (const scope of [p + ":", ""]) {
      for (const h of heads) if (h !== text && D[scope + text + "@" + h]) return D[scope + text + "@" + h];
      if (D[scope + text]) return D[scope + text];
    }
    if (POS[text] && p !== "tactics") return th.classList.contains("wt") ? "Attribute weights for the " + POS[text] + " score" : "Score as a " + POS[text] + ", 1–20";
    for (const [re, tip] of PATTERNS) if (re.test(text)) return tip;
    if (/^\d+$/.test(text)) {
      if (th.classList.contains("rank")) return "%win of the club's " + text + (text === "1" ? "st" : text === "2" ? "nd" : text === "3" ? "rd" : "th") + " best player";
      if (heads.includes("Attribute")) return "Attribute level";
    }
    const pos = [...th.parentNode.children].indexOf(th);
    if (th.classList.contains("a") && heads.length) return "Player on the left";
    if (th.classList.contains("b") && heads.length) return "Player on the right";
    if (p === "tactics" && pos === 1 && heads.includes("League avg")) return "Your club, per match";
    if (p === "finance" && heads[0] === "" && pos > 0) return "Season total: the sum of the months fmsave has";
    return null;
  }
  // Fills the title of one <th> (or every <th> under an element) that has none; returns the filled count.
  function fill(el) {
    const ths = el.matches && el.matches("th") ? [el] : [...(el.querySelectorAll ? el.querySelectorAll("th") : [])];
    let n = 0;
    for (const th of ths) {
      if (th.hasAttribute("title")) continue;
      const tip = lookup(th);
      if (tip) { th.title = tip; n++; }
    }
    return n;
  }
  window.__fillHeaderTitles = fill;
  const onHover = e => { const th = e.target.closest && e.target.closest("th"); if (th) fill(th); };
  document.addEventListener("mouseover", onHover, true);
  document.addEventListener("touchstart", onHover, { capture: true, passive: true });
})();

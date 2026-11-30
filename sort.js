// Click a table header to sort that table by the column; click again to reverse. Shared by every page (score.py inlines it
// at __SORT__). Delegated on document, so tables re-rendered by the pages keep working. Skips tables marked data-nosort
// (they sort themselves) and tables whose data rows use colspan/rowspan (the column would be ambiguous).
(() => {
  const MISSING = /^(|[-–—−]+|n\/a|none|\?)$/i;
  const MUL = { k: 1e3, m: 1e6, b: 1e9, mio: 1e6 };
  const cellText = c => (c.dataset.sort ?? c.textContent).replace(/\s+/g, " ").trim();
  // A number from the start of the text (dates as days, ranges and "132/145" by the first number), or null
  function parseNum(s) {
    let m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (m) return Date.UTC(+m[1], +m[2] - 1, +m[3]) / 864e5;
    m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})/.exec(s);
    if (m) return Date.UTC(+m[3], +m[2] - 1, +m[1]) / 864e5;
    m = /^(?:~\s*)?([+\-−])?\s*[£€$]?\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*(k|m|b|mio)?(?![a-z0-9])/i.exec(s);
    if (!m) return null;
    const v = parseFloat(m[2].replace(/,/g, "")) * (m[3] ? MUL[m[3].toLowerCase()] : 1);
    return m[1] === "-" || m[1] === "−" ? -v : v;
  }
  // The cell of a row that starts at table column `col` (colspans counted), or null
  function cellAt(row, col) {
    let at = 0;
    for (const c of row.cells) {
      if (at === col) return c;
      at += c.colSpan || 1;
      if (at > col) return null;
    }
    return null;
  }
  const hasSpan = r => [...r.cells].some(c => (c.colSpan || 1) > 1 || (c.rowSpan || 1) > 1);
  // A row with no data cell, or a single wide cell: a group heading, not data
  const isSep = r => ![...r.cells].some(c => c.tagName === "TD") || (r.cells.length === 1 && hasSpan(r));

  document.addEventListener("click", e => {
    const th = e.target.closest && e.target.closest("th");
    if (!th || e.target.closest("a, button, input, select")) return;
    const table = th.closest("table"), hr = th.parentElement;
    if (!table || table.closest("[data-nosort]")) return;
    const head = hr.parentElement.tagName === "THEAD" ? hr.parentElement : null;
    if (head ? head.rows[head.rows.length - 1] !== hr   // multi-row thead: its last row names the columns
             : hr !== table.rows[0] || [...hr.cells].some(c => c.tagName !== "TH")) return;  // no thead: a first row of th only
    let col = 0;
    for (const c of hr.cells) { if (c === th) break; col += c.colSpan || 1; }
    const all = [...table.rows].filter(r => r !== hr && r.parentElement.tagName !== "THEAD");
    const data = all.filter(r => !isSep(r));
    if (data.length < 2 || data.some(hasSpan)) return;
    const vals = new Map();
    let nums = 0, filled = 0;
    for (const r of data) {
      const c = cellAt(r, col), s = c ? cellText(c) : "", v = { s, n: null, empty: MISSING.test(s) };
      if (!v.empty) { filled++; v.n = parseNum(s); if (v.n != null && !isNaN(v.n)) nums++; else v.n = null; }
      vals.set(r, v);
    }
    const numeric = filled > 0 && nums >= filled / 2;
    if (numeric) for (const v of vals.values()) if (v.n == null) v.empty = true;  // a word in a number column ("free") goes last
    const prev = table.querySelector("th[data-sorted]");
    const dir = prev === th ? (th.dataset.sorted === "asc" ? -1 : 1) : numeric ? -1 : 1;  // numbers: biggest first
    if (prev) delete prev.dataset.sorted;
    th.dataset.sorted = dir > 0 ? "asc" : "desc";
    const cmp = (a, b) => {
      const x = vals.get(a), y = vals.get(b);
      if (x.empty || y.empty) return x.empty === y.empty ? 0 : x.empty ? 1 : -1;  // missing last, either way
      return dir * (numeric ? x.n - y.n : x.s.localeCompare(y.s, undefined, { sensitivity: "base", numeric: true }));
    };
    // Each run of data rows between group headings is sorted within its own parent (tbody, or the table itself when a script
    // appended the rows without one); headings stay where they are
    let run = [];
    const flush = () => {
      if (run.length > 1) {
        const parent = run[0].parentElement, end = run[run.length - 1].nextSibling;
        for (const r of [...run].sort(cmp)) parent.insertBefore(r, end);
      }
      run = [];
    };
    for (const r of all) {
      if (isSep(r) || (run.length && run[0].parentElement !== r.parentElement)) flush();
      if (!isSep(r)) run.push(r);
    }
    flush();
  });
})();

// The sticky toolbar's height, for the table header that sticks under it and for scrollIntoView (--barh); 0 where the bar does not stick (narrow)
(() => {
  const bar = document.querySelector(".bar");
  if (!bar) return;
  const set = () => document.documentElement.style.setProperty("--barh", getComputedStyle(bar).position === "sticky" ? bar.offsetHeight + "px" : "0px");
  set();
  if (window.ResizeObserver) new ResizeObserver(set).observe(bar); else addEventListener("resize", set);
})();

// Two tiles side by side where they fit, one column where they don't. Every page's tile grids (.tiles, .grid) are two columns in CSS;
// this measures them that way and adds .one to a grid when any of its tiles would scroll sideways, so a table is never scrolled
// when a full-width column would show it whole. Tiles that span the grid (.tile.xi) stay full width either way and are skipped.
// It re-measures on resize, when a tile list is re-rendered (childList changes inside a grid, e.g. the a / e toggles) and when a
// <details> opens. Measure-then-decide runs synchronously, so nothing is painted between the two-column probe and the result.
(() => {
  const grids = () => [...document.querySelectorAll(".tiles, .grid")].filter(g => !g.closest("#pitch, #help, #detail"));
  function fit() {
    const gs = grids();
    for (const g of gs) g.classList.remove("one");
    for (const g of gs) {
      if (!g.getClientRects().length) continue;  // hidden (a closed <details>): decided when it opens
      const full = g.clientWidth;
      if (getComputedStyle(g).gridTemplateColumns.split(" ").length < 2) continue;  // already one column (narrow screen)
      const bad = [...g.children].some(c => c.clientWidth < full * 0.9 && c.scrollWidth > c.clientWidth + 1);
      if (bad) g.classList.add("one");
    }
  }
  let queued = false;
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; fit(); }); } };
  addEventListener("resize", later);
  addEventListener("load", later);
  document.addEventListener("toggle", later, true);
  new MutationObserver(ms => { if (ms.some(m => m.target.nodeType === 1 && m.target.closest(".tiles, .grid, #above, #below, #app"))) later(); })
    .observe(document.body, { childList: true, subtree: true });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(later);
  window.fitGrids = fit;
  fit();
})();
// On a phone the nav scrolls sideways (theme.css): bring the current page's link into view so you can see where you are
(function () {
  const n = document.querySelector(".pages"), a = n && n.querySelector("a.on");
  if (a && n.scrollWidth > n.clientWidth) n.scrollLeft += a.getBoundingClientRect().left - n.getBoundingClientRect().left - (n.clientWidth - a.offsetWidth) / 2;
})();

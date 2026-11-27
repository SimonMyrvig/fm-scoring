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

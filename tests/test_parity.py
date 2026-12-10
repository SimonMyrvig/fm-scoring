"""Python vs JavaScript parity: functions in template.html that mirror score.py must give the same numbers.

The JS functions are cut out of template.html by name, run under node on the same inputs as the Python ones, and compared.
Skipped when node is not installed. Run: python -m unittest discover -s tests -v
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import score  # noqa: E402

TEMPLATE = (ROOT / "template.html").read_text(encoding="utf-8")


def extract_const(src, name):
    """The source of `const NAME = ...;` (or `function NAME`) in src: scans to the first `;` outside any (), [], {}, string or template literal."""
    for head in (f"\nconst {name} =", f"\nfunction {name}("):
        i = src.find(head)
        if i >= 0:
            break
    else:
        raise KeyError(name)
    i += 1
    depth, j, n = 0, i, len(src)
    stack = []  # open template literals: depth at which each `${` was entered
    while j < n:
        c = src[j]
        if c in "\"'":
            k = j + 1
            while src[k] != c:
                k += 2 if src[k] == "\\" else 1
            j = k
        elif c == "`":
            k = j + 1
            while src[k] != "`":
                if src[k] == "\\":
                    k += 2
                elif src[k] == "$" and src[k + 1] == "{":
                    # nested expression: find its matching brace recursively
                    d, m = 1, k + 2
                    while d:
                        if src[m] == "{":
                            d += 1
                        elif src[m] == "}":
                            d -= 1
                        elif src[m] in "\"'`":
                            q, m = src[m], m + 1
                            while src[m] != q:
                                m += 2 if src[m] == "\\" else 1
                        m += 1
                    k = m
                else:
                    k += 1
            j = k
        elif c == "/" and src[j + 1] == "/":
            j = src.index("\n", j)
            continue
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0 and src.startswith("function", i):
                return src[i:j + 1]
        elif c == ";" and depth == 0:
            return src[i:j + 1]
        j += 1
    raise ValueError(f"no end for {name}")


def run_node(js):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "parity.js"
        p.write_text(js, encoding="utf-8", newline="\n")
        r = subprocess.run(["node", str(p)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if r.returncode:
        raise RuntimeError(r.stderr)
    return json.loads(r.stdout)


JS_NAMES = ["lerp", "curveValue", "PTS_LEVELS", "ptsValue", "FOOT", "footWord", "FAMILIARITY", "famFactor", "pyRound", "GROW_MEMO", "growCell", "projCA", "projCA24", "footAdj"]


def js_prelude(world):
    parts = ["const WORLD = " + json.dumps(world) + ";"]
    parts += [extract_const(TEMPLATE, n) for n in JS_NAMES]
    return "\n".join(parts) + "\n"


# a model with fitted cells (some half-values, so medians land on .5) and the shifts; the rest comes from the fallback table
MODEL = {"cells": {"17:2": [-1, 2.5, 8, 3, 300], "17:3": [0, 4.25, 9.5, 4, 300], "19:1": [-2, 0.5, 3.5, 1, 300], "21:0": [-3, -0.5, 2, 0, 300],
                   "24:2": [-1.5, 1.5, 6, 1.5, 300], "16:4": [1, 7.5, 15, 8, 300]},
         "prof": [-1.5, -0.5, 0.5, 1.5, 2.5], "amb": [-1, -0.5, 0.5, 1.0], "momK": 0.5, "mom": {}}


def growth_inputs():
    rows = []
    ages = [14, 15, 16, 17, 19, 20, 21, 24, 27, 28, 29, 31, 33, 35, 38]
    for age in ages:
        for ca, pa in [(60, 62), (100, 104), (100, 112), (100, 120), (100, 135), (100, 150), (130, 130), (140, 138), (50, 140)]:
            rows.append({"age": age, "ca": ca, "pa": pa, "prof": None, "amb": None})
    for age in (16, 17, 19, 20, 21):
        for prof in (1, 7, 11, 14, 17, 20):
            for amb in (1, 8, 13, 17, 20):
                rows.append({"age": age, "ca": 100, "pa": 125, "prof": prof, "amb": amb})
        rows.append({"age": age, "ca": 100, "pa": 125, "prof": 10, "amb": None})
        rows.append({"age": age, "ca": 100, "pa": 125, "prof": None, "amb": 10})
    return rows


@unittest.skipIf(shutil.which("node") is None, "node is not installed")
class ParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prelude = js_prelude({"growth": score.growth_page(MODEL)})

    def js(self, body):
        return run_node(self.prelude + body)

    def test_extractor_finds_everything(self):
        for n in JS_NAMES:
            self.assertTrue(extract_const(TEMPLATE, n).startswith(("const", "function")), n)

    def test_proj_ca_12(self):
        rows = growth_inputs()
        got = self.js("const rows = %s; console.log(JSON.stringify(rows.map(r => projCA({...r}))));" % json.dumps(rows))
        self.assertGreater(len(rows), 200)
        for r, g in zip(rows, got):
            want = score.project_ca({**r, "mom": None}, MODEL, 12)
            self.assertEqual(g, list(want), r)

    def test_proj_ca_24(self):
        rows = growth_inputs()
        got = self.js("const rows = %s; console.log(JSON.stringify(rows.map(r => projCA24({...r}))));" % json.dumps(rows))
        for r, g in zip(rows, got):
            want = score.project_ca({**r, "mom": None}, MODEL, 24)
            self.assertEqual(g, list(want), r)

    def test_py_round(self):
        xs = [-1.5, -0.5, 0.5, 1.5, 2.5, 3.5, 99.5, 100.5, 0.49, 0.51, 7.0, 2.4999, 130.5, 131.5]
        got = self.js("console.log(JSON.stringify(%s.map(pyRound)));" % json.dumps(xs))
        self.assertEqual(got, [round(x) for x in xs])

    def test_curve_and_pts(self):
        xs = [1, 2, 5.5, 6, 8, 11.99, 12, 14, 18, 20]
        pts3, pts4 = [10, 4, -8], [5, 3, -2, -6]
        got = self.js("const xs = %s; console.log(JSON.stringify([xs.map(x => curveValue(%s, x)), xs.filter(x => x <= 20).map(x => ptsValue(%s, x))]));"
                      % (json.dumps(xs), json.dumps(pts3), json.dumps(pts4)))
        for x, g in zip(xs, got[0]):
            self.assertAlmostEqual(g, score.curve_value(pts3, x), places=9, msg=x)
        for x, g in zip(xs, got[1]):
            self.assertAlmostEqual(g, score.pts_value(pts4, x), places=9, msg=x)

    def test_fam_factor(self):
        got = self.js("console.log(JSON.stringify([null, 5, 4, 3, 2, 1, 0].map(famFactor)));")
        self.assertEqual(got, [score.fam_factor(b) for b in (None, 5, 4, 3, 2, 1, 0)])

    def test_foot_word(self):
        vs = list(range(1, 21))
        got = self.js("console.log(JSON.stringify(%s.map(footWord)));" % json.dumps(vs))
        self.assertEqual(got, [score.foot_word(v) for v in vs])

    def test_foot_adj(self):
        wr = {"fine": score.FOOT_DEF_FINE, "okAt": score.FOOT_DEF_OK_AT, "ok": score.FOOT_DEF_OK, "weak": score.FOOT_DEF_WEAK,
              "wide": score.FOOT_WIDE, "wideAt": score.FOOT_WIDE_AT}
        js = js_prelude({"footRule": wr})
        cases = []
        for kind in ("def", "wide"):
            for hand in ("L", "R"):
                for left in (None, 1, 5, 10, 11, 12, 14, 15, 20):
                    for right in (None, 3, 10, 11, 15):
                        cases.append((kind, hand, left, right))
        cases.append((None, None, 5, 5))
        arr = [{"need": [k, h] if k else None, "l": l, "r": r} for k, h, l, r in cases]
        got = run_node(js + "console.log(JSON.stringify(%s.map(c => footAdj(c.l, c.r, c.need, 'SLOT'))));" % json.dumps(arr))
        for (k, h, l, r), g in zip(cases, got):
            row = {"foot": "" if l is None else str(l), "right_foot": "" if r is None else str(r)}
            slot = {"fneed": (k, h) if k else None, "slot": "SLOT"}
            d, note = score.foot_adj(row, slot)
            self.assertAlmostEqual(g[0], d, places=9, msg=(k, h, l, r))
            self.assertEqual(g[1], note, (k, h, l, r))


if __name__ == "__main__":
    unittest.main()

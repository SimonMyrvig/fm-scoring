"""Characterization tests: pin down score.py's current numbers on small hand-made inputs.

Run from the repo root:  python -m unittest discover -s tests -v
A failure here means a function's output changed; if the change was intended, update the expected value.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import score  # noqa: E402


class MoneyTests(unittest.TestCase):
    def test_parse(self):
        cases = [("€1.5K p/w", 1500), ("£16K - £150K", 16000), ("£0", 0), ("€2.1M", 2100000), ("£3B", 3e9), ("  £250 ", 250),
                 ("£1,500 p/w", 1500), ("€12,500,000", 12500000), ("1,5K", 1500), ("€2,1M", 2100000), ("£1,50", 1.5), ("£1.K", 1000)]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertAlmostEqual(score.money(text), want, places=6)

    def test_none(self):
        for text in ("N/A", "Not for Sale", ""):
            with self.subTest(text=text):
                self.assertIsNone(score.money(text))


class CurveTests(unittest.TestCase):
    pts = [10, 4, -8]  # value at 1, 6, 18 (0 at 12)

    def test_points(self):
        for x, want in [(1, 10.0), (3, 7.6), (6, 4.0), (9, 2.0), (12, 0.0), (15, -4.0), (18, -8.0)]:
            with self.subTest(x=x):
                self.assertAlmostEqual(score.curve_value(self.pts, x), want, places=6)

    def test_pts_value(self):
        pts = [5, 3, -2, -6]  # at 1, 8, (12 = 0), 16, 20
        want = {1: 5.0, 4: 4.142857, 8: 3.0, 10: 1.5, 12: 0.0, 14: -1.0, 16: -2.0, 18: -4.0, 20: -6.0}
        for x, v in want.items():
            with self.subTest(x=x):
                self.assertAlmostEqual(score.pts_value(pts, x), v, places=5)


class WeightedTests(unittest.TestCase):
    def test_groups(self):
        attrs = {"a": 10, "b": 12, "c": 4}
        groups = {"g1": {"a": 1, "b": 3}, "g2": {"a": 2, "c": 2}, "g3": {"a": 1, "z": 5}}
        got = score.weighted(attrs, groups)
        self.assertEqual(set(got), {"g1", "g2"})  # g3 needs the unknown attribute z: dropped
        self.assertAlmostEqual(got["g1"], 11.5, places=6)
        self.assertAlmostEqual(got["g2"], 7.0, places=6)

    def test_all_missing(self):
        self.assertEqual(score.weighted({"a": 1}, {"g": {"b": 1}}), {})


class RoleWeightsTests(unittest.TestCase):
    w = {"gk": {"Handling": 2}, "outfield": {"CB": {"Tackling": 2, "Heading": 2}, "DM": {"Passing": 3, "Tackling": 1}},
         "roles": {"RoleA": ["Tackling"], "RoleB": ["Passing", "Vision"]}}

    def check(self, got, want):
        self.assertEqual(set(got), set(want))
        for k, v in want.items():
            self.assertAlmostEqual(got[k], v, places=6, msg=k)

    def test_constants(self):
        self.assertEqual(score.XI_ROLE_TOTAL, 9)
        self.assertAlmostEqual(score.XI_IN_POSSESSION, 2 / 3)

    def test_one_role_takes_all(self):
        self.check(score.role_weights(self.w, "CB", ["RoleA"]), {"Tackling": 11.0, "Heading": 2})

    def test_two_roles_split(self):
        self.check(score.role_weights(self.w, "CB", ["RoleA", "RoleB"]), {"Tackling": 8.0, "Heading": 2, "Passing": 1.5, "Vision": 1.5})

    def test_hybrid(self):
        self.check(score.role_weights(self.w, "CB", ["RoleA"], "DM"), {"Tackling": 10.666667, "Heading": 1.333333, "Passing": 1.0})

    def test_same_pos2_is_plain(self):
        self.assertEqual(score.role_weights(self.w, "CB", ["RoleA"], "CB"), score.role_weights(self.w, "CB", ["RoleA"]))

    def test_gk(self):
        self.check(score.role_weights(self.w, "GK", ["RoleA"]), {"Handling": 2, "Tackling": 9.0})

    def test_does_not_mutate(self):
        score.role_weights(self.w, "CB", ["RoleA"])
        self.assertEqual(self.w["outfield"]["CB"], {"Tackling": 2, "Heading": 2})

    def test_real_weights_total(self):
        w = score.load_weights("fm27v2")
        base = sum(w["outfield"]["CB"].values())
        role = next(iter(w["roles"]))
        got = sum(score.role_weights(w, "CB", [role]).values())
        self.assertAlmostEqual(got, base + score.XI_ROLE_TOTAL, places=6)
        self.assertEqual(base, 31)


class BandTests(unittest.TestCase):
    def test_rating_band(self):
        want = {1: 0, 2: 1, 4: 1, 5: 2, 9: 2, 10: 3, 12: 3, 13: 4, 17: 4, 18: 5, 20: 5}
        for x, b in want.items():
            with self.subTest(x=x):
                self.assertEqual(score.rating_band(x), b)

    def test_fam_factor(self):
        want = {None: 1.0, 5: 1.0, 4: 1.0, 3: 0.97, 2: 0.93, 1: None, 0: None}
        for b, f in want.items():
            with self.subTest(band=b):
                self.assertEqual(score.fam_factor(b), f)


class FootTests(unittest.TestCase):
    def test_def_slot(self):
        slot = {"fneed": ("def", "L"), "slot": "CB (L)"}
        self.assertEqual(score.foot_adj({"foot": "5", "right_foot": "20"}, slot), (-0.3, "-0.3: weak left foot at CB (L)"))
        self.assertEqual(score.foot_adj({"foot": "12", "right_foot": "1"}, slot), (-0.1, "-0.1: fairly strong left foot at CB (L)"))
        self.assertEqual(score.foot_adj({"foot": "15"}, slot), (0.0, None))
        self.assertEqual(score.foot_adj({"foot": "", "right_foot": ""}, slot), (0.0, None))

    def test_wide_slot(self):
        slot = {"fneed": ("wide", "R"), "slot": "W (R)"}
        self.assertEqual(score.foot_adj({"foot": "10", "right_foot": "3"}, slot), (-0.1, "-0.1: very weak right foot at W (R)"))
        self.assertEqual(score.foot_adj({"foot": "10", "right_foot": "11"}, slot), (0.0, None))

    def test_no_need(self):
        self.assertEqual(score.foot_adj({"foot": "5", "right_foot": "20"}, {"slot": "x"}), (0.0, None))

    def test_slot_foot(self):
        cases = [
            ({"score": "CB", "fm": ["dc"], "slot": "CB"}, None),
            ({"score": "FB", "fm": ["dl"], "slot": "FB (L)", "roles": []}, ("def", "L")),
            ({"score": "W", "fm": ["amr"], "slot": "W (R)", "roles": ["Inside Forward"]}, ("wide", "L")),
            ({"score": "W", "fm": ["aml"], "slot": "W (L)", "roles": ["Winger"]}, ("wide", "L")),
            ({"score": "W", "fm": ["aml"], "slot": "W (L)", "roles": ["Playmaker"]}, None),
            ({"score": "GK", "fm": ["gk"], "slot": "GK"}, None),
            ({"score": "CB", "fm": [], "slot": "CB (R)"}, ("def", "R")),
        ]
        for slot, want in cases:
            with self.subTest(slot=slot["slot"], roles=slot.get("roles")):
                self.assertEqual(score.slot_foot(slot), want)


MODEL = {"cells": {"17:2": [-1, 3, 8, 3, 300], "20:1": [-2, 1, 4, 1, 300]}, "prof": [-1, 0, 1, 2, 3], "amb": [-1, 0, 1, 2], "momK": 0.5, "mom": {}}


class GrowthTests(unittest.TestCase):
    def row(self, age, ca, pa, prof=None, amb=None, mom=None):
        return {"age": age, "ca": ca, "pa": pa, "prof": prof, "amb": amb, "mom": mom}

    def test_project_ca(self):
        # (row, 12 months, 24 months)
        cases = [
            (self.row(17, 100, 120), (99, 103, 108), (101, 105, 113)),
            (self.row(17, 100, 120, 15, 17), (103, 107, 112), (104, 108, 114)),
            (self.row(17, 100, 120, 15, 17, 10), (106, 110, 116), (107, 112, 118)),  # momentum, first step only
            (self.row(20, 110, 118, 3, 3), (108, 111, 114), (107, 111, 115)),  # gap < 15: no prof / amb shift
            (self.row(26, 130, 150), (129, 131, 136), (129, 132, 139)),  # fallback table
            (self.row(17, 118, 120), (117, 118, 120), (116, 118, 120)),  # capped at PA
            (self.row(30, 140, 140), (133, 139, 140), (126, 134, 139)),
        ]
        for row, y1, y2 in cases:
            with self.subTest(row=row):
                self.assertEqual(score.project_ca(row, MODEL, 12), y1)
                self.assertEqual(score.project_ca(row, MODEL, 24), y2)

    def test_none(self):
        self.assertIsNone(score.project_ca(None, MODEL, 12))

    def test_gap_bucket(self):
        for gap, b in [(-3, 0), (4, 0), (5, 1), (14, 1), (15, 2), (24, 2), (25, 3), (39, 3), (40, 4), (99, 4)]:
            with self.subTest(gap=gap):
                self.assertEqual(score._gap_bucket(gap), b)

    def test_cell_fitted_and_fallback(self):
        self.assertEqual(score._growth_cell(MODEL, 17, 20), [-1, 3, 8, 3, 300])
        self.assertEqual(score._growth_cell(MODEL, 26, 20), (-1, 1, 6, None, 0))  # the fallback table, age 21-27, bucket 2
        self.assertEqual(score._growth_cell(MODEL, 50, 0), (-15, -10, -4, None, 0))  # age clamped to 35


class PoissonTests(unittest.TestCase):
    def test_xpts(self):
        for (xh, xa), (h, a) in [((1.5, 1.0), (1.723684, 1.016468)), ((0.5, 2.5), (0.299088, 2.566517)), ((1.0, 1.0), (1.345746, 1.345746))]:
            with self.subTest(xh=xh, xa=xa):
                got = score.poisson_xpts(xh, xa)
                self.assertAlmostEqual(got[0], h, places=5)
                self.assertAlmostEqual(got[1], a, places=5)

    def test_tie_through(self):
        self.assertAlmostEqual(score.tie_through(1.2, 1.0), 0.550246, places=5)
        self.assertAlmostEqual(score.tie_through(2.0, 1.0, 1, 0), 0.877031, places=5)
        self.assertAlmostEqual(score.tie_through(1, 1), 0.5, places=6)


class TacticTests(unittest.TestCase):
    w = {"roles": {"RoleA": ["Tackling"], "RoleB": ["Passing"]}}
    tac = {"name": "T", "slots": [
        {"slot": 1, "in_positions": ["goalkeeper"], "out_positions": ["goalkeeper"], "in_role": "RoleA", "out_role": None},
        {"slot": 2, "in_positions": ["defender_left"], "out_positions": ["defender_left"], "in_role": "RoleA", "out_role": "RoleB"},
        {"slot": 3, "in_positions": ["attacking_midfielder_right"], "out_positions": ["midfielder_right"], "in_role": "RoleB", "out_role": "Nope"},
        {"slot": 4, "in_positions": ["unknown"], "out_positions": ["striker_centre"], "in_role": None, "out_role": None},
        {"slot": 5, "in_positions": ["unknown"], "out_positions": ["unknown"]}]}

    def test_slots_and_warnings(self):
        msgs, hit = [], []
        got = score.tactic_xi(self.tac, self.w, warn=msgs.append, dropped_out=hit)
        self.assertEqual(got, [
            {"slot": "GK", "score": "GK", "fm": ["gk"], "roles": ["RoleA"]},
            {"slot": "FB (L)", "score": "FB", "fm": ["dl", "wbl"], "roles": ["RoleA", "RoleB"]},
            {"slot": "W (R)", "score": "W", "fm": ["amr", "mr"], "roles": ["RoleB"]},
            {"slot": "ST", "score": "ST", "fm": ["stc"], "roles": []}])
        self.assertEqual(msgs, ["tactic T: slot 5 has no known position: left out", "tactic T: roles not in the weights file's [roles], left out: W (R): Nope (scored with RoleB)"])
        self.assertEqual(hit, [{"slot": "W (R)", "dropped": ["Nope"], "kept": ["RoleB"]}])

    def test_overrides(self):
        got = score.tactic_xi(self.tac, self.w, {"3": ["RoleA", "RoleB"], "2": "RoleB"}, warn=lambda m: None)
        self.assertEqual([s["roles"] for s in got], [["RoleA"], ["RoleB"], ["RoleA", "RoleB"], []])

    def test_hybrid(self):
        tac = {"name": "H", "slots": [{"slot": 1, "in_positions": ["defensive_midfielder"], "out_positions": ["defender_centre"], "in_role": "RoleA", "out_role": "RoleB"}]}
        self.assertEqual(score.tactic_xi(tac, self.w), [{"slot": "CB/DM", "score": "DM", "fm": ["dm"], "score2": "CB", "fm2": ["dc", "sw"], "roles": ["RoleA", "RoleB"]}])


class SeasonProjectionTests(unittest.TestCase):
    def run_it(self):
        return score.season_projection(
            ["a", "b", "c"], {"a": "A", "b": "B", "c": "C"},
            {"a": (2, 4, 2, 3), "b": (2, 3, 0, 2), "c": (2, 0, -2, 1)},
            {"a": (2, 3.0, 2.0), "b": (2, 2.0, 2.0), "c": (2, 1.0, 3.0)},
            1.5, 1.1, [("a", "b"), ("b", "c"), ("c", "a")], "2031-05-01", "a", sims=500)

    def test_pinned(self):
        r = self.run_it()
        self.assertEqual((r["sims"], r["k"], r["left"], r["leagueLeft"]), (500, 6, 3, 3))
        got = {c["uid"]: (c["mean"], c["lo"], c["hi"], c["pos"]) for c in r["clubs"]}
        self.assertEqual(got, {"a": (7.08, 4, 10, [346, 133, 21]), "b": (5.72, 3, 9, [138, 284, 78]), "c": (2.39, 0, 4, [16, 83, 401])})

    def test_deterministic(self):
        self.assertEqual(self.run_it(), self.run_it())

    def test_place_counts_sum_to_sims(self):
        for c in self.run_it()["clubs"]:
            self.assertEqual(sum(c["pos"]), 500)


if __name__ == "__main__":
    unittest.main()

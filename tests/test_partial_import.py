"""Partial import: which fmsave_read units may fail on a layout error, the division carry-over, and the header note (no real import)."""
import gzip
import csv
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.modules.setdefault("fmsave", types.ModuleType("fmsave"))  # fmsave_read imports it at the top; only its pure helpers are tested here
import fmsave_read  # noqa: E402
import score  # noqa: E402

LAYOUT = "save.fm: section 'game_db': no stadium table found, so the save layout differs from what fmsave expects."


class ToleranceTests(unittest.TestCase):
    def test_optional_unit_with_layout_error_is_tolerated(self):
        for unit in ("leagues", "finance", "tmstats", "lineups", "history", "tactics"):
            self.assertTrue(fmsave_read.tolerated(unit, RuntimeError(LAYOUT)), unit)

    def test_mandatory_units_never(self):
        for unit in ("players", "managed", "stats", "staff", "cands"):
            self.assertFalse(fmsave_read.tolerated(unit, RuntimeError(LAYOUT)), unit)

    def test_other_errors_on_optional_units_still_fail(self):
        self.assertFalse(fmsave_read.tolerated("leagues", ValueError("bad value 12")))
        self.assertFalse(fmsave_read.tolerated("leagues", RuntimeError("section 'x': checksum mismatch")))

    def test_every_optional_unit_exists(self):
        self.assertTrue(set(fmsave_read.OPTIONAL_UNITS) <= set(fmsave_read.UNITS))

    def test_words_match_score(self):
        self.assertEqual(tuple(fmsave_read.LAYOUT_WORDS), tuple(score.LAYOUT_ERROR_WORDS))

    def test_one_line(self):
        e = RuntimeError(LAYOUT + " Please report it at https://github.com/rhiever/fmsave/issues")
        line = fmsave_read.one_line(e)
        self.assertNotIn("\n", line)
        self.assertNotIn("issues", line)
        self.assertLessEqual(len(line), 200)

    def test_run_group_skips_a_failed_optional_unit_and_removes_its_files(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / "match").mkdir()

            def leagues(s, o, c):
                (o / "league_tables.json").write_text("[]")
                raise RuntimeError(LAYOUT)
            ran = []
            saved = dict(fmsave_read.UNITS), fmsave_read.open_save
            try:
                fmsave_read.UNITS.update({"leagues": leagues, "tmstats": lambda s, o, c: ran.append("tmstats")})
                class Ctx:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                fmsave_read.open_save = lambda save: Ctx()
                done, failed = fmsave_read.run_group("x", out, ["leagues", "tmstats"], {})
            finally:
                fmsave_read.UNITS.clear()
                fmsave_read.UNITS.update(saved[0])
                fmsave_read.open_save = saved[1]
            self.assertEqual(list(failed), ["leagues"])
            self.assertEqual(ran, ["tmstats"])  # the next unit still ran
            self.assertFalse((out / "league_tables.json").exists())
            self.assertEqual([u for u, _ in done], ["leagues", "tmstats"])


class CarryTests(unittest.TestCase):
    clubs = {"1": {"short_name": "Alpha"}, "2": {"short_name": "Beta"}, "3": {"short_name": "Gamma"}}
    nat = {"1": "DEN", "2": "ESP", "3": "ENG"}

    def test_carry_by_name_and_managed_name(self):
        prior = {"Alpha FC": {"DEN": "DEN1"}, "Beta": {"ESP": "ESP2"}}
        divs, n = score.carry_divisions({"1": "DEN", "2": "ESP", "3": "ENG"}, self.clubs, "1", "Alpha FC", prior, self.nat)
        self.assertEqual(divs, {"1": "DEN1", "2": "ESP2", "3": "ENG"})  # Gamma is not in the old file: keeps its own
        self.assertEqual(n, 2)

    def test_name_shared_by_two_nations_each_gets_its_own(self):
        clubs = {"1": {"short_name": "Union"}, "2": {"short_name": "Union"}}
        prior = {"Union": {"BEL": "BEL1", "GER": "GER2"}}
        divs, n = score.carry_divisions({"1": "BEL", "2": "GER"}, clubs, "9", "X", prior, {"1": "BEL", "2": "GER"})
        self.assertEqual((divs, n), ({"1": "BEL1", "2": "GER2"}, 2))

    def test_prior_nation_differs_from_clubs_nation_not_carried(self):
        clubs = {"1": {"short_name": "Union"}, "2": {"short_name": "Union"}}
        prior = {"Union": {"BEL": "BEL1"}}  # the old file only knew the Belgian one
        divs, n = score.carry_divisions({"1": "BEL", "2": "FRA"}, clubs, "9", "X", prior, {"1": "BEL", "2": "FRA"})
        self.assertEqual((divs, n), ({"1": "BEL1", "2": "FRA"}, 1))
        divs, n = score.carry_divisions({"1": "ENG"}, clubs, "9", "X", prior, {})  # nation unknown: nothing carried
        self.assertEqual((divs, n), ({"1": "ENG"}, 0))

    def test_prior_world_divs_newest_file_most_common(self):
        with tempfile.TemporaryDirectory() as d:
            save = Path(d)
            (save / "world").mkdir()
            def write(name, rows):
                with gzip.open(save / "world" / name, "wt", newline="", encoding="utf-8") as g:
                    w = csv.writer(g)
                    w.writerow(["uid", "club", "div"])
                    w.writerows(rows)
            write("2034-08-01.csv.gz", [["1", "Alpha", "OLD"]])
            write("2034-08-04.csv.gz", [["1", "Alpha", "DEN1"], ["2", "Alpha", "DEN1"], ["3", "Alpha", "DEN2"], ["4", "Beta", ""], ["5", "", "X"]])
            write("2034-08-05_staff.csv.gz", [["1", "Zed", "STAFF"]])
            self.assertEqual(score.prior_world_divs(save), {"Alpha": {"DEN": "DEN1"}})
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "world").mkdir()
            self.assertEqual(score.prior_world_divs(Path(d)), {})

    def test_prior_world_divs_keeps_nations_apart(self):
        with tempfile.TemporaryDirectory() as d:
            save = Path(d)
            (save / "world").mkdir()
            with gzip.open(save / "world" / "2034-08-06.csv.gz", "wt", newline="", encoding="utf-8") as g:
                w = csv.writer(g)
                w.writerow(["uid", "club", "div"])
                w.writerows([["1", "Union", "BEL1"], ["2", "Union", "GER2"], ["3", "Union", "GER2"], ["4", "Union", "GER3"]])
            self.assertEqual(score.prior_world_divs(save), {"Union": {"BEL": "BEL1", "GER": "GER2"}})

    def test_club_nation_codes(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            (tmp / "nations.csv").write_text("nation_id,database_id\n1,5\n2,99999999\n", encoding="utf-8")
            codes = score.load_toml(score.DIVISIONS)["nations"]
            if "5" in codes:
                self.assertEqual(score.club_nation_codes(tmp, {"7": {"nation_id": "1"}, "8": {"nation_id": "2"}})["7"], codes["5"])
            self.assertEqual(score.club_nation_codes(tmp, {"8": {"nation_id": "2"}}), {"8": ""})

    def test_club_divisions_without_league_tables(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            (tmp / "nations.csv").write_text("nation_id,database_id\n1,5\n", encoding="utf-8")
            (tmp / "competitions.csv").write_text("id,database_id\n", encoding="utf-8")
            clubs = {"7": {"nation_id": "1", "short_name": "A", "reputation": "100", "uid": "7"}}
            divs, nations, unnamed = score.club_divisions(tmp, clubs)
            self.assertEqual(set(divs), {"7"})
            self.assertEqual(unnamed, [])


class NoteTests(unittest.TestCase):
    def test_partial_text(self):
        self.assertEqual(score.partial_text(["leagues", "tmstats"], "2034-08-04"), "fixtures, league tables and match data from 4 Aug 2034")
        self.assertEqual(score.partial_text(["leagues"]), "fixtures, league tables and match data not read")
        self.assertEqual(score.partial_text(["finance"], None, "2034-08-04"), "finance from 4 Aug 2034")

    def _warning(self, info):
        with tempfile.TemporaryDirectory() as d:
            save = Path(d)
            (save / "world").mkdir()
            (save / "world" / "2034-11-11_import.json").write_text(json.dumps(info), encoding="utf-8")
            return score.build_warning(save)

    def test_unverified_only_is_unchanged(self):
        w = self._warning({"build": "27.2.0", "known_build": False})
        self.assertIn("FM build 27.2.0 not verified by fmsave: check a few values against FM</span>", w)

    def test_partial_note(self):
        w = self._warning({"build": "27.2.0", "known_build": False, "partial": ["leagues", "tmstats"], "match_from": "2034-08-04"})
        self.assertIn("FM build 27.2.0 not verified by fmsave · partial import: fixtures, league tables and match data from 4 Aug 2034</span>", w)

    def test_non_string_match_from_is_ignored(self):
        w = self._warning({"build": "27.2.0", "known_build": False, "partial": ["leagues"], "match_from": 5})
        self.assertIn("partial import</span>", w)

    def test_known_build_complete_has_no_note(self):
        self.assertEqual(self._warning({"build": "27.1.0", "known_build": True}), "")


if __name__ == "__main__":
    unittest.main()

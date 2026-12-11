"""Which date is "today" for match-folder data: the match folder's own date when a partial import left it older than the world file."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import score  # noqa: E402


class MatchTodayTests(unittest.TestCase):
    def test_same_day_is_unchanged(self):
        self.assertEqual(score.match_today("2034-08-04", "2034-08-04"), "2034-08-04")
        self.assertIsNone(score.match_stale("2034-08-04", "2034-08-04"))

    def test_older_match_data_wins(self):
        self.assertEqual(score.match_today("2034-08-04", "2034-11-29"), "2034-08-04")
        st = score.match_stale("2034-08-04", "2034-11-29")
        self.assertEqual(st["asOf"], "2034-08-04")
        self.assertEqual(st["text"], "as of 4 Aug 2034 (fixtures not read since)")

    def test_never_later_than_world_file(self):
        self.assertEqual(score.match_today("2034-12-01", "2034-11-29"), "2034-11-29")
        self.assertIsNone(score.match_stale("2034-12-01", "2034-11-29"))

    def test_brief_line_marker(self):
        t = {"comps": {"league": {"opp": "X", "home": True, "date": "2034-12-02"}}, "seasons": []}
        plain = score.competition_lines(t)
        self.assertNotIn("as of", plain[0][1])
        t["stale"] = score.match_stale("2034-08-04", "2034-11-29")
        self.assertTrue(score.competition_lines(t)[0][1].endswith("[as of 4 Aug 2034 (fixtures not read since)]"))


if __name__ == "__main__":
    unittest.main()

"""Partial import on the default uvx command: when to ask for a newer fmsave and rerun (partial_decision in score.py; no uvx, no real import)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import score  # noqa: E402

FAILED = {"leagues": "layout"}
DEFAULT = score.FMSAVE_PYTHON


class PartialDecisionTests(unittest.TestCase):
    def test_partial_newer_reruns(self):
        self.assertEqual(score.partial_decision(DEFAULT, FAILED, "0.18.1", "0.19.0"), "rerun")
        self.assertEqual(score.partial_decision(DEFAULT, FAILED, "0.18.1", "0.18.10"), "rerun")

    def test_partial_same_or_older_keeps(self):
        self.assertEqual(score.partial_decision(DEFAULT, FAILED, "0.18.1", "0.18.1"), "keep")
        self.assertEqual(score.partial_decision(DEFAULT, FAILED, "0.18.1", "0.18.0"), "keep")

    def test_partial_check_failed_keeps(self):
        self.assertEqual(score.partial_decision(DEFAULT, FAILED, "0.18.1", None), "keep")
        self.assertEqual(score.partial_decision(DEFAULT, FAILED, "", "0.19.0"), "keep")  # old reader: version unknown

    def test_not_partial_no_check(self):
        self.assertFalse(score.needs_version_check(DEFAULT, {}))
        self.assertEqual(score.partial_decision(DEFAULT, {}, "0.18.1", "0.19.0"), "keep")

    def test_custom_command_no_check(self):
        custom = ["python", "-m", "x"]
        self.assertFalse(score.needs_version_check(custom, FAILED))
        self.assertEqual(score.partial_decision(custom, FAILED, "0.18.1", "0.19.0"), "keep")

    def test_check_command(self):
        c = score.version_check_cmd(DEFAULT)
        self.assertEqual(c[:3], ["uvx", "--refresh-package", "fmsave"])
        self.assertIn("-I", c)


if __name__ == "__main__":
    unittest.main()

"""Partial import on the default uvx command: when to ask for a newer fmsave and rerun (partial_decision in score.py; no uvx, no real import)."""
import os
import sys
import tempfile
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




class PinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("FM_OUT_DIR")
        os.environ["FM_OUT_DIR"] = self.tmp.name
        score.out_root.cache_clear()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("FM_OUT_DIR", None)
        else:
            os.environ["FM_OUT_DIR"] = self.old
        score.out_root.cache_clear()
        self.tmp.cleanup()

    def test_no_file_is_the_built_in_command(self):
        self.assertEqual(score.default_fmsave_cmd(), DEFAULT)
        self.assertTrue(score.is_default_cmd(DEFAULT))

    def test_stored_version_raises_the_minimum(self):
        score.store_fmsave_min("0.19.2")
        cmd = score.default_fmsave_cmd()
        self.assertIn("fmsave>=0.19.2", cmd)
        self.assertEqual(len(cmd), len(DEFAULT))
        self.assertTrue(score.is_default_cmd(cmd))
        self.assertEqual(score.partial_decision(cmd, FAILED, "0.19.2", "0.19.2"), "keep")
        self.assertEqual(score.partial_decision(cmd, FAILED, "0.19.2", "0.20.0"), "rerun")

    def test_never_lowered_and_junk_ignored(self):
        score.store_fmsave_min("0.19.2")
        score.store_fmsave_min("0.18.0")
        self.assertIn("fmsave>=0.19.2", score.default_fmsave_cmd())
        (score.out_root() / ".cache" / score.FMSAVE_MIN_FILE).write_text("junk", encoding="utf-8")
        self.assertEqual(score.default_fmsave_cmd(), DEFAULT)

    def test_lower_than_built_in_is_ignored(self):
        score.store_fmsave_min("0.1.0")
        self.assertEqual(score.default_fmsave_cmd(), DEFAULT)

    def test_custom_command_is_not_default(self):
        self.assertFalse(score.is_default_cmd(["python"]))


if __name__ == "__main__":
    unittest.main()

"""Import failure messages: read_failure / retry_failure / layout_error / refresh_cmd in score.py (no uvx, no real import)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import score  # noqa: E402

LAYOUT = ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
          "fmsave._errors.ReaderCheckError: save.fm: section 'game_db': no stadium table found, so the save layout differs "
          "from what fmsave expects. Please report it at https://github.com/rhiever/fmsave/issues\n")
OFFLINE = "error: Failed to fetch `https://pypi.org/simple/fmsave/`\n  Caused by: dns error: failed to lookup address information\n"
OTHER_CHECK = "fmsave._errors.ReaderCheckError: save.fm: section 'x': checksum mismatch\n"
VALUE = "Traceback (most recent call last):\n  File \"x.py\", line 3\nValueError: bad value 12\n"


class ReadFailureTests(unittest.TestCase):
    def test_layout_error_real(self):
        short, detail = score.read_failure(LAYOUT)
        self.assertTrue(short.startswith("ReaderCheckError: save.fm: section 'game_db'"))
        self.assertNotIn("fmsave._errors", short)
        self.assertNotIn("Please report", short)
        self.assertIn("wait for a new fmsave release", short)
        self.assertLessEqual(len(short), score.CHIP_MAX)
        self.assertIn("Traceback", detail)

    def test_layout_error_words(self):
        self.assertTrue(score.layout_error(LAYOUT))
        self.assertTrue(score.layout_error("not a known build"))
        self.assertFalse(score.layout_error(OTHER_CHECK))
        self.assertFalse(score.layout_error(OFFLINE))

    def test_other_check_error_has_no_hint(self):
        short, _ = score.read_failure(OTHER_CHECK)
        self.assertEqual(short, "ReaderCheckError: save.fm: section 'x': checksum mismatch")
        self.assertIsNone(score.refresh_cmd(score.FMSAVE_PYTHON, OTHER_CHECK))

    def test_uv_offline_line(self):
        short, _ = score.read_failure(OFFLINE)
        self.assertEqual(short, "error: Failed to fetch `https://pypi.org/simple/fmsave/`")

    def test_empty(self):
        self.assertEqual(score.read_failure("")[0], "no error text")

    def test_non_layout_value_error(self):
        short, _ = score.read_failure(VALUE)
        self.assertEqual(short, "ValueError: bad value 12")

    def test_short_fits_chip_even_with_long_exception(self):
        short, _ = score.read_failure("ReaderCheckError: " + "x" * 600 + " so the save layout differs\n")
        self.assertLessEqual(len(short), score.CHIP_MAX)
        self.assertIn("wait for a new fmsave release", short)

    def test_refresh_cmd_only_for_default_uvx_layout_error(self):
        if score.FMSAVE_PYTHON and score.FMSAVE_PYTHON[0] == "uvx":
            cmd = score.refresh_cmd(score.FMSAVE_PYTHON, LAYOUT)
            self.assertEqual(cmd[:3], ["uvx", "--refresh-package", "fmsave"])
        self.assertIsNone(score.refresh_cmd(["python"], LAYOUT))


class RetryFailureTests(unittest.TestCase):
    def test_retry_offline_keeps_first_error(self):
        short, detail = score.retry_failure(LAYOUT, OFFLINE)
        self.assertTrue(short.startswith("ReaderCheckError: save.fm"))
        self.assertIn("FM was probably updated", short)
        self.assertNotIn("dns", short)
        self.assertTrue(detail.startswith("(checking for a newer fmsave failed: error: Failed to fetch"))
        self.assertIn("no stadium table", detail)

    def test_retry_layout_again(self):
        short, detail = score.retry_failure(LAYOUT, LAYOUT)
        self.assertIn("no newer fmsave can read it yet", short)
        self.assertIn("wait for a new fmsave release", short)
        self.assertLessEqual(len(short), score.CHIP_MAX)
        self.assertNotIn("checking for a newer", detail)

    def test_retry_empty_stderr(self):
        short, detail = score.retry_failure(LAYOUT, "")
        self.assertIn("FM was probably updated", short)
        self.assertIn("checking for a newer fmsave failed: no error text", detail)

    def test_exception_text(self):
        e = score.ReadSaveFailed(*score.retry_failure(LAYOUT, OFFLINE))
        self.assertIn("Reading the save failed: ReaderCheckError", str(e))
        self.assertTrue(e.short.startswith("ReaderCheckError"))


if __name__ == "__main__":
    unittest.main()

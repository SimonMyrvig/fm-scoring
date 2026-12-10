"""tools/pagecheck.py must pass a clean page and flag an uncaught error, a console.error and a missing script. Skipped without Chrome."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import pagecheck  # noqa: E402


@unittest.skipIf(pagecheck.find_chrome() is None, "Chrome is not installed")
class PageCheckTests(unittest.TestCase):
    def run_check(self, pages):
        with tempfile.TemporaryDirectory() as d:
            for name, body in pages.items():
                Path(d, f"{name}.html").write_text(f"<!DOCTYPE html><html><head><title>t</title></head><body>{body}</body></html>", encoding="utf-8", newline="\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = pagecheck.main(["--dir", d, "--pages", ",".join(pages), "--settle", "1"])
        return code, out.getvalue()

    def test_clean_page(self):
        code, out = self.run_check({"ok": "<p>hi</p><script>console.log('fine')</script>"})
        self.assertEqual(code, 0, out)

    def test_uncaught_error_late(self):
        code, out = self.run_check({"bad": "<script>setTimeout(function(){throw new Error('late-boom')}, 300)</script>"})
        self.assertEqual(code, 1)
        self.assertIn("late-boom", out)

    def test_console_error_and_missing_script(self):
        code, out = self.run_check({"bad": "<script>console.error('c-boom')</script><script src='nope.js'></script>"})
        self.assertEqual(code, 1)
        self.assertIn("c-boom", out)
        self.assertIn("nope.js", out)


if __name__ == "__main__":
    unittest.main()

import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "src")
)

from postmortem_copilot.cli import main
from postmortem_copilot.formatters import (
    convert,
    markdown_to_confluence,
    markdown_to_notion,
)

SAMPLE = """# Postmortem: checkout-api

## Summary

Latency **degraded** for *27 min*; see `pmc eval` and
[the dashboard](https://example.com/dash).

- first
- second
  - nested

1. one
2. two

| Action | Owner |
|---|---|
| Add guardrail | release engineering |

> quoted note

---

```
code <not> markup
```
"""


class TestConfluence(unittest.TestCase):
    def setUp(self):
        self.out = markdown_to_confluence(SAMPLE)

    def test_headings(self):
        self.assertIn("h1. Postmortem: checkout-api", self.out)
        self.assertIn("h2. Summary", self.out)

    def test_inline(self):
        self.assertIn("*degraded*", self.out)
        self.assertIn("_27 min_", self.out)
        self.assertIn("{{pmc eval}}", self.out)
        self.assertIn("[the dashboard|https://example.com/dash]", self.out)

    def test_lists(self):
        self.assertIn("* first", self.out)
        self.assertIn("** nested", self.out)
        self.assertIn("# one", self.out)

    def test_table(self):
        self.assertIn("||Action||Owner||", self.out)
        self.assertIn("|Add guardrail|release engineering|", self.out)
        self.assertNotIn("|---|", self.out)

    def test_quote_hr_code(self):
        self.assertIn("{quote}quoted note{quote}", self.out)
        self.assertIn("----", self.out)
        self.assertIn("{code}\ncode <not> markup\n{code}", self.out)

    def test_unterminated_fence_closed(self):
        self.assertTrue(markdown_to_confluence("```\nx\n").rstrip().endswith("{code}"))

    def test_unknown_text_passes_through(self):
        self.assertIn("plain (unknown) text", markdown_to_confluence("plain (unknown) text\n"))


class TestNotion(unittest.TestCase):
    def test_clamps_deep_headings_and_strips_comments(self):
        out = markdown_to_notion("# T\n\n#### Deep\n\n<!-- note -->body\n")
        self.assertIn("### Deep", out)
        self.assertNotIn("<!--", out)
        self.assertIn("body", out)

    def test_tables_and_lists_unchanged(self):
        self.assertIn("| Action | Owner |", markdown_to_notion(SAMPLE))


class TestConvertAndCli(unittest.TestCase):
    def test_convert_dispatch(self):
        self.assertEqual(convert("x\n", "markdown"), "x\n")
        with self.assertRaises(ValueError):
            convert("x", "docx")

    def test_cli_convert_writes_file(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "draft.md")
            dst = os.path.join(d, "draft.confluence.txt")
            with open(src, "w", encoding="utf-8") as f:
                f.write(SAMPLE)
            rc = main(["convert", src, "--format", "confluence", "-o", dst])
            self.assertEqual(rc, 0)
            with open(dst, encoding="utf-8") as f:
                self.assertIn("h1. Postmortem", f.read())

    def test_cli_convert_missing_file(self):
        self.assertEqual(main(["convert", "/nonexistent.md", "--format", "notion"]), 1)


if __name__ == "__main__":
    unittest.main()

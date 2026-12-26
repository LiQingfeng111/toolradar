"""Tests for the Markdown README renderer (safety + basic structure)."""
from __future__ import annotations

import unittest

from toolradar.readme_render import render_markdown


class ReadmeRenderTests(unittest.TestCase):
    def test_headings_lists_code(self):
        md = "# Title\n\n- a\n- b\n\n```bash\npip install x\n```"
        out = render_markdown(md, "o/r", "main")
        self.assertIn("<h1>Title</h1>", out)
        self.assertIn("<li>a</li>", out)
        self.assertIn('<code class="lang-bash">pip install x</code>', out)

    def test_html_is_escaped(self):
        out = render_markdown("<script>alert(1)</script>", "o/r", "main")
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("<script>", out)

    def test_relative_image_rewritten_to_raw(self):
        out = render_markdown("![logo](./logo.png)", "o/r", "main")
        self.assertIn("https://raw.githubusercontent.com/o/r/main/logo.png", out)

    def test_link_gets_target_blank(self):
        out = render_markdown("[x](https://example.com)", "o/r", "main")
        self.assertIn('href="https://example.com"', out)
        self.assertIn('rel="noopener noreferrer"', out)


if __name__ == "__main__":
    unittest.main()

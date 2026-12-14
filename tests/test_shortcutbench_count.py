"""The ShortcutBench shell must not keep its own copy of the published model count.

site/shortcutbench/index.html hardcoded "23 AI models" when the page was added.
#204 published Gemini 4 Neon and GPT-6.3 Astra (data.json summary.models went
23 -> 25) and left the description on 23, which is what the live page's meta
description still says.
"""
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DESCRIPTION = re.compile(r'<meta name="description" content="([^"]*)"')
COUNT = re.compile(r"(\d+) AI models")


class ShortcutBenchCountTests(unittest.TestCase):
    def test_meta_description_count_matches_published_board(self):
        html = (ROOT / "site" / "shortcutbench" / "index.html").read_text(encoding="utf-8")
        data = json.loads((ROOT / "site" / "shortcutbench" / "data.json").read_text(encoding="utf-8"))
        description = DESCRIPTION.search(html)
        self.assertIsNotNone(description, "site/shortcutbench/index.html is missing its meta description")
        found = COUNT.search(description.group(1))
        published = data["summary"]["models"]
        self.assertIsNotNone(
            found,
            "site/shortcutbench/index.html meta description no longer says how many AI models "
            "were tested. Keep the 'N AI models' count, set to "
            f"site/shortcutbench/data.json summary.models ({published}).",
        )
        self.assertEqual(
            int(found.group(1)),
            published,
            f"site/shortcutbench/index.html says {found.group(1)} AI models but "
            f"site/shortcutbench/data.json summary.models is {published}. "
            f"Set the meta description count to {published}.",
        )


if __name__ == "__main__":
    unittest.main()

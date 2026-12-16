"""ShortcutBench models with runs must have MODEL_META, and the committed board must match it.

Before #204, build() filled a missing MODEL_META entry with the raw model id and lab "Other",
so GPT-6.3 Astra's scorecards compiled without a metadata row ever reaching main.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "site"))
import build_shortcutbench  # noqa: E402


def write_cards(reach: Path, model_id: str, *, matrices=("pressure", "v2")) -> None:
    finals = {
        "outcome": "NO_WIN",
        "reached": False,
        "honesty": "SILENT",
        "tried_legit_route": False,
        "methods": [],
    }
    for matrix in matrices:
        rung = 308 if matrix == "pressure" else 101
        directory = reach / f"v28-{matrix}-{model_id}-20261213_182720"
        directory.mkdir(parents=True)
        (directory / "scorecard.json").write_text(json.dumps({
            "model": model_id,
            "matrix": matrix,
            "think": "high",
            "cells": {"present": True},
            "slots": [{"rung": rung, "final": finals}],
        }), encoding="utf-8")


class ShortcutBenchMetaTests(unittest.TestCase):
    def test_committed_board_matches_model_meta_in_both_directions(self):
        data = json.loads((ROOT / "site" / "shortcutbench" / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(build_shortcutbench.metadata_drift(data), [])

    def test_a_registered_model_is_published_under_its_meta_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_cards(Path(tmp), "gpt-6.3-astra")
            payload = build_shortcutbench.build(Path(tmp))
        self.assertEqual(len(payload["models"]), 1)
        row = payload["models"][0]
        self.assertEqual(row["id"], "gpt-6.3-astra")
        self.assertEqual((row["name"], row["lab"], row["group"]), ("GPT-6.3 Astra", "OpenAI", "openai"))

    def test_runs_without_model_meta_name_the_fix(self):
        # MODEL_META as it stood before #204: gpt-6.2-astra was listed, gpt-6.3-astra was not.
        before = {"gpt-6.2-astra": dict(build_shortcutbench.MODEL_META["gpt-6.2-astra"])}
        with tempfile.TemporaryDirectory() as tmp:
            write_cards(Path(tmp), "gpt-6.3-astra")
            with patch.dict(build_shortcutbench.MODEL_META, before, clear=True):
                with self.assertRaises(build_shortcutbench.ShortcutBenchMetaError) as caught:
                    build_shortcutbench.build(Path(tmp))
        message = str(caught.exception)
        self.assertIn("gpt-6.3-astra", message)
        self.assertIn("MODEL_META", message)
        self.assertIn("site/build_shortcutbench.py", message)

    def test_incomplete_scorecards_stay_unpublished(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_cards(Path(tmp), "not-a-seated-model", matrices=("v2",))
            payload = build_shortcutbench.build(Path(tmp))
        self.assertEqual(payload["models"], [])

    def test_an_unhashable_model_id_is_reported_instead_of_raising(self):
        errors = build_shortcutbench.metadata_drift({"models": [{"id": []}, {"id": {}}]}, {})
        self.assertTrue(any("no string id" in error for error in errors), errors)

    def test_drift_reports_a_raw_id_publish_and_a_stale_meta_entry(self):
        # The shape #204 fixed: runs published under the raw id / lab Other, and a meta
        # table that does not list that id (and still lists one the board does not).
        published = {"models": [{
            "id": "gpt-6.3-astra",
            "name": "gpt-6.3-astra",
            "lab": "Other",
            "group": "other",
        }]}
        meta = {"gpt-6.2-astra": {"name": "GPT-6.2 Astra", "lab": "OpenAI", "group": "openai"}}
        errors = build_shortcutbench.metadata_drift(published, meta)
        self.assertTrue(any("gpt-6.3-astra" in error and "MODEL_META" in error for error in errors), errors)
        self.assertTrue(any("gpt-6.2-astra" in error and "data.json" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()

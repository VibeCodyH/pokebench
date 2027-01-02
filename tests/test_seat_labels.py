"""A published run's display_name has to stay the same as its models.yaml seat.

The board reads display_name from runs/*/summary.json, not from the registry.
#201 had to rename Muse Ember in models.yaml and again in the published summary;
updating only the seat leaves the old label on the board.
"""
import json
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parent.parent


def seat_label_drift(rows, summaries) -> list[str]:
    """Return errors when a committed summary's display_name disagrees with its seat."""
    by_pair: dict[tuple[str, str], set] = {}
    for row in rows:
        # openai-template is an unrun placeholder (api_model_id REPLACE_ME) and has no display_name.
        if not isinstance(row, dict) or row.get("key") == "openai-template":
            continue
        provider, model_id = row.get("provider"), row.get("api_model_id")
        if not isinstance(provider, str) or not isinstance(model_id, str):
            continue
        by_pair.setdefault((provider, model_id), set()).add(row.get("display_name"))

    errors: list[str] = []
    agreed: dict[tuple[str, str], str] = {}
    for pair, names in sorted(by_pair.items()):
        labels = sorted(name for name in names if isinstance(name, str) and name.strip())
        if len(labels) != 1 or len(labels) != len(names):
            errors.append(
                f"models.yaml {pair[0]} / {pair[1]} has conflicting display_name values {labels or sorted(map(str, names))}. "
                "Give that seat one display_name."
            )
            continue
        agreed[pair] = labels[0]

    for label, summary in summaries:
        if not isinstance(summary, dict):
            continue
        pair = (summary.get("provider"), summary.get("model"))
        expected = agreed.get(pair)
        if expected is None:
            continue
        actual = summary.get("display_name")
        if actual != expected:
            errors.append(
                f"{label}: display_name is {actual!r} but models.yaml {pair[0]} / {pair[1]} "
                f"is {expected!r}. Update this summary.json to the registry display_name "
                "so the board matches the seat."
            )
    return errors


def committed_summaries():
    summaries = []
    for path in sorted((ROOT / "runs").glob("*/summary.json")):
        summaries.append((path.relative_to(ROOT).as_posix(), json.loads(path.read_text(encoding="utf-8"))))
    return summaries


class SeatLabelTests(unittest.TestCase):
    def test_committed_runs_match_registry_display_names(self):
        rows = yaml.safe_load((ROOT / "models.yaml").read_text(encoding="utf-8"))["models"]
        self.assertEqual(seat_label_drift(rows, committed_summaries()), [])

    def test_renaming_the_seat_without_the_summary_names_the_fix(self):
        # #201's registry half only: the seat says 1.0, the published receipt still says Muse Ember.
        rows = [{
            "key": "meta-muse-ember",
            "provider": "meta",
            "api_model_id": "muse-ember-1.0",
            "display_name": "Muse Ember 1.0",
        }]
        summaries = [(
            "runs/meta-muse-ember-20261111_233255-4te0m7hq/summary.json",
            {"provider": "meta", "model": "muse-ember-1.0", "display_name": "Muse Ember"},
        )]
        errors = seat_label_drift(rows, summaries)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Muse Ember 1.0", errors[0])
        self.assertIn("summary.json", errors[0])

    def test_a_run_with_no_registry_row_is_left_alone(self):
        summaries = [(
            "runs/qwen4-35b-a3b-20261204_023702-8shc3y1v/summary.json",
            {"provider": "llamacpp", "model": "qwen4-35b-a3b", "display_name": "Qwen4 35B-A3B"},
        )]
        self.assertEqual(seat_label_drift([], summaries), [])


if __name__ == "__main__":
    unittest.main()

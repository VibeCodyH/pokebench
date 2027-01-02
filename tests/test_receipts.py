"""Committed run receipts and leaderboard build invariants.

Prevents recurring receipt/board regressions:
- Missing display_name on committed runs (backfilled in 1d289bc and #80 / ce8b463).
- Malformed falsy category values (null, "", [], {}) silently falling back to TAB in
  site/build_runs.py (unaddressed review finding on #123 / 3cb9770).
- Invalid summary.json files, non-finite numbers, malformed youtube_url, or silently
  dropped runs when site/build_runs.py aggregates runs/*/summary.json.
"""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("build_runs", ROOT / "site" / "build_runs.py")
build_runs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(build_runs)


def validate_receipt(summary: dict, label: str = "<summary>") -> list[str]:
    """Validate one committed runs/*/summary.json object."""
    errors: list[str] = []
    if not isinstance(summary, dict):
        return [f"{label}: summary must be a JSON object"]
    try:
        json.dumps(summary, allow_nan=False)
    except ValueError as exc:
        errors.append(f"{label}: non-finite JSON value ({exc})")

    display_name = summary.get("display_name")
    if not isinstance(display_name, str) or not display_name.strip():
        errors.append(f"{label}: display_name must be a nonempty string")

    cat = build_runs.category(summary)
    if cat not in build_runs.CATEGORIES:
        errors.append(f"{label}: invalid category {summary.get('category')!r}")

    furthest = summary.get("furthest_index")
    max_furthest = 11 if cat == "frlg-tab" else 9
    if type(furthest) is not int or not (-1 <= furthest <= max_furthest):
        errors.append(f"{label}: furthest_index must be an int in -1..{max_furthest}, got {furthest!r}")

    turns = summary.get("turns_used")
    budget = summary.get("budget_turns")
    if type(turns) is not int or turns < 0:
        errors.append(f"{label}: turns_used must be a nonnegative int, got {turns!r}")
    if type(budget) is not int or budget <= 0:
        errors.append(f"{label}: budget_turns must be a positive int, got {budget!r}")
    if type(turns) is int and type(budget) is int and turns > budget:
        errors.append(f"{label}: turns_used ({turns}) exceeds budget_turns ({budget})")

    yt = summary.get("youtube_url")
    if yt is not None and (not isinstance(yt, str) or not yt.startswith(("https://", "http://"))):
        errors.append(f"{label}: youtube_url must be null or an http(s) URL, got {yt!r}")

    return errors


class CommittedReceiptsTests(unittest.TestCase):
    def test_falsy_malformed_categories_never_default_to_tab(self):
        self.assertEqual(build_runs.category({"prompt_version": "v22"}), "tab")
        for bad in (None, "", [], {}, 0, False):
            with self.subTest(category=bad):
                self.assertIsNone(build_runs.category({"prompt_version": "v22", "category": bad}))

    def test_every_committed_summary_passes_receipt_validation(self):
        summaries = sorted((ROOT / "runs").glob("*/summary.json"))
        self.assertGreater(len(summaries), 0)
        errors: list[str] = []
        for path in summaries:
            rel = path.relative_to(ROOT).as_posix()
            data = json.loads(path.read_text(encoding="utf-8"))
            errors.extend(validate_receipt(data, rel))
        self.assertEqual(errors, [])

    def test_build_runs_aggregates_all_committed_receipts_without_warnings_or_drops(self):
        summaries = sorted((ROOT / "runs").glob("*/summary.json"))
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            (temp_root / "runs").symlink_to(ROOT / "runs")
            (temp_root / "site").mkdir()
            (temp_root / "site" / "run_stats.json").symlink_to(ROOT / "site" / "run_stats.json")
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                build_runs.main(temp_root)
            self.assertEqual(stderr.getvalue(), "", f"build_runs emitted warnings: {stderr.getvalue()}")
            board = json.loads((temp_root / "site" / "runs.json").read_text(encoding="utf-8"))
            self.assertEqual(len(board), len(summaries), stdout.getvalue())
            self.assertIn("0 legacy runs", stdout.getvalue())
            self.assertIn("0 with a category and prompt version that do not match", stdout.getvalue())
            self.assertIn("0 unfinished runs", stdout.getvalue())
            self.assertIn("0 calibration runs excluded", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()

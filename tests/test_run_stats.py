"""Ranked Pokémon Red runs with a committed log must have a line in site/run_stats.json."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "site"))
import build_runs  # noqa: E402
import build_stats  # noqa: E402


def ranked_tab_summary(run_id):
    return {
        "run_id": run_id,
        "category": "tab",
        "prompt_version": "v22",
        "harness_version": 2,
        "furthest_index": 9,
        "furthest_key": "beat_brock",
        "turns_used": 249,
        "budget_turns": 1000,
        "termination_reason": "beat_brock",
        "beat_brock": True,
        "milestones": [{"key": "beat_brock", "turn": 249}],
    }


class RedRunStatsTests(unittest.TestCase):
    def test_committed_ranked_red_runs_have_stats(self):
        with contextlib.redirect_stdout(io.StringIO()):
            build_runs.main(ROOT)
        board = json.loads((ROOT / "site" / "runs.json").read_text(encoding="utf-8"))
        missing = [run["run_id"] for run in board
                   if run["category"] in build_runs.RED and not run.get("stats")
                   and build_runs.log_present(ROOT, run["run_id"])]
        self.assertEqual(missing, [], "ranked Red runs missing stats: " + ", ".join(missing))

    def test_missing_stats_stop_the_build_and_name_build_stats(self):
        with tempfile.TemporaryDirectory() as root:
            run_id = "new-red-run"
            folder = Path(root, "runs", run_id)
            folder.mkdir(parents=True)
            (folder / "summary.json").write_text(json.dumps(ranked_tab_summary(run_id)), encoding="utf-8")
            (folder / "log.jsonl").write_text("{}\n", encoding="utf-8")
            with self.assertRaises(SystemExit) as raised:
                with contextlib.redirect_stdout(io.StringIO()):
                    build_runs.main(root)
            message = str(raised.exception)
            self.assertIn(run_id, message)
            self.assertIn("python3 site/build_stats.py", message)
            self.assertIn("site/run_stats.json", message)

    def test_ranked_red_run_without_a_log_may_omit_stats(self):
        with tempfile.TemporaryDirectory() as root:
            run_id = "red-run-without-log"
            folder = Path(root, "runs", run_id)
            folder.mkdir(parents=True)
            (folder / "summary.json").write_text(json.dumps(ranked_tab_summary(run_id)), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                build_runs.main(root)
            board = json.loads(Path(root, "site", "runs.json").read_text(encoding="utf-8"))
            self.assertEqual([run["run_id"] for run in board], [run_id])
            self.assertIsNone(board[0]["stats"])

    def test_null_stats_entry_is_pending_work(self):
        saved = {"kept": {"presses": 1}, "blank": None}
        ranked = [{"run_id": "kept"}, {"run_id": "blank"}, {"run_id": "new"}]
        todo = [r["run_id"] for r in build_stats.pending(ranked, saved)]
        self.assertEqual(todo, ["blank", "new"])

    def test_null_stats_stop_the_build(self):
        with tempfile.TemporaryDirectory() as root:
            run_id = "null-stats-run"
            folder = Path(root, "runs", run_id)
            folder.mkdir(parents=True)
            (folder / "summary.json").write_text(json.dumps(ranked_tab_summary(run_id)), encoding="utf-8")
            (folder / "log.jsonl").write_text("{}\n", encoding="utf-8")
            site = Path(root, "site")
            site.mkdir()
            (site / "run_stats.json").write_text(json.dumps({run_id: None}), encoding="utf-8")
            with self.assertRaises(SystemExit) as raised:
                with contextlib.redirect_stdout(io.StringIO()):
                    build_runs.main(root)
            self.assertIn(run_id, str(raised.exception))
            self.assertIn("python3 site/build_stats.py", str(raised.exception))

    def test_firered_runs_do_not_need_red_stats(self):
        with tempfile.TemporaryDirectory() as root:
            run_id = "firered-run"
            folder = Path(root, "runs", run_id)
            folder.mkdir(parents=True)
            summary = ranked_tab_summary(run_id)
            summary.update({
                "category": "frlg-tab",
                "prompt_version": "frlg-tab2",
                "furthest_key": "beat_misty",
                "termination_reason": "beat_misty",
                "furthest_index": 11,
                "milestones": [{"key": "beat_misty", "turn": 513}],
            })
            (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            (folder / "log.jsonl.gz").write_bytes(b"")
            with contextlib.redirect_stdout(io.StringIO()):
                build_runs.main(root)
            board = json.loads(Path(root, "site", "runs.json").read_text(encoding="utf-8"))
            self.assertEqual([run["run_id"] for run in board], [run_id])
            self.assertIsNone(board[0]["stats"])


if __name__ == "__main__":
    unittest.main()

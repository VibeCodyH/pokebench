#!/usr/bin/env python3
"""Build the static leaderboard from runs/*/summary.json."""

import json
from pathlib import Path
import re
import sys

# Ranking floor. Prompt v19 (9c5a845) dropped the map reachability flood-fill, the last harness
# feature that did spatial reasoning FOR the model; v17 had already removed prompt coaching.
# Runs before v19 scored a different game and cannot sit on the same board.
HARNESS_FLOOR = 19
# RVB's floor. rvb3 was locked as the scored RVB prompt after calibration (#102, Phase 2); rvb4
# (#125, #126) is rvb3 in a cache-friendly order plus two wording changes; every seat runs it and
# rvb3 results no longer rank. rvb1 and rvb2 only ever ran as calibration.
RVB_FLOOR = 4
# FireRed (Pallet Town to Misty's Cascade Badge). frlg-tab2 is the scored prompt.
FRLG_FLOOR = 2
# Each category has its own prompt namespace and floor, and ranks only against itself.
CATEGORIES = {"tab": (r"v(\d+)", HARNESS_FLOOR), "rvb": (r"rvb(\d+)", RVB_FLOOR),
              "frlg-tab": (r"frlg-tab(\d+)", FRLG_FLOOR)}
# FireRed harness 3 fixed the dialog button, which changes how many turns a battle takes. Both
# versions are listed, and the page tags harness 3 runs "fixed buttons" because the turn counts do
# not compare directly. Any other version stays off until someone decides how to show it.
HARNESS_VERSIONS = {"frlg-tab": {2, 3}}
# Only runs that reached the end of the game or the end of the budget are results. Smoke tests,
# Ctrl-C'd runs and provider outages write partial summaries and stay off the board.
FINISHED = {"budget", "beat_brock", "beat_misty"}
# Play stats are computed from Red logs by build_stats.py. FireRed logs are left out of that file.
RED = {"tab", "rvb"}


def finished(run):
    reason = run.get("termination_reason")
    if reason is not None:
        return reason in FINISHED
    # v19/v20 summaries predate termination_reason: infer it from the outcome.
    return bool(run.get("beat_brock")) or run["turns_used"] >= (run.get("budget_turns") or 0) > 0


def category(run):
    # Summaries written before RVB existed carry no category key; they are all TAB.
    # A present category that is not a nonempty string matches no board.
    if "category" not in run:
        return "tab"
    value = run["category"]
    return value if isinstance(value, str) and value else None


def prompt_number(run):
    pattern = CATEGORIES.get(category(run), (None,))[0]
    match = pattern and re.fullmatch(pattern, str(run.get("prompt_version") or ""))
    return int(match.group(1)) if match else None


def log_present(root, run_id):
    folder = Path(root) / "runs" / str(run_id)
    return (folder / "log.jsonl").exists() or (folder / "log.jsonl.gz").exists()


def main(root=None, require_stats=True):
    root = Path(root) if root else Path(__file__).resolve().parent.parent
    runs = []
    legacy = unfinished = calibration = mismatched = other_harness = 0
    for path in sorted(root.glob("runs/*/summary.json")):
        try:
            run = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(run, dict):
                raise ValueError("summary must be a JSON object")
            for field in ("furthest_index", "turns_used"):
                if type(run.get(field)) not in (int, float):
                    raise ValueError(f"{field} must be a number")
            # Reject non-finite numbers, which are not valid JSON.
            json.dumps(run, allow_nan=False)
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"Warning: skipping {path.relative_to(root)}: {exc}", file=sys.stderr)
            continue
        if run.get("calibration"):
            # A pilot run to size a category (run_benchmark.py --calibration). Never a result,
            # whatever its category or prompt version.
            calibration += 1
            continue
        if category(run) not in CATEGORIES:
            mismatched += 1
            continue
        version = prompt_number(run)
        if version is None:
            # A prompt from the other category's namespace (a v21 run labelled rvb, or an
            # rvb3 run with no category) would rank on the wrong board.
            if re.fullmatch(r"v\d+|rvb\d+|frlg-tab\d+", str(run.get("prompt_version") or "")):
                mismatched += 1
            else:
                legacy += 1
            continue
        if version < CATEGORIES[category(run)][1]:
            legacy += 1
            continue
        allowed = HARNESS_VERSIONS.get(category(run))
        if allowed and run.get("harness_version") not in allowed:
            other_harness += 1
            continue
        if not finished(run):
            unfinished += 1
            continue
        run["category"] = category(run)
        runs.append(run)

    def furthest_turn(run):
        # Spec tiebreaker: same furthest milestone -> fewer turns to REACH it. Non-winners all
        # run to budget, so turns_used ties them all; the furthest milestone's first-hit turn
        # is the real discriminator. Falls back to turns_used when no milestone was reached.
        key = run.get("furthest_key")
        for milestone in run.get("milestones") or []:
            if milestone.get("key") == key and type(milestone.get("turn")) in (int, float):
                return milestone["turn"]
        return run["turns_used"]

    # Play stats worked out from the logs by build_stats.py. A ranked Red run whose log is
    # committed must have a stats line; otherwise the popup would show dashes.
    stats_file = root / "site" / "run_stats.json"
    stats = json.loads(stats_file.read_text(encoding="utf-8")) if stats_file.exists() else {}
    missing_stats = []
    for run in runs:
        run["stats"] = stats.get(run.get("run_id"))
        if (require_stats and run["category"] in RED and run["stats"] is None
                and log_present(root, run.get("run_id"))):
            missing_stats.append(run.get("run_id"))
    if missing_stats:
        listed = ", ".join(missing_stats)
        raise SystemExit(
            f"ranked Red runs missing play stats: {listed}. "
            "Run python3 site/build_stats.py and commit site/run_stats.json.")

    order = list(CATEGORIES)
    runs.sort(key=lambda run: (order.index(run["category"]), -run["furthest_index"], furthest_turn(run)))
    output = root / "site" / "runs.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(runs, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    per_category = ", ".join(f"{sum(run['category'] == c for run in runs)} {c.upper()}" for c in CATEGORIES)
    print(f"Aggregated {len(runs)} runs into site/runs.json ({per_category}; "
          f"{legacy} legacy runs below each category's prompt floor, {mismatched} with a category "
          f"and prompt version that do not match, {other_harness} on another harness version, {unfinished} unfinished runs, "
          f"{calibration} calibration runs excluded)")


if __name__ == "__main__":
    main()

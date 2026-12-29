#!/usr/bin/env python3
"""Work out each ranked Pokémon Red run's play stats from its log and save them to site/run_stats.json.

    python3 site/build_stats.py               # only runs that have no stats yet
    python3 site/build_stats.py --all         # every run again (after changing a definition here)
    python3 site/build_stats.py --logs DIR    # read the logs from another checkout's runs/

The output is committed because the logs are far too big to read on every deploy; build_runs.py
only merges it. Every run is checked against its own summary (turns, failed calls, button presses)
and a mismatch stops the build rather than publishing a number the receipts disagree with.

FireRed is left out: its reader does not flag menus and battles per step the way Red's does, so a
cursor move would count as walking into a wall.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
from pathlib import Path
import re
from statistics import median

import build_runs

RED = {"tab", "rvb"}


def pending(ranked, saved, recompute_all=False):
    return [r for r in ranked if recompute_all or saved.get(r["run_id"]) is None]


WALKS = {f"{prefix}{way}" for prefix in ("", "walk_") for way in ("up", "down", "left", "right")}
# Replies that arrived but could not be played: the model's own doing. Everything else that fails a
# call (rate limits, timeouts, outages, content filters) is the provider's.
UNUSABLE = ("finish_reason=length", "valid JSON plan", "presses; the limit is", "outside the allowed set",
            "must be a list", "must be a JSON object", "no complete plan: max_tokens", "JSON plan: MAX_TOKENS",
            "unexpected output", "returned no choice")
MON = re.compile(r"\(([^()]+)\) L(\d+) HP \d+/\d+")


def presses_in(steps):
    """Same rule as run_benchmark.presses_in, for the runs recorded before the harness counted."""
    total = 0
    for step in steps:
        if "error" in step:
            continue
        if isinstance(step.get("dialog"), dict):
            total += int(step["dialog"].get("presses") or 0)
        elif not str(step.get("action", "")).startswith("wait_"):
            total += 1
    return total


def scene(state):
    """(first Pokémon's species, in battle) from a logged state: text from run_benchmark.py, a dict from qwen_red.py."""
    if isinstance(state, dict):
        species = next((m.get("species") for m in state.get("party") or [] if m.get("level")), None)
        return species, bool((state.get("battle") or {}).get("in_battle"))
    mon = MON.search(state or "")
    return mon and mon.group(1), "in_battle: True" in (state or "")


def play_stats(rows):
    turns = unusable = provider = presses = walks = bumps = 0
    battle_turns = lost = lost_from = since_new = 0
    seconds, fights, tiles = [], [], set()
    starter, fighting, last_new, was_ui = None, False, 0, False
    for row in rows:
        if row.get("turn_not_counted") or row.get("model_error"):
            if any(text in str(row.get("model_error")) for text in UNUSABLE):
                unusable += 1
            else:
                provider += 1
            continue
        turns += 1
        turn, steps = row["turn"], [s for s in row.get("steps") or [] if isinstance(s, dict)]
        presses += presses_in(steps)
        if isinstance(row.get("model_s"), (int, float)):
            seconds.append(row["model_s"])
        (had, was), (has, still) = scene(row.get("state")), scene(row.get("state_after"))
        starter = starter or had or has

        # A fight is an unbroken run of turns that start or end in battle.
        still = still if row.get("state_after") else was  # no state after a failed action
        if was or still:
            battle_turns += 1
            if not (fighting and was):
                fights.append(0)
            fights[-1] += 1
        fighting = still

        new_tile, roaming = False, not steps and bool(row.get("map_loaded")) and not (
            was or row.get("dialog_open") or row.get("menu_open"))
        for step in steps:
            a, b = step.get("before") or {}, step.get("after") or {}
            if not (a.get("loaded") and b.get("loaded")):
                continue
            spot = (b.get("map_id"), tuple(b.get("pos") or ()))
            if spot not in tiles:
                tiles.add(spot)
                new_tile = True
            # The game can eat the first press while a battle, menu or text box is still closing.
            eaten, was_ui = was_ui, bool(a.get("ui") or b.get("ui"))
            if was_ui:
                continue
            roaming = True
            # Turning on the spot is not a bump: the press did something.
            nothing = all(a.get(k) == b.get(k) for k in ("map_id", "pos", "facing"))
            if step.get("action") in WALKS and not (nothing and eaten):
                walks += 1
                bumps += nothing
        if new_tile:
            since_new, last_new = 0, turn
        elif roaming:
            since_new += 1
            if since_new > lost:
                lost, lost_from = since_new, last_new
    return {
        "turns": turns, "presses": presses, "walks": walks,
        "bump_pct": round(100 * bumps / walks, 1) if walks else None,
        "lost_turns": lost, "lost_from_turn": lost_from, "starter": starter,
        "battle_pct": round(100 * battle_turns / turns) if turns else None,
        "fights": len(fights), "fight_turns": median(fights) if fights else None,
        "turn_s": round(median(seconds), 1) if seconds else None,
        "unusable_replies": unusable, "provider_errors": provider,
    }


def read_log(folder):
    plain = folder / "log.jsonl"
    with (open(plain, encoding="utf-8") if plain.exists()
          else gzip.open(folder / "log.jsonl.gz", "rt", encoding="utf-8")) as lines:
        for line in lines:
            yield json.loads(line)


def check(run, stats):
    """The harness counted these itself while the run was live, so they have to agree."""
    want = {"turns": run["turns_used"], "failed calls": (run.get("failed_attempts") or {}).get("count")}
    got = {"turns": stats["turns"], "failed calls": stats["unusable_replies"] + stats["provider_errors"]}
    if run.get("presses_exact"):
        want["presses"], got["presses"] = run["presses_used"], stats["presses"]
    wrong = {k: (got[k], want[k]) for k in want if want[k] is not None and want[k] != got[k]}
    if wrong:
        raise SystemExit(f"{run['run_id']}: log and summary disagree (log, summary): {wrong}")


def work(job):
    logs, run = job
    stats = play_stats(read_log(Path(logs) / run["run_id"]))
    check(run, stats)
    del stats["turns"]  # already in the summary
    if run.get("presses_exact") is False:  # some presses went unrecorded, so the total is unknown
        stats["presses"] = None
    return run["run_id"], stats


def main():
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true", help="recompute runs that already have stats")
    parser.add_argument("--logs", default=root / "runs", help="runs/ folder to read logs from")
    args = parser.parse_args()
    output = root / "site" / "run_stats.json"
    saved = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {}
    build_runs.main(root, require_stats=False)
    ranked = [r for r in json.loads((root / "site" / "runs.json").read_text(encoding="utf-8")) if r["category"] in RED]
    todo = pending(ranked, saved, args.all)
    with ProcessPoolExecutor(2) as pool:
        saved.update(pool.map(work, [(str(args.logs), r) for r in todo]))
    keep = {r["run_id"] for r in ranked}
    # One run per line, so publishing a run is a one-line diff.
    lines = [f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(saved.items()) if k in keep]
    output.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
    print(f"{len(todo)} runs read, {len(lines)} in site/run_stats.json")
    build_runs.main(root)


if __name__ == "__main__":
    main()

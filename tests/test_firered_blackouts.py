"""FireRed summary blackouts must match the turns whose log feedback says the party whited out."""

import gzip
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PHRASE = "whited out!"


def read_log(folder):
    plain = folder / "log.jsonl"
    opener = (open(plain, encoding="utf-8") if plain.exists()
              else gzip.open(folder / "log.jsonl.gz", "rt", encoding="utf-8"))
    with opener as lines:
        for line in lines:
            yield json.loads(line)


def whiteout_turns(folder):
    turns = []
    for row in read_log(folder):
        if PHRASE in str(row.get("feedback") or "").lower():
            turns.append(row.get("turn"))
    return turns


def firered_mismatches(root):
    mismatches = []
    for path in sorted(Path(root).glob("runs/*/summary.json")):
        summary = json.loads(path.read_text(encoding="utf-8"))
        if summary.get("category") != "frlg-tab":
            continue
        folder = path.parent
        if not ((folder / "log.jsonl").exists() or (folder / "log.jsonl.gz").exists()):
            mismatches.append(f"{folder.name}: FireRed summary has no log to check blackouts against")
            continue
        logged = whiteout_turns(folder)
        recorded = list(summary.get("blackouts") or [])
        if recorded != logged:
            mismatches.append(
                f"{path.relative_to(root)}: blackouts {recorded} but the log's "
                f"\"{PHRASE}\" turns are {logged}. Set blackouts to those turns.")
    return mismatches


class FireRedBlackoutTests(unittest.TestCase):
    def test_committed_firered_blackouts_match_the_log(self):
        self.assertEqual(firered_mismatches(ROOT), [])


if __name__ == "__main__":
    unittest.main()

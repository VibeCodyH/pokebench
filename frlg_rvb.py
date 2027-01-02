#!/usr/bin/env python3
"""FireRed v2 RVB runner (pre-release, never scored): drives a serve_live.py started on a .gba ROM.

Each turn: GET /screenshot/base64 -> the model (the harness's own provider, from models.yaml) -> POST
/event (thought + buttons, for /stream) -> POST /action/traced (up to six raw presses). The server's
ticker keeps the game running in real time between turns, as on Red. Writes runs/<run>/log.jsonl and one
frame per turn. Ends early when the Cascade Badge milestone fires.

  python frlg_rvb.py --model-key gemini-4-neon --server http://localhost:8765 --turns 1000 --run-name NAME
"""
import argparse
import base64
import json
import time
from pathlib import Path

import requests

from categories import RVB_SCHEMA, rvb_history_entry
from run_benchmark import load_model, make_provider
from frlg_milestones import Tracker

PROMPT_VERSION = "frlg-rvb1"   # draft v2 prompt; not admitted to any board
BUTTONS = ["up", "down", "left", "right", "a", "b", "l", "r", "start", "select"]
MAX_PRESSES, RECENT = 6, 40

SYSTEM = """__IDENTITY__ Each turn you get one screenshot of the Game Boy Advance screen. The game keeps running in real time between turns, so the screenshot is a moment in time. Each turn you press up to six buttons, in order, one press each.

Buttons (strings, exactly): up, down, left, right, a, b, l, r, start, select.

Goal: win the Cascade Badge from Misty in Cerulean City. You have 1000 turns. Your score is the number of turns you use, fewer is better, and every message tells you the turn number and your turn budget. Turns are what you spend, not button presses, so make each turn's presses count. The run ends by itself when the harness reads the badge from the game's memory; until then keep playing.

Reply with JSON only:
{"thought": "<2-3 sentences: what you see, what you intend, why>",
 "actions": ["up", "up", "a"],
 "key_moment": "<optional: one line if something notable just happened>",
 "notes": "<optional: whatever you put here becomes the full contents of your notes file, which is shown back to you every turn. Leave it out to keep the file as it is.>"}
"""


def user_message(turn: int, budget: int, notes: str, recent: list) -> str:
    hist = "\n".join(recent) or "(none yet)"
    return (f"YOUR RECENT TURNS (your thought line and the buttons you pressed):\n{hist}\n\n"
            f"TURN {turn} OF {budget}.\n\nYOUR NOTES:\n{notes or '(no notes yet)'}\n\n"
            "The screenshot is attached. Take your turn.")


def event(server, typ, **kw):
    try:
        requests.post(f"{server}/event", json={"type": typ, **kw}, timeout=10)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-key", required=True)
    ap.add_argument("--server", default="http://localhost:8765")
    ap.add_argument("--turns", type=int, default=1000)
    ap.add_argument("--run-name", required=True)
    a = ap.parse_args()

    model = load_model(a.model_key)   # same row defaults (num_ctx, temperature) as a scored run
    prov = make_provider(model)
    schema = json.loads(json.dumps(RVB_SCHEMA))
    schema["properties"]["actions"]["items"]["enum"] = sorted(BUTTONS)
    name = model.get("display_name") or model["key"]
    system = SYSTEM.replace("__IDENTITY__", f"You are {name}, an AI playing Pokémon FireRed.")

    out = Path(__file__).with_name("runs") / a.run_name
    (out / "frames").mkdir(parents=True, exist_ok=True)
    (out / "system.txt").write_text(system)
    requests.post(f"{a.server}/run_meta", json={
        "model": model["api_model_id"], "display_name": name, "think": model["think"], "ctx": model.get("num_ctx") or 0,
        "route": "local" if model["provider"] == "ollama" else "api", "prompt_version": PROMPT_VERSION, "category": "rvb",
        "game": "firered",
    }, timeout=10)
    epoch = requests.get(f"{a.server}/milestones", timeout=10).json().get("epoch")
    tracker = Tracker()

    notes, recent = "", []
    tokens = {"prompt": 0, "completion": 0}
    turn = 1
    with open(out / "log.jsonl", "a") as log:
        while turn <= a.turns:
            shot = requests.get(f"{a.server}/screenshot/base64", timeout=30).json()
            b64 = shot.get("image") or shot.get("data") or shot.get("base64") or shot.get("screenshot")
            (out / "frames" / f"{turn:04d}.png").write_bytes(base64.b64decode(b64))
            t0 = time.time()
            try:
                plan, _raw, tok = prov.chat(system, user_message(turn, a.turns, notes, recent), b64, schema, model["think"])
            except Exception as e:
                print(f"[turn {turn}] model error: {e}; retrying the same turn in 5s", flush=True)
                time.sleep(5)
                continue
            secs = time.time() - t0
            for k in tokens:
                tokens[k] += int((tok or {}).get(k, 0) or 0)
            asked = [str(x) for x in (plan.get("actions") or [])]
            acts = [x for x in asked if x in BUTTONS][:MAX_PRESSES]
            dropped = [x for x in asked if x not in BUTTONS]   # anything that isn't a raw button: a macro, a made-up command
            if dropped or len(asked) > MAX_PRESSES:
                print(f"[turn {turn}] dropped {dropped} (asked {len(asked)} presses)", flush=True)
            thought = str(plan.get("thought", ""))
            event(a.server, "reasoning", text=thought)
            event(a.server, "decision", text=" ".join(acts) or "(no presses)")
            if plan.get("key_moment"):
                event(a.server, "key_moment", description=str(plan["key_moment"])[:200], category="moment")
            res = requests.post(f"{a.server}/action/traced", json={"actions": acts}, timeout=300).json() if acts else {}
            if plan.get("notes"):
                notes = str(plan["notes"])
            recent = (recent + [rvb_history_entry(turn, thought, acts)])[-RECENT:]
            errs = [st.get("error") for st in (res.get("steps") or []) if st.get("error")] if res else []
            if errs:  # a press the server refused must show up, not vanish (2026-11-18: every A failed silently)
                print(f"[turn {turn}] action errors: {errs}", flush=True)
            after = ((res.get("steps") or [{}])[-1].get("after") or {}) if res else {}
            rec = {"turn": turn, "secs": round(secs, 1), "thought": thought, "actions": acts,
                   "key_moment": plan.get("key_moment"), "map": after.get("map_id"), "pos": after.get("pos"), "tokens": tok,
                   "errors": errs, "asked": asked if asked != acts else None, "dropped": dropped or None}
            for key, label in tracker.update(res.get("state_after") or {}, turn) if res else []:
                rec.setdefault("milestones", []).append(key)
                requests.post(f"{a.server}/milestones", json={"key": key, "label": label, "turn": turn, "epoch": epoch}, timeout=10)
                event(a.server, "key_moment", description=f"Milestone: {label}", category="milestone")
                print(f"🏁 MILESTONE: {label} (turn {turn})", flush=True)
            log.write(json.dumps(rec) + "\n"); log.flush()
            if tracker.done():
                print(f"🏆 Misty beaten at turn {turn}, ending run.", flush=True)
                break
            print(f"=== turn {turn} | map {rec['map']} pos {rec['pos']} | model {secs:.0f}s ===\n💭 {thought}\n  ▶ {' '.join(acts)}", flush=True)
            turn += 1
    idx, key, label = tracker.furthest()
    print(f"done: furthest {label} (idx {idx}) | milestones {tracker.first_turn} | tokens {tokens}", flush=True)


if __name__ == "__main__":
    main()

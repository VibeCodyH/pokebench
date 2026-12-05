#!/usr/bin/env python3
"""Shared TAB prompt, action schema, and state/map formatting helpers for PokéBench.

All runs go through `run_benchmark.py` (or `./run.sh <model-key>`). This module keeps
the TAB prompt template and pure helpers imported by `run_benchmark.py`, `categories.py`,
`providers.py`, and the subscription probes; its standalone CLI runner was retired to
prevent summary/loop drift.
"""
import base64
import hashlib
import io
import json
import os

import requests
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS_DIR = os.path.join(HERE, "runs")

SYSTEM = """__IDENTITY__ You get the game state read from RAM, an ASCII walkability map, and a screenshot. The game keeps running in real time between turns (NPCs move, animations finish), so the screenshot is a moment in time; each turn only 1-6 button presses happen.

How the game works: overworld movement is one tile per walk_X. Talk to people/signs with press_a while facing them. DOORS, STAIRS, and building entrances are WARP tiles: you trigger them by WALKING ONTO them, never with A (the one exception is an EXIT MAT inside a building, explained under Map reading). Enterable warp tiles are marked on the ASCII map (read from the game's own warp table and collision data): `D` = a door between inside and outside (a building's street entrance from the outside, or its exit mat from the inside), `S` = a warp to some OTHER map (stairs to another floor, a cave mouth, the far side of a gate house). A `.` is never a door. In menus and dialog, press_a advances/confirms, press_b cancels. a_until_dialog_end presses A through dialogue until the text box closes or a choice/menu appears (up to 100 presses); it does nothing when no text box is open. ★SCREEN TEXT below is exactly what is written on screen right now, read from the game's memory; dialogue a_until_dialog_end skipped past is quoted back to you in RECENT TURNS, with omitted lines counted if a quote is shortened. You cannot walk while a text box is open. The title/intro screens need press_start then press_a. Name entry (yours, then your rival's): move onto a preset name and press_a, or pick NEW NAME: on the letter grid walk_X moves the cursor, press_a types the highlighted letter, press_b deletes; to finish, move the cursor to the ED (end) tile at the bottom-right and press_a, or press_start to submit.

Map reading: the ASCII map is 10 columns (A-J) x 9 rows (1-9); you are @ at E5. The grid is a WINDOW that moves with you: E5 is always your current STATE position (x,y), so grid letters/rows are NOT world coordinates (column A = x-4, J = x+5; row 1 = y-4, row 9 = y+4) and E5 never disagrees with STATE. `.` walkable, `#` blocked, `D` door between inside and outside / `S` warp to another map. Outdoor doors and stairs trigger the moment you step onto them; an EXIT MAT inside a building (the `D` tiles on its edge wall) does not: standing on it, you walk once more INTO the wall behind it (down for a bottom-wall mat, up for a top-wall mat) to go through. `v` is a ledge: walk_down from the tile above it hops you over to the tile below; you can never go back up through it. ★MOVEMENT RULE: you can only step a direction if the tile IMMEDIATELY next to `@` in that direction is `.`, `D`, `S`, or (going down only) `v`. The ONE exception is the exit-mat step above: from a `D` mat you walk into the `#` wall behind it. up = row-1, down = row+1, left = col-1, right = col+1.

Overall goal: beat the game.

Available actions (strings, exactly): press_a, press_b, press_start, press_select, walk_up, walk_down, walk_left, walk_right, hold_a_30, wait_60, a_until_dialog_end.

Reply with JSON only:
{"thought": "<2-3 sentences: what you see, what you intend, why>",
 "actions": ["walk_up", "walk_up", "press_a"],
 "key_moment": "<optional: one line if something notable just happened (new town, badge, catch, starter)>",
 "notes": "<optional: rewrite your persistent notes (where you are, plan, lessons). Under 600 chars>"}
"""

ALLOWED = {"press_a", "press_b", "press_start", "press_select", "walk_up", "walk_down", "walk_left",
           "walk_right", "hold_a_30", "wait_60", "a_until_dialog_end"}
SCHEMA = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        # First line of defence against a name outside ALLOWED, and only that: MEASURED
        # 2026-09-22, Ollama accepts this schema and then ignores the enum -- qwen3:8b asked for
        # press_down returned press_down. So the enum is worth sending, because a backend that
        # does enforce it never emits a bad name, but the runner's own rejection is what actually
        # holds the line. Do not remove that check on the strength of this one.
        # Sorted so the schema is byte-stable across runs -- a set's order is not, and this goes
        # into the request every turn.
        "actions": {"type": "array", "items": {"type": "string", "enum": sorted(ALLOWED)}},
        "key_moment": {"type": "string"},
        "notes": {"type": "string"},
    },
    "required": ["thought", "actions"],
}

# Provenance (BENCHMARK-SPEC.md §2b — same prompt, same rules, public receipts).
# v22 = STATE no longer reports the starter-preview dex count as owned, and an action outside
#       ALLOWED is rejected instead of silently dropped from the batch
# v21 = STATE says "none loaded yet" on the title/intro instead of Red's House 2F (3,6)
# v20 = door rule no longer contradicts the exit-mat rule
# v19 = map shows raw walkability, no reachability flood-fill
# v18 = truthful warp/UI/party/feedback
PROMPT_VERSION = "v22"
# 3 = FireRed's buttons wait until the game listens again (2026-12-21). It lowers FireRed turn counts, so v2 and v3
# FireRed runs do not share a record. Red's buttons did not change.
HARNESS_VERSION = 3
NUM_CTX = 65536
TEMPERATURE = 0.6
PROMPT_SHA = hashlib.sha256(SYSTEM.encode()).hexdigest()[:16]  # hashes the __IDENTITY__ template: name-independent "prompt design" fingerprint, stable across models

# The opening identity sentence is the ONLY model-specific part of the prompt. Same framing for
# every model so runs stay comparable; only the name changes ("Name only" per Cody, 2026-09-09).
IDENTITY_SENTENCES = {
    "qwen": "You are Qwen, a local AI playing Pokémon Red live on stream.",
}
ANTHROPIC_DISPLAY = {  # model-id prefix -> on-prompt name
    "claude-haiku": "Claude Haiku",
    "claude-sonnet": "Claude Sonnet",
    "claude-opus": "Claude Opus",
}
GEMINI_DISPLAY = {"gemini-3.8": "Gemini 3.8 Flash", "gemini-3": "Gemini 3", "gemini-2.5": "Gemini 2.5"}


def resolve_identity(model: str, provider: str) -> str:
    if provider == "anthropic":
        name = next((v for k, v in ANTHROPIC_DISPLAY.items() if model.startswith(k)), None)
        if not name:  # unknown claude id: title-case the middle token, e.g. claude-foo-5 -> "Claude Foo"
            parts = model.split("-")
            name = "Claude " + (parts[1].capitalize() if len(parts) > 1 else model)
        return f"You are {name}, an AI playing Pokémon Red live on stream."
    if provider == "gemini":
        name = next((v for k, v in GEMINI_DISPLAY.items() if model.startswith(k)), None)
        if not name:  # unknown gemini id: e.g. gemini-3.8-flash -> "Gemini 3.8 Flash"
            toks = model.split("-")[1:]
            name = "Gemini " + " ".join(t.capitalize() for t in toks) if toks else "Gemini"
        return f"You are {name}, an AI playing Pokémon Red live on stream."
    return IDENTITY_SENTENCES.get("qwen")


def render_system(identity: str) -> str:
    return SYSTEM.replace("__IDENTITY__", identity)


def compact(state):
    p = state.get("player", {}) or {}
    party = [(f"{m.get('species') or m.get('nickname') or 'Pokémon'} (initializing)"
              if not m.get("level") or m.get("max_hp") == 0 else
              f"{m.get('nickname')}({m.get('species')}) L{m.get('level')} HP {m.get('hp')}/{m.get('max_hp')}"
             + (f" {m.get('status')}" if m.get('status') else "") + " moves " + ",".join(
                 mv.get("name") if isinstance(mv, dict) else str(mv) for mv in m.get("moves", [])))
             for m in state.get("party", []) or []]
    b = state.get("battle") or {}
    sm = state.get("map") or {}
    # Title screen / Oak's intro: RAM already holds Red's House 2F (3,6) but no map is loaded yet.
    # A run once cited that "location" as proof its save was corrupt, so say plainly there is none.
    where = (f"map: {sm.get('map_name')}  pos {p.get('position')}  facing {p.get('facing')}" if sm.get("loaded", True)
             else "map: none loaded yet (title screen or intro)  pos none")
    lines = [
        f"{where}  money {p.get('money')}  badges {p.get('badges')}",
        "party: " + ("; ".join(party) if party else "none"),
        "bag: " + (", ".join(f"{i.get('item')}x{i.get('quantity')}" for i in state.get("bag", []) or []) or "empty"),
        f"in_battle: {b.get('in_battle')}",
    ]
    if b.get("in_battle"):
        lines.append("battle: " + json.dumps({k: v for k, v in b.items() if k != "in_battle"})[:400])
    fl = state.get("flags") or {}
    in_bag = any("PARCEL" in str(i.get("item", "")).upper() for i in state.get("bag", []) or [])
    parcel = "in your bag" if in_bag else ("already delivered to Oak" if fl.get("has_oaks_parcel") else "not yet picked up")
    # The starter-pick screen sets the owned bits for the three starters plus Ivysaur to draw its
    # preview, then clears them (pokered engine/events/starter_dex.asm). Reporting "owned 4" with an
    # empty party told the model it had caught Pokemon it had never seen. Qualified rather than
    # silently zeroed so the log record, which is this string, still shows what the RAM said.
    owned = fl.get("pokedex_owned")
    owned_text = (f"0 (starter preview is showing {owned})"
                  if not party and isinstance(owned, int) and owned > 0 else owned)
    lines.append(f"flags: pokedex {fl.get('has_pokedex')}, parcel {parcel}, seen {fl.get('pokedex_seen')} owned {owned_text}")
    return "\n".join(lines)


def shrink_png(png_bytes: bytes) -> str:
    src = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    # Preserve native aspect ratio: 160x144 GB -> 480x432 (3x), 240x160 GBA -> 480x320 (2x).
    target = (480, 320) if src.width * 2 == src.height * 3 else (480, 432)
    im = src.resize(target, Image.NEAREST)
    buf = io.BytesIO(); im.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _extract_json(text: str) -> str:
    """Pull the JSON object out of a model text reply: strip a ```json fence, else slice first { .. last }.
    The caller's json.loads + parse-error path still guards anything this misses."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1] if "\n" in t else t
        t = t.rsplit("```", 1)[0].strip()
        if t.lower().startswith("json"):
            t = t[4:].strip()
    i, j = t.find("{"), t.rfind("}")
    return t[i:j + 1] if i != -1 and j > i else t


def event(server, typ, **kw):
    try:
        requests.post(f"{server}/event", json={"type": typ, **kw}, timeout=10)
    except Exception:
        pass


def build_map(state, warps=()):
    """Render the walkability grid straight from the collision RAM: `.` walkable, `#` blocked. No
    reachability flood-fill (2026-09-10 audit: it painted 292 walkable tiles as `#`, mostly Pewter City,
    because "no route inside this window" is not "blocked terrain"). Warp tiles (doors, stairs) from the
    game's warp table render as `D`/`S` (test run 4: a door shown as `.` cost ~95 turns of re-entering home)."""
    c = state.get("collision") or {}
    grid = c.get("walkable")
    cell = c.get("player_cell") or "E5"
    if not grid:
        return None
    rows, cols = len(grid), len(grid[0])
    pc = ord(cell[0].upper()) - ord("A"); pr = int(cell[1:]) - 1
    ids = c.get("tile_ids") or []
    ledge_down = set()
    if c.get("tileset") == 0 and ids:  # overworld tileset: 0x36/0x37 are the one-way ledge tiles you hop DOWN over
        for r in range(rows):
            for cc in range(cols):
                if r < len(ids) and cc < len(ids[r]) and ids[r][cc] in (0x36, 0x37):
                    ledge_down.add((r, cc))
    ppos = (state.get("player") or {}).get("position") or {}
    doors, stairs = set(), set()
    outdoors = c.get("tileset") == 0
    if ppos.get("x") is not None:
        for w in warps or ():
            wx, wy = w[0], w[1]
            dest = w[2] if len(w) > 2 else 0xFF
            cell_rc = (wy - ppos["y"] + pr, wx - ppos["x"] + pc)  # world -> window: @ sits at (pr, pc)
            # outdoors every warp is a building entrance (D); indoors only LAST_MAP (0xFF) leads back outside,
            # the rest are stairs/passages to another indoor map (S). Test run 6: stairs shown as D = 15-turn 1F<->2F loop.
            (doors if outdoors or dest == 0xFF else stairs).add(cell_rc)
    out = ["   " + " ".join(chr(ord("A")+x) for x in range(cols))]
    for r in range(rows):
        line = []
        for cc in range(cols):
            if (r, cc) == (pr, pc): line.append("@")
            elif (r, cc) in doors and grid[r][cc]: line.append("D")
            elif (r, cc) in stairs and grid[r][cc]: line.append("S")
            elif (r, cc) in ledge_down: line.append("v")
            elif grid[r][cc]: line.append(".")
            else: line.append("#")
        out.append(f"{r+1:2d} " + " ".join(line))
    out.append("@ you  . walkable  # blocked  D door (inside<->outside)  S warp to another map (stairs/cave/far side of a gate)  v ledge (hop DOWN over it; one-way)")
    out.append("up=row-1 down=row+1 left=col-1 right=col+1")
    return "\n".join(out)


def main():
    raise SystemExit(
        "qwen_red.py's standalone runner has been retired because it drifted from run_benchmark.py "
        "and stamped hardcoded model metadata onto summaries.\n"
        "Use the registry runner instead:\n"
        "  ./run.sh <model-key> [--run-name \"...\"]\n"
        "  python run_benchmark.py --model-key <model-key> [--run-name \"...\"]"
    )


if __name__ == "__main__":
    main()

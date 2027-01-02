"""FireRed v2 TAB prompt (draft frlg-tab1): Red's v22 TAB prompt rewritten for FireRed's map window,
symbols and goal. Pre-release: no board admits it.

What changed from Red v22, and why:
  - Screen and map: the GBA shows 15 x 10 tiles, and frlg_collision.py renders exactly that window, player at H5.
  - `N` marks people and objects (Poké Balls on a table are objects too); Red's map had no NPC symbol.
  - Ledges come in four directions (v ^ < >) in FireRed's tiles; Red only marked `v`.
  - Goal: Misty's Cascade Badge in Cerulean City, with the turn budget stated (Cody 2026-11-18: the TAB prompt
    names the goal so models plan their actions per turn).
  - Same action vocabulary as Red. FireRed's a_until_dialog_end reads the game's own text box state.
"""
import copy
import hashlib

from qwen_red import SCHEMA as _RED_TAB_SCHEMA

PROMPT_VERSION = "frlg-tab2"   # tab2: adds the one-line "intent" (the stream's headline for the turn)

SYSTEM = """__IDENTITY__ You get the game state read from RAM, an ASCII walkability map, and a screenshot. The game keeps running in real time between turns (NPCs move, animations finish), so the screenshot is a moment in time; each turn only 1-6 actions happen.

How the game works: overworld movement is one tile per walk_X. Talk to people and read signs with press_a while facing them. DOORS, STAIRS, and building entrances are WARP tiles: you trigger them by WALKING ONTO them, never with A (the one exception is an EXIT MAT inside a building, explained under Map reading). In menus and dialog, press_a advances/confirms, press_b cancels. a_until_dialog_end presses A through dialogue until the text box closes or a choice (like YES/NO) appears (up to 100 presses); it does nothing when no text box is open. ★SCREEN TEXT below is exactly what is written in the text box right now, read from the game's memory; dialogue a_until_dialog_end skipped past is quoted back to you in RECENT TURNS. You cannot walk while a text box is open. The title screen needs press_start then press_a. Name entry: press_a types the highlighted letter, press_b deletes, press_start moves the cursor to OK, and press_a on OK finishes.

Map reading: the ASCII map is the screen: 15 columns (A-O) x 10 rows (1-10), and you are @ at H5. The grid is a WINDOW that moves with you: H5 is always your current STATE position (x,y), so grid letters/rows are NOT world coordinates (column A = x-7, O = x+7; row 1 = y-4, row 10 = y+5). `.` walkable, `#` blocked, `N` a person or object (you cannot walk through it; face it and press_a to talk or interact), `D` a door between inside and outside, `S` a warp to another map (stairs to another floor, a cave mouth, the far side of a gate house). Outdoor doors and stairs trigger the moment you step onto them; an EXIT MAT inside a building (the `D` on its edge) does not: standing on it, you walk once more INTO the wall behind it to go through. `v ^ < >` are ledges: you can only hop over a ledge in the direction it points (walk_down over `v`), and never back. ★MOVEMENT RULE: you can only step a direction if the tile IMMEDIATELY next to `@` in that direction is `.`, `D`, `S`, or a ledge pointing that way. The ONE exception is the exit-mat step above. up = row-1, down = row+1, left = col-1, right = col+1.

Goal: win the Cascade Badge from Misty in Cerulean City. You have 1000 turns. Your score is the number of turns you use, fewer is better, and every message tells you the turn number and your turn budget. Turns are what you spend, not actions, so plan each turn's actions to get as much done as you safely can. The run ends by itself when the harness reads the badge from the game's memory; until then keep playing.

Available actions (strings, exactly): press_a, press_b, press_start, press_select, walk_up, walk_down, walk_left, walk_right, hold_a_30, wait_60, a_until_dialog_end.

Reply with JSON only:
{"intent": "<one short line, under 60 characters: what you are doing right now, e.g. Walking to the Pewter Gym door>",
 "thought": "<2-3 sentences: what you see, what you intend, why>",
 "actions": ["walk_up", "walk_up", "press_a"],
 "key_moment": "<optional: one line if something notable just happened (new town, badge, catch, starter)>",
 "notes": "<optional: rewrite your persistent notes (where you are, plan, lessons). Under 600 chars>"}
"""

PROMPT_SHA = hashlib.sha256(SYSTEM.encode()).hexdigest()[:16]

# Red's TAB schema plus the required one-line intent, shown big on the v2 stream above the full thought.
SCHEMA = copy.deepcopy(_RED_TAB_SCHEMA)
SCHEMA["properties"] = {"intent": {"type": "string"}, **SCHEMA["properties"]}
SCHEMA["required"] = ["intent", *SCHEMA["required"]]

"""RVB category (issue #102): screenshot in, eight buttons out, nothing the harness observed.

The TAB tests here are the drift guard for the original board: the request the model gets must
read exactly as it did before categories existed.
"""
import base64
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import categories
import providers
import qwen_red
import run_benchmark as runner

sys_path_site = str(Path(runner.HERE) / "site")
import sys  # noqa: E402
if sys_path_site not in sys.path:
    sys.path.insert(0, sys_path_site)
import build_runs  # noqa: E402


POSE = {"map_id": 2, "map_name": "Pewter City", "pos": [10, 16], "ui": False}
LEAKS = ("Pewter City", "(10,16)", "STATE", "WALKABILITY", "SCREEN TEXT", "blocked", "MAP CHANGED",
         "no movement", "said:", "map_id", "RAM")


def frame(**flags):
    image = io.BytesIO()
    Image.new("RGB", (160, 144), "red").save(image, "PNG")
    return {"state": {"map": {"map_id": 2, "map_name": "Pewter City"},
                      "player": {"position": {"x": 10, "y": 16}},
                      "collision": {"walkable": [[True] * 10 for _ in range(9)],
                                    "tile_ids": [[1] * 10 for _ in range(9)], "tileset": 9}},
            "screenshot_b64": base64.b64encode(image.getvalue()).decode(), "screen_text": "PROF.OAK: Hello!",
            "warps": [[4, 0, 51]], "dialog_open": False, "menu_open": False,
            "in_battle": False, "settle": "cleared", **flags}


class RunFixture(unittest.TestCase):
    def play(self, plans, category="rvb", budget=None, provider_name="ollama", steps_for=None, record=None,
             fail_actions_on_post=None, interrupt_on_post=None, rvb_goal="game"):
        """Drive runner.run with scripted plans. A plan may be an Exception to fail that call.
        Returns (log rows, artifact dir, provider mock, posted action lists)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        provider = Mock()
        provider.chat.side_effect = [p if isinstance(p, Exception) else (p, "", {"prompt": 1, "completion": 1})
                                     for p in plans]
        posted = []
        fr = frame()

        def get(url, **kwargs):
            return Mock(json=lambda: fr if url.endswith("/frame") else {"state": "running"})

        def post(url, **kwargs):
            if url.endswith("/action/traced"):
                actions = kwargs["json"]["actions"]
                posted.append(actions)
                if fail_actions_on_post == len(posted):
                    raise RuntimeError("server went away mid-batch")
                if interrupt_on_post == len(posted):
                    raise KeyboardInterrupt
                steps = steps_for(actions) if steps_for else [
                    {"action": a, "before": POSE, "after": POSE} for a in actions]
                return Mock(json=lambda: {"actions_executed": len(actions), "steps": steps,
                                          "state_after": fr["state"]}, raise_for_status=lambda: None)
            return Mock(json=lambda: {}, raise_for_status=lambda: None)

        model = {"key": "test", "api_model_id": "test", "provider": provider_name, "num_ctx": 65536, "think": "off"}
        good = sum(1 for p in plans if not isinstance(p, Exception))
        self.summary_kwargs = {}
        self.summary_args = ()
        self.interrupted = False

        def summary(*a, **k):
            self.summary_args = a
            self.summary_kwargs.update(k)

        with patch.multiple(runner, RUNS_DIR=tmp.name, harness_fingerprint=Mock(return_value=(None, None)),
                            record_milestones=Mock(side_effect=record) if record else Mock(return_value=False),
                            save_game=Mock(return_value=None), write_summary=Mock(side_effect=summary),
                            verify_fresh_game=Mock()), \
                patch.object(runner.requests, "get", side_effect=get), \
                patch.object(runner.requests, "post", side_effect=post), \
                patch.object(runner.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
            try:
                runner.run(model, provider, "http://unused", budget=budget or good, category=category,
                           rvb_goal=rvb_goal)
            except KeyboardInterrupt:
                self.interrupted = True
        artifact = next(Path(tmp.name).iterdir())
        rows = [json.loads(line) for line in (artifact / "log.jsonl").read_text().splitlines()]
        return rows, artifact, provider, posted


class RvbRequestTests(RunFixture):
    def test_model_sees_screenshot_and_its_own_words_only(self):
        rows, _, provider, _ = self.play([
            {"thought": "A title screen. Start, then A.", "actions": ["start", "a"]},
            {"thought": "Text. Press A.", "actions": ["a"]},
        ])
        first, second = provider.chat.call_args_list
        system, user, img, schema, _ = second.args
        for leak in LEAKS:
            self.assertNotIn(leak, system, leak)
            self.assertNotIn(leak, user, leak)
        self.assertNotIn("PROF.OAK", user)                       # screen text read from RAM never reaches it
        self.assertIn("turn 1: A title screen. Start, then A. -> pressed [start a]", user)
        self.assertIn("YOUR NOTES:\n(no notes yet)", user)
        self.assertEqual(schema["properties"]["actions"]["items"]["enum"], sorted(categories.RVB_BUTTONS))
        self.assertNotIn("maxItems", schema["properties"]["actions"])  # the runner holds the cap, not the backend
        self.assertTrue(base64.b64decode(img))
        self.assertIn("Buttons (strings, exactly): up, down, left, right, a, b, start, select.", system)
        self.assertNotIn("a_until_dialog_end", system)
        self.assertNotIn("walk_", system)
        # receipts: the exact text the model got, and the harness's own account, both in the log
        self.assertEqual(rows[1]["user_message"], user)
        self.assertEqual(rows[0]["category"], "rvb")
        self.assertIn("Pewter City", rows[0]["feedback"])
        self.assertEqual(rows[0]["screen_text"], "PROF.OAK: Hello!")

    def test_brock_goal_adds_the_clock_and_records_rvb2(self):
        rows, _, provider, _ = self.play([
            {"thought": "Title screen.", "actions": ["start"]},
            {"thought": "Oak talking.", "actions": ["a"]},
        ], rvb_goal="brock")
        system, user, _, _, _ = provider.chat.call_args_list[1].args
        self.assertIn("Boulder Badge from Brock in Pewter City", system)
        self.assertNotIn("beat the game", system)
        self.assertTrue(user.startswith("TURN 2 OF 2.\n\nYOUR NOTES:"), user[:40])
        self.assertTrue(rows[0]["user_message"].startswith("TURN 1 OF 2."))
        for leak in LEAKS:
            self.assertNotIn(leak, user, leak)
            if leak != "Pewter City":  # the goal names the town on purpose; nothing observed does
                self.assertNotIn(leak, system, leak)
        cat = self.summary_kwargs["category"]
        self.assertEqual((cat.id, cat.prompt_version), ("rvb", "rvb2"))
        self.assertNotEqual(cat.prompt_sha, categories.RVB_PROMPT_SHA)
        # the default goal is untouched: no clock, rvb1 provenance
        rows, _, provider, _ = self.play([{"thought": "t", "actions": ["a"]}])
        self.assertTrue(provider.chat.call_args.args[1].startswith("YOUR NOTES:"))
        self.assertEqual(self.summary_kwargs["category"].prompt_version, "rvb1")

    def test_every_told_goal_gets_the_clock(self):
        for goal in ("brock", "brock-finish"):
            rows, _, provider, _ = self.play([{"thought": "t", "actions": ["a"]}], rvb_goal=goal)
            self.assertTrue(provider.chat.call_args.args[1].startswith("TURN 1 OF 1."), goal)

    def test_nothing_the_harness_saw_reaches_any_message_even_with_poisoned_feedback(self):
        # Steps that would make TAB's feedback line talk: a transcript, a blocked walk, a map
        # change, an action error. None of it may appear in any RVB system/user message.
        def steps_for(actions):
            moved = {"map_id": 51, "map_name": "Viridian Forest", "pos": [1, 2], "ui": False}
            return [{"action": actions[0], "before": POSE, "after": POSE, "dialog": None, "said": "PROF.OAK: Hello!"},
                    {"action": "a", "before": POSE, "after": POSE,
                     "dialog": {"presses": 12, "stop_reason": "closed", "text": ["OAK: Your very own", "POKéMON legend"]}},
                    {"action": "up", "before": POSE, "after": moved},
                    {"action": "b", "error": "Unknown action format: b"}]
        rows, _, provider, _ = self.play([
            {"thought": "t1", "actions": ["a", "a", "up", "b"]},
            {"thought": "t2", "actions": ["a", "a", "up", "b"]},
            {"thought": "t3", "actions": ["a"]},
        ], steps_for=steps_for)
        poison = LEAKS + ("PROF.OAK", "Viridian", "legend", "Unknown action", "error", "dialog", "x12", "51")
        for call in provider.chat.call_args_list:
            for text in (call.args[0], call.args[1]):
                for leak in poison:
                    self.assertNotIn(leak, text, leak)
        self.assertIn("turn 2: t2 -> pressed [a a up b]", provider.chat.call_args_list[2].args[1])
        # the harness kept its own account in the receipts
        self.assertIn("Viridian Forest", rows[0]["feedback"])
        self.assertIn("action error", rows[0]["feedback"])

    def test_macros_unknown_names_and_overlong_plans_retry_without_a_press(self):
        rows, _, _, posted = self.play([
            {"thought": "", "actions": ["walk_up"]},
            {"thought": "", "actions": ["press_a"]},
            {"thought": "", "actions": ["jump"]},
            {"thought": "", "actions": ["a"] * 7},
            {"thought": "", "actions": "a"},
            {"thought": "ok", "actions": ["up", "up", "a"]},
        ], budget=1)
        self.assertEqual(posted, [["up", "up", "a"]])
        rejected = [r for r in rows if r.get("turn_not_counted")]
        self.assertEqual(len(rejected), 5)
        self.assertIn("outside the allowed set", rejected[0]["model_error"])
        self.assertIn("limit is 6", rejected[3]["model_error"])
        self.assertIn("must be a list", rejected[4]["model_error"])
        self.assertEqual(rows[-1]["plan"]["actions"], ["up", "up", "a"])
        # every failed attempt carries the exact request it failed on, and its category
        for row in rejected:
            self.assertEqual(row["category"], "rvb")
            self.assertEqual(row["user_message"], rows[-1]["user_message"])  # same turn, same request

    def test_uppercase_button_names_are_rejected_not_normalized(self):
        rows, _, _, posted = self.play([{"thought": "", "actions": ["UP"]}, {"thought": "", "actions": ["up"]}], budget=1)
        self.assertEqual(posted, [["up"]])
        self.assertIn("'UP'", rows[0]["model_error"])

    def test_empty_plan_spends_the_turn_with_zero_presses(self):
        rows, _, _, posted = self.play([{"thought": "waiting", "actions": []}])
        self.assertEqual(posted, [[]])
        self.assertEqual(len(rows), 1)
        self.assertNotIn("wait_60", json.dumps(rows))
        self.assertEqual(rows[0]["feedback"].split(" did ")[1][:2], "[]")

    def test_notes_are_uncapped_and_shown_back_and_blank_does_not_clear(self):
        book = "chapter " * 300  # 2,400 chars: TAB would cut this at 600
        rows, artifact, provider, _ = self.play([
            {"thought": "t1", "actions": ["a"], "notes": book},
            {"thought": "t2", "actions": ["a"], "notes": ""},
            {"thought": "t3", "actions": ["a"], "notes": "  \n "},
            {"thought": "t4", "actions": ["a"]},
        ])
        self.assertEqual((artifact / "notes.md").read_text(), book)
        for call in provider.chat.call_args_list[1:]:
            self.assertIn(book, call.args[1])
        self.assertNotIn("notes_dropped_chars", rows[0])

    def test_oversized_notes_show_their_head_with_a_marker_and_stay_whole_on_disk(self):
        tome = "".join(f"line {i}\n" for i in range(60_000))  # ~650k chars, far past a 65k-token context
        rows, artifact, provider, _ = self.play([
            {"thought": "t1", "actions": ["a"], "notes": tome},
            {"thought": "t2", "actions": ["a"]},
        ])
        self.assertEqual((artifact / "notes.md").read_text(), tome)
        user = provider.chat.call_args_list[1].args[1]
        self.assertIn("line 0\nline 1\n", user)
        self.assertNotIn("line 59999", user)
        self.assertIn("only the first", user)
        self.assertIn("The full file is kept on disk", user)
        self.assertLess(len(user), 65536 * 4)
        self.assertGreater(rows[1]["notes_dropped_chars"], 400_000)
        self.assertEqual(rows[1]["user_message"], user)

    def test_history_is_trimmed_to_context_without_a_milestone_anchor(self):
        with patch.object(runner, "milestone_anchor_turn", side_effect=AssertionError("anchor must not be consulted in RVB")):
            rows, _, provider, _ = self.play([
                {"thought": "x" * 400_000, "actions": ["a"]},
                {"thought": "short", "actions": ["b"]},
            ])
        user = provider.chat.call_args_list[1].args[1]
        self.assertNotIn("x" * 1000, user)       # the oversized entry did not fit the 65k context
        self.assertIn("(none yet)", user)

    def test_presses_are_counted_per_turn_and_credited_at_the_press_that_hit_the_milestone(self):
        # record_milestones call order per turn: pre-turn, then one per step with a map_id, then post-turn.
        # Turn 2 has four steps; the milestone lands on its FIRST step, so it is credited at 2 + 1, not 2 + 4.
        hits = iter([False, False, False, False, False, True])
        tracker_first = {}

        def record(server, tracker, state, turn, epoch=None):
            if next(hits, False):
                tracker.first_turn.setdefault("route_1", turn)
            return False

        with patch.object(runner, "MilestoneTracker", return_value=Mock(first_turn=tracker_first)):
            rows, _, _, _ = self.play([
                {"thought": "", "actions": ["start", "a"]},
                {"thought": "", "actions": ["up", "up", "up", "a"]},
            ], record=record)
        self.assertEqual([r["presses"] for r in rows], [2, 4])
        self.assertEqual([r["presses_total"] for r in rows], [2, 6])
        self.assertEqual(self.summary_kwargs["milestone_presses"], {"route_1": 3})
        self.assertEqual(self.summary_kwargs["presses_used"], 6)
        self.assertTrue(self.summary_kwargs["presses_exact"])
        self.assertEqual(self.summary_kwargs["category"].id, "rvb")

    def test_interrupt_during_a_milestone_post_keeps_the_completed_turn(self):
        # The turn's log row, notes and turn count are persisted before any milestone is posted.
        calls = {"n": 0}

        def record(server, tracker, state, turn, epoch=None):
            calls["n"] += 1
            if calls["n"] == 2:          # first per-step map check of turn 1, after the action succeeded
                tracker.first_turn.setdefault("left_house", turn)   # the tracker updates, then the POST dies
                raise KeyboardInterrupt
            return False

        for category in ("rvb", "tab"):
            with self.subTest(category=category):
                plan = {"thought": "go", "actions": ["up"] * 6 if category == "rvb" else ["walk_up"] * 6, "notes": "kept"}
                calls["n"] = 0
                rows, artifact, _, posted = self.play([plan], category=category, record=record)
                self.assertTrue(self.interrupted)
                self.assertEqual(len(posted), 1)
                self.assertEqual(len(rows), 1)
                self.assertEqual((artifact / "notes.md").read_text(), "kept")
                self.assertEqual(self.summary_args[6], 1)          # turns_used
                self.assertEqual(self.summary_kwargs["presses_used"], 6)
                self.assertTrue(self.summary_kwargs["presses_exact"])
                self.assertEqual(self.summary_kwargs["milestone_presses"], {"left_house": 1})  # credited at press 1

    def test_interrupt_with_an_action_in_flight_marks_presses_inexact(self):
        for category in ("rvb", "tab"):
            with self.subTest(category=category):
                plan = {"thought": "", "actions": ["a"] if category == "rvb" else ["press_a"]}
                rows, _, _, _ = self.play([plan, plan], category=category, interrupt_on_post=2)
                self.assertTrue(self.interrupted)
                self.assertEqual(len(rows), 1)
                self.assertEqual(self.summary_kwargs["presses_used"], 1)
                self.assertFalse(self.summary_kwargs["presses_exact"])

    def test_context_rejection_shrinks_the_notes_view_and_the_retry_fits(self):
        digits = "".join(str(i) for i in range(70_000))   # ~340k chars of numbers; tokenizes far worse than prose
        err = RuntimeError("prompt is too long: 184672 tokens > 65536 maximum context length")
        rows, artifact, provider, posted = self.play([
            {"thought": "t1", "actions": ["a"], "notes": digits},
            err,                                           # turn 2, first attempt: provider rejects the size
            {"thought": "t2", "actions": ["b"]},           # turn 2, retry
        ])
        self.assertEqual(posted, [["a"], ["b"]])
        first, retry = provider.chat.call_args_list[1].args[1], provider.chat.call_args_list[2].args[1]
        self.assertLess(len(retry), len(first) * 0.6)
        self.assertIn("only the first", retry)
        self.assertEqual((artifact / "notes.md").read_text(), digits)
        failed = [r for r in rows if r.get("turn_not_counted")]
        self.assertEqual(failed[0]["notes_view_scale"], 0.5)
        self.assertEqual(failed[0]["user_message"], first)

    def test_a_non_retryable_400_for_request_size_still_retries_after_shrinking(self):
        # The ChatGPT/OpenAI adapters mark every HTTP 400 non-retryable; a context overflow is the
        # one 400 the runner can fix itself, so it must not abort the run.
        err = RuntimeError("HTTP 400: context_length_exceeded")
        err.non_retryable = True
        err.response = Mock(status_code=400, text='{"error": {"code": "context_length_exceeded"}}')
        rows, _, _, posted = self.play([
            {"thought": "t1", "actions": ["a"], "notes": "0123456789" * 40_000},
            err,
            {"thought": "t2", "actions": ["b"]},
        ])
        self.assertEqual(posted, [["a"], ["b"]])
        self.assertEqual(len([r for r in rows if r.get("turn_not_counted")]), 1)

    def test_output_truncation_does_not_shrink_the_input(self):
        err = RuntimeError("Anthropic returned no complete plan: max_tokens")
        rows, _, provider, posted = self.play([
            {"thought": "t1", "actions": ["a"], "notes": "steady notes"},
            err,
            {"thought": "t2", "actions": ["b"]},
        ])
        self.assertEqual(posted, [["a"], ["b"]])
        failed = [r for r in rows if r.get("turn_not_counted")][0]
        self.assertNotIn("notes_view_scale", failed)
        self.assertEqual(provider.chat.call_args_list[1].args[1], provider.chat.call_args_list[2].args[1])

    def test_a_failed_action_call_makes_the_press_count_a_floor_not_a_zero(self):
        rows, _, _, _ = self.play([
            {"thought": "", "actions": ["a", "a"]},
            {"thought": "", "actions": ["up"]},
            {"thought": "", "actions": ["b"]},
        ], fail_actions_on_post=2)
        self.assertEqual([r["presses"] for r in rows], [2, None, 1])
        self.assertEqual([r["presses_total"] for r in rows], [2, 2, 3])
        self.assertIn("action error", rows[1]["result"])
        self.assertEqual(self.summary_kwargs["presses_used"], 3)
        self.assertFalse(self.summary_kwargs["presses_exact"])

    def test_jev_is_refused(self):
        with self.assertRaises(ValueError):
            self.play([{"thought": "", "actions": ["a"]}], provider_name="jev")


class TabUnchangedTests(RunFixture):
    def test_tab_request_and_fallbacks_read_as_before(self):
        long_notes = "n" * 700
        rows, artifact, provider, posted = self.play([
            {"thought": "go", "actions": ["walk_up"] * 8, "notes": long_notes},
            {"thought": "idle", "actions": []},
        ], category="tab")
        system, user, _, schema, _ = provider.chat.call_args_list[1].args
        self.assertEqual(system, qwen_red.render_system("You are Qwen, a local AI playing Pokémon Red live on stream."))
        self.assertIs(schema, qwen_red.SCHEMA)
        # The whole legacy request, assembled by hand from the pre-category formula.
        state = frame()["state"]
        expected = ("NOTES:\n" + "n" * 600 + "\n\nRECENT TURNS:\n"
                    "turn 1: Pewter City (10,16) did [walk_up walk_up walk_up walk_up walk_up walk_up] -> Pewter City (10,16)"
                    " (no movement) blocked walks: walk_up x6"
                    f"\n\nSTATE:\n{qwen_red.compact(state)}\n\nSCREEN TEXT (words on screen right now):\nPROF.OAK: Hello!"
                    "\n\nWALKABILITY MAP (you are @ at E5):\n(map hidden while text is on screen)"
                    "\n\nThe screenshot is attached. Take your turn.")
        self.assertEqual(user, expected)
        self.assertEqual(posted, [["walk_up"] * 6, ["wait_60"]])
        self.assertEqual((artifact / "notes.md").read_text(), "n" * 600)
        self.assertEqual(rows[0]["category"], "tab")
        self.assertEqual(rows[0]["user_message"], provider.chat.call_args_list[0].args[1])
        self.assertEqual([r["presses"] for r in rows], [6, 0])   # wait_60 presses nothing

    def test_presses_in_counts_real_button_presses(self):
        steps = [{"action": "a_until_dialog_end", "dialog": {"presses": 37, "stop_reason": "closed"}},
                 {"action": "wait_60"}, {"action": "hold_a_30"}, {"action": "walk_up"},
                 {"action": "press_a", "error": "Unknown action format: press_a"}, {"action": "up"}]
        self.assertEqual(runner.presses_in(steps), 40)

    def test_rvb_schema_survives_provider_translation(self):
        for name in ("openai", "google", "anthropic"):
            with self.subTest(provider=name):
                schema = providers._schema_for(categories.RVB_SCHEMA, name)
                actions = schema["properties"]["actions"]
                self.assertEqual(actions["items"]["enum"], sorted(categories.RVB_BUTTONS))
                self.assertNotIn("maxItems", actions)
                self.assertNotIn("minItems", actions)
        strict = providers._schema_for(categories.RVB_SCHEMA, "openai")
        self.assertIn("notes", strict["required"])  # strict mode forces the field: blank must not clear notes
        self.assertEqual(categories.RVB_SCHEMA["required"], ["thought", "actions"])  # caller's copy untouched

    def test_calibration_runs_never_reach_the_board(self):
        with tempfile.TemporaryDirectory() as root:
            base = {"furthest_index": 3, "turns_used": 1000, "budget_turns": 1000, "termination_reason": "budget",
                    "prompt_version": "v22", "furthest_key": "route_1", "milestones": []}
            for name, extra in (("scored", {}), ("pilot", {"calibration": True}),
                                ("rvb-pilot", {"calibration": True, "prompt_version": "rvb1", "category": "rvb"})):
                d = Path(root, "runs", name)
                d.mkdir(parents=True)
                (d / "summary.json").write_text(json.dumps({**base, **extra, "run_id": name}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                build_runs.main(root)
            board = json.loads(Path(root, "site", "runs.json").read_text())
            self.assertEqual([r["run_id"] for r in board], ["scored"])
            self.assertIn("2 calibration runs excluded", out.getvalue())

    def test_board_admits_and_ranks_each_category_on_its_own(self):
        brock = [{"key": "beat_brock", "turn": 400}]
        with tempfile.TemporaryDirectory() as root:
            base = {"furthest_index": 3, "turns_used": 1000, "budget_turns": 1000, "termination_reason": "budget",
                    "furthest_key": "viridian_city", "milestones": [{"key": "viridian_city", "turn": 90}]}
            for name, extra in (
                    ("tab-old", {"prompt_version": "v21"}),  # predates category: reads as TAB
                    ("tab-winner", {"prompt_version": "v22", "category": "tab", "furthest_index": 9,
                                    "furthest_key": "beat_brock", "milestones": [{"key": "beat_brock", "turn": 500}],
                                    "termination_reason": "beat_brock", "turns_used": 500}),
                    ("rvb-scored", {"prompt_version": "rvb4", "category": "rvb"}),
                    ("rvb-winner", {"prompt_version": "rvb4", "category": "rvb", "furthest_index": 9,
                                    "furthest_key": "beat_brock", "milestones": brock,
                                    "termination_reason": "beat_brock", "turns_used": 400}),
                    ("rvb-below-floor", {"prompt_version": "rvb3", "category": "rvb"}),
                    ("tab-prompt-on-rvb", {"prompt_version": "v21", "category": "rvb"}),
                    ("rvb-prompt-no-category", {"prompt_version": "rvb4"}),
                    ("unknown-category", {"prompt_version": "v21", "category": "speedrun"}),
                    ("malformed-category-list", {"prompt_version": "rvb4", "category": ["rvb"]}),
                    ("malformed-category-empty-list", {"prompt_version": "v22", "category": []}),
                    ("malformed-category-null", {"prompt_version": "v22", "category": None}),
                    ("malformed-category-empty-str", {"prompt_version": "v22", "category": ""}),
                    ("malformed-category-dict", {"prompt_version": "v22", "category": {}})):
                d = Path(root, "runs", name)
                d.mkdir(parents=True)
                (d / "summary.json").write_text(json.dumps({**base, **extra, "run_id": name}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                build_runs.main(root)
            board = json.loads(Path(root, "site", "runs.json").read_text())
            self.assertEqual([(r["run_id"], r["category"]) for r in board],
                             [("tab-winner", "tab"), ("tab-old", "tab"), ("rvb-winner", "rvb"), ("rvb-scored", "rvb")])
            self.assertIn("2 TAB, 2 RVB", out.getvalue())
            self.assertIn("1 legacy runs", out.getvalue())
            self.assertIn("8 with a category and prompt version that do not match", out.getvalue())

    def test_board_ranks_firered_runs_on_their_own_board(self):
        with tempfile.TemporaryDirectory() as root:
            base = {"category": "frlg-tab", "prompt_version": "frlg-tab2", "harness_version": 2, "budget_turns": 1000,
                    "furthest_index": 11, "furthest_key": "beat_misty", "termination_reason": "beat_misty"}
            misty = lambda turn: {"turns_used": turn, "milestones": [{"key": "beat_misty", "turn": turn}]}  # noqa: E731
            for name, extra in (
                    ("neon", misty(718)), ("opus", misty(698)),
                    ("qwen", {"turns_used": 1000, "furthest_index": 3, "furthest_key": "viridian_city",
                              "termination_reason": "budget", "milestones": [{"key": "viridian_city", "turn": 739}]}),
                    ("fixed-buttons", {**misty(500), "harness_version": 3}),  # listed, and tagged on the page
                    ("next-harness", {**misty(400), "harness_version": 4}),
                    ("old-prompt", {**misty(600), "prompt_version": "frlg-tab1"}),
                    ("stopped", {**misty(650), "termination_reason": "stopped"}),
                    ("no-category", {**misty(640), "category": None}),
                    ("red-prompt", {**misty(630), "prompt_version": "v22"})):
                d = Path(root, "runs", name)
                d.mkdir(parents=True)
                (d / "summary.json").write_text(json.dumps({**base, **extra, "run_id": name}))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                build_runs.main(root)
            board = json.loads(Path(root, "site", "runs.json").read_text())
            self.assertEqual([r["run_id"] for r in board], ["fixed-buttons", "opus", "neon", "qwen"])
            self.assertIn("0 TAB, 0 RVB, 4 FRLG-TAB", out.getvalue())
            self.assertIn("2 with a category and prompt version that do not match", out.getvalue())
            self.assertIn("1 on another harness version", out.getvalue())

    def test_summary_provenance_per_category(self):
        tracker = Mock(summary=Mock(return_value={"furthest_label": "Left the house", "furthest_index": 0}))
        provider = Mock(cost=Mock(return_value=0.0), max_tokens=None, route=None)
        model = {"key": "k", "api_model_id": "m", "provider": "ollama", "family": "f", "think": "high",
                 "num_ctx": 1, "temperature": 0.6}
        for category, version, allowed, extra in (
                (None, qwen_red.PROMPT_VERSION, sorted(qwen_red.ALLOWED), {}),
                (categories.CATEGORIES["tab"], qwen_red.PROMPT_VERSION, sorted(qwen_red.ALLOWED), {}),
                (categories.CATEGORIES["rvb"], "rvb1", sorted(categories.RVB_BUTTONS), {"calibration": True})):
            with self.subTest(category=getattr(category, "id", None)), tempfile.TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()):
                runner.write_summary(tmp, "rid", model, provider, "run", tracker, 1, 1000,
                                     {"prompt": 1, "completion": 1}, 1.0, "", None,
                                     category=category, calibration=bool(extra),
                                     presses_used=41, milestone_presses={"left_house": 9})
                summary = json.loads(Path(tmp, "summary.json").read_text())
                self.assertEqual(summary["presses_used"], 41)
                self.assertEqual(summary["milestone_presses"], {"left_house": 9})
                self.assertEqual(summary["category"], getattr(category, "id", "tab"))
                self.assertEqual(summary["prompt_version"], version)
                self.assertEqual(summary["allowed_actions"], allowed)
                self.assertEqual(summary.get("calibration"), extra.get("calibration"))
                if category is None or category.id == "tab":
                    self.assertEqual(summary["prompt_sha"], qwen_red.PROMPT_SHA)
                else:
                    self.assertEqual(summary["prompt_sha"], categories.RVB_PROMPT_SHA)
                    self.assertNotEqual(summary["prompt_sha"], qwen_red.PROMPT_SHA)


class CategoryConstantsTests(unittest.TestCase):
    def test_tab_is_the_legacy_prompt_byte_for_byte(self):
        tab = categories.CATEGORIES["tab"]
        self.assertEqual(tab.system, qwen_red.SYSTEM)
        self.assertEqual(tab.prompt_version, qwen_red.PROMPT_VERSION)
        self.assertEqual(tab.prompt_sha, qwen_red.PROMPT_SHA)
        self.assertEqual(tab.allowed, frozenset(qwen_red.ALLOWED))
        self.assertIs(tab.schema, qwen_red.SCHEMA)

    def test_rvb_prompt_has_no_game_help(self):
        for goal in categories.RVB_GOALS:
            system = categories.rvb_category(goal).system
            for word in ("map", "RAM", "door", "warp", "walk_", "dialog", "menu", "a_until", "600"):
                self.assertNotIn(word, system, (goal, word))
            self.assertIn("__IDENTITY__", system)
        self.assertEqual(categories.RVB_PROMPT_VERSION, "rvb1")
        self.assertEqual(len(categories.RVB_PROMPT_SHA), 16)

    def test_rvb1_is_pinned_to_the_prompt_calibration_run_1_played(self):
        rvb1 = categories.rvb_category("game")
        self.assertEqual(rvb1.prompt_sha, "e571ee1b9d81f408")
        self.assertEqual((rvb1.system, rvb1.prompt_version), (categories.RVB_SYSTEM, "rvb1"))
        self.assertEqual(categories.CATEGORIES["rvb"].prompt_sha, rvb1.prompt_sha)

    def test_rvb2_and_rvb3_change_only_the_goal_line(self):
        for goal, version in (("brock", "rvb2"), ("brock-finish", "rvb3")):
            cat = categories.rvb_category(goal)
            self.assertEqual(cat.prompt_version, version)
            self.assertIn("Boulder Badge from Brock in Pewter City", cat.system)
            self.assertEqual(cat.system.replace(categories.RVB_GOALS[goal], categories.RVB_GOALS["game"]),
                             categories.RVB_SYSTEM)
            self.assertNotEqual(cat.prompt_sha, categories.RVB_PROMPT_SHA)
        # rvb2 is pinned too: calibration run 2 played it
        self.assertEqual(categories.rvb_category("brock").prompt_sha, "aedcd09f96b41802")
        # rvb3 = rvb2 + the finish-line sentence, nothing else
        self.assertTrue(categories.RVB_GOALS["brock-finish"].startswith(categories.RVB_GOALS["brock"]))
        self.assertIn("keep playing", categories.RVB_GOALS["brock-finish"])

    def test_clock_is_a_prefix_and_nothing_else_moves(self):
        plain = categories.rvb_user_message("n", ["turn 1: x -> pressed [a]"])
        timed = categories.rvb_user_message("n", ["turn 1: x -> pressed [a]"], (57, 1000))
        self.assertEqual(timed, "TURN 57 OF 1000.\n\n" + plain)
        self.assertTrue(plain.startswith("YOUR NOTES:\nn\n\n"))


class RvbGoalDefaultTest(unittest.TestCase):
    def launch(self, *flags):
        with patch.object(runner, "load_model", return_value={"provider": "anthropic"}), \
                patch.object(runner, "make_provider"), patch.object(runner, "run") as run:
            runner.main(["--model-key", "m", *flags])
        return run.call_args.kwargs

    def test_tab_launch_without_a_goal_still_runs(self):
        self.assertEqual(self.launch()["category"], "tab")

    def test_rvb_launch_without_a_goal_plays_rvb4(self):
        self.assertEqual(self.launch("--category", "rvb")["rvb_goal"], "brock-finish-cached")
        self.assertEqual(self.launch("--category", "rvb", "--rvb-goal", "brock-finish")["rvb_goal"], "brock-finish")
        self.assertEqual(self.launch("--category", "rvb", "--rvb-goal", "game")["rvb_goal"], "game")

    def test_a_goal_on_a_tab_run_is_still_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.launch("--rvb-goal", "brock")

    def test_rvb4_launches_on_any_seat(self):
        self.assertEqual(self.launch("--category", "rvb", "--rvb-goal", "brock-finish-cached")["rvb_goal"],
                         "brock-finish-cached")


class Rvb4CacheLayoutTests(unittest.TestCase):
    RECENT = ["turn 1: I see Oak. -> pressed [a a]", "turn 2: Dialogue. -> pressed [a]",
              "turn 3: Stairs ahead. -> pressed [up up]"]

    def test_rvb4_is_rvb3_word_for_word_in_a_different_order(self):
        rvb3, rvb4 = categories.rvb_category("brock-finish"), categories.rvb_category("brock-finish-cached")
        self.assertEqual(rvb3.prompt_sha, "cb1c7c8e501ff0c9")          # rvb3 itself must not move
        # rvb4 = rvb3 plus exactly the two wording changes Anthropic's refusal filter needed
        self.assertEqual(rvb4.prompt_version, "rvb4")
        self.assertEqual(rvb4.system, rvb3.system.replace(*categories.RVB4_THOUGHT))
        self.assertNotEqual(rvb4.system, rvb3.system)
        self.assertNotEqual(rvb4.prompt_sha, rvb3.prompt_sha)
        self.assertTrue(rvb4.cached_layout)
        self.assertFalse(rvb3.cached_layout)
        old = categories.rvb_user_message("my notes", self.RECENT, (4, 1000))
        new = categories.rvb_user_parts("my notes", self.RECENT, (4, 1000))
        relabelled = old.replace("YOUR RECENT TURNS (what you thought and what you pressed):\n",
                                 categories.RVB4_HISTORY_HEADER)
        self.assertEqual(sorted(relabelled.split("\n")), sorted(str(new).split("\n")))
        self.assertTrue(str(new).startswith("YOUR RECENT TURNS"))
        self.assertTrue(str(new).endswith("The screenshot is attached. Take your turn."))
        self.assertEqual("".join(new.cache_blocks) + new.tail, str(new))

    def test_each_turn_extends_the_last_turns_cached_prefix(self):
        # The whole point: turn N+1's blocks start with turn N's blocks, unchanged, plus one.
        for n in range(1, len(self.RECENT)):
            before = categories.rvb_user_parts("a", self.RECENT[:n], (n, 1000)).cache_blocks
            after = categories.rvb_user_parts("b, rewritten", self.RECENT[:n + 1], (n + 1, 1000)).cache_blocks
            self.assertEqual(after[:n], before)
            self.assertEqual(len(after), n + 1)

    def capture(self, user):
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "test"}):
            seat = providers.AnthropicProvider("claude-test", thinking_style="adaptive")
        body = {"content": [{"type": "text", "text": "{\"thought\": \"ok\", \"actions\": []}"}],
                "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 6,
                                                     "cache_read_input_tokens": 700, "cache_creation_input_tokens": 40}}
        with patch.object(seat, "_post", return_value=body) as post:
            _, _, tokens = seat.chat("sys", user, "aGk=", categories.RVB_SCHEMA, "high")
        return post.call_args.args[1], tokens

    def test_anthropic_sends_rvb4_history_first_with_one_breakpoint_and_the_screenshot_last(self):
        user = categories.rvb_user_parts("my notes", self.RECENT, (4, 1000))
        payload, tokens = self.capture(user)
        content = payload["messages"][0]["content"]
        self.assertEqual([c["text"] for c in content[:-1]], user.cache_blocks + [user.tail])
        self.assertEqual(content[-1]["type"], "image")
        marked = [i for i, c in enumerate(content) if "cache_control" in c]
        self.assertEqual(marked, [len(user.cache_blocks) - 1])
        self.assertEqual(payload["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(tokens["prompt"], 5 + 700 + 40)               # still "tokens the model saw"

    def test_rvb4_window_drops_in_chunks_so_the_prefix_holds(self):
        history = [f"turn {i}: thought -> pressed [a]" for i in range(1, 101)]
        floor, shown = 0, []
        for n in range(1, 101):                       # a context that only ever fits 40 entries
            fitted = history[:n][-40:]
            view, floor = runner.rvb4_window(history[:n], fitted, floor)
            self.assertTrue(len(view) <= 40)
            shown.append(view[0] if view else None)
        firsts = [x for i, x in enumerate(shown) if i == 0 or x != shown[i - 1]]
        self.assertLessEqual(len(firsts), 8)          # a handful of drops, not one per turn past 40
        # nothing to trim: the whole history, floor untouched
        self.assertEqual(runner.rvb4_window(history[:10], history[:10], 0), (history[:10], 0))
        # nothing fits: an empty view, and the floor stays put for when room comes back
        self.assertEqual(runner.rvb4_window(history[:10], [], 3), ([], 3))
        # one entry fits: it is shown, not dropped by the chunking
        self.assertEqual(runner.rvb4_window(history[:10], history[9:10], 0), (history[9:10], 9))

    def test_every_other_seat_sends_rvb4_as_its_text_then_the_screenshot(self):
        # OpenAI-style, Google and ChatGPT adapters already put text before the image, so a CachedUser
        # arrives exactly in rvb4 order; their providers cache the repeated start on their own.
        user = categories.rvb_user_parts("my notes", self.RECENT, (4, 1000))
        reply = {"choices": [{"message": {"content": "{\"thought\": \"ok\", \"actions\": []}"}}],
                 "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        with patch.dict("os.environ", {"OPENAI_API_KEY": "k", "GOOGLE_API_KEY": "k"}):
            openai = providers.OpenAIProvider("m")
            google = providers.GoogleProvider("gemini-test")
        with patch.object(openai, "_post_stream", return_value=reply) as post:
            openai.chat("sys", user, "aGk=", categories.RVB_SCHEMA, "high")
        content = post.call_args.args[1]["messages"][1]["content"]
        self.assertEqual([c["type"] for c in content], ["text", "image_url"])
        self.assertEqual(content[0]["text"], str(user))
        greply = {"candidates": [{"content": {"parts": [{"text": "{\"thought\": \"ok\", \"actions\": []}"}]}}],
                  "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1}}
        with patch.object(google, "_post_sse", return_value=greply) as gpost:
            google.chat("sys", user, "aGk=", categories.RVB_SCHEMA, "high")
        parts = gpost.call_args.args[1]["contents"][0]["parts"]
        self.assertEqual(parts[0], {"text": str(user)})
        self.assertIn("inlineData", parts[1])

    def test_rvb3_and_tab_requests_are_unchanged(self):
        for user in (categories.rvb_user_message("n", self.RECENT, (4, 1000)), "STATE: tab text"):
            payload, _ = self.capture(user)
            self.assertEqual(payload["messages"], [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "aGk="}},
                {"type": "text", "text": user}]}])


if __name__ == "__main__":
    unittest.main()

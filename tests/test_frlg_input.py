"""FireRed button timing, replayed on real saves. Needs the ROM, the mGBA build and two save states, so it only
runs inside the server image (skipped elsewhere):
  FRLG_ROM     the FireRed US v1.0 ROM
  FRLG_STATES  a directory with rival-battle.state (Oak's tutorial battle, first round),
               pallet-parcel.state (Pallet Town (12,0), Oak's Parcel in the bag, starter at L5) and
               misty-done.state (Cerulean Gym (9,6), Misty just beaten, one IVYSAUR at L20)
All are saves from Claude Opus 5.6's runs of 2026-12-21, where these inputs were lost."""
import asyncio
import os
import unittest

ROM, STATES = os.environ.get("FRLG_ROM"), os.environ.get("FRLG_STATES")
# From Misty (9,6) to (9,12), beside SWIMMER LUIS at (10,12)
TO_LUIS = ["walk_down", *["walk_right"] * 3, *["walk_down"] * 3, *["walk_left"] * 3, *["walk_down"] * 2]


@unittest.skipUnless(ROM and STATES, "needs FRLG_ROM and FRLG_STATES")
class InputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import frlg
        import serve_live
        from pokemon_agent.emulator import create_emulator
        from pokemon_agent.memory.firered import FireRedMemoryReader
        serve_live._GBA = True
        frlg.install()
        cls.L, cls.emu = serve_live, create_emulator(ROM)
        serve_live.S._emulator, serve_live.S._reader = cls.emu, FireRedMemoryReader(cls.emu)

    def do(self, *actions):
        async def run():
            return [await self.L._execute_unlocked(a) for a in actions]
        return asyncio.run(run())

    def load(self, name):
        self.emu.load_state(os.path.join(STATES, name))

    def in_battle(self):
        return self.L.S._reader.read_battle()["in_battle"]

    def to_wild_battle(self):
        self.load("pallet-parcel.state")
        self.do(*["walk_up"] * 3)
        for i in range(60):
            if self.in_battle():
                return
            self.do(["walk_up", "walk_down"][i % 2])
        self.fail("no wild battle in 60 steps")

    def test_wild_battle_loses_no_input(self):
        self.to_wild_battle()
        for _ in range(8):
            res = self.do("a_until_dialog_end")[0]
            if not self.in_battle():
                break
            self.assertEqual(res["stop_reason"], "choice")
            self.assertEqual(self.emu.read_u16(0x02022976), 160)   # FIGHT/BAG/POKeMON/RUN is up
            self.do("press_a")
            self.assertEqual(self.emu.read_u16(0x02022976), 320)   # the move list opened
            self.do("press_a")
            self.assertEqual(self.emu.read_u16(0x02022976), 0)     # the move was picked
        self.assertFalse(self.in_battle())
        self.assertIn("fainted", " ".join(res["text"]))

    def test_catch_stops_at_the_nickname_question(self):
        self.load("pallet-parcel.state")
        sb1, sb2 = self.emu.read_u32(0x03005008), self.emu.read_u32(0x0300500C)
        self.emu.write_u16(sb1 + 0x430, 1)   # one Master Ball, so the catch cannot fail
        self.emu.write_u16(sb1 + 0x432, 1 ^ (self.emu.read_u32(sb2 + 0xF20) & 0xFFFF))
        self.do(*["walk_up"] * 3)
        for i in range(60):
            if self.in_battle():
                break
            self.do(["walk_up", "walk_down"][i % 2])
        self.do("a_until_dialog_end", "walk_right", "press_a", "walk_right", "walk_right", "press_a", "press_a")
        res = [self.do("a_until_dialog_end")[0] for _ in range(2)][-1]
        self.assertEqual(res["stop_reason"], "choice")
        self.assertIn("nickname", res["text"][-1])
        self.assertTrue(self.in_battle())    # still on YES/NO: nothing was answered for the player

    def test_rival_battle_runs_through_oaks_long_speech(self):
        self.load("rival-battle.state")
        for _ in range(20):
            res = self.do("a_until_dialog_end")[0]
            if not self.in_battle():
                break
            self.assertEqual(res["stop_reason"], "choice")
            self.do("press_a", "walk_right", "press_a")   # GROWL every round: only the losing speech is too long
        self.assertFalse(self.in_battle())
        self.assertEqual(res["stop_reason"], "closed")
        self.assertIn("strengthen your POKéMON by battling wild POKéMON", " ".join(res["text"]))

    def test_step_after_a_door_is_not_lost_and_parcel_scene_completes(self):
        self.load("pallet-parcel.state")
        self.do(*["walk_down"] * 14, *["walk_right"] * 4, *["walk_up"] * 11)
        self.assertEqual(self.L._pose()["pos"], [6, 4])   # one tile short of this before the fix
        self.do("press_a", "a_until_dialog_end")
        self.assertTrue(self.L.S._reader.read_flags()["has_pokedex"])

    # ---- from Cerulean Gym: SWIMMER LUIS has two POKeMON, so he covers every prompt a trainer battle can raise ----
    def battle_luis(self, exp, level):
        """Give the lead `exp`, add a second party member (SHIFT asks about switching only then), and talk to Luis."""
        emu = self.emu
        self.load("misty-done.state")
        self.do("a_until_dialog_end")
        sb1, mon = emu.read_u32(0x03005008), 0x02024284
        for off in range(0xA0, 0x100, 2):
            emu.write_u16(sb1 + 0xEE0 + off, 0)         # trainer flags: Misty's badge marks the gym's trainers beaten
        for off in range(0, 100, 2):
            emu.write_u16(mon + 100 + off, emu.read_u16(mon + off))
        emu.write_u16(0x02024028, emu.read_u16(0x02024028) & 0xFF | 2 << 8)
        key = emu.read_u32(mon) ^ emu.read_u32(mon + 4)
        words = [emu.read_u32(mon + 32 + 4 * i) ^ key for i in range(12)]
        words[10] = exp                                  # this mon's growth block is last (personality % 24 == 11)
        for half in (0, 1):
            emu.write_u16(mon + 32 + 40 + 2 * half, ((exp ^ key) >> 16 * half) & 0xFFFF)
        emu.write_u16(mon + 0x1C, sum((w & 0xFFFF) + (w >> 16) for w in words) & 0xFFFF)
        emu.write_u16(mon + 0x54, emu.read_u16(mon + 0x54) & 0xFF00 | level)
        emu.write_u16(mon + 0x56, emu.read_u16(mon + 0x58))
        emu.tick(1)
        self.do(*TO_LUIS, "walk_right", "press_a", "a_until_dialog_end")

    def vine_whip(self):
        mon = 0x02023BE4
        self.emu.write_u16(mon + 0x28, self.emu.read_u16(mon + 0x2C))     # full HP, so only the prompts decide
        return self.do("press_a", "walk_down", "walk_right", "press_a", "a_until_dialog_end")[-1]

    def party(self):
        lead = self.L.S._reader.read_party()[0]
        return lead["species"], [m["name"] for m in lead["moves"]]

    def test_learn_move_and_switch_questions_are_left_to_the_player(self):
        self.battle_luis(7570, 21)
        res = self.vine_whip()                           # HORSEA faints, IVYSAUR reaches L22 with four moves
        self.assertEqual(res["stop_reason"], "choice")
        self.assertIn("Delete a move", res["text"][-1])
        self.do("press_a", "walk_down", "press_a")       # YES, then the first move
        res = self.do("a_until_dialog_end")[0]
        self.assertEqual(res["stop_reason"], "choice")
        self.assertIn("change POKéMON?", res["text"][-1])
        self.do("press_b", "a_until_dialog_end")
        self.assertEqual(self.vine_whip()["stop_reason"], "closed")
        self.assertFalse(self.in_battle())
        self.assertIn("RAZOR LEAF", self.party()[1])

    def to_evolution(self):
        self.battle_luis(27015, 31)
        self.vine_whip()
        self.do("press_b", "a_until_dialog_end")
        res = self.vine_whip()
        self.assertEqual(self.emu.read_u32(0x030030F4) & ~1, 0x080CE710)   # the scene has begun, and it is ours
        self.assertEqual(res["stop_reason"], "choice")

    def test_evolution_runs_to_its_end(self):
        self.to_evolution()
        res = self.do("a_until_dialog_end")[0]
        self.assertEqual(res["stop_reason"], "closed")
        self.assertIn("evolved into VENUSAUR", " ".join(res["text"]))
        self.assertEqual(self.party()[0], "VENUSAUR")

    def test_evolution_can_be_cancelled(self):
        self.to_evolution()
        self.do(*["press_b"] * 12)
        self.assertIn("stopped evolving", " ".join(self.do("a_until_dialog_end")[0]["text"]))
        self.assertEqual(self.party()[0], "IVYSAUR")

    def test_item_use_settles_without_capping_and_ui_flags_match_screen(self):
        self.load("misty-done.state")
        self.do("a_until_dialog_end")
        # Overworld: ui is False, menu_open is False.
        self.assertFalse(self.L._pose()["ui"])
        # Open Start menu -> Bag -> Potion -> USE -> Ivysaur (triggers _CB2_ITEM_USE 0x0811C6FC).
        sb1, sb2 = self.emu.read_u32(0x03005008), self.emu.read_u32(0x0300500C)
        key = self.emu.read_u32(sb2 + 0xF20) & 0xFFFF
        self.emu.write_u16(0x02024284 + 0x56, 15)
        self.emu.write_u16(sb1 + 0x310, 13)
        self.emu.write_u16(sb1 + 0x312, 5 ^ key)
        self.emu.tick(2)
        self.do("press_start")
        self.assertTrue(self.L._pose()["ui"])
        self.do("press_a", "press_a", "press_a")
        self.assertTrue(self.L._pose()["ui"])
        self.do("press_a")
        self.assertEqual(self.L._last_settle.get("busy_reason"), "cleared")
        self.do("press_a")
        self.assertEqual(self.emu.read_u32(0x030030F4) & ~1, 0x0811EBA0)  # returned cleanly to Party screen

    def test_battle_pose_marks_ui_open(self):
        self.to_wild_battle()
        self.assertTrue(self.L._pose()["ui"])


@unittest.skipUnless(ROM and STATES, "needs FRLG_ROM and FRLG_STATES")
class RedirectedDoorTests(InputTests):
    """Leaves Cerulean Gym by its exit (8,18), repointed in a temporary ROM copy to the map under test."""
    def leave_gym(self, warp, num, group, *then):
        import tempfile
        global ROM
        with open(ROM, "rb") as rom_file:
            rom = bytearray(rom_file.read())
        rom[0x3BA605:0x3BA608] = bytes((warp, num, group))
        real = ROM
        with tempfile.NamedTemporaryFile(suffix=".gba") as tmp:
            tmp.write(rom)
            tmp.flush()
            ROM = tmp.name
            try:
                type(self).setUpClass()
            finally:
                ROM = real
        self.load("misty-done.state")
        self.do("a_until_dialog_end")
        sb1 = self.emu.read_u32(0x03005008)
        for off in range(0x112, 0x118, 2):
            self.emu.write_u16(sb1 + 0xEE0 + off, 0)     # places seen: a first visit has the long title card
        self.do(*TO_LUIS, *["walk_down"] * 6, "walk_left", "walk_down", *then)

    def test_first_step_in_mt_moon_is_not_eaten_by_the_title_card(self):
        self.leave_gym(0, 1, 1)                          # Mt. Moon 1F, on a ladder
        self.assertEqual(self.L._pose()["pos"], [5, 6])
        self.do("walk_right")
        self.assertEqual(self.L._pose()["pos"], [6, 6])
        self.do("walk_left", "walk_down")                # back on the ladder, then the first step on the floor below
        self.assertEqual(self.L._pose()["pos"], [3, 4])

    def test_shop_purchase_takes_one_press_per_prompt(self):
        self.leave_gym(1, 7, 7, *["walk_up"] * 4, "walk_left", "press_a")   # Cerulean's shop, to the counter
        res = self.do("a_until_dialog_end")[0]
        self.assertEqual(res["stop_reason"], "choice")
        money = self.L.S._reader.read_player()["money"]
        self.do("press_a", "press_a", "press_a", "press_a")   # BUY, first item, quantity 1, YES
        self.do("press_b", "press_b")                         # thanks, leave the list
        self.assertEqual(money - self.L.S._reader.read_player()["money"], 200)


def load_tests(loader, tests, pattern):
    suite = loader.loadTestsFromTestCase(InputTests)
    suite.addTests(RedirectedDoorTests(n) for n in vars(RedirectedDoorTests) if n.startswith("test_"))   # not the inherited ones
    return suite


if __name__ == "__main__":
    unittest.main()

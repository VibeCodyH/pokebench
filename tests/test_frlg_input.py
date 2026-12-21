"""FireRed button timing, replayed on real saves. Needs the ROM, the mGBA build and two save states, so it only
runs inside the server image (skipped elsewhere):
  FRLG_ROM     the FireRed US v1.0 ROM
  FRLG_STATES  a directory with rival-battle.state (Oak's tutorial battle, first round) and
               pallet-parcel.state (Pallet Town (12,0), Oak's Parcel in the bag, starter at L5)
Both are saves from Claude Opus 5.6's runs of 2026-12-21, where these inputs were lost."""
import asyncio
import os
import unittest

ROM, STATES = os.environ.get("FRLG_ROM"), os.environ.get("FRLG_STATES")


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


if __name__ == "__main__":
    unittest.main()

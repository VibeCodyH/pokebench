"""Offline FireRed reader tests. Captures and the copyrighted ROM stay outside the repo."""
import itertools
import os
import struct
import unittest
from functools import lru_cache
from pathlib import Path

import frlg_reader as fr

FIXTURES = Path(os.environ.get("FRLG_FIXTURES") or "/home/cody/Projects/scratch/firered-scope/fixtures")
ROM_FILE = Path(os.environ.get("FRLG_ROM") or "/run/media/cody/Seagate/PokeBench/Pokemon Fire Red.gba")
CLOSED = {"active": False, "printing": False, "waiting_for_input": False, "text": None}
SB1, SB2 = 0x0202552C, 0x02024588  # symbols gSaveBlock1 (171), gSaveBlock2 (169)


@lru_cache(maxsize=1)
def cartridge():
    if not ROM_FILE.is_file():
        raise unittest.SkipTest(f"missing FireRed ROM: {ROM_FILE}")
    data = ROM_FILE.read_bytes()
    # RomHeaderGameCode and RomHeaderSoftwareVersion, symbols 921 and 927.
    if len(data) != 0x1000000 or data[0xAC:0xB0] != b"BPRE" or data[0xBC] != 0:
        raise ValueError("expected the 16 MiB FireRed US v1.0 cartridge")
    return data


class FakeEmu:
    def __init__(self, ewram=bytes(0x40000), iwram=bytes(0x8000), rom=b""):
        if len(ewram) != 0x40000 or len(iwram) != 0x8000:
            raise ValueError("truncated RAM dump")
        self.regions = {fr.EWRAM: bytearray(ewram), fr.IWRAM: bytearray(iwram), fr.ROM: rom}
        self.rom_reads = []

    @classmethod
    def fixture(cls, name):
        path = FIXTURES / name
        if not path.is_dir():
            raise unittest.SkipTest(f"missing fixture: {name}")
        return cls((path / "ewram.bin").read_bytes(), (path / "iwram.bin").read_bytes(), cartridge())

    def read_range(self, addr, n):
        for base, memory in self.regions.items():
            offset = addr - base
            if 0 <= offset and offset + n <= len(memory):
                if base == fr.ROM:
                    self.rom_reads.append((addr, n))
                return bytes(memory[offset:offset + n])
        raise IndexError(f"unmapped access at {addr:#x}, size {n}")

    def read_u8(self, addr):
        return self.read_range(addr, 1)[0]

    def read_u16(self, addr):
        return int.from_bytes(self.read_range(addr, 2), "little")

    def read_u32(self, addr):
        return int.from_bytes(self.read_range(addr, 4), "little")


class CaptureTests(unittest.TestCase):
    def test_bedroom(self):
        reader = fr.FireRedReader(FakeEmu.fixture("bedroom"))
        self.assertEqual(reader.game_name, "Pokemon FireRed (USA)")
        self.assertEqual(reader.read_map_info(), {"map_id": "4.1", "map_name": "PALLET TOWN", "loaded": True})
        player = reader.read_player()
        self.assertEqual(player["position"], {"x": 6, "y": 6})
        self.assertEqual(player["name"], "AAAAAAA")
        self.assertEqual(player["gender"], "boy")
        self.assertEqual(player["text_speed"], "Mid")
        self.assertEqual(reader.read_party(), [])
        self.assertEqual(reader.read_battle(), {"in_battle": False, "type": "none"})
        self.assertEqual(reader.read_dialog(), CLOSED)

    def test_other_captures(self):
        # Expected values are read off each capture's screen.png (Neon's FireRed RVB smoke, 2026-11-19),
        # not from the reader. A missing directory or an unannotated capture gets its own subtest skip.
        def talking(text):
            return {("dialog", "active"): True, ("dialog", "waiting_for_input"): True, ("dialog", "text"): text}
        walking = {("dialog", "active"): False, ("battle", "in_battle"): False}
        expected = {
            "cap-034144": {("map", "map_id"): "4.1", **walking},           # bedroom, top of the stairs
            "cap-034314": {("map", "map_id"): "4.0", **walking},           # downstairs, by Mom's table
            "cap-034914": {("map", "map_id"): "3.0", **walking},           # outside the house, Pallet Town
            "cap-035645": {("map", "map_id"): "3.0", **talking("I know!\nHere, come with me!")},
            "cap-035815": {("map", "map_id"): "4.3", **talking("GREEN: Gramps!\nI’m fed up with waiting!")},
            "cap-035945": {("map", "map_id"): "4.3", **talking("OAK: GREEN?\nLet me think…")},
            "cap-040115": {("map", "map_id"): "4.3", **talking("The POKéMON are held inside\nthese POKé BALLS.")},
            "cap-040245": {("map", "map_id"): "4.3", **talking("GREEN: Hey! Gramps! No fair!\nWhat about me?")},
            "cap-040415": {("map", "map_id"): "4.3", **talking("OAK: Be patient, GREEN.\nYou can have one, too!")},
            "cap-040715": {("map", "map_id"): "4.3", ("party",): [],  # Bulbasaur offered, not handed over yet
                           **talking("I see! BULBASAUR is your choice.\nIt’s very easy to raise.")},
        }
        for directory in FIXTURES.glob("*"):
            if directory.is_dir() and directory.name != "bedroom":
                expected.setdefault(directory.name, {})
        for capture, fields in expected.items():
            with self.subTest(capture=capture):
                reader = fr.FireRedReader(FakeEmu.fixture(capture))
                state = {"player": reader.read_player(), "party": reader.read_party(),
                         "bag": reader.read_bag(), "flags": reader.read_flags(), "map": reader.read_map_info(),
                         "battle": reader.read_battle(), "dialog": reader.read_dialog()}
                if not fields:
                    self.skipTest("TODO: annotate expected fields from screen.png")
                # Keys are paths, e.g. ("map", "map_id") or ("party", 0, "level").
                for path, expected_value in fields.items():
                    value = state
                    for key in path:
                        value = value[key]
                    self.assertEqual(value, expected_value, path)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.emu = FakeEmu()
        self.reader = fr.FireRedReader(self.emu)

    def put(self, addr, fmt, *values):
        base = fr.IWRAM if addr >= fr.IWRAM else fr.EWRAM
        struct.pack_into("<" + fmt, self.emu.regions[base], addr - base, *values)

    def test_relocated_saves_pockets_badges_and_facing(self):
        self.emu.regions[fr.ROM] = cartridge()
        self.put(fr.AVATAR + 5, "B", 3)
        obj = fr.OBJECTS + 3 * 0x24
        self.put(obj, "I", 0x10001)
        self.put(obj + 0x18, "B", 0x34)
        for shift, gender, money in ((0, 0, 3000), (0x70, 1, 999999)):
            with self.subTest(shift=shift):
                a, b = SB1 + shift, SB2 + shift
                self.put(fr.SB1_PTR, "II", a, b)
                self.put(a + 4, "BB", 4, 1 + gender)
                self.put(a, "hh", 6 + gender, 7)
                self.put(b + 8, "B", gender)
                self.put(b + 10, "I", 0x12345678)
                key = 0xDCBA1234 ^ shift
                self.put(b + 0xF20, "I", key)
                self.put(a + 0x290, "I", money ^ key)
                # Moving the synthetic blocks overlaps bytes of the previous save.
                self.put(a + 0x310, "744x")
                for offset, item, qty in ((0x310, 13, 4), (0x3B8, 349, 1), (0x430, 4, 2),
                                          (0x464, 289, 1), (0x54C, 133, 7)):
                    self.put(a + offset, "HH", item, qty ^ (key & 0xFFFF))
                self.put(a + 0xEE0 + 0x820 // 8, "B", 0x81 >> gender)
                self.put(a + 0xEE0 + 0x829 // 8, "B", 3)
                self.put(a + 0x1000 + 2 * 0x57, "H", 1 + gender)
                self.put(b + 0x28, "B", 3)
                self.put(b + 0x5C, "B", 7)
                self.put(a + 0x5F8, "B", 7)
                self.put(a + 0x3A18, "B", 5)
                badges = ["Volcano"] if gender else ["Boulder", "Earth"]
                player = self.reader.read_player()
                self.assertEqual((player["money"], player["trainer_id"]), (money, 0x12345678))
                self.assertEqual(player["position"], {"x": 6 + gender, "y": 7})
                self.assertEqual(player["gender"], ("boy", "girl")[gender])
                self.assertEqual(player["facing"], "right")
                self.assertEqual(player["badges"], badges)
                self.assertEqual(self.reader.read_map_info()["map_id"], f"4.{1 + gender}")
                bag = self.reader.read_bag()
                self.assertEqual([i["quantity"] for i in bag], [4, 1, 2, 1, 7])
                self.assertEqual([i["item"] for i in bag], ["POTION", "OAK’S PARCEL", "POKé BALL", "TM01", "CHERI BERRY"])
                self.assertEqual(self.reader.read_flags(), {"badges": badges, "badge_count": len(badges),
                    "has_oaks_parcel": True, "has_pokemon": True, "has_pokedex": True,
                    "pokedex_seen": 2, "pokedex_owned": 1})
        self.put(obj + 2, "B", 0)
        self.assertIsNone(self.reader.read_player()["facing"])

    def test_all_party_orders_checksum_and_name_cache(self):
        self.emu.regions[fr.ROM] = cartridge()
        self.put(fr.PARTY_COUNT, "B", 1)
        # Build the physical layout independently using all permutations in lexical
        # G/A/E/M order. Encrypt bytewise to exercise the reader's little-endian words.
        blocks = {"G": struct.pack("<HHIB3x", 25, 0, 3125, 0x09),
                  "A": struct.pack("<4H4B", 33, 0, 45, 0, 19, 0, 12, 0),
                  "E": bytes(range(12)), "M": b"\xff" * 12}
        for n, order in enumerate(itertools.permutations("GAEM")):
            with self.subTest(order=order):
                pid, ot = n + 24 * 123456, 0x8A64EE19
                clear = b"".join(blocks[tag] for tag in order)
                key = (pid ^ ot).to_bytes(4, "little")
                encrypted = bytes(b ^ key[i % 4] for i, b in enumerate(clear))
                checksum = sum(int.from_bytes(clear[i:i+2], "little") for i in range(0, 48, 2)) % 65536
                self.put(fr.PARTY, "II10sBB", pid, ot, bytes.fromhex("CA D6 AD FF"), 2, 2)
                self.put(fr.PARTY + 0x1C, "H", checksum)
                self.put(fr.PARTY + 0x20, "48sIBxHH", encrypted, 0x40, 12, 15, 30)
                mon, = self.reader.read_party()
                self.assertFalse(mon.get("corrupt", False))
                self.assertEqual((mon["species"], mon["dex_number"], mon["nickname"]), ("PIKACHU", 25, "Pb."))
                self.assertEqual((mon["level"], mon["hp"], mon["max_hp"], mon["status"]), (12, 15, 30, "PAR"))
                self.assertEqual(mon["moves"], [{"id": 33, "name": "TACKLE", "pp": 19, "pp_up": 1},
                                               {"id": 45, "name": "GROWL", "pp": 12, "pp_up": 0}])
                self.assertEqual(mon["experience"], 3125)
        self.assertEqual(self.emu.rom_reads.count((fr.MOVE_NAMES + 33 * 13, 13)), 1)
        self.put(fr.PARTY + 0x1C, "H", checksum ^ 1)
        mon, = self.reader.read_party()
        self.assertTrue(mon["corrupt"])
        self.assertIsNone(mon["species"])
        self.assertEqual(mon["moves"], [])
        self.assertEqual(mon["nickname"], "Pb.")

    def test_wild_trainer_and_stale_flags(self):
        self.emu.regions[fr.ROM] = cartridge()
        enemy = fr.BATTLE_MONS + 0x58
        self.put(enemy, "H", 277)  # Treecko's internal ID differs from its National Dex number
        self.put(enemy + 0x0C, "4H", 1, 0, 0, 0)
        self.put(enemy + 0x28, "HBxH", 0, 7, 25)
        self.put(enemy + 0x4C, "I", 0x180)
        self.put(fr.MAIN + 0x439, "B", 2)
        for flags, kind in ((0, "wild"), (8, "trainer")):
            self.put(fr.BATTLE_FLAGS, "I", flags)
            self.assertEqual(self.reader.read_battle(), {"in_battle": True, "type": kind,
                "enemy": {"species_id": 277, "species": "TREECKO", "dex_number": 252, "hp": 0,
                          "max_hp": 25, "level": 7, "status": "TOX", "moves": ["POUND"]}})
        self.put(fr.MAIN + 0x439, "B", 1)
        self.assertEqual(self.reader.read_battle(), {"in_battle": False, "type": "none"})

    def printer(self, window, cursor, active, state):
        base = fr.TEXT_PRINTERS + window * 0x24
        self.put(base, "IB", cursor, window)
        self.put(base + 0x1B, "BB", active, state)

    def test_field_pages_final_wait_choice_and_close(self):
        # A, an FC color control whose argument is FF, B, page break, C, EOS.
        self.put(fr.FIELD_TEXT, "8s", bytes.fromhex("BB FC 01 FF BC FB BD FF"))
        self.put(fr.MESSAGE_BOX, "B", 2)
        self.printer(0, fr.FIELD_TEXT + 5, 1, 0)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, printing=True, text="AB"))
        self.printer(0, fr.FIELD_TEXT + 6, 1, 2)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, waiting_for_input=True, text="AB"))
        self.put(fr.TEXT_FLAGS, "B", 4)
        self.assertFalse(self.reader.read_dialog()["waiting_for_input"])
        self.put(fr.TEXT_FLAGS, "B", 0)
        self.printer(0, fr.FIELD_TEXT + 7, 1, 0)
        self.assertEqual(self.reader.read_dialog()["text"], "C")
        self.printer(0, fr.FIELD_TEXT + 8, 0, 0)
        self.put(fr.MESSAGE_BOX, "B", 0)
        self.put(fr.FIELD_LOCK, "B", 1)
        self.put(fr.BG_CONFIGS + 4, "I", fr.EWRAM)  # synthetic tilemap in gHeap
        self.put(fr.EWRAM + 14 * 32 * 2, "2H", 0xF200, 0xF201)
        self.put(fr.SCRIPT_CONTEXT + 1, "B", 2)
        self.put(fr.SCRIPT_CONTEXT + 4, "I", fr.WAIT_BUTTON | 1)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, waiting_for_input=True, text="C"))
        self.put(fr.QUEST_PLAYBACK, "B", 3)
        self.assertFalse(self.reader.read_dialog()["waiting_for_input"])
        self.put(fr.QUEST_PLAYBACK, "B", 0)
        self.put(fr.SCRIPT_STATUS, "B", 1)  # suspended for a choice; nativePtr stale
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, text="C"))
        self.put(fr.EWRAM + 14 * 32 * 2, "2H", 0, 0)
        self.assertEqual(self.reader.read_dialog(), CLOSED)

    def test_battle_printers_timed_message_and_menu(self):
        self.put(fr.MAIN + 0x439, "B", 2)
        self.put(fr.BATTLE_TEXT, "5s", bytes.fromhex("BB FE BC FA FF"))
        self.printer(0, fr.BATTLE_TEXT + 4, 1, 3)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, waiting_for_input=True, text="A\nB"))
        self.printer(0, fr.BATTLE_TEXT + 5, 0, 0)
        self.put(fr.BG_CONFIGS + 4, "I", fr.EWRAM)
        self.put(fr.EWRAM + (15 * 32 + 1) * 2, "2H", 0x90, 0x91)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, text="B"))
        self.put(fr.BATTLE_BG_Y, "H", 160)
        self.printer(1, fr.BATTLE_TEXT + 2, 1, 0)  # action menu
        self.assertEqual(self.reader.read_dialog(), CLOSED)
        self.put(fr.BATTLE_BG_Y, "H", 0)
        self.printer(24, fr.BATTLE_TEXT + 1, 1, 0)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, printing=True, text="A"))
        # Teachy TV's voiceover controller holds the final page for A after EOS.
        self.put(fr.BATTLE_FLAGS, "I", 1 << 16)
        self.put(fr.CONTROLLERS, "I", 0x08159BA9)  # Thumb pointer, symbol 12914
        self.put(fr.POKEDUDE_STATES, "I", fr.EWRAM)
        self.put(fr.EWRAM + 2, "B", 3)
        self.printer(24, fr.BATTLE_TEXT + 5, 0, 0)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, waiting_for_input=True, text="B"))
        # Gym leader victory speeches (e.g. Brock's) expand past byte 300 on window 0 too.
        self.put(fr.BATTLE_FLAGS, "I", 8)
        self.printer(24, 0, 0, 0)
        long_speech = b"\xBB" * 310 + b"\xFB" + b"\xBC\xBD\xFF"
        self.put(fr.BATTLE_TEXT, f"{len(long_speech)}s", long_speech)
        self.printer(0, fr.BATTLE_TEXT + 313, 1, 2)
        self.assertEqual(self.reader.read_dialog(), dict(CLOSED, active=True, waiting_for_input=True, text="BC"))

    def test_bad_pointers_short_reads_and_garbage(self):
        for bad in (0, fr.ROM, fr.EWRAM + 0x3FFFC, fr.IWRAM, 0xFFFFFFFF):
            self.put(fr.SB1_PTR, "II", bad, bad)
            self.assertEqual(self.reader.read_player()["position"], {"x": None, "y": None})
            self.assertIsNone(self.reader.read_player()["money"])
            self.assertIsNone(self.reader.read_map_info()["map_name"])
            self.assertEqual(self.reader.read_bag(), [])
            self.assertIsNone(self.reader.read_flags()["badge_count"])
        self.put(fr.PARTY_COUNT, "B", 255)
        self.assertEqual(self.reader.read_party(), [])
        for fill in (b"", b"\xff"):
            self.emu.read_range = lambda addr, n: fill * n
            for method in ("read_player", "read_party", "read_bag", "read_flags",
                           "read_battle", "read_dialog", "read_map_info"):
                with self.subTest(fill=fill, method=method):
                    self.assertIsInstance(getattr(self.reader, method)(), (dict, list))


if __name__ == "__main__":
    unittest.main()

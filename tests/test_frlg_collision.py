"""Tests for frlg_collision.py against FireRed RAM fixtures + ROM and synthetic RAM.

Run from the repo root:
    python3 -m unittest tests.test_frlg_collision -v
"""
from __future__ import annotations

import json
import os
import random
import struct
import unittest
from pathlib import Path

import frlg_collision as fc

FIXTURES_DIR = Path(os.environ.get("FRLG_FIXTURES") or "/home/cody/Projects/scratch/firered-scope/fixtures")
ROM_PATH = Path(os.environ.get("FRLG_ROM") or "/run/media/cody/Seagate/PokeBench/Pokemon Fire Red.gba")

_ROM_CACHE: bytes | None = None


def _load_rom() -> bytes | None:
    global _ROM_CACHE
    if _ROM_CACHE is None and ROM_PATH.is_file():
        _ROM_CACHE = ROM_PATH.read_bytes()
    return _ROM_CACHE


class FakeEmu:
    """Minimal GBA memory reader backed by EWRAM, IWRAM, and ROM byte buffers."""

    def __init__(self, ewram: bytes | bytearray, iwram: bytes | bytearray, rom: bytes | bytearray):
        self.ewram = bytearray(ewram)
        self.iwram = bytearray(iwram)
        self.rom = bytearray(rom)

    @classmethod
    def from_fixture(cls, fixture_dir: Path, rom: bytes) -> "FakeEmu":
        ewram = (fixture_dir / "ewram.bin").read_bytes()
        iwram = (fixture_dir / "iwram.bin").read_bytes()
        return cls(ewram, iwram, rom)

    def read_range(self, addr: int, n: int) -> bytes:
        if n < 0:
            raise ValueError(f"negative read size {n}")
        if fc.EWRAM_START <= addr and addr + n <= fc.EWRAM_START + len(self.ewram):
            off = addr - fc.EWRAM_START
            return bytes(self.ewram[off:off + n])
        if fc.IWRAM_START <= addr and addr + n <= fc.IWRAM_START + len(self.iwram):
            off = addr - fc.IWRAM_START
            return bytes(self.iwram[off:off + n])
        if fc.ROM_START <= addr and addr + n <= fc.ROM_START + len(self.rom):
            off = addr - fc.ROM_START
            return bytes(self.rom[off:off + n])
        raise ValueError(f"unmapped read at {addr:#010x} (len={n})")

    def read_u8(self, addr: int) -> int:
        return self.read_range(addr, 1)[0]

    def read_u16(self, addr: int) -> int:
        return struct.unpack("<H", self.read_range(addr, 2))[0]

    def read_u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read_range(addr, 4))[0]

    def write_bytes(self, addr: int, data: bytes) -> None:
        if fc.EWRAM_START <= addr and addr + len(data) <= fc.EWRAM_START + len(self.ewram):
            off = addr - fc.EWRAM_START
            self.ewram[off:off + len(data)] = data
        elif fc.IWRAM_START <= addr and addr + len(data) <= fc.IWRAM_START + len(self.iwram):
            off = addr - fc.IWRAM_START
            self.iwram[off:off + len(data)] = data
        elif fc.ROM_START <= addr and addr + len(data) <= fc.ROM_START + len(self.rom):
            off = addr - fc.ROM_START
            self.rom[off:off + len(data)] = data
        else:
            raise ValueError(f"unmapped write at {addr:#010x} (len={len(data)})")


def _ascii_cell(ascii_map: str, label: str) -> str:
    """Return the single character rendered at cell label (e.g. 'H5') in render_ascii()."""
    row, col = fc.parse_cell(label)
    lines = ascii_map.splitlines()
    # Line 0 is column header; line r+1 is f"{r+1:2d} c0 c1 ... c14".
    tokens = lines[row + 1].split()
    return tokens[col + 1]


def _make_synthetic_emu(
    *,
    width: int = 16,
    height: int = 12,
    player_pos: tuple[int, int] = (7, 5),
    src_map_type: int = fc.MAP_TYPE_TOWN,
    avatar_flags: int = 0x01,
    tiles: dict[tuple[int, int], tuple[int, int]] | None = None,
    behaviors_by_mid: dict[int, int] | None = None,
    warps: list[tuple[int, int, int, int]] | None = None,
    dest_map_types: dict[tuple[int, int], int] | None = None,
    npcs: list[tuple[int, int, int, int, bool]] | None = None,
    dynamic_warp: tuple[int, int] | None = None,
) -> FakeEmu:
    """Construct a minimal valid FireRed RAM + ROM snapshot without external files.

    tiles: {(map_x, map_y): (metatile_id, collision_0_or_1)}
    warps: [(wx, wy, dest_group, dest_num)]
    npcs:  [(cur_mx, cur_my, prev_mx, prev_my, single_move_active)]
    """
    ewram = bytearray(0x40000)
    iwram = bytearray(0x8000)
    rom = bytearray(0x360000)  # covers gMapGroups at 0x083526a8
    emu = FakeEmu(ewram, iwram, rom)

    # ROM layout addresses (all inside 0x08000000..0x08360000)
    attr_addr = 0x08010000       # 640 * 4 = 0xA00 bytes
    ts_addr = 0x08011000         # struct Tileset (0x18 bytes)
    border_addr = 0x08011100     # 2x2 border u16s
    layout_addr = 0x08011200     # struct MapLayout (0x1C bytes)
    warps_addr = 0x08011300      # struct WarpEvent[]
    events_addr = 0x08011500     # struct MapEvents (0x14 bytes)
    dest_hdr_base = 0x08012000   # synthetic destination MapHeader structs

    for mid, beh in (behaviors_by_mid or {}).items():
        emu.write_bytes(attr_addr + mid * 4, struct.pack("<I", beh & 0x1FF))

    emu.write_bytes(ts_addr + fc.TILESET_OFF_ATTRIBUTES, struct.pack("<I", attr_addr))
    emu.write_bytes(border_addr, struct.pack("<HHHH", 0, 0, 0, 0))
    emu.write_bytes(
        layout_addr,
        struct.pack(
            "<iiIIIIBB",
            width,
            height,
            border_addr,
            0x08011800,
            ts_addr,
            0,
            2,
            2,
        ),
    )

    warp_list = warps or []
    for i, (wx, wy, dgrp, dnum) in enumerate(warp_list):
        emu.write_bytes(
            warps_addr + i * fc.WARP_EVENT_SIZE,
            struct.pack("<hhBBBB", wx, wy, 3, 0, dnum, dgrp),
        )
    emu.write_bytes(
        events_addr,
        struct.pack("<BBBBIIII", 0, len(warp_list), 0, 0, 0, warps_addr if warp_list else 0, 0, 0),
    )

    # Populate gMapGroups table at 0x083526a8 with monotonic group tables up to 0x083526a8.
    # Place 43 group tables of 4 entries each starting at 0x08352000.
    grp_table_base = 0x08352000
    for g in range(fc.NUM_MAP_GROUPS):
        g_ptr = grp_table_base + g * 16  # 4 pointers per group (43 * 16 = 0x2B0 < 0x6A8)
        emu.write_bytes(fc.ADDR_MAP_GROUPS + g * 4, struct.pack("<I", g_ptr))
    for idx, ((dg, dn), mtype) in enumerate((dest_map_types or {}).items()):
        hdr_ptr = dest_hdr_base + idx * 0x20
        hdr = bytearray(fc.MAP_HEADER_SIZE)
        hdr[fc.MH_OFF_MAP_TYPE] = mtype
        emu.write_bytes(hdr_ptr, bytes(hdr))
        g_ptr = grp_table_base + dg * 16
        emu.write_bytes(g_ptr + dn * 4, struct.pack("<I", hdr_ptr))

    # VMap + gBackupMapData in EWRAM
    vmap_x = width + fc.MAP_OFFSET_W
    vmap_y = height + fc.MAP_OFFSET_H
    vmap_ptr = 0x02031DFC
    emu.write_bytes(fc.ADDR_VMAP, struct.pack("<iiI", vmap_x, vmap_y, vmap_ptr))
    # Fill VMap with MAPGRID_UNDEFINED, then populate real map area as walkable (0x3000: elev 3, col 0, mid 0).
    undef_row = struct.pack("<H", fc.MAPGRID_UNDEFINED) * vmap_x
    for gy in range(vmap_y):
        emu.write_bytes(vmap_ptr + gy * vmap_x * 2, undef_row)
    floor_row = struct.pack("<H", 0x3000) * width
    for my in range(height):
        emu.write_bytes(
            vmap_ptr + ((my + fc.MAP_OFFSET) * vmap_x + fc.MAP_OFFSET) * 2,
            floor_row,
        )
    for (mx, my), (mid, col) in (tiles or {}).items():
        blk = (3 << 12) | ((col & 3) << 10) | (mid & 0x3FF)
        emu.write_bytes(
            vmap_ptr + ((my + fc.MAP_OFFSET) * vmap_x + (mx + fc.MAP_OFFSET)) * 2,
            struct.pack("<H", blk),
        )

    # gMapHeader in EWRAM
    mh = bytearray(fc.MAP_HEADER_SIZE)
    struct.pack_into("<IIII", mh, 0, layout_addr, events_addr, 0, 0)
    mh[fc.MH_OFF_MAP_TYPE] = src_map_type
    emu.write_bytes(fc.ADDR_MAP_HEADER, bytes(mh))

    # SaveBlock1 (for dynamicWarp if tested)
    sb1_ptr = 0x02025500
    emu.write_bytes(fc.ADDR_SAVEBLOCK1_PTR, struct.pack("<I", sb1_ptr))
    if dynamic_warp is not None:
        emu.write_bytes(sb1_ptr + fc.SB1_OFF_DYNAMIC_WARP, struct.pack("<BB", *dynamic_warp))

    # gPlayerAvatar & gObjectEvents[0] (player) + NPCs
    avatar = bytearray(8)
    avatar[fc.AVATAR_OFF_FLAGS] = avatar_flags
    avatar[fc.AVATAR_OFF_OBJECT_EVENT_ID] = 0
    emu.write_bytes(fc.ADDR_PLAYER_AVATAR, bytes(avatar))

    px, py = player_pos
    p_obj = bytearray(fc.OBJECT_EVENT_SIZE)
    struct.pack_into("<I", p_obj, fc.OBJ_OFF_FLAGS, fc.OBJ_FLAG_ACTIVE | fc.OBJ_FLAG_IS_PLAYER)
    struct.pack_into("<hh", p_obj, fc.OBJ_OFF_CURRENT_COORDS, px + fc.MAP_OFFSET, py + fc.MAP_OFFSET)
    struct.pack_into("<hh", p_obj, fc.OBJ_OFF_PREVIOUS_COORDS, px + fc.MAP_OFFSET, py + fc.MAP_OFFSET)
    emu.write_bytes(fc.ADDR_OBJECT_EVENTS, bytes(p_obj))

    for i, (cx, cy, prx, pry, moving) in enumerate(npcs or (), start=1):
        n_obj = bytearray(fc.OBJECT_EVENT_SIZE)
        flags = fc.OBJ_FLAG_ACTIVE | (fc.OBJ_FLAG_SINGLE_MOVE if moving else 0)
        struct.pack_into("<I", n_obj, fc.OBJ_OFF_FLAGS, flags)
        struct.pack_into("<hh", n_obj, fc.OBJ_OFF_CURRENT_COORDS, cx + fc.MAP_OFFSET, cy + fc.MAP_OFFSET)
        struct.pack_into("<hh", n_obj, fc.OBJ_OFF_PREVIOUS_COORDS, prx + fc.MAP_OFFSET, pry + fc.MAP_OFFSET)
        emu.write_bytes(fc.ADDR_OBJECT_EVENTS + i * fc.OBJECT_EVENT_SIZE, bytes(n_obj))

    return emu


class FixtureCollisionTests(unittest.TestCase):
    """Ground-truth tests against real FireRed RAM dumps + ROM, verified vs screen.png."""

    def _load_fixture(self, name: str) -> tuple[dict, str]:
        rom = _load_rom()
        if rom is None:
            self.skipTest(f"ROM not found at {ROM_PATH}")
        fdir = FIXTURES_DIR / name
        if not (fdir / "ewram.bin").is_file() or not (fdir / "iwram.bin").is_file():
            self.skipTest(f"Fixture {name!r} missing under {FIXTURES_DIR}")
        emu = FakeEmu.from_fixture(fdir, rom)
        col = fc.build_collision_grid(emu)
        self.assertNotIn("error", col, f"Unexpected error on fixture {name}: {col.get('error')}")
        ascii_map = fc.render_ascii(col)
        print(f"\n=== {name} (player_pos={col['player_pos']}, warps={col['warps']}, npcs={col['npcs']}) ===")
        print(ascii_map)
        # Ensure the collision dict is JSON-serializable for /frame and logs.
        json.dumps(col)
        # Common shape invariants for the 15x10 GBA viewport.
        self.assertEqual(len(col["walkable"]), 10)
        self.assertTrue(all(len(row) == 15 for row in col["walkable"]))
        self.assertEqual(len(col["metatile_behaviors"]), 10)
        self.assertTrue(all(len(row) == 15 for row in col["metatile_behaviors"]))
        self.assertEqual(col["player_cell"], "H5")
        self.assertEqual(_ascii_cell(ascii_map, "H5"), "@")
        return col, ascii_map

    def test_bedroom(self):
        """Player's House 2F (4.1) at (6, 6): TV/NES, bed, stairs mat, and room margins."""
        col, amap = self._load_fixture("bedroom")
        self.assertEqual(col["player_pos"], (6, 6))
        self.assertEqual(col["npcs"], [])
        self.assertEqual(col["ledges"], {})

        # Player stands on walkable green rug at H5 facing TV/NES directly above (H3, H4).
        self.assertTrue(col["walkable"][4][7])
        for cell in ("H3", "H4"):
            r, c = fc.parse_cell(cell)
            self.assertFalse(col["walkable"][r][c], f"{cell} (TV/NES) should be blocked")
            self.assertEqual(_ascii_cell(amap, cell), "#")
        self.assertEqual(col["metatile_behaviors"][2][7], 0x86)  # H3 = MB_TELEVISION

        # Bed foot at D5 is blocked; adjacent floor tiles C5 and E5 (elev=4) are walkable.
        self.assertFalse(col["walkable"][4][3])
        self.assertEqual(_ascii_cell(amap, "D5"), "#")
        self.assertTrue(col["walkable"][4][2])  # C5
        self.assertTrue(col["walkable"][4][4])  # E5

        # Stairs railing (J1..K2) blocked; orange stair mat warp at L1 = map (10, 2) is S.
        for cell in ("J1", "K1", "J2", "K2"):
            r, c = fc.parse_cell(cell)
            self.assertFalse(col["walkable"][r][c], f"{cell} (stairs railing) should be blocked")
        self.assertEqual(col["warps"], [(10, 2, "stairs")])
        self.assertTrue(col["walkable"][0][11])  # L1
        self.assertEqual(col["metatile_behaviors"][0][11], 0x6F)  # MB_DOWN_LEFT_STAIR_WARP
        self.assertEqual(_ascii_cell(amap, "L1"), "S")

        # Left wall/margin (A*, B*), right void (N*, O*), and bottom void (rows 8..10) blocked.
        for r in range(10):
            for c in (0, 1, 13, 14):
                self.assertFalse(col["walkable"][r][c])
        for r in (7, 8, 9):
            self.assertTrue(all(not cell for cell in col["walkable"][r]))

        # Open floor around player (G5, I5, H6, H7) walkable.
        for cell in ("G5", "I5", "H6", "H7"):
            r, c = fc.parse_cell(cell)
            self.assertTrue(col["walkable"][r][c], f"{cell} should be walkable floor")
            self.assertEqual(_ascii_cell(amap, cell), ".")

    def test_house_1f_cap_034314(self):
        """Player's House 1F (4.0) at (10, 5): Mom NPC, table, stairs, red exit mat, walls."""
        col, amap = self._load_fixture("cap-034314")
        self.assertEqual(col["player_pos"], (10, 5))

        # Back wall (row 1), right black void (K..O), and bottom wall/void (rows 9..10) blocked.
        self.assertTrue(all(not v for v in col["walkable"][0]))
        for r in range(10):
            for c in range(10, 15):
                self.assertFalse(col["walkable"][r][c])
        for r in (8, 9):
            self.assertTrue(all(not v for v in col["walkable"][r]))

        # Stairs mat directly above player at H2 = map (10, 2), railing at I2/J2.
        self.assertIn((10, 2, "stairs"), col["warps"])
        self.assertEqual(col["metatile_behaviors"][1][7], 0x6C)  # MB_UP_RIGHT_STAIR_WARP
        self.assertEqual(_ascii_cell(amap, "H2"), "S")
        self.assertFalse(col["walkable"][1][8])  # I2
        self.assertFalse(col["walkable"][1][9])  # J2

        # Red exit doormat at bottom-left B8 = map (4, 8) is a door; dummy warps (5,8)/(3,9) excluded.
        self.assertIn((4, 8, "door"), col["warps"])
        self.assertEqual(len(col["warps"]), 2)
        self.assertEqual(col["metatile_behaviors"][7][1], 0x65)  # MB_SOUTH_ARROW_WARP
        self.assertEqual(_ascii_cell(amap, "B8"), "D")
        self.assertEqual(_ascii_cell(amap, "C8"), ".")  # decorative right edge of mat
        self.assertEqual(_ascii_cell(amap, "A9"), "#")  # wall below mat

        # Center table (D4..E5) and lower-right potted plant (J7) blocked.
        for cell in ("D4", "E4", "D5", "E5", "J7"):
            r, c = fc.parse_cell(cell)
            self.assertFalse(col["walkable"][r][c], f"{cell} should be blocked")
            self.assertEqual(_ascii_cell(amap, cell), "#")

        # Mom sits at the upper-right chair F4 = map (8, 4): listed in npcs, non-walkable, renders N.
        self.assertEqual(col["npcs"], ["F4"])
        self.assertFalse(col["walkable"][3][5])
        self.assertEqual(_ascii_cell(amap, "F4"), "N")

        # Open floor around player walkable.
        for cell in ("G5", "I5", "H4", "H6"):
            r, c = fc.parse_cell(cell)
            self.assertTrue(col["walkable"][r][c])
            self.assertEqual(_ascii_cell(amap, cell), ".")

    def test_pallet_outside_house_cap_034914(self):
        """Pallet Town (3.0) at (6, 8) outside Red's House: door above player, trees, fence, flowers."""
        col, amap = self._load_fixture("cap-034914")
        self.assertEqual(col["player_pos"], (6, 8))
        self.assertEqual(col["npcs"], [])  # Pallet Town's NPCs are south of the 15x10 screen

        # Left tree border (cols A, B, C) blocked.
        for r in range(10):
            for c in (0, 1, 2):
                self.assertFalse(col["walkable"][r][c])

        # Red's house footprint (G1..K4) blocked, with its door at H4 = map (6, 7) rendered as D.
        for r in range(4):
            for c in range(6, 11):
                self.assertFalse(col["walkable"][r][c])
        self.assertIn((6, 7, "door"), col["warps"])
        self.assertEqual(col["warps"], [(6, 7, "door"), (15, 7, "door"), (16, 13, "door")])
        self.assertEqual(col["metatile_behaviors"][3][7], fc.MB_WARP_DOOR)
        self.assertEqual(_ascii_cell(amap, "H4"), "D")

        # Mailboxes (F4, O4), picket fence + sign (G8..K8), and Oak's Lab edge (O7..O10) blocked.
        for cell in ("F4", "O4", "G8", "H8", "I8", "J8", "K8", "O7", "O8", "O9", "O10"):
            r, c = fc.parse_cell(cell)
            self.assertFalse(col["walkable"][r][c], f"{cell} should be blocked")
            self.assertEqual(_ascii_cell(amap, cell), "#")

        # Open yard and both visible rows of red flowers (G9..J10) walkable.
        for cell in ("G5", "I5", "H6", "G9", "H9", "I9", "J9", "G10", "H10", "I10", "J10"):
            r, c = fc.parse_cell(cell)
            self.assertTrue(col["walkable"][r][c], f"{cell} should be walkable")
            self.assertEqual(_ascii_cell(amap, cell), ".")

    def test_pallet_north_exit_cap_035044(self):
        """Pallet Town (3.0) at (12, 2) facing Route 1: north connection gap, both house doors."""
        col, amap = self._load_fixture("cap-035044")
        self.assertEqual(col["player_pos"], (12, 2))
        self.assertEqual(col["npcs"], [])

        # Top 4 rows (rows 1..2 are Route 1 via north connection!): trees on A..G and J..O,
        # 2-wide opening on H..I (with Route 1 tall grass MB_TALL_GRASS = 0x02 in rows 1..2).
        for r in range(4):
            for c in range(15):
                if c in (7, 8):
                    self.assertTrue(col["walkable"][r][c], f"row {r+1} col {c} should be open path")
                else:
                    self.assertFalse(col["walkable"][r][c], f"row {r+1} col {c} should be trees")
        for cell in ("H1", "I1", "H2", "I2"):
            r, c = fc.parse_cell(cell)
            self.assertEqual(col["metatile_behaviors"][r][c], 0x02)  # MB_TALL_GRASS

        # Horizontal road across rows 5..6 is completely walkable.
        for r in (4, 5):
            self.assertTrue(all(col["walkable"][r]), f"row {r+1} should be open road")

        # Both house doors at the bottom edge of screen.png: Red's (B10) and Blue's (K10).
        self.assertEqual(_ascii_cell(amap, "B10"), "D")
        self.assertEqual(_ascii_cell(amap, "K10"), "D")
        # Blue's mailbox at I10 is blocked; path between the two houses (F7..I9, F10..H10) walkable.
        self.assertFalse(col["walkable"][9][8])
        self.assertEqual(_ascii_cell(amap, "I10"), "#")
        for cell in ("F7", "G8", "H9", "H10"):
            r, c = fc.parse_cell(cell)
            self.assertTrue(col["walkable"][r][c])

    def test_pallet_south_shore_water_and_rom_ledges(self):
        """Real ROM metatileAttributes decode Pallet Town ocean water (col=0) and Route 1 ledges."""
        rom = _load_rom()
        if rom is None:
            self.skipTest(f"ROM not found at {ROM_PATH}")
        fdir = FIXTURES_DIR / "cap-034914"
        if not (fdir / "ewram.bin").is_file() or not (fdir / "iwram.bin").is_file():
            self.skipTest("Fixture 'cap-034914' missing")

        emu = FakeEmu.from_fixture(fdir, rom)
        # Reposition player to Pallet Town (7, 15) so real VMap south-shore ocean (x=7..10, y=17..19)
        # lands at window cells H7..K9. Those ocean cells have collision=0, elevation=1, beh=0x15.
        emu.write_bytes(
            fc.ADDR_OBJECT_EVENTS + fc.OBJ_OFF_CURRENT_COORDS,
            struct.pack("<hh", 7 + fc.MAP_OFFSET, 15 + fc.MAP_OFFSET),
        )
        col_foot = fc.build_collision_grid(emu)
        self.assertNotIn("error", col_foot)
        for r in (6, 7, 8):
            for c in (7, 8, 9, 10):
                self.assertEqual(col_foot["metatile_behaviors"][r][c], fc.MB_OCEAN_WATER)
                self.assertFalse(col_foot["walkable"][r][c], "ocean water must be blocked on foot")

        # Enable PLAYER_AVATAR_FLAG_SURFING -> real ocean cells become walkable.
        emu.write_bytes(fc.ADDR_PLAYER_AVATAR + fc.AVATAR_OFF_FLAGS, bytes([fc.PLAYER_AVATAR_FLAG_SURFING]))
        col_surf = fc.build_collision_grid(emu)
        self.assertTrue(col_surf["walkable"][6][7])

        # Patch real gTileset_General ledge metatiles (135=JUMP_SOUTH, 132=JUMP_EAST, 131=JUMP_WEST)
        # into VMap around (7, 15) and verify real ROM metatileAttributes decode them.
        vmap_x, _vmap_y, vmap_ptr = struct.unpack("<iiI", emu.read_range(fc.ADDR_VMAP, 12))
        for (mx, my), mid in (((7, 16), 135), ((8, 15), 132), ((6, 15), 131)):
            blk = (1 << 10) | mid
            emu.write_bytes(
                vmap_ptr + ((my + fc.MAP_OFFSET) * vmap_x + (mx + fc.MAP_OFFSET)) * 2,
                struct.pack("<H", blk),
            )
        col_ledge = fc.build_collision_grid(emu)
        self.assertEqual(col_ledge["ledges"], {"G5": "left", "I5": "right", "H6": "down"})
        amap = fc.render_ascii(col_ledge)
        self.assertEqual(_ascii_cell(amap, "H6"), "v")
        self.assertEqual(_ascii_cell(amap, "I5"), ">")
        self.assertEqual(_ascii_cell(amap, "G5"), "<")

    def test_missing_fixture_skips(self):
        with self.assertRaises(unittest.SkipTest):
            self._load_fixture("nonexistent-fixture-name")


class BehaviorAndRobustnessTests(unittest.TestCase):
    """Self-contained unit tests for ledges, water/surfing, moving NPCs, warps, and garbage RAM."""

    def test_ledges_all_four_directions(self):
        emu = _make_synthetic_emu(
            behaviors_by_mid={
                1: fc.MB_JUMP_SOUTH,
                2: fc.MB_JUMP_NORTH,
                3: fc.MB_JUMP_WEST,
                4: fc.MB_JUMP_EAST,
            },
            tiles={
                (7, 6): (1, 1),  # H6 -> v
                (7, 4): (2, 1),  # H4 -> ^
                (6, 5): (3, 1),  # G5 -> <
                (8, 5): (4, 0),  # I5 -> > (blocked even if collision bits clear)
            },
        )
        col = fc.build_collision_grid(emu)
        self.assertNotIn("error", col)
        self.assertEqual(col["ledges"], {"H4": "up", "G5": "left", "I5": "right", "H6": "down"})
        amap = fc.render_ascii(col)
        for cell, glyph in (("H6", "v"), ("H4", "^"), ("G5", "<"), ("I5", ">")):
            r, c = fc.parse_cell(cell)
            self.assertFalse(col["walkable"][r][c])
            self.assertEqual(_ascii_cell(amap, cell), glyph)

    def test_water_blocked_on_foot_walkable_when_surfing(self):
        tiles = {
            (8, 5): (1, 0),  # I5: MB_OCEAN_WATER with col=0 (matches Pallet Town south shore)
            (9, 5): (2, 0),  # J5: MB_FAST_WATER with col=0 (always blocked)
        }
        behs = {1: fc.MB_OCEAN_WATER, 2: fc.MB_FAST_WATER}

        on_foot = _make_synthetic_emu(tiles=tiles, behaviors_by_mid=behs, avatar_flags=0x01)
        col_foot = fc.build_collision_grid(on_foot)
        self.assertFalse(col_foot["walkable"][4][8])  # I5 ocean blocked on foot
        self.assertFalse(col_foot["walkable"][4][9])  # J5 fast water blocked on foot

        surfing = _make_synthetic_emu(
            tiles=tiles,
            behaviors_by_mid=behs,
            avatar_flags=fc.PLAYER_AVATAR_FLAG_SURFING,
        )
        col_surf = fc.build_collision_grid(surfing)
        self.assertTrue(col_surf["walkable"][4][8])   # I5 ocean walkable while surfing
        self.assertFalse(col_surf["walkable"][4][9])  # J5 fast water still blocked

    def test_moving_npc_blocks_current_and_previous_tile(self):
        emu = _make_synthetic_emu(
            npcs=[(9, 5, 8, 5, True)],  # moving from I5 (8,5) -> J5 (9,5)
        )
        col = fc.build_collision_grid(emu)
        self.assertEqual(col["npcs"], ["J5"])
        self.assertFalse(col["walkable"][4][9])  # J5 currentCoords
        self.assertFalse(col["walkable"][4][8])  # I5 previousCoords while mid-step
        amap = fc.render_ascii(col)
        self.assertEqual(_ascii_cell(amap, "J5"), "N")

    def test_dynamic_warp_and_map_type_classification(self):
        emu = _make_synthetic_emu(
            src_map_type=fc.MAP_TYPE_INDOOR,
            behaviors_by_mid={1: 0x65, 2: 0x6C},  # MB_SOUTH_ARROW_WARP, MB_UP_RIGHT_STAIR_WARP
            tiles={(7, 6): (1, 0), (8, 5): (2, 0)},
            warps=[
                (7, 6, fc.MAP_DYNAMIC_BYTE, fc.MAP_DYNAMIC_BYTE),  # dynamic -> outdoor town (door)
                (8, 5, 4, 1),                                      # indoor -> indoor (stairs)
            ],
            dest_map_types={(3, 0): fc.MAP_TYPE_TOWN, (4, 1): fc.MAP_TYPE_INDOOR},
            dynamic_warp=(3, 0),
        )
        col = fc.build_collision_grid(emu)
        self.assertEqual(col["warps"], [(7, 6, "door"), (8, 5, "stairs")])
        amap = fc.render_ascii(col)
        self.assertEqual(_ascii_cell(amap, "H6"), "D")
        self.assertEqual(_ascii_cell(amap, "I5"), "S")

    def test_garbage_ram_never_raises(self):
        rom = bytearray(0x10000)

        # All-zero RAM
        col = fc.build_collision_grid(FakeEmu(bytearray(0x40000), bytearray(0x8000), rom))
        self.assertIn("error", col)
        self.assertIsInstance(fc.render_ascii(col), str)

        # All-0xFF RAM
        col = fc.build_collision_grid(
            FakeEmu(bytearray([0xFF] * 0x40000), bytearray([0xFF] * 0x8000), rom)
        )
        self.assertIn("error", col)

        # Deterministic random bytes across multiple seeds
        for seed in range(10):
            rng = random.Random(seed)
            ew = rng.randbytes(0x40000)
            iw = rng.randbytes(0x8000)
            col = fc.build_collision_grid(FakeEmu(ew, iw, rom))
            self.assertIn("error", col, f"seed {seed} unexpectedly succeeded")

        # Corrupted MapLayout size mismatch
        emu = _make_synthetic_emu()
        emu.write_bytes(fc.ADDR_VMAP, struct.pack("<ii", 20, 20))
        self.assertIn("error", fc.build_collision_grid(emu))

        # Inactive player object
        emu = _make_synthetic_emu()
        emu.write_bytes(fc.ADDR_OBJECT_EVENTS, struct.pack("<I", 0))
        self.assertIn("error", fc.build_collision_grid(emu))

        # Emulator whose read methods always raise
        class BrokenEmu:
            def read_u8(self, a): raise RuntimeError("boom")
            def read_u16(self, a): raise RuntimeError("boom")
            def read_u32(self, a): raise RuntimeError("boom")
            def read_range(self, a, n): raise RuntimeError("boom")

        col = fc.build_collision_grid(BrokenEmu())
        self.assertIn("error", col)
        self.assertIn("RuntimeError", col["error"])


if __name__ == "__main__":
    unittest.main()

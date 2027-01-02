"""Offline regressions for the FireRed harness audit fixes (no ROM or mGBA needed)."""
import base64
import gzip
import io
import json
import struct
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import qwen_red
import run_benchmark

ROOT = Path(__file__).resolve().parent.parent


class _FakeEmu:
    def __init__(self):
        self.mem = {}

    def put_u8(self, addr, val):
        self.mem[addr] = val & 0xFF

    def put_u16(self, addr, val):
        for i, b in enumerate(struct.pack("<H", val)):
            self.mem[addr + i] = b

    def put_u32(self, addr, val):
        for i, b in enumerate(struct.pack("<I", val)):
            self.mem[addr + i] = b

    def read_u8(self, addr):
        return self.mem.get(addr, 0)

    def read_u16(self, addr):
        return int.from_bytes(bytes(self.read_u8(addr + i) for i in range(2)), "little")

    def read_u32(self, addr):
        return int.from_bytes(bytes(self.read_u8(addr + i) for i in range(4)), "little")

    def read_range(self, addr, size):
        return bytes(self.read_u8(addr + i) for i in range(size))


def _import_frlg():
    """Import frlg.py even in environments without pokemon_agent installed."""
    if "frlg" in sys.modules:
        return sys.modules["frlg"]
    emu_mod = types.ModuleType("pokemon_agent.emulator")
    emu_mod._EXT_MAP = {}
    emu_mod.PyGBAEmulator = type("PyGBAEmulator", (), {})
    fr_mod = types.ModuleType("pokemon_agent.memory.firered")
    fr_mod.FireRedMemoryReader = type("FireRedMemoryReader", (), {"__init__": lambda self, emu: setattr(self, "emu", emu)})
    mem_mod = types.ModuleType("pokemon_agent.memory")
    mem_mod.firered = fr_mod
    pkg = types.ModuleType("pokemon_agent")
    pkg.emulator = emu_mod
    pkg.memory = mem_mod
    with patch.dict(sys.modules, {
        "pokemon_agent": pkg,
        "pokemon_agent.emulator": emu_mod,
        "pokemon_agent.memory": mem_mod,
        "pokemon_agent.memory.firered": fr_mod,
    }):
        import frlg
        return frlg


class ShrinkPngTests(unittest.TestCase):
    def _png(self, size):
        buf = io.BytesIO()
        Image.new("RGB", size, (10, 20, 30)).save(buf, "PNG")
        return buf.getvalue()

    def test_red_keeps_480x432_integer_3x(self):
        out = Image.open(io.BytesIO(base64.b64decode(qwen_red.shrink_png(self._png((160, 144))))))
        self.assertEqual(out.size, (480, 432))

    def test_firered_keeps_3_to_2_aspect_at_480x320_integer_2x(self):
        out = Image.open(io.BytesIO(base64.b64decode(qwen_red.shrink_png(self._png((240, 160))))))
        self.assertEqual(out.size, (480, 320))


class FRLGStateAndInstallTests(unittest.TestCase):
    def test_item_use_screen_is_busy_only_while_animating_or_printing(self):
        frlg = _import_frlg()
        emu = _FakeEmu()
        emu.put_u32(frlg._MAIN + 4, frlg._CB2_ITEM_USE | 1)
        # Animation task active -> busy
        emu.put_u32(frlg._TASKS, 0x0811DDA4 | 1)
        emu.put_u8(frlg._TASKS + 4, 1)
        self.assertEqual(frlg.input_state(emu, {}), "busy")
        # Animation ends, text printer 0 still printing -> busy
        emu.put_u8(frlg._TASKS + 4, 0)
        emu.put_u8(frlg._PRINTER0_ACTIVE, 1)
        self.assertEqual(frlg.input_state(emu, {}), "busy")
        # Text finishes, waiting for A/B -> free (so _settle_gba clears instead of capping at 6 s)
        emu.put_u8(frlg._PRINTER0_ACTIVE, 0)
        self.assertEqual(frlg.input_state(emu, {}), "free")

    def test_ui_open_and_menu_open(self):
        frlg = _import_frlg()
        emu = _FakeEmu()
        sb1 = 0x0202552C
        emu.put_u32(frlg.SB1_PTR, sb1)
        emu.put_u8(sb1 + 4, 3)
        emu.put_u8(sb1 + 5, 0)  # Pallet Town loaded
        emu.put_u32(frlg._MAIN + 4, frlg._CB2_OVERWORLD | 1)
        self.assertFalse(frlg.ui_open(emu, {}))
        self.assertFalse(frlg.menu_open(emu, {}))
        # Start menu task active -> both ui_open and menu_open
        emu.put_u32(frlg._TASKS, 0x0806F1F0 | 1)
        emu.put_u8(frlg._TASKS + 4, 1)
        self.assertTrue(frlg.ui_open(emu, {}))
        self.assertTrue(frlg.menu_open(emu, {}))
        # Subscreen (Bag) -> both ui_open and menu_open
        emu.put_u8(frlg._TASKS + 4, 0)
        emu.put_u32(frlg._MAIN + 4, 0x08107EE0 | 1)
        self.assertTrue(frlg.ui_open(emu, {}))
        self.assertTrue(frlg.menu_open(emu, {}))
        # Battle -> ui_open is True, menu_open is False
        emu.put_u32(frlg._MAIN + 4, frlg._CB2_BATTLE | 1)
        emu.put_u8(frlg._MAIN + 0x439, 2)
        self.assertTrue(frlg.ui_open(emu, {}))
        self.assertFalse(frlg.menu_open(emu, {}))

    def test_unloaded_map_zero_never_labels_as_battle_colosseum(self):
        frlg = _import_frlg()
        frlg.install()
        emu = _FakeEmu()
        sb1 = 0x0202552C
        emu.put_u32(frlg.SB1_PTR, sb1)
        # map_id 0.0 with unloaded gMapHeader (title screen / intro)
        reader = frlg._fr.FireRedMemoryReader(emu)
        info = reader.read_map_info()
        self.assertFalse(info["loaded"])
        self.assertIsNone(info["map_name"])
        # Loaded Oak's Lab (4.3) resolves from MAP_NAMES
        emu.put_u8(sb1 + 4, 4)
        emu.put_u8(sb1 + 5, 3)
        emu.put_u32(0x02036DFC, 0x08350000)  # valid ROM layout ptr -> loaded=True
        info = reader.read_map_info()
        self.assertTrue(info["loaded"])
        self.assertEqual(info["map_name"], "Pallet Town Oak's Lab")


class PackagingAndReceiptsTests(unittest.TestCase):
    def test_dockerfiles_copy_all_runtime_modules(self):
        required = ("xai_auth.py", "frlg.py", "frlg_reader.py", "frlg_collision.py",
                    "frlg_milestones.py", "frlg_mapnames.py", "frlg_tab.py", "stream_v2.html")
        for rel in ("docker/Dockerfile", "docker/Dockerfile.frlg", "docker/Dockerfile.frlg-layer"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            for mod in required:
                self.assertIn(mod, text, f"{rel} missing {mod}")

    def test_committed_firered_blackouts_match_logged_whiteouts(self):
        for summary_path in sorted(ROOT.glob("runs/*/summary.json")):
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            if summary.get("category") != "frlg-tab":
                continue
            folder = summary_path.parent
            plain = folder / "log.jsonl"
            opener = (open(plain, encoding="utf-8") if plain.exists()
                      else gzip.open(folder / "log.jsonl.gz", "rt", encoding="utf-8"))
            logged = []
            with opener as lines:
                for line in lines:
                    row = json.loads(line)
                    if "whited out!" in str(row.get("feedback") or "").lower():
                        logged.append(row.get("turn"))
            self.assertEqual(list(summary.get("blackouts") or []), logged, summary_path.name)


if __name__ == "__main__":
    unittest.main()

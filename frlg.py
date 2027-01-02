"""Pokémon FireRed (GBA) support for serve_live.py: a working mGBA emulator and a minimal RAM reader.

Upstream pokemon-agent ships a PyGBA backend and a FireRed reader skeleton, but neither runs:
  - PyGBAEmulator.get_screen reads `pygba.screen`, which pygba does not have, and save/load call
    pygba methods that do not exist. mGBA only renders into a video buffer set BEFORE core.reset().
  - its press() is pygba's 2-frame tap, which in Gen 3 only turns the player. A held direction of
    16 frames walks one tile (measured 2026-11-18 on the spike: left x2 moved x 6 -> 4).
  - every public FireRedMemoryReader method raises NotImplementedError.
install() fixes the first two by swapping the emulator factory, and fills the reader with what the
stream and the RVB runner need now: map and position from SaveBlock1. Party, bag, battle, dialog and
badges come later, with the full v2 reader.

FireRed US v1.0 (BPRE rev 0) only: the addresses below are that revision's.
"""
import pokemon_agent.emulator as _emu_mod
from pokemon_agent.emulator import PyGBAEmulator
from pokemon_agent.memory import firered as _fr

SB1_PTR = 0x03005008   # gSaveBlock1Ptr. The block is relocated (DMA) at boot and on map loads: follow it every read.
SB2_PTR = 0x0300500C   # gSaveBlock2Ptr: playerName[8] at +0, options u16 at +0x14 (textSpeed in bits 0-2)
_SB2_OPTIONS = 0x14
_TEXT_FAST = 2         # 0 slow, 1 mid (the new-game default), 2 fast. Verified 2026-11-18: a fresh save reads 1.
_EWRAM = (0x02000000, 0x02040000)
_DIRECTIONS = {"up", "down", "left", "right"}
_WALK_HOLD = 16        # frames; a shorter hold only turns in Gen 3
_AUDIO_PER_FRAME = 800 # 48000 Hz / 60 frames a second, serve_live's pace


class FRLGEmulator(PyGBAEmulator):
    BUTTONS = ["a", "b", "start", "select", "up", "down", "left", "right", "l", "r"]

    def load(self, rom_path: str) -> None:
        import mgba.image
        import mgba.log
        from pygba.pygba import KEY_MAP
        mgba.log.silence()   # mGBA logs every DMA/SWI to stdout otherwise
        super().load(rom_path)
        self._img = mgba.image.Image(240, 160)
        self._gba.core.set_video_buffer(self._img)
        self._gba.core.reset()   # mGBA only renders into a buffer set before reset (pygba's gym env does the same)
        self._audio = None       # built on the first read_audio, after reset has set the core's clock
        self._keys = {k.lower(): v for k, v in KEY_MAP.items()}   # pygba spells A/B/L/R in capitals, the rest in lowercase

    def press(self, button: str, frames: int = 1) -> None:
        """Hold `button` for `frames` frames through self.tick, so serve_live's wrapped tick keeps the
        stream fed and paced during the hold (pygba's own press runs the frames internally)."""
        b = button.lower()
        if b not in self._keys:
            raise ValueError(f"Unknown button '{button}'. Valid: {self.BUTTONS}")
        if b in _DIRECTIONS:
            frames = max(frames, _WALK_HOLD)
        key = self._keys[b]
        self._gba.core.add_keys(key)
        try:
            self.tick(max(frames, 2))
        finally:
            self._gba.core.clear_keys(key)

    def release_all(self) -> None:
        for key in self._keys.values():
            self._gba.core.clear_keys(key)

    def get_screen(self):
        return self._img.to_pil().convert("RGB")

    def read_audio(self) -> bytes:
        """The s16le stereo samples since the last call, 800 per frame. serve_live paces frames at 1/60 s, a
        hair faster than the GBA's 59.7275 fps, so the resampler rate is set per FRAME: asking for a plain
        48000 would make 0.45% more audio than wall time and the ring would drop samples forever."""
        import mgba.core
        core = self._gba.core
        if self._audio is None:
            self._audio = core.get_audio_channels()
            self._audio.set_rate(_AUDIO_PER_FRAME * core.frequency / core.frame_cycles)
            self._audio.clear()
        n = self._audio.available
        if n <= 0:
            return b""
        buf = mgba.core.ffi.new(f"short[{2 * n}]")
        self._audio.read_into(buf, n)
        return bytes(mgba.core.ffi.buffer(buf))

    def save_state(self, path: str) -> None:
        import mgba.core
        state = self._gba.core.save_raw_state()
        if not state:
            raise RuntimeError("mGBA save_raw_state failed")
        with open(path, "wb") as f:
            f.write(bytes(mgba.core.ffi.buffer(state)))

    def load_state(self, path: str) -> None:
        import mgba.core
        with open(path, "rb") as f:
            raw = f.read()
        if not self._gba.core.load_raw_state(mgba.core.ffi.new(f"unsigned char[{len(raw)}]", raw)):
            raise RuntimeError(f"mGBA load_raw_state failed: {path}")

    def read_range(self, addr: int, size: int) -> bytes:
        return bytes(self._gba.read_u8(addr + i) for i in range(size))

    def write_u16(self, addr: int, value: int) -> None:
        self._gba.core.memory.u16[addr] = value


def hold_fast_text(emu) -> bool:
    """Keep the in-game TEXT SPEED option on Fast. A new game writes Mid into SaveBlock2 during Oak's
    intro, so this runs on every idle tick rather than once; it also holds Fast if a model changes it in
    OPTIONS. It is the setting a human picks in the first minutes, the same for every model, and it only
    shortens how long each dialog page takes to print. Returns True when it changed the byte."""
    p = emu.read_u32(SB2_PTR)
    if not _EWRAM[0] <= p < _EWRAM[1]:
        return False
    opt = emu.read_u16(p + _SB2_OPTIONS)
    if opt & 7 == _TEXT_FAST:
        return False
    emu.write_u16(p + _SB2_OPTIONS, (opt & ~7) | _TEXT_FAST)
    return True


def _sb1(self):
    p = self.emu.read_u32(SB1_PTR)
    return p if _EWRAM[0] <= p < _EWRAM[1] else None


def _read_player(self):
    p = _sb1(self)
    if p is None:
        return {"position": {"x": None, "y": None}, "facing": None}
    return {"position": {"x": self.emu.read_u16(p), "y": self.emu.read_u16(p + 2)}, "facing": None}


def _read_map_info(self):
    p = _sb1(self)
    if p is None:
        return {"map_id": None, "map_name": None}
    group, num = self.emu.read_u8(p + 4), self.emu.read_u8(p + 5)
    return {"map_id": f"{group}.{num}", "map_name": f"Map {group}.{num}"}


_FLAGS = 0x0EE0            # SaveBlock1.flags (include/global.h)
_KEY_ITEMS, _N_KEY_ITEMS = 0x03B8, 30   # SaveBlock1.bagPocket_KeyItems: {u16 itemId, u16 quantity}; the id is not encrypted
_SYS_FLAGS = 0x800         # include/constants/flags.h
_BADGES = ["Boulder", "Cascade", "Thunder", "Rainbow", "Soul", "Marsh", "Volcano", "Earth"]  # FLAG_BADGE01_GET.. = SYS+0x20..
_FLAG_POKEMON_GET, _FLAG_POKEDEX_GET = _SYS_FLAGS + 0x28, _SYS_FLAGS + 0x29
_ITEM_OAKS_PARCEL = 349


def _read_flags(self):
    p = _sb1(self)
    if p is None:
        return {}

    def flag(n: int) -> bool:
        return bool(self.emu.read_u8(p + _FLAGS + n // 8) >> (n % 8) & 1)

    key_items = [self.emu.read_u16(p + _KEY_ITEMS + 4 * i) for i in range(_N_KEY_ITEMS)]
    return {"badges": [name for i, name in enumerate(_BADGES) if flag(_SYS_FLAGS + 0x20 + i)],
            "has_pokemon": flag(_FLAG_POKEMON_GET), "has_pokedex": flag(_FLAG_POKEDEX_GET),
            "has_oaks_parcel": _ITEM_OAKS_PARCEL in key_items}


def map_loaded(emu) -> bool:
    """True once the player is on a real map: SaveBlock1 is placed and the map is not 0.0 (title/intro)."""
    p = emu.read_u32(SB1_PTR)
    if not _EWRAM[0] <= p < _EWRAM[1]:
        return False
    return (emu.read_u8(p + 4), emu.read_u8(p + 5)) != (0, 0)


def install() -> None:
    """Point pokemon-agent's emulator factory at FRLGEmulator, and its FireRed reader at frlg_reader's full
    reader (party, battle, dialog, money, names from ROM), with map names from the decomp's map table."""
    from frlg_mapnames import MAP_NAMES
    from frlg_reader import FireRedReader
    _emu_mod._EXT_MAP[".gba"] = FRLGEmulator   # create_emulator picks the class by ROM extension
    R = _fr.FireRedMemoryReader

    def full(self):
        r = self.__dict__.get("_full")
        if r is None or r.emu is not self.emu:
            r = self.__dict__["_full"] = FireRedReader(self.emu)
        return r

    def read_map_info(self):
        info = full(self).read_map_info() or {}
        info["map_name"] = MAP_NAMES.get(info.get("map_id"), info.get("map_name"))  # "Pallet Town Oak's Lab", not "PALLET TOWN"
        return info

    for name in ("read_player", "read_party", "read_bag", "read_battle", "read_dialog", "read_flags"):
        setattr(R, name, (lambda n: lambda self: getattr(full(self), n)())(name))
    R.read_map_info = read_map_info

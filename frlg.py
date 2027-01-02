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
        # pygba caches full region byte copies in _mem_cache and only clears on tick();
        # loading directly into mGBA's core leaves stale RAM cached until cleared here.
        self._gba._mem_cache.clear()
        if self._audio is not None:
            self._audio.clear()

    def read_range(self, addr: int, size: int) -> bytes:
        if size <= 0:
            return b""
        if (addr >> 24) == ((addr + size - 1) >> 24):
            return bytes(self._gba.read_memory(addr, size))
        return bytes(self._gba.read_u8(addr + i) for i in range(size))

    def write_u16(self, addr: int, value: int) -> None:
        self._gba.core.memory.u16[addr] = value
        self._gba._mem_cache.clear()


# ---- is the game listening to buttons right now? (pokefirered.sym, BPRE rev 0) ----
_MAIN = 0x030030F0           # gMain: callback2 at +4, inBattle = bit 1 of +0x439
_PALETTE_FADE = 0x02037AB8   # gPaletteFade: active = bit 7 of byte 7
_TASKS = 0x03005090          # gTasks[16], stride 0x28: func at +0, isActive at +4
_AVATAR_TILE_STATE = 0x0203707B   # gPlayerAvatar.tileTransitionState: 1 = between tiles
_BATTLE_BG0_Y = 0x02022976   # gBattle_BG0_Y: 160 = FIGHT/BAG/POKeMON/RUN, 320 = move list, 0 = battle text
_LVLUP_BOX = 0x02023FC4 + 0x1E    # gBattleScripting.drawlvlupboxState: 1-9 = the level-up stats box, which only A clears; it rests at 10
_BG_CONFIGS = 0x030008E8     # sGpuBgConfigs2[0].tilemap at +4
_CB2_OVERWORLD, _CB2_BATTLE = 0x080565B4, 0x08011100
_CB2_LOADING = {0x080565A8,   # CB2_OverworldBasic: the field keeps drawing under a battle wipe or map change, input off
                0x0805671C, 0x0805674C, 0x080567DC, 0x08056808, 0x080566A4,   # map loads, back to the field, white-out
                0x080568A8, 0x080568C4, 0x080568E0,
                0x0800FD9C, 0x0800FE24, 0x08010508, 0x0807FB40, 0x0807FBA0, 0x080804AC,
                0x08108CF0, 0x080777E8,  # battle set-up, end, and return from the bag or party screen
                0x080CDD18, 0x080CE0E8,  # evolution scene set-up
                0x0809AE14, 0x08107EB8, 0x08107F10, 0x08124D90,   # opening the shop list, the bag
                0x0811EBD0, 0x08126EB0, 0x08124C8C, 0x08122DBC, 0x08125E84,   # the party screen
                0x08122D78, 0x08125E4C, 0x08135C34, 0x080895B8, 0x0810275C, 0x08102858,   # summary, Trainer Card, Pokedex
                0x08088454, 0x08088388, 0x08131894, 0x08124DA0, 0x0813CE30, 0x08124DB0,   # options, TM animation, TM Case, Berry Pouch
                0x0809D9E0, 0x08130C64, 0x080C0100, 0x0808C7B4, 0x08128184,   # naming, Town Map, PC exit, back to battle
                0x080C9BD0, 0x080C9BFC}  # the title card on entering a cave (Mt. Moon), longer on the first visit
_CB2_ITEM_USE = 0x0811C6FC     # item-use animation screen ("X was used on Y."): animates, then waits for A/B
_TASKS_ITEM_USE_BUSY = {0x0811DDA4, 0x0811D9BC}  # item-use sparkle animation and post-text stat/HP update
_PRINTER0_ACTIVE = 0x02020034 + 0x1B             # sTextPrinters[0].active
_TASKS_BUSY = {0x0807DFBC, 0x0807E2CC, 0x0807E31C, 0x0807E718, 0x0807E784, 0x0807E80C, 0x0807E980, 0x0807EC34,  # doors, stairs
               0x0807F620, 0x08084484, 0x080847C0, 0x08084A24,   # battle wipe, falls, escalators
               0x080F83D0}   # Viridian Forest's title card
_TASK_DEX_ENTRY = 0x08106BE8   # the new Pokédex entry shown after a catch: only A clears it, as Red's macro does
_TASKS_CHOICE = {0x0809CE54, 0x0809CC98, 0x080CBB28, 0x0806F1F0,   # yes/no, multichoice, list menu, Start menu
                 0x0809AC10, 0x0808C39C}   # the shop's BUY/SELL menu, the PC's menu
_TASK_MESSAGE = 0x080BF534     # a shop, bag or party screen is printing a line and moves on by itself
_CB2_EVOLUTION = 0x080CE710    # the evolution scene, once its graphics are up


def input_state(emu, dialog: dict) -> str:
    """What a button press would do on this frame, given the reader's dialog read:
      page    a text page that A clears or speeds up
      choice  a menu or YES/NO is up: the player decides
      busy    the game is moving on by itself (fade, door, battle wipe, attack animation, cutscene)
      evolving  the evolution animation: it runs by itself, but B still cancels it
      idle    a text box is up, nothing is printing or waiting, and no known menu is open
      free    the player can act (walk, or press on a screen this function does not know)
    Reads RAM only. It never says WHICH choice is up or what to press."""
    cb2 = emu.read_u32(_MAIN + 4) & ~1
    if emu.read_u8(_PALETTE_FADE + 7) & 0x80 or cb2 in _CB2_LOADING:
        return "busy"
    page = bool(dialog.get("waiting_for_input") or dialog.get("printing"))
    funcs = {emu.read_u32(_TASKS + 0x28 * i) & ~1 for i in range(16) if emu.read_u8(_TASKS + 0x28 * i + 4)}
    if cb2 == _CB2_BATTLE:
        if _TASK_DEX_ENTRY in funcs:   # first: its page draws over the spot _battle_yes_no looks at
            return "page"
        if emu.read_u16(_BATTLE_BG0_Y) or _battle_yes_no(emu):
            return "choice"
        if page or 0 < emu.read_u8(_LVLUP_BOX) < 10:
            return "page"
        return "busy"      # battle text and animations run on their own until the next menu
    if _TASK_MESSAGE in funcs:
        return "busy"
    if cb2 == _CB2_ITEM_USE:
        if (funcs & _TASKS_ITEM_USE_BUSY) or emu.read_u8(_PRINTER0_ACTIVE) != 0:
            return "busy"
        return "free"
    if cb2 == _CB2_EVOLUTION:
        return "choice" if _battle_yes_no(emu) else "page" if page else "evolving"
    if cb2 != _CB2_OVERWORLD:
        return "page" if page else "idle" if dialog.get("active") else "free"
    if funcs & _TASKS_BUSY:
        return "busy"
    if funcs & _TASKS_CHOICE:
        return "choice"
    if page:
        return "page"
    if dialog.get("active"):
        return "idle"
    if emu.read_u8(_AVATAR_TILE_STATE) == 1:
        return "busy"
    if emu.read_u8(0x03000F9C) and emu.read_u8(0x03000EA8) == 0:   # controls locked by a running script: a cutscene
        return "busy"
    return "free"


def in_battle(emu) -> bool:
    return bool(emu.read_u8(_MAIN + 0x439) & 2)


def in_evolution(emu) -> bool:
    return emu.read_u32(_MAIN + 4) & ~1 == _CB2_EVOLUTION


def ui_open(emu, dialog: dict) -> bool:
    """True when a battle, menu, screen, or text box is open so directional presses move a cursor, not the player."""
    if in_battle(emu):
        return True
    cb2 = emu.read_u32(_MAIN + 4) & ~1
    if cb2 != _CB2_OVERWORLD:
        return True
    if dialog.get("active"):
        return True
    return input_state(emu, dialog) in ("page", "choice", "idle", "evolving")


def menu_open(emu, dialog: dict) -> bool:
    """True when a non-battle menu/subscreen is open over or instead of the overworld map."""
    if in_battle(emu) or not map_loaded(emu):
        return False
    cb2 = emu.read_u32(_MAIN + 4) & ~1
    if cb2 != _CB2_OVERWORLD:
        return True
    return input_state(emu, dialog) == "choice"


def _battle_yes_no(emu) -> bool:
    """HandleBattleWindow(23, 8, 29, 13) draws the battle YES/NO frame on BG0 and clears it to 0 after."""
    tilemap = emu.read_u32(_BG_CONFIGS + 4)
    return _EWRAM[0] <= tilemap < _EWRAM[1] - 0x800 and emu.read_u16(tilemap + (8 * 32 + 23) * 2) != 0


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
        if info.get("loaded"):
            info["map_name"] = MAP_NAMES.get(info.get("map_id"), info.get("map_name"))  # "Pallet Town Oak's Lab", not "PALLET TOWN"
        else:
            info["map_name"] = None  # title/intro has zeroed map 0.0; never label it "Battle Colosseum 2 P"
        return info

    for name in ("read_player", "read_party", "read_bag", "read_battle", "read_dialog", "read_flags"):
        setattr(R, name, (lambda n: lambda self: getattr(full(self), n)())(name))
    R.read_map_info = read_map_info

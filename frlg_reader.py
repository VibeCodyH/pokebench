"""Read Pokémon FireRed US v1.0 (BPRE, revision 0) using an emulator's memory bus.

The symbol addresses below come from pret's pokefirered.sym for this revision.
Only ROM strings are cached. All pointers, including both save blocks, are live.
"""

import struct

# pokefirered.sym line numbers. Sizes are bytes.
TEXT_PRINTERS = 0x02020034       # 10  sTextPrinters[32], stride 0x24
FIELD_TEXT = 0x02021D18          # 30  gStringVar4[1000]
MAIN_CALLBACK2 = 0x030030F4      # gMain.callback2
EVOLUTION_SCENE = 0x080CE710     # CB2_EvolutionSceneUpdate
BATTLE_BG_Y = 0x02022976         # 52  gBattle_BG0_Y
BATTLE_TEXT = 0x0202298C         # 63  gDisplayedStringBattle[300]
BATTLE_FLAGS = 0x02022B4C        # 68  gBattleTypeFlags
BATTLE_MONS = 0x02023BE4         # 86  gBattleMons[4], stride 0x58
PARTY_COUNT = 0x02024029         # 158 gPlayerPartyCount
PARTY = 0x02024284               # 161 gPlayerParty[6], stride 0x64
MAP_HEADER = 0x02036DFC          # 198 gMapHeader
OBJECTS = 0x02036E38             # 205 gObjectEvents[16], stride 0x24
AVATAR = 0x02037078              # 206 gPlayerAvatar
MESSAGE_BOX = 0x0203709C         # 209 sMessageBoxType
QUEST_LOG = 0x0203ADFA           # 469 gQuestLogState
BG_CONFIGS = 0x030008E8          # 622 sGpuBgConfigs2
SCRIPT_STATUS = 0x03000EA8       # 663 sGlobalScriptContextStatus
SCRIPT_CONTEXT = 0x03000EB0      # 665 sGlobalScriptContext
FIELD_LOCK = 0x03000F9C          # 668 sLockFieldControls
MAIN = 0x030030F0                # 745 gMain
TEXT_FLAGS = 0x03003E50          # 760 gTextFlags
CONTROLLERS = 0x03004FE0         # 802 gBattlerControllerFuncs[4]
SB1_PTR = 0x03005008             # 809 gSaveBlock1Ptr
SB2_PTR = 0x0300500C             # 810 gSaveBlock2Ptr
QUEST_PLAYBACK = 0x03005E88      # 866 gQuestLogPlaybackState
POKEDUDE_STATES = 0x03005EE0     # 877 gPokedudeBattlerStates[4]

WAIT_BUTTON = 0x0806B898         # 4651 WaitForAorBPress (Thumb symbol)
# battle_controller_pokedude.c: these callbacks require A after printer 24 finishes.
TUTORIAL_WAIT = {
    0x08159BA8: 3,               # 12914 PokedudeAction_PrintVoiceoverMessage
    0x08159D04: 4,               # 12915 PokedudeAction_PrintMessageWithHealthboxPals
}
SPECIES_NAMES = 0x08245EE0       # 26690 gSpeciesNames, 0x11B4 bytes
MOVE_NAMES = 0x08247094          # 26691 gMoveNames, 0x1207 bytes
TYPE_NAMES = 0x0824F1A0          # 26774 gTypeNames, 0x7E bytes
DEX_NUMBERS = 0x08251FEE         # 26908 sSpeciesToNationalPokedexNum, 0x336 bytes
SPECIES_INFO = 0x08254784        # 26981 gSpeciesInfo, 0x2D10 bytes
ITEMS = 0x083DB028               # 33955 gItems, 0x4074 bytes
MAP_NAMES = 0x083F1CAC           # 36394 sMapNames, 0x1B4 bytes
LINK_STANDBY = 0x083FE714        # 37030 gText_LinkStandby[17]

# include/gba/defines.h, ROM mapping of the 16 MiB BPRE cartridge.
EWRAM, IWRAM, ROM = 0x02000000, 0x03000000, 0x08000000
REGIONS = ((EWRAM, EWRAM + 0x40000), (IWRAM, IWRAM + 0x8000), (ROM, ROM + 0x1000000))

# include/global.h, SaveBlock1.flags and SaveBlock2.encryptionKey.
FLAGS, KEY = 0xEE0, 0xF20
BADGE01, POKEMON_GET, POKEDEX_GET = 0x820, 0x828, 0x829  # include/constants/flags.h
BADGES = ("Boulder", "Cascade", "Thunder", "Rainbow", "Soul", "Marsh", "Volcano", "Earth")
DIRECTIONS = {1: "down", 2: "up", 3: "left", 4: "right"}  # constants/global.h

# Physical order in BoxPokemon.secure (inverse of the indices in pokemon.c:GetSubstruct).
ORDERS = ("GAEM GAME GEAM GEMA GMAE GMEA AGEM AGME AEGM AEMG AMGE AMEG "
          "EGAM EGMA EAGM EAMG EMGA EMAG MGAE MGEA MAGE MAEG MEGA MEAG").split()

# English charmap.txt and include/characters.h. Player and mon names share this font.
CHARSET = {
    **dict(enumerate(" ÀÁÂÇÈÉÊËÌ")),
    **dict(enumerate("ÎÏÒÓÔŒÙÚÛÑßàá", 0x0B)),
    **dict(enumerate("çèéêëì", 0x19)),
    **dict(enumerate("îïòóôœùúûñºª", 0x20)),
    0x2C: "ᵉʳ", 0x2D: "&", 0x2E: "+", 0x34: "Lv", 0x35: "=", 0x36: ";",
    0x37: " ", 0x50: "▯", 0x51: "¿", 0x52: "¡", 0x53: "PK", 0x54: "MN",
    0x55: "PO", 0x56: "Ké", 0x57: "BL", 0x58: "O", 0x59: "CK",
    0x5A: "Í", 0x5B: "%", 0x5C: "(", 0x5D: ")", 0x68: "â", 0x6F: "í",
    0x77: " ", 0x79: "↑", 0x7A: "↓", 0x7B: "←", 0x7C: "→",
    0x84: "ᵉ", 0x85: "<", 0x86: ">", 0xA0: "ʳᵉ",
    **dict(enumerate("0123456789!?.-·…“”‘’♂♀¥,×/", 0xA1)),
    **dict(enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz▶:ÄÖÜäöü", 0xBB)),
}
KANA = {
    **CHARSET, **dict(enumerate("　あいうえおかきくけこさしすせそたちつてとなにぬねの"
        "はひふへほまみむめもやゆよらりるれろわをんぁぃぅぇぉゃゅょ"
        "がぎぐげござじずぜぞだぢづでどばびぶべぼぱぴぷぺぽっ"
        "アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホ"
        "マミムメモヤユヨラリルレロワヲンァィゥェォャュョガギグゲゴ"
        "ザジズゼゾダヂヅデドバビブベボパピプペポッ")),
    0xAB: "！", 0xAC: "？", 0xAD: "。", 0xAE: "ー", 0xB0: "‥",
}
# Argument lengths after FC xx in text.c:RenderText. Arguments can themselves be FF.
CONTROL_ARGS = (0, 1, 1, 1, 3, 1, 1, 0, 1, 0, 0, 2, 1, 1, 1, 0, 2, 1, 1, 1, 1, 0, 0, 0, 0)
ICONS = ("[A]", "[B]", "[L]", "[R]", "[START]", "[SELECT]", "↑", "↓", "←", "→", "↕", "↔", "[D-pad]")
EXTRAS = ("↑", "↓", "←", "→", "+", "Lv", "PP", "ID", "No", "_", *"①②③④⑤⑥⑦⑧⑨()◎△×")


def _decode(raw, *, japanese=False, printer_state=None):
    """Decode fixed-width names or the consumed prefix of a printer's current page."""
    lines = [""]
    i = 0
    while raw and i < len(raw):
        char = raw[i]
        i += 1
        if char == 0xFF:
            break
        if char == 0xFC:
            if i == len(raw) or raw[i] >= len(CONTROL_ARGS):
                break
            command = raw[i]
            i += 1 + CONTROL_ARGS[command]
            if i > len(raw):
                break
            if command == 0x15 or command == 0x16:
                japanese = command == 0x15
            elif command == 0x0F:
                lines = [""]
            elif command == 0x0C:  # escaped font glyph
                lines[-1] += "+" if raw[i - 1] == 0xFB else "?"
        elif char in (0xF8, 0xF9, 0xFD):
            if i == len(raw):
                break
            arg = raw[i]
            i += 1
            table = ICONS if char == 0xF8 else EXTRAS
            if char != 0xFD:
                lines[-1] += table[arg] if arg < len(table) else "?"
        elif char == 0xFE:
            lines.append("")
        elif char in (0xFA, 0xFB):
            # The marker is consumed *before* the player acknowledges it.
            if i == len(raw) and printer_state in (2, 3):
                break
            lines = [""] if char == 0xFB else lines[1:] + [""]
        else:
            lines[-1] += (KANA if japanese else CHARSET).get(char, "?")
    return "\n".join(lines).strip() or None


def _u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _status(value):
    # include/constants/battle.h STATUS1_*. Bits 8..11 count turns of toxic poison.
    if value & ~0xFFF:
        return None
    parts = [f"SLP({value & 7})"] if value & 7 else []
    for mask, name in ((8, "PSN"), (16, "BRN"), (32, "FRZ"), (64, "PAR"), (128, "TOX")):
        if value & mask:
            parts.append(name)
    return "/".join(parts) or "OK"


def _vitals(level, hp, maximum, status):
    return {"level": level if 1 <= level <= 100 else None,
            "hp": hp if hp <= maximum < 0xFFFF else None,
            "max_hp": maximum if maximum < 0xFFFF else None, "status": _status(status)}


class FireRedReader:
    """Duck-typed GameMemoryReader. The only dependency is emu.read_range(addr, n)."""

    def __init__(self, emu):
        self.emu = emu
        self._names = {}

    @property
    def game_name(self):
        return "Pokemon FireRed (USA)"

    def _read(self, base, size, offset=0):
        if base is None:
            return None
        addr = base + offset
        if not any(start <= addr and addr + size <= end for start, end in REGIONS):
            return None
        try:
            data = self.emu.read_range(addr, size)
            return bytes(data) if len(data) == size else None
        except (IndexError, KeyError, OSError, RuntimeError, ValueError, TypeError, OverflowError):
            return None

    def _uint(self, base, size=1, offset=0):
        data = self._read(base, size, offset)
        return int.from_bytes(data, "little") if data else None

    def _save(self, symbol):
        ptr = self._uint(symbol, 4)
        size = 0x3D68 if symbol == SB1_PTR else 0xF24  # sizeof(SaveBlock1/2)
        if ptr is not None and ptr % 4 == 0 and EWRAM <= ptr <= REGIONS[0][1] - size:
            return ptr
        return None

    def _rom_name(self, addr, length):
        if addr is None or not ROM <= addr < REGIONS[2][1]:
            return None
        key = (addr, length)
        if key not in self._names:
            raw = self._read(addr, length)
            if not raw or 0xFF not in raw:
                return None
            self._names[key] = _decode(raw)
        return self._names[key]

    def _badges(self, sb1):
        bits = self._uint(sb1, offset=FLAGS + BADGE01 // 8)
        badges = None if bits is None else [name for i, name in enumerate(BADGES) if bits & (1 << i)]
        return {"badges": badges, "badge_count": None if badges is None else len(badges)}

    def _facing(self):
        slot = self._uint(AVATAR, offset=5)  # global.fieldmap.h: PlayerAvatar.objectEventId
        if slot is not None and slot < 16:
            obj = self._read(OBJECTS, 0x19, slot * 0x24)
            if obj and obj[0] & 1 and obj[2] & 1:  # ObjectEvent.active and isPlayer
                return DIRECTIONS.get(obj[0x18] & 15)
        return None

    def read_player(self):
        sb1, sb2 = self._save(SB1_PTR), self._save(SB2_PTR)
        # include/global.h: SaveBlock1.pos is Coords16 (signed), money is encrypted.
        pos = self._read(sb1, 4)
        x, y = struct.unpack("<hh", pos) if pos else (None, None)
        cipher, key = self._uint(sb1, 4, 0x290), self._uint(sb2, 4, KEY)
        money = cipher ^ key if cipher is not None and key is not None else None
        # SaveBlock2.playerTrainerId[4] starts at an unaligned address.
        clock = self._read(sb2, 4, 0x0E)
        options = self._uint(sb2, offset=0x14)
        return {
            "name": _decode(self._read(sb2, 8)), "rival_name": _decode(self._read(sb1, 8, 0x3A4C)),
            "gender": {0: "boy", 1: "girl"}.get(self._uint(sb2, offset=8)),
            "trainer_id": self._uint(sb2, 4, 0x0A),
            "text_speed": {0: "Slow", 1: "Mid", 2: "Fast"}.get(options & 7 if options is not None else None),
            "play_time": (f"{_u16(clock, 0)}:{clock[2]:02}:{clock[3]:02}"
                          if clock and clock[2] < 60 and clock[3] < 60 else None),
            "money": money if money is not None and money <= 999999 else None,
            "position": {"x": x, "y": y}, "facing": self._facing(), **self._badges(sb1),
        }

    def read_flags(self):
        sb1, sb2 = self._save(SB1_PTR), self._save(SB2_PTR)
        bits = self._uint(sb1, offset=FLAGS + POKEDEX_GET // 8)
        # VAR_MAP_SCENE_VIRIDIAN_CITY_MART (0x4057). ParcelScene sets 1 on pickup,
        # ReceiveDexScene sets 2 on delivery. TAB distinguishes possession via the bag.
        parcel = self._uint(sb1, 2, 0x1000 + 2 * (0x4057 - 0x4000))
        # pokedex_screen.c:DexScreen_GetSetPokedexFlag cross-checks all three seen sets.
        # Only the first 386 bits are National Dex numbers.
        seen = owned = None
        copies = [self._read(sb2, 49, 0x18 + 0x44), self._read(sb1, 49, 0x5F8),
                  self._read(sb1, 49, 0x3A18)]
        if all(copies):
            mask = (1 << 386) - 1
            for copy in copies:
                mask &= int.from_bytes(copy, "little")
            seen = mask.bit_count()
            caught = self._read(sb2, 49, 0x18 + 0x10)
            if caught:
                owned = (mask & int.from_bytes(caught, "little")).bit_count()
        return {
            **self._badges(sb1),
            "has_pokemon": None if bits is None else bool(bits & (1 << (POKEMON_GET % 8))),
            "has_pokedex": None if bits is None else bool(bits & (1 << (POKEDEX_GET % 8))),
            "has_oaks_parcel": None if parcel not in (0, 1, 2) else bool(parcel),
            "pokedex_seen": seen, "pokedex_owned": owned,
        }

    def read_bag(self):
        sb1, sb2 = self._save(SB1_PTR), self._save(SB2_PTR)
        key = self._uint(sb2, 2, KEY)  # item.c:GetBagItemQuantity returns u16
        # SaveBlock1's five contiguous bag pockets end at seen1. ItemSlot is two u16s.
        slots = self._read(sb1, 0x5F8 - 0x310, 0x310)
        items = []
        for item, cipher in struct.iter_unpack("<HH", slots or b""):
            if not item:
                continue
            name = self._rom_name(ITEMS + item * 44, 14) if item < 375 else None
            quantity = cipher ^ key if key is not None else None
            items.append({"id": item if item < 375 else None, "item": name,
                          "quantity": quantity if quantity is not None and 0 < quantity <= 999 else None})
        return items

    def _species(self, species):
        # pokemon.c:SpeciesToNationalPokedexNum indexes by internal ID minus one.
        valid = species is not None and 0 < species < 0x11B4 // 11
        dex = self._uint(DEX_NUMBERS, 2, 2 * (species - 1)) if valid and species <= 0x336 // 2 else None
        return {"species_id": species if valid else None, "dex_number": dex,
                "species": self._rom_name(SPECIES_NAMES + 11 * species, 11) if valid else None}

    def _moves(self, data, offset):
        for slot, move in enumerate(struct.unpack_from("<4H", data, offset)):
            if 0 < move < 355:
                name = self._rom_name(MOVE_NAMES + 13 * move, 13)
                if name is not None:  # qwen_red.compact joins these names as strings
                    yield slot, move, name

    def _party_mon(self, data):
        mon = {**self._species(None), "nickname": None, "moves": [], "types": [], "stats": {},
               "level": None, "hp": None, "max_hp": None, "status": None, "experience": None, "ot_id": None}
        if not data:
            return mon
        # include/pokemon.h: BoxPokemon occupies 0x00..0x4F; Pokemon adds battle stats.
        personality, ot = struct.unpack_from("<II", data)
        mon.update(nickname=_decode(data[8:18], japanese=data[0x12] == 1), ot_id=ot,
                   stats=dict(zip(("attack", "defense", "speed", "sp_attack", "sp_defense"),
                                  struct.unpack_from("<5H", data, 0x5A))),
                   **_vitals(data[0x54], _u16(data, 0x56), _u16(data, 0x58), _u32(data, 0x50)))
        key = personality ^ ot
        clear = struct.pack("<12I", *(w ^ key for w in struct.unpack_from("<12I", data, 0x20)))
        if sum(struct.unpack("<24H", clear)) & 0xFFFF != _u16(data, 0x1C) or data[0x13] & 1:
            mon["corrupt"] = True
            return mon
        order = ORDERS[personality % 24]
        growth, attacks = order.index("G") * 12, order.index("A") * 12
        species = _u16(clear, growth)
        mon.update(self._species(species))
        mon["experience"] = _u32(clear, growth + 4)
        mon["moves"] = [{"id": move, "name": name, "pp": clear[attacks + 8 + slot],
                         "pp_up": (clear[growth + 8] >> (2 * slot)) & 3}
                        for slot, move, name in self._moves(clear, attacks)]
        if 0 < species < 0x2D10 // 28:
            types = self._read(SPECIES_INFO, 2, species * 28 + 6)
            for kind in dict.fromkeys(types or b""):
                name = self._rom_name(TYPE_NAMES + 7 * kind, 7) if kind < 18 else None
                if name:
                    mon["types"].append(name.title())
        return mon

    def read_party(self):
        count = self._uint(PARTY_COUNT)
        if count is None or count > 6:
            return []
        return [self._party_mon(self._read(PARTY, 100, 100 * i)) for i in range(count)]

    def _in_battle(self):
        bits = self._uint(MAIN, offset=0x439)  # main.h: Main.inBattle is bit 1
        return bits is not None and bool(bits & 2)

    def read_battle(self):
        if not self._in_battle():
            return {"in_battle": False, "type": "none"}
        flags = self._uint(BATTLE_FLAGS, 4)
        # pokemon.h: BattlePokemon is already decrypted. Enemy lead is battler 1.
        data = self._read(BATTLE_MONS, 0x58, 0x58)
        enemy = {**self._species(_u16(data, 0) if data else None), "moves": [],
                 "level": None, "hp": None, "max_hp": None, "status": None}
        if data:
            enemy.update(_vitals(data[0x2A], _u16(data, 0x28), _u16(data, 0x2C), _u32(data, 0x4C)))
            enemy["moves"] = [name for _, _, name in self._moves(data, 0x0C)]
        kind = None if flags is None else ("trainer" if flags & 8 else "wild")
        return {"in_battle": True, "type": kind, "enemy": enemy}

    def read_map_info(self):
        loc = self._read(self._save(SB1_PTR), 2, 4)  # SaveBlock1.location.{mapGroup,mapNum}
        # 43 map groups (sym lines 29493..29535), WarpData uses signed bytes.
        map_id = f"{loc[0]}.{loc[1]}" if loc and loc[0] < 43 and loc[1] < 127 else None
        # global.fieldmap.h: gMapHeader is the overworld's loaded MapHeader copy.
        layout = self._uint(MAP_HEADER, 4)
        loaded = map_id is not None and layout is not None and ROM <= layout < REGIONS[2][1]
        section = self._uint(MAP_HEADER, offset=0x14)
        # region_map.c:GetMapName, KANTO_MAPSEC_START = PALLET_TOWN (JSON enum index 88).
        name = None
        if loaded and section is not None and 0 <= section - 88 < 0x1B4 // 4:
            ptr = self._uint(MAP_NAMES, 4, 4 * (section - 88))
            name = self._rom_name(ptr, 64)
        return {"map_id": map_id, "map_name": name, "loaded": loaded}

    def _printer(self, window):
        # text.h: TextPrinterTemplate.currentChar, windowId, TextPrinter.active/state.
        data = self._read(TEXT_PRINTERS, 0x1D, window * 0x24)
        if not data or data[4] != window or data[0x1B] > 1 or data[0x1C] > 6:
            return None
        return _u32(data, 0), bool(data[0x1B]), data[0x1C]

    def _dialog_page(self, printer, sources, *, open_box=False, button_wait=False, tiles_visible=False):
        cursor, running, state = printer or (0, False, 0)
        source = next((base for base, size in sources if base <= cursor <= base + size), None)
        # Empty screen/menu prompts also use window 0. Its cursor identifies the
        # backing string, and bounds decoding to what RenderText has consumed.
        running = running and source is not None
        active = open_box or running or button_wait or (tiles_visible and source is not None)
        at_prompt = running and state in (1, 2, 3)  # WAIT, CLEAR, SCROLL_START
        flags = self._uint(TEXT_FLAGS) if at_prompt else None
        text = None
        if active and source is not None:
            text = _decode(self._read(source, cursor - source), printer_state=state)
        return {"active": active, "printing": running and not at_prompt,
                "waiting_for_input": button_wait or (at_prompt and flags is not None and not bool(flags & 4)),
                "text": text}

    def _bg_tiles(self, x, y):
        # src/bg.c: BgConfig2[0].tilemap points to 32-wide blocks of u16 tiles.
        tilemap = self._uint(BG_CONFIGS, 4, 4)
        if tilemap is None or not EWRAM <= tilemap <= REGIONS[0][1] - 0x800:
            return None
        data = self._read(tilemap, 4, (y * 32 + x) * 2)
        return struct.unpack("<HH", data) if data else None

    def _tutorial_button_wait(self):
        flags = self._uint(BATTLE_FLAGS, 4)
        if not flags or not flags & (1 << 16):  # BATTLE_TYPE_POKEDUDE
            return False
        for battler in range(4):
            func = self._uint(CONTROLLERS, 4, battler * 4)
            timer = TUTORIAL_WAIT.get((func or 0) & ~1)
            if timer is not None:
                ptr = self._uint(POKEDUDE_STATES, 4, battler * 4)
                if ptr and EWRAM <= ptr < REGIONS[0][1] - 2 and self._uint(ptr, offset=2) == timer:
                    return True
        return False

    def read_dialog(self):
        if (self._uint(MAIN_CALLBACK2, 4) or 0) & ~1 == EVOLUTION_SCENE:
            # evolution_scene.c prints "What? X is evolving!" and "Congratulations!" from gStringVar4 in window 0.
            return self._dialog_page(self._printer(0), ((FIELD_TEXT, 1000), (BATTLE_TEXT, 300)))
        if self._in_battle():
            # battle_message.c: ordinary battle text uses B_WIN_MSG (0); Oak and
            # Teachy TV use B_WIN_OAK_OLD_MAN (24). Menu labels have other windows.
            sources = ((BATTLE_TEXT, 300), (LINK_STANDBY, 17))
            # battle_bg.c:sStandardBattleWindowTemplates and window.c:PutWindowTilemap.
            # The completed message can remain on screen during a timed pause or
            # animation. The action and move menus scroll BG0 to Y=160 and Y=320.
            if self._uint(BATTLE_BG_Y, 2) != 0:
                return self._dialog_page(None, ())
            tutorial = self._printer(24)
            tutorial_wait = self._tutorial_button_wait() and not (tutorial and tutorial[1])
            # Oak's speech after the first rival battle is longer than the 300-byte buffer it is
            # expanded into, and the game prints straight on past the end (cursor 0x02022ABB and up,
            # measured 2026-12-21). Only window 24 shows it, so only window 24 gets the longer bound.
            page = self._dialog_page(tutorial, ((BATTLE_TEXT, 600), (LINK_STANDBY, 17)), button_wait=bool(tutorial_wait),
                                     tiles_visible=self._bg_tiles(2, 15) == (0x7090, 0x7091))
            if page["active"]:
                return page
            return self._dialog_page(self._printer(0), sources,
                                     tiles_visible=self._bg_tiles(1, 15) == (0x90, 0x91))

        # field_message_box.c clears sMessageBoxType as soon as printer 0 finishes.
        # The actual frame persists through waitmessage, waitbuttonpress, and choices.
        # A control lock alone also occurs during NPC movement and cutscenes.
        box = self._uint(MESSAGE_BOX) in (2, 3)
        # WindowFunc_DrawDialogueFrame stamps the same first two border tiles
        # for a normal message and a sign. ClearDialogWindowAndFrame erases both.
        frame = self._bg_tiles(0, 14) == (0xF200, 0xF201)
        wait = False
        if frame and self._uint(FIELD_LOCK) == 1 and self._uint(SCRIPT_STATUS) == 0:
            ctx = self._read(SCRIPT_CONTEXT, 8)
            wait = bool(ctx and ctx[1] == 2 and (_u32(ctx, 4) & ~1) == WAIT_BUTTON)
            if wait:  # scrcmd.c:WaitForAorBPress advances automatically during quest-log replay.
                wait = self._uint(QUEST_LOG) != 2 and self._uint(QUEST_PLAYBACK) not in (1, 3)
        printer = self._printer(0) if box or frame else None
        return self._dialog_page(printer, ((FIELD_TEXT, 1000),), open_box=box or frame, button_wait=wait)

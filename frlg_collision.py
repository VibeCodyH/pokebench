"""Pokémon FireRed (US v1.0, BPRE rev 0) walkability map and ASCII renderer.

Reads the active overworld collision map directly from GBA RAM and ROM using
symbols from pokefirered.sym and struct layouts from the pokefirered decomp:
  - VMap (0x03005040)           : struct BackupMapLayout {s32 Xsize, Ysize; u16 *map}
  - gMapHeader (0x02036dfc)     : struct MapHeader (mapLayout, events, connections, mapType)
  - gObjectEvents (0x02036e38)  : struct ObjectEvent[16], stride 0x24
  - gPlayerAvatar (0x02037078)  : struct PlayerAvatar (flags at +0x00, objectEventId at +0x05)
  - gSaveBlock1Ptr (0x03005008) : pointer to SaveBlock1 (dynamicWarp at +0x14)
  - gMapGroups (0x083526a8)     : 43-entry ROM table of map-group header pointer tables

Screen window & player cell ("H5") evidence:
  The GBA screen is 240x160 px = 15 columns (A..O) x 10 rows (1..10) of 16x16
  metatiles. In src/field_camera.c, DrawWholeMapViewInternal renders a 16x16
  metatile ring anchored at VMap (pos.x, pos.y) (so the player at VMap
  (pos.x + MAP_OFFSET, pos.y + MAP_OFFSET) is at buffer index (7, 7)), and
  FieldUpdateBgTilemapScroll sets BG*HOFS += 0 and BG*VOFS += sVerticalCameraPan
  (32) + 8 = 40 px (2.5 metatiles). Consequently:
    - Horizontally, the player's metatile occupies GBA x=112..127 (2x: 224..255),
      which is exact column index 7 ('H'), with 7 columns left (A..G) and 7 right (I..O).
    - Vertically, the player's metatile sits at GBA y=72..87 (2x: 144..175), with
      4.5 metatiles above (dy=-4..-1 full, dy=-5 bottom 8 px at y=0..7) and 4.5
      below (dy=+1..+4 full, dy=+5 top 8 px at y=152..159).
    - Measured across all fixture screenshots (bedroom, cap-034314, cap-034914,
      cap-035044, 480x320 = 240x160 @ 2x) and confirmed in gSprites[0]: the player's
      16x32 OAM sprite top-left is fixed at GBA (112, 56), and the visible sprite
      pixels span GBA x=113..126, y=68..86 (2x: x=226..253, y=136..172; midpoint
      (119.5, 77)). Mapping into the 15x10 screen grid (16x16 px cells) places the
      player at col = 119 // 16 = 7 ('H') and row = 77 // 16 = 4 (1-based 5) -> "H5",
      with 12 of 19 visible sprite rows inside y=64..79 (row 5) and the window
      covering dx in -7..+7, dy in -4..+5. Visually this matches every fixture: e.g.
      in cap-035044 (Pallet Town north exit), rows 1-4 show the 4 tree/tall-grass
      rows and row 10 retains both house doors (B10, K10) and mailbox (I10) visible
      along the bottom edge of screen.png.

Warp classification ("door" vs "stairs"):
  Warp events come from gMapHeader.events->warps (in map coordinates). Per
  src/field_control_avatar.c (TryArrowWarp, TryStartWarpEventScript, TryDoorWarp),
  only tiles whose metatile behavior is a warp behavior (0x60..0x6F or 0x71) and
  that are either passable (collision == 0) or MB_WARP_DOOR (0x69, whose VMap
  collision bit is always 1 because you trigger it by walking north into it) can
  actually trigger a warp; side-edge exit mat tiles (e.g. (5, 8) in Red's House 1F,
  beh=0x00) and solid wall entries (e.g. (3, 9)) are ignored. Each active warp's
  destination map header is resolved through gMapGroups[mapGroup][mapNum] (with
  MAP_DYNAMIC 0x7F/0x7F resolved via gSaveBlock1Ptr->dynamicWarp), and classified
  using IsMapTypeOutdoors / IsMapTypeIndoors from src/overworld.c:
    - "door"   : crosses between an outdoor map (TOWN/CITY/ROUTE/UNDERWATER/
                 OCEAN_ROUTE) and an indoor map (INDOOR/SECRET_BASE).
    - "stairs" : all other warps (indoor<->indoor stairs/escalators/teleporters,
                 cave mouths and underground ladders/holes, outdoor<->outdoor).
"""
from __future__ import annotations

import struct
from typing import Any

# --- GBA memory region bounds (FireRed US v1.0 is a 16 MiB ROM) ---
EWRAM_START = 0x02000000
EWRAM_END = 0x02040000
IWRAM_START = 0x03000000
IWRAM_END = 0x03008000
ROM_START = 0x08000000
ROM_END = 0x09000000

# --- Exact RAM/ROM addresses from pokefirered.sym (BPRE US v1.0 rev 0) ---
ADDR_SAVEBLOCK1_PTR = 0x03005008  # gSaveBlock1Ptr (size 0x04)
ADDR_VMAP = 0x03005040            # VMap (struct BackupMapLayout, size 0x0C)
ADDR_MAP_HEADER = 0x02036DFC      # gMapHeader (struct MapHeader, size 0x1C)
ADDR_OBJECT_EVENTS = 0x02036E38   # gObjectEvents (struct ObjectEvent[16], size 0x240)
ADDR_PLAYER_AVATAR = 0x02037078   # gPlayerAvatar (struct PlayerAvatar, size 0x20)
ADDR_MAP_GROUPS = 0x083526A8      # gMapGroups (43 pointers, 0x083526A8..0x08352754)
NUM_MAP_GROUPS = 43

# --- Fieldmap constants (include/fieldmap.h, include/global.fieldmap.h) ---
MAP_OFFSET = 7
MAP_OFFSET_W = MAP_OFFSET * 2 + 1  # 15
MAP_OFFSET_H = MAP_OFFSET * 2      # 14
VIRTUAL_MAP_SIZE = 0x2800          # max u16 cells in gBackupMapData
NUM_METATILES_IN_PRIMARY = 640
NUM_METATILES_TOTAL = 1024

MAPGRID_METATILE_ID_MASK = 0x03FF
MAPGRID_COLLISION_MASK = 0x0C00
MAPGRID_ELEVATION_MASK = 0xF000
MAPGRID_UNDEFINED = MAPGRID_METATILE_ID_MASK
METATILE_BEHAVIOR_MASK = 0x000001FF  # src/fieldmap.c sMetatileAttrMasks[0]

# --- Struct sizes & offsets (include/global.fieldmap.h, include/global.h) ---
OBJECT_EVENTS_COUNT = 16           # include/constants/global.h:41
OBJECT_EVENT_SIZE = 0x24           # sizeof(struct ObjectEvent)
OBJ_OFF_FLAGS = 0x00               # bit 0: active, bit 1: singleMovementActive, bit 16: isPlayer
OBJ_OFF_CURRENT_COORDS = 0x10      # s16 x, s16 y (VMap coords = map coords + MAP_OFFSET)
OBJ_OFF_PREVIOUS_COORDS = 0x14     # s16 x, s16 y (VMap coords)
OBJ_FLAG_ACTIVE = 1 << 0
OBJ_FLAG_SINGLE_MOVE = 1 << 1
OBJ_FLAG_IS_PLAYER = 1 << 16

AVATAR_OFF_FLAGS = 0x00
AVATAR_OFF_OBJECT_EVENT_ID = 0x05
PLAYER_AVATAR_FLAG_SURFING = 1 << 3  # include/global.fieldmap.h:304

MAP_HEADER_SIZE = 0x1C
MH_OFF_LAYOUT = 0x00
MH_OFF_EVENTS = 0x04
MH_OFF_CONNECTIONS = 0x0C
MH_OFF_MAP_TYPE = 0x17

MAP_LAYOUT_SIZE = 0x1A
ML_OFF_WIDTH = 0x00
ML_OFF_HEIGHT = 0x04
ML_OFF_BORDER = 0x08
ML_OFF_PRIMARY_TILESET = 0x10
ML_OFF_SECONDARY_TILESET = 0x14
ML_OFF_BORDER_WIDTH = 0x18
ML_OFF_BORDER_HEIGHT = 0x19

TILESET_OFF_ATTRIBUTES = 0x14      # const u32 *metatileAttributes

MAP_EVENTS_SIZE = 0x14
ME_OFF_WARP_COUNT = 0x01
ME_OFF_WARPS = 0x08
WARP_EVENT_SIZE = 0x08             # s16 x, s16 y, u8 elev, u8 warpId, u8 mapNum, u8 mapGroup

MAP_CONNS_SIZE = 0x08              # s32 count, const struct MapConnection *connections
MAP_CONN_SIZE = 0x0C               # u8 direction (+0x00), pad, u32 offset (+0x04), u8 grp, u8 num
CONNECTION_SOUTH = 1               # include/constants/global.h:121-124
CONNECTION_NORTH = 2
CONNECTION_WEST = 3
CONNECTION_EAST = 4

SB1_OFF_DYNAMIC_WARP = 0x14        # struct WarpData dynamicWarp (s8 mapGroup, s8 mapNum, ...)
MAP_DYNAMIC_BYTE = 0x7F            # include/constants/maps.h:9 MAP_DYNAMIC = 0x7F7F

# --- Map types (include/constants/map_types.h, src/overworld.c:1228-1258) ---
MAP_TYPE_TOWN = 1
MAP_TYPE_CITY = 2
MAP_TYPE_ROUTE = 3
MAP_TYPE_UNDERGROUND = 4
MAP_TYPE_UNDERWATER = 5
MAP_TYPE_OCEAN_ROUTE = 6
MAP_TYPE_INDOOR = 8
MAP_TYPE_SECRET_BASE = 9

OUTDOOR_MAP_TYPES = frozenset({
    MAP_TYPE_TOWN,
    MAP_TYPE_CITY,
    MAP_TYPE_ROUTE,
    MAP_TYPE_UNDERWATER,
    MAP_TYPE_OCEAN_ROUTE,
})
INDOOR_MAP_TYPES = frozenset({
    MAP_TYPE_INDOOR,
    MAP_TYPE_SECRET_BASE,
})

# --- Metatile behaviors (include/constants/metatile_behaviors.h, src/metatile_behavior.c) ---
MB_POND_WATER = 0x10
MB_FAST_WATER = 0x11
MB_DEEP_WATER = 0x12
MB_WATERFALL = 0x13
MB_OCEAN_WATER = 0x15
MB_UNDERWATER_BLOCKED_ABOVE = 0x19
MB_UNUSED_WATER = 0x1A
MB_CYCLING_ROAD_WATER = 0x1B
MB_JUMP_EAST = 0x38
MB_JUMP_WEST = 0x39
MB_JUMP_NORTH = 0x3A
MB_JUMP_SOUTH = 0x3B
MB_EASTWARD_CURRENT = 0x50
MB_WESTWARD_CURRENT = 0x51
MB_NORTHWARD_CURRENT = 0x52
MB_SOUTHWARD_CURRENT = 0x53
MB_WARP_DOOR = 0x69

# One-way ledge behaviors -> direction name.
LEDGE_BEHAVIORS: dict[int, str] = {
    MB_JUMP_EAST: "right",
    MB_JUMP_WEST: "left",
    MB_JUMP_NORTH: "up",
    MB_JUMP_SOUTH: "down",
}

# Surfable water behaviors (sBehaviorSurfable in src/metatile_behavior.c:5-17).
# These have collision == 0 in VMap (elevation == 1) and are blocked on foot.
SURFABLE_BEHAVIORS: frozenset[int] = frozenset({
    MB_POND_WATER,
    MB_FAST_WATER,
    MB_DEEP_WATER,
    MB_WATERFALL,
    MB_OCEAN_WATER,
    MB_UNUSED_WATER,
    MB_CYCLING_ROAD_WATER,
    MB_EASTWARD_CURRENT,
    MB_WESTWARD_CURRENT,
    MB_NORTHWARD_CURRENT,
    MB_SOUTHWARD_CURRENT,
})

# Behaviors impassable even while surfing (fast water, waterfalls, one-way ledges).
ALWAYS_BLOCKED_BEHAVIORS: frozenset[int] = frozenset({
    MB_FAST_WATER,
    MB_WATERFALL,
    MB_UNDERWATER_BLOCKED_ABOVE,
    MB_JUMP_EAST,
    MB_JUMP_WEST,
    MB_JUMP_NORTH,
    MB_JUMP_SOUTH,
})

# Metatile behaviors that can trigger a warp event (src/field_control_avatar.c:825-958).
WARP_BEHAVIORS: frozenset[int] = frozenset(range(0x60, 0x70)) | frozenset({0x71})

# --- Screen viewport constants (240x160 / 16 px = 15x10 metatiles) ---
VIEW_COLS = 15
VIEW_ROWS = 10
PLAYER_COL = 7   # 'H' (GBA x=112..127 -> 112 // 16 = 7)
PLAYER_ROW = 4   # '5' (1-based; GBA sprite y=68..86, midpoint 77 // 16 = 4)
PLAYER_CELL = f"{chr(ord('A') + PLAYER_COL)}{PLAYER_ROW + 1}"  # "H5"

_DIR_GLYPH = {
    "down": "v", "south": "v", "v": "v",
    "up": "^", "north": "^", "^": "^",
    "left": "<", "west": "<", "<": "<",
    "right": ">", "east": ">", ">": ">",
}


def cell_name(row: int, col: int) -> str:
    """Format 0-based (row, col) as an 'H5'-style cell label (A..O, 1..10)."""
    return f"{chr(ord('A') + col)}{row + 1}"


def parse_cell(label: str) -> tuple[int, int]:
    """Parse an 'H5'-style cell label into 0-based (row, col)."""
    col = ord(label[0].upper()) - ord("A")
    row = int(label[1:]) - 1
    return row, col


def _is_ewram(addr: int, size: int = 1, align: int = 1) -> bool:
    return (
        addr % align == 0
        and EWRAM_START <= addr
        and addr + size <= EWRAM_END
    )


def _is_rom(addr: int, size: int = 1, align: int = 1) -> bool:
    return (
        addr % align == 0
        and ROM_START <= addr
        and addr + size <= ROM_END
    )


def _read_bytes(emu: Any, addr: int, size: int) -> bytes:
    data = emu.read_range(addr, size)
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) != size:
        raise ValueError(f"short read at {addr:#x}: expected {size} bytes")
    return bytes(data)


def _read_connection_dirs(emu: Any, conns_ptr: int) -> set[int]:
    """Return the set of active CONNECTION_* directions from gMapHeader.connections."""
    if conns_ptr == 0:
        return set()
    if not _is_rom(conns_ptr, MAP_CONNS_SIZE, align=4):
        raise ValueError(f"invalid MapConnections pointer {conns_ptr:#x}")
    count, list_ptr = struct.unpack("<iI", _read_bytes(emu, conns_ptr, MAP_CONNS_SIZE))
    if count == 0:
        return set()
    if count < 0 or count > 16 or not _is_rom(list_ptr, count * MAP_CONN_SIZE, align=4):
        raise ValueError(f"invalid MapConnections list {list_ptr:#x} (count={count})")
    raw = _read_bytes(emu, list_ptr, count * MAP_CONN_SIZE)
    return {raw[i * MAP_CONN_SIZE] for i in range(count)}


def _resolve_dest_map_type(emu: Any, map_group: int, map_num: int) -> int | None:
    """Look up destination mapHeader->mapType via gMapGroups[group][num].

    Handles MAP_DYNAMIC (0x7F, 0x7F) by reading gSaveBlock1Ptr->dynamicWarp.
    Returns None if the destination header cannot be resolved safely.
    """
    if map_group == MAP_DYNAMIC_BYTE and map_num == MAP_DYNAMIC_BYTE:
        sb1_ptr = emu.read_u32(ADDR_SAVEBLOCK1_PTR)
        if not _is_ewram(sb1_ptr, SB1_OFF_DYNAMIC_WARP + 2, align=4):
            return None
        map_group = emu.read_u8(sb1_ptr + SB1_OFF_DYNAMIC_WARP)
        map_num = emu.read_u8(sb1_ptr + SB1_OFF_DYNAMIC_WARP + 1)

    if not (0 <= map_group < NUM_MAP_GROUPS):
        return None
    group_ptr = emu.read_u32(ADDR_MAP_GROUPS + map_group * 4)
    next_ptr = (
        ADDR_MAP_GROUPS
        if map_group == NUM_MAP_GROUPS - 1
        else emu.read_u32(ADDR_MAP_GROUPS + (map_group + 1) * 4)
    )
    if not (_is_rom(group_ptr, 4, align=4) and group_ptr < next_ptr <= ADDR_MAP_GROUPS):
        return None
    group_len = (next_ptr - group_ptr) // 4
    if not (0 <= map_num < group_len):
        return None
    header_ptr = emu.read_u32(group_ptr + map_num * 4)
    if not _is_rom(header_ptr, MAP_HEADER_SIZE, align=4):
        return None
    return emu.read_u8(header_ptr + MH_OFF_MAP_TYPE)


def build_collision_grid(emu: Any) -> dict[str, Any]:
    """Build the 15x10 screen walkability map from FireRed RAM + ROM.

    Never raises on garbage RAM or emulator read failures; returns {"error": "..."}
    instead.
    """
    try:
        return _build_collision_grid_impl(emu)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def _build_collision_grid_impl(emu: Any) -> dict[str, Any]:
    # 1. Read and validate VMap (struct BackupMapLayout at 0x03005040).
    vmap_x, vmap_y, vmap_ptr = struct.unpack("<iiI", _read_bytes(emu, ADDR_VMAP, 12))
    if vmap_x <= MAP_OFFSET_W or vmap_y <= MAP_OFFSET_H:
        return {"error": f"invalid VMap size ({vmap_x}x{vmap_y})"}
    if vmap_x * vmap_y > VIRTUAL_MAP_SIZE:
        return {"error": f"VMap exceeds VIRTUAL_MAP_SIZE ({vmap_x}x{vmap_y})"}
    if not _is_ewram(vmap_ptr, vmap_x * vmap_y * 2, align=2):
        return {"error": f"invalid VMap.map pointer {vmap_ptr:#x}"}

    # 2. Read and validate gMapHeader (0x02036dfc).
    mh_raw = _read_bytes(emu, ADDR_MAP_HEADER, MAP_HEADER_SIZE)
    layout_ptr, events_ptr, _scripts_ptr, conns_ptr = struct.unpack_from("<IIII", mh_raw, 0)
    src_map_type = mh_raw[MH_OFF_MAP_TYPE]
    if not _is_rom(layout_ptr, MAP_LAYOUT_SIZE, align=4):
        return {"error": f"invalid gMapHeader.mapLayout pointer {layout_ptr:#x}"}
    if events_ptr != 0 and not _is_rom(events_ptr, MAP_EVENTS_SIZE, align=4):
        return {"error": f"invalid gMapHeader.events pointer {events_ptr:#x}"}

    # 3. Read and cross-check MapLayout against VMap dimensions.
    ml_raw = _read_bytes(emu, layout_ptr, MAP_LAYOUT_SIZE)
    map_width, map_height, border_ptr, _map_ptr, prim_ts_ptr, sec_ts_ptr = struct.unpack_from(
        "<iiIIII", ml_raw, 0
    )
    border_w = ml_raw[ML_OFF_BORDER_WIDTH]
    border_h = ml_raw[ML_OFF_BORDER_HEIGHT]
    if map_width <= 0 or map_height <= 0:
        return {"error": f"invalid MapLayout dimensions ({map_width}x{map_height})"}
    if vmap_x != map_width + MAP_OFFSET_W or vmap_y != map_height + MAP_OFFSET_H:
        return {
            "error": (
                f"VMap size ({vmap_x}x{vmap_y}) does not match "
                f"MapLayout ({map_width}x{map_height}) + padding"
            )
        }

    # 4. Read tileset metatileAttributes pointers (u32 arrays in ROM).
    if not _is_rom(prim_ts_ptr, TILESET_OFF_ATTRIBUTES + 4, align=4):
        return {"error": f"invalid primaryTileset pointer {prim_ts_ptr:#x}"}
    prim_attr_ptr = emu.read_u32(prim_ts_ptr + TILESET_OFF_ATTRIBUTES)
    if not _is_rom(prim_attr_ptr, NUM_METATILES_IN_PRIMARY * 4, align=4):
        return {"error": f"invalid primary metatileAttributes pointer {prim_attr_ptr:#x}"}

    sec_attr_ptr = 0
    if sec_ts_ptr != 0:
        if not _is_rom(sec_ts_ptr, TILESET_OFF_ATTRIBUTES + 4, align=4):
            return {"error": f"invalid secondaryTileset pointer {sec_ts_ptr:#x}"}
        sec_attr_ptr = emu.read_u32(sec_ts_ptr + TILESET_OFF_ATTRIBUTES)
        if sec_attr_ptr != 0 and not _is_rom(
            sec_attr_ptr, (NUM_METATILES_TOTAL - NUM_METATILES_IN_PRIMARY) * 4, align=4
        ):
            return {"error": f"invalid secondary metatileAttributes pointer {sec_attr_ptr:#x}"}

    # 5. Read gPlayerAvatar & gObjectEvents to locate the player and all active NPCs.
    avatar_raw = _read_bytes(emu, ADDR_PLAYER_AVATAR, 8)
    avatar_flags = avatar_raw[AVATAR_OFF_FLAGS]
    player_obj_id = avatar_raw[AVATAR_OFF_OBJECT_EVENT_ID]
    if player_obj_id >= OBJECT_EVENTS_COUNT:
        return {"error": f"invalid gPlayerAvatar.objectEventId {player_obj_id}"}

    objs_raw = _read_bytes(emu, ADDR_OBJECT_EVENTS, OBJECT_EVENTS_COUNT * OBJECT_EVENT_SIZE)
    p_off = player_obj_id * OBJECT_EVENT_SIZE
    p_flags = struct.unpack_from("<I", objs_raw, p_off + OBJ_OFF_FLAGS)[0]
    if not (p_flags & OBJ_FLAG_ACTIVE) or not (p_flags & OBJ_FLAG_IS_PLAYER):
        return {"error": "no active player object event"}
    p_vx, p_vy = struct.unpack_from("<hh", objs_raw, p_off + OBJ_OFF_CURRENT_COORDS)
    if not (0 <= p_vx < vmap_x and 0 <= p_vy < vmap_y):
        return {"error": f"player VMap coords ({p_vx},{p_vy}) outside VMap ({vmap_x}x{vmap_y})"}
    px, py = p_vx - MAP_OFFSET, p_vy - MAP_OFFSET

    # Active non-player object events inside the 15x10 screen window.
    npc_cells_rc: set[tuple[int, int]] = set()
    npc_blocked_rc: set[tuple[int, int]] = set()
    for idx in range(OBJECT_EVENTS_COUNT):
        if idx == player_obj_id:
            continue
        off = idx * OBJECT_EVENT_SIZE
        flags = struct.unpack_from("<I", objs_raw, off + OBJ_OFF_FLAGS)[0]
        if not (flags & OBJ_FLAG_ACTIVE) or (flags & OBJ_FLAG_IS_PLAYER):
            continue
        cx, cy = struct.unpack_from("<hh", objs_raw, off + OBJ_OFF_CURRENT_COORDS)
        col = (cx - MAP_OFFSET) - px + PLAYER_COL
        row = (cy - MAP_OFFSET) - py + PLAYER_ROW
        if 0 <= row < VIEW_ROWS and 0 <= col < VIEW_COLS:
            npc_cells_rc.add((row, col))
            npc_blocked_rc.add((row, col))
        # Mid-step NPCs also block previousCoords (DoesObjectCollideWithObjectAt).
        if flags & OBJ_FLAG_SINGLE_MOVE:
            prev_x, prev_y = struct.unpack_from("<hh", objs_raw, off + OBJ_OFF_PREVIOUS_COORDS)
            pcol = (prev_x - MAP_OFFSET) - px + PLAYER_COL
            prow = (prev_y - MAP_OFFSET) - py + PLAYER_ROW
            if 0 <= prow < VIEW_ROWS and 0 <= pcol < VIEW_COLS:
                npc_blocked_rc.add((prow, pcol))

    # 6. Helper to read metatile behaviors with caching.
    behavior_cache: dict[int, int] = {}

    def behavior_of(metatile_id: int) -> int:
        cached = behavior_cache.get(metatile_id)
        if cached is not None:
            return cached
        if metatile_id < NUM_METATILES_IN_PRIMARY:
            raw_attr = emu.read_u32(prim_attr_ptr + metatile_id * 4)
            beh = raw_attr & METATILE_BEHAVIOR_MASK
        elif metatile_id < NUM_METATILES_TOTAL and sec_attr_ptr != 0:
            raw_attr = emu.read_u32(sec_attr_ptr + (metatile_id - NUM_METATILES_IN_PRIMARY) * 4)
            beh = raw_attr & METATILE_BEHAVIOR_MASK
        else:
            beh = 0xFF
        behavior_cache[metatile_id] = beh
        return beh

    def border_behavior_at(gx: int, gy: int) -> int:
        if border_w == 0 or border_h == 0:
            return 0
        if not _is_rom(border_ptr, border_w * border_h * 2, align=2):
            return 0
        bx = (gx - MAP_OFFSET) % border_w
        by = (gy - MAP_OFFSET) % border_h
        blk = emu.read_u16(border_ptr + (bx + by * border_w) * 2)
        return behavior_of(blk & MAPGRID_METATILE_ID_MASK)

    # 7. Map connection directions for GetMapBorderIdAt parity (src/fieldmap.c:574-612).
    conn_dirs = _read_connection_dirs(emu, conns_ptr)
    has_north = CONNECTION_NORTH in conn_dirs
    has_south = CONNECTION_SOUTH in conn_dirs
    has_west = CONNECTION_WEST in conn_dirs
    has_east = CONNECTION_EAST in conn_dirs

    surfing = bool(avatar_flags & PLAYER_AVATAR_FLAG_SURFING)
    blocked_behaviors = (
        ALWAYS_BLOCKED_BEHAVIORS
        if surfing
        else (ALWAYS_BLOCKED_BEHAVIORS | SURFABLE_BEHAVIORS)
    )

    # 8. Sample the 15x10 screen window (dx in -7..+7, dy in -4..+5).
    walkable: list[list[bool]] = []
    behaviors: list[list[int]] = []
    ledges: dict[str, str] = {}

    for r in range(VIEW_ROWS):
        wy = py + (r - PLAYER_ROW)
        gy = wy + MAP_OFFSET
        row_walk: list[bool] = []
        row_beh: list[int] = []
        for c in range(VIEW_COLS):
            wx = px + (c - PLAYER_COL)
            gx = wx + MAP_OFFSET

            in_vmap = 0 <= gx < vmap_x and 0 <= gy < vmap_y
            block = (
                emu.read_u16(vmap_ptr + (gy * vmap_x + gx) * 2)
                if in_vmap
                else MAPGRID_UNDEFINED
            )

            border_blocked = (
                block == MAPGRID_UNDEFINED
                or (wx < 0 and not has_west)
                or (wx >= map_width and not has_east)
                or (wy < 0 and not has_north)
                or (wy >= map_height and not has_south)
            )
            if border_blocked:
                beh = border_behavior_at(gx, gy)
                row_walk.append(False)
                row_beh.append(beh)
                continue

            mid = block & MAPGRID_METATILE_ID_MASK
            col_bits = block & MAPGRID_COLLISION_MASK
            beh = behavior_of(mid)
            if beh in LEDGE_BEHAVIORS:
                ledges[cell_name(r, c)] = LEDGE_BEHAVIORS[beh]

            is_walkable = (
                col_bits == 0
                and beh not in blocked_behaviors
                and (r, c) not in npc_blocked_rc
            )
            row_walk.append(is_walkable)
            row_beh.append(beh)

        walkable.append(row_walk)
        behaviors.append(row_beh)

    # 9. Read active enterable warps from gMapHeader.events->warps (map coordinates).
    warps: list[tuple[int, int, str]] = []
    seen_warps: set[tuple[int, int]] = set()
    if events_ptr != 0:
        ev_raw = _read_bytes(emu, events_ptr, MAP_EVENTS_SIZE)
        warp_count = ev_raw[ME_OFF_WARP_COUNT]
        warps_ptr = struct.unpack_from("<I", ev_raw, ME_OFF_WARPS)[0]
        if warp_count > 0:
            if not _is_rom(warps_ptr, warp_count * WARP_EVENT_SIZE, align=2):
                return {"error": f"invalid warps pointer {warps_ptr:#x} (count={warp_count})"}
            w_raw = _read_bytes(emu, warps_ptr, warp_count * WARP_EVENT_SIZE)
            for i in range(warp_count):
                wx, wy, _elev, _wid, dest_num, dest_group = struct.unpack_from(
                    "<hhBBBB", w_raw, i * WARP_EVENT_SIZE
                )
                if (wx, wy) in seen_warps:
                    continue
                if not (0 <= wx < map_width and 0 <= wy < map_height):
                    continue
                blk = emu.read_u16(
                    vmap_ptr + ((wy + MAP_OFFSET) * vmap_x + (wx + MAP_OFFSET)) * 2
                )
                if blk == MAPGRID_UNDEFINED:
                    continue
                beh = behavior_of(blk & MAPGRID_METATILE_ID_MASK)
                col_bits = blk & MAPGRID_COLLISION_MASK
                # Only tiles with a FireRed warp metatile behavior can actually warp
                # (src/field_control_avatar.c). MB_WARP_DOOR (0x69) has collision=1
                # by design; all other warps require standing on the tile (collision=0).
                if beh not in WARP_BEHAVIORS:
                    continue
                if col_bits != 0 and beh != MB_WARP_DOOR:
                    continue
                dest_type = _resolve_dest_map_type(emu, dest_group, dest_num)
                if dest_type is not None:
                    crosses_building = (
                        (src_map_type in OUTDOOR_MAP_TYPES and dest_type in INDOOR_MAP_TYPES)
                        or (src_map_type in INDOOR_MAP_TYPES and dest_type in OUTDOOR_MAP_TYPES)
                    )
                    kind = "door" if crosses_building else "stairs"
                else:
                    kind = "door" if (beh == MB_WARP_DOOR or src_map_type in OUTDOOR_MAP_TYPES) else "stairs"
                warps.append((wx, wy, kind))
                seen_warps.add((wx, wy))

    npcs = [cell_name(r, c) for r, c in sorted(npc_cells_rc)]
    return {
        "walkable": walkable,
        "player_cell": PLAYER_CELL,
        "player_pos": (px, py),
        "ledges": ledges,
        "warps": warps,
        "npcs": npcs,
        "metatile_behaviors": behaviors,
    }


def render_ascii(col: dict[str, Any]) -> str:
    """Render a collision dict from build_collision_grid() as an ASCII map.

    Matches qwen_red.build_map's visual style: column letters A..O, 1-based row
    numbers 1..10, '@' player, '.' walkable, '#' blocked, 'D' door, 'S' stairs/warp,
    'v ^ < >' one-way ledge direction, 'N' NPC, plus a one-line legend.
    """
    if not isinstance(col, dict):
        return ""
    if col.get("error"):
        return f"(no map: {col['error']})"
    grid = col.get("walkable")
    if not grid or not grid[0]:
        return ""

    rows, cols = len(grid), len(grid[0])
    pr, pc = parse_cell(col.get("player_cell") or PLAYER_CELL)

    npc_rc: set[tuple[int, int]] = set()
    for item in col.get("npcs") or ():
        if isinstance(item, str):
            npc_rc.add(parse_cell(item))
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            npc_rc.add((int(item[0]), int(item[1])))

    ledge_rc: dict[tuple[int, int], str] = {}
    raw_ledges = col.get("ledges") or {}
    if isinstance(raw_ledges, dict):
        for key, direction in raw_ledges.items():
            rc = parse_cell(key) if isinstance(key, str) else (int(key[0]), int(key[1]))
            glyph = _DIR_GLYPH.get(str(direction).lower())
            if glyph:
                ledge_rc[rc] = glyph
    else:
        for item in raw_ledges:
            if isinstance(item, (tuple, list)) and len(item) >= 3:
                glyph = _DIR_GLYPH.get(str(item[2]).lower())
                if glyph:
                    ledge_rc[(int(item[0]), int(item[1]))] = glyph

    doors: set[tuple[int, int]] = set()
    stairs: set[tuple[int, int]] = set()
    ppos = col.get("player_pos")
    if isinstance(ppos, (tuple, list)) and len(ppos) >= 2 and ppos[0] is not None and ppos[1] is not None:
        px, py = int(ppos[0]), int(ppos[1])
        for w in col.get("warps") or ():
            if len(w) < 3:
                continue
            wx, wy, kind = int(w[0]), int(w[1]), str(w[2])
            rc = (wy - py + pr, wx - px + pc)
            if 0 <= rc[0] < rows and 0 <= rc[1] < cols:
                (doors if kind == "door" else stairs).add(rc)

    out = ["   " + " ".join(chr(ord("A") + x) for x in range(cols))]
    for r in range(rows):
        line: list[str] = []
        for c in range(cols):
            rc = (r, c)
            if rc == (pr, pc):
                line.append("@")
            elif rc in npc_rc:
                line.append("N")
            elif rc in doors:
                line.append("D")
            elif rc in stairs:
                line.append("S")
            elif rc in ledge_rc:
                line.append(ledge_rc[rc])
            elif grid[r][c]:
                line.append(".")
            else:
                line.append("#")
        out.append(f"{r + 1:2d} " + " ".join(line))
    out.append(
        "@ you  . walkable  # blocked  D door  S stairs/warp  "
        "v^<> ledge  N NPC  (up=row-1 down=row+1 left=col-1 right=col+1)"
    )
    return "\n".join(out)

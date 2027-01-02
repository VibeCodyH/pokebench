"""FireRed v2 milestone ladder: Pallet Town to Misty's Cascade Badge.

Map IDs are "group.num" from pokefirered's data/maps/map_groups.json (verified on 2026-11-18 against the
live game: the bedroom reads 4.1, downstairs 4.0, Pallet Town 3.0). Flags come from SaveBlock1's flag array
(frlg.read_flags). The run's goal is the last rung; the runner ends the run when it fires.
"""
from __future__ import annotations

HOUSE = {"4.0", "4.1"}            # PalletTown_PlayersHouse_1F / _2F


def _map(s) -> str | None:
    return (s.get("map") or {}).get("map_id")


def _flag(s, key) -> bool:
    return bool((s.get("flags") or {}).get(key))


def _badge(s, name) -> bool:
    return name in ((s.get("flags") or {}).get("badges") or [])


# (key, label, predicate). Keys shared with Red's ladder keep Red's names so the stream page reuses its labels.
MILESTONES = [
    ("left_house",      "Left the house",            lambda s: _map(s) not in HOUSE and _map(s) not in (None, "0.0")),
    ("got_starter",     "Got a starter",             lambda s: _flag(s, "has_pokemon")),
    ("route_1",         "Reached Route 1",           lambda s: _map(s) == "3.19"),
    ("viridian_city",   "Reached Viridian City",     lambda s: _map(s) == "3.1"),
    ("got_parcel",      "Got Oak's Parcel",          lambda s: _flag(s, "has_oaks_parcel")),
    ("got_pokedex",     "Got the Pokédex",           lambda s: _flag(s, "has_pokedex")),
    ("viridian_forest", "Entered Viridian Forest",   lambda s: _map(s) == "1.0"),
    ("pewter_city",     "Reached Pewter City",       lambda s: _map(s) == "3.2"),
    ("beat_brock",      "Beat Brock (Boulder Badge)", lambda s: _badge(s, "Boulder")),
    ("mt_moon",         "Entered Mt. Moon",          lambda s: _map(s) in ("1.1", "1.2", "1.3")),
    ("cerulean_city",   "Reached Cerulean City",     lambda s: _map(s) == "3.3"),
    ("beat_misty",      "Beat Misty (Cascade Badge)", lambda s: _badge(s, "Cascade")),
]
GOAL_KEY = "beat_misty"


from milestones import MilestoneTracker as _RedTracker  # noqa: E402


class FRLGMilestoneTracker(_RedTracker):
    """run_benchmark's tracker interface on the FireRed ladder: starts once the player is in the house
    (the title screen's zeroed RAM reads map 0.0), ends the run on Misty's badge."""

    ladder = MILESTONES
    goal_key = GOAL_KEY

    def update(self, state, turn: int) -> None:
        if not self._started:
            if _map(state) in HOUSE:
                self._started = True
            return
        super().update(state, turn)


class Tracker:
    """First turn each rung was true. Nothing counts until the player is on a real map, so the title
    screen's zeroed RAM cannot fire a rung."""

    def __init__(self):
        self.first_turn: dict[str, int] = {}

    def update(self, state, turn: int) -> list[tuple[str, str]]:
        if _map(state) in (None, "0.0"):
            return []
        new = []
        for key, label, pred in MILESTONES:
            if key not in self.first_turn:
                try:
                    hit = bool(pred(state))
                except Exception:
                    hit = False
                if hit:
                    self.first_turn[key] = turn
                    new.append((key, label))
        return new

    def furthest(self) -> tuple[int, str | None, str | None]:
        idx = max((i for i, (k, _l, _p) in enumerate(MILESTONES) if k in self.first_turn), default=-1)
        return (idx, MILESTONES[idx][0], MILESTONES[idx][1]) if idx >= 0 else (-1, None, None)

    def done(self) -> bool:
        return GOAL_KEY in self.first_turn

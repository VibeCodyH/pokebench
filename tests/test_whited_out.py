"""White-out detection. The FireRed numbers are from Sonnet 5.6's 2026-12-22 run (turn 234, lost to Lass Janice)."""
import unittest

from run_benchmark import whited_out


def state(map_id, money, in_battle=False):
    return {"map": {"map_id": map_id}, "player": {"money": money}, "battle": {"in_battle": in_battle}}


class WhitedOutTests(unittest.TestCase):
    ROUTE_3, CENTER = "Route 3", "Pewter City Pokémon Center 1F"

    def test_firered_loss_from_the_text(self):
        steps = [{"action": "press_a", "said": "ROAK paid ¥208 as the prize money… | ROAK whited out!"}]
        self.assertTrue(whited_out(state(self.ROUTE_3, 4880), state(self.CENTER, 4672), steps))

    def test_firered_loss_from_a_until_dialog_end_transcript(self):
        # serve_live.py omits step["said"] for a_until_dialog_end and stores the transcript in step["dialog"]["text"].
        steps = [{"action": "a_until_dialog_end",
                  "dialog": {"presses": 17, "stop_reason": "closed",
                             "text": ["ROAK is out of usable POKéMON!", "ROAK paid ¥208 as the prize money…", "ROAK whited out!"]}}]
        # Works even with $0 money or out-of-battle poison white-out where the money fallback cannot fire.
        self.assertTrue(whited_out(state(self.ROUTE_3, 0, in_battle=False), state(self.CENTER, 0), steps))

    def test_firered_loss_when_the_text_was_missed(self):
        self.assertTrue(whited_out(state(self.ROUTE_3, 4880, True), state(self.CENTER, 4672), []))

    def test_red_halves_the_money(self):
        self.assertTrue(whited_out(state(51, 3175), state(41, 1587), []))

    def test_shopping_then_leaving_is_not_a_white_out(self):
        self.assertFalse(whited_out(state("Pewter Mart", 4672), state("Pewter City", 2272), []))

    def test_winning_a_battle_is_not_a_white_out(self):
        self.assertFalse(whited_out(state(self.ROUTE_3, 2048, True), state(self.ROUTE_3, 2192), []))


if __name__ == "__main__":
    unittest.main()

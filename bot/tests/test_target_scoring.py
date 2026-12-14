import unittest

from bot.combat.target_scoring import (
    KILL_BONUS,
    PROTECTIVE_BARRIER_ABSORB,
    TargetTier,
    compute_shot,
    shot_value,
    target_sort_key,
    target_tier,
)

# (supply, max life, dps)
HYDRALISK = (2, 90, 22.4)
ROACH = (2, 145, 11.2)
ZERGLING = (0.5, 35, 10)
STALKER = (2, 160, 9.7)
MARINE = (1, 45, 9.8)

# raw damage per attack, armor included
TANK_VS_LIGHT = 40
TANK_VS_ARMORED_1_ARMOR = 69
MARAUDER_VS_LIGHT = 10
MARAUDER_VS_ARMORED_1_ARMOR = 19


def score(target: tuple, raw_damage: float, current_life: float) -> float:
    supply, max_life, dps = target
    effective_damage, killed = compute_shot(raw_damage, current_life)
    return shot_value(supply, effective_damage, max_life, killed, dps)


class TestComputeShot(unittest.TestCase):
    def test_overkill_is_capped(self):
        self.assertEqual(compute_shot(40, 4), (4, True))

    def test_no_kill(self):
        self.assertEqual(compute_shot(40, 90), (40, False))

    def test_exact_kill(self):
        self.assertEqual(compute_shot(40, 40), (40, True))

    def test_protective_barrier_absorbs_damage(self):
        self.assertEqual(compute_shot(40, 10, has_barrier=True), (0, False))
        self.assertEqual(compute_shot(PROTECTIVE_BARRIER_ABSORB + 50, 45, has_barrier=True), (45, True))

    def test_dead_target_is_not_a_kill(self):
        self.assertEqual(compute_shot(40, 0), (0, False))


class TestShotValue(unittest.TestCase):
    def test_marauder_finishes_hydralisk_over_full_roach(self):
        self.assertGreater(
            score(HYDRALISK, MARAUDER_VS_LIGHT, 10),
            score(ROACH, MARAUDER_VS_ARMORED_1_ARMOR, 145),
        )

    def test_tank_finishes_hydralisk_over_full_roach(self):
        self.assertGreater(
            score(HYDRALISK, TANK_VS_LIGHT, 30),
            score(ROACH, TANK_VS_ARMORED_1_ARMOR, 145),
        )

    def test_tank_finishes_hydralisk_over_full_hydralisk(self):
        self.assertGreater(
            score(HYDRALISK, TANK_VS_LIGHT, 30),
            score(HYDRALISK, TANK_VS_LIGHT, 90),
        )

    def test_tank_kills_marine_over_full_stalker(self):
        self.assertGreater(
            score(MARINE, TANK_VS_LIGHT, 40),
            score(STALKER, TANK_VS_ARMORED_1_ARMOR, 160),
        )

    def test_tank_doesnt_waste_shot_on_low_zergling(self):
        self.assertLess(
            score(ZERGLING, TANK_VS_LIGHT, 4),
            score(STALKER, TANK_VS_ARMORED_1_ARMOR, 160),
        )

    def test_marauder_prefers_full_roach_over_full_hydralisk(self):
        # without a kill, only the value destroyed matters
        self.assertGreater(
            score(ROACH, MARAUDER_VS_ARMORED_1_ARMOR, 145),
            score(HYDRALISK, MARAUDER_VS_LIGHT, 90),
        )

    def test_kill_bonus_scales_with_dps(self):
        self.assertAlmostEqual(shot_value(2, 10, 90, True, 22.4) - shot_value(2, 10, 90, False, 22.4), KILL_BONUS * 22.4)

    def test_no_max_life(self):
        self.assertEqual(shot_value(0, 10, 0, True, 10), 0)


class TestTier(unittest.TestCase):
    def test_scrambled_beats_priority(self):
        self.assertEqual(target_tier(False, True), TargetTier.SCRAMBLED)
        self.assertEqual(target_tier(True, True), TargetTier.SCRAMBLED)

    def test_not_scrambled(self):
        self.assertEqual(target_tier(True, False), TargetTier.PRIORITY)
        self.assertEqual(target_tier(False, False), TargetTier.DEFAULT)


class TestSortKey(unittest.TestCase):
    def test_tier_beats_value(self):
        self.assertLess(
            target_sort_key(TargetTier.PRIORITY, False, 0.1, False, 0, 100),
            target_sort_key(TargetTier.DEFAULT, False, 5, False, 0, 100),
        )

    def test_scrambled_beats_priority(self):
        self.assertLess(
            target_sort_key(TargetTier.SCRAMBLED, False, 0.1, False, 0, 100),
            target_sort_key(TargetTier.PRIORITY, False, 5, False, 0, 100),
        )

    def test_sniped_comes_last_within_tier(self):
        self.assertLess(
            target_sort_key(TargetTier.DEFAULT, False, 0.1, False, 0, 100),
            target_sort_key(TargetTier.DEFAULT, True, 5, False, 0, 100),
        )

    def test_highest_value_first(self):
        self.assertLess(
            target_sort_key(TargetTier.DEFAULT, False, 2, False, 0, 100),
            target_sort_key(TargetTier.DEFAULT, False, 1, True, 0, 10),
        )

    def test_fallback_bonus_then_shield_then_life(self):
        bonus = target_sort_key(TargetTier.DEFAULT, False, 0, True, 50, 100)
        no_bonus_low_shield = target_sort_key(TargetTier.DEFAULT, False, 0, False, 0, 100)
        no_bonus_low_life = target_sort_key(TargetTier.DEFAULT, False, 0, False, 0, 10)
        self.assertLess(bonus, no_bonus_low_shield)
        self.assertLess(no_bonus_low_life, no_bonus_low_shield)


if __name__ == "__main__":
    unittest.main()

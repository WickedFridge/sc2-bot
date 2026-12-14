"""
Pure target scoring logic (numbers only, no sc2 objects) so it can be unit tested.

Targets are ordered by:
1. tier: enemies under a Scrambler Missile (to kill them before it expires), then priority targets, then the rest
2. sniped targets last (they are dying anyway)
3. shot value, highest first
4. bonus damage, then lowest shield, then lowest life (fallback when no damage can be computed)
"""
from enum import IntEnum
from typing import Tuple

# a kill is worth KILL_BONUS supply per point of DPS removed
KILL_BONUS: float = 0.04
# damage absorbed by a Protective Barrier (Medivac boost: assume it is untouched)
PROTECTIVE_BARRIER_ABSORB: float = 100


class TargetTier(IntEnum):
    SCRAMBLED = 0
    PRIORITY = 1
    DEFAULT = 2


def compute_shot(raw_damage: float, current_life: float, has_barrier: bool = False) -> Tuple[float, bool]:
    """
    raw_damage: damage of one full attack, armor included, overkill included
    current_life: health + shield of the target
    Returns (effective damage capped to the target's life, whether the target dies)
    """
    damage: float = max(0, raw_damage - PROTECTIVE_BARRIER_ABSORB) if has_barrier else raw_damage
    killed: bool = current_life > 0 and damage >= current_life
    return min(damage, current_life), killed


def shot_value(
    supply: float,
    effective_damage: float,
    max_life: float,
    killed: bool,
    dps: float,
    kill_bonus: float = KILL_BONUS,
) -> float:
    """Supply destroyed by the shot, plus a bonus for the DPS removed if the target dies"""
    if (max_life <= 0):
        return 0
    value: float = supply * effective_damage / max_life
    if (killed):
        value += kill_bonus * dps
    return value


def target_tier(is_priority: bool, is_scrambled: bool) -> TargetTier:
    if (is_scrambled):
        return TargetTier.SCRAMBLED
    if (is_priority):
        return TargetTier.PRIORITY
    return TargetTier.DEFAULT


def target_sort_key(
    tier: TargetTier,
    is_sniped: bool,
    value: float,
    has_bonus_damage: bool,
    shield: float,
    life: float,
) -> Tuple[int, bool, float, bool, float, float]:
    """Lowest key = best target. life is health + shield"""
    return (tier, is_sniped, -value, not has_bonus_damage, shield, life)

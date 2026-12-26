"""
How one of our units trades shots with the enemies around it, from weapon ranges and movement speeds.
Speeds are read as they are: enemy speed upgrades (zergling speed...) aren't known yet.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional

from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

# weapon ranges are integers: under this gap, two units have the same range
RANGE_TOLERANCE: float = 0.5


class Relation(Enum):
    """
    An enemy, from our unit's point of view. Ordered by priority:
    the first relation present around our unit decides how it fights (see Engagement.mode)
    """
    # shorter range than ours (zealots, zerglings...): kite back
    OUTRANGE = 0
    # same range: spread the damage taken, focus fire
    EVEN = 1
    # longer range but slower than us (concussive shell, sieged tank...): pick them up
    PICKUP = 2
    # longer range and at least as fast as us: a trade we can't win
    HOPELESS = 3


def relation(our_range: float, our_speed: float, their_range: float, their_speed: float) -> Relation:
    if (their_range < our_range - RANGE_TOLERANCE):
        return Relation.OUTRANGE
    if (their_range <= our_range + RANGE_TOLERANCE):
        return Relation.EVEN
    if (their_speed < our_speed):
        return Relation.PICKUP
    return Relation.HOPELESS


@dataclass
class Engagement:
    unit: Unit
    # enemies that can shoot our unit and that it can shoot, by relation (only the relations present)
    enemies: Dict[Relation, List[Unit]]

    @property
    def mode(self) -> Relation:
        return min(self.enemies.keys(), key=lambda enemy_relation: enemy_relation.value)

    def units(self, enemy_relation: Optional[Relation] = None) -> Units:
        """Enemies with this relation, all of them if None"""
        enemies: List[Unit] = (
            [enemy for enemies in self.enemies.values() for enemy in enemies]
            if enemy_relation is None
            else self.enemies.get(enemy_relation, [])
        )
        return Units(enemies, self.unit._bot_object)

    def closest(self, enemy_relation: Optional[Relation] = None) -> Unit:
        """Closest enemy with this relation (edge to edge), all of them if None. The relation must be present (e.g. the mode)."""
        return min(self.units(enemy_relation), key=lambda enemy: self.unit.distance_to(enemy) - enemy.radius)


def evaluate_engagement(unit: Unit, enemies: Units, our_speed: float) -> Optional[Engagement]:
    """
    enemies: the ones around our unit that can shoot it and that it can shoot.
    our_speed: our unit's speed once it's done what it can to fight (stimmed if it can stim).
    None if there's no such enemy.
    """
    by_relation: Dict[Relation, List[Unit]] = {}
    for enemy in enemies:
        our_range: float = unit.air_range if enemy.is_flying else unit.ground_range
        their_range: float = enemy.air_range if unit.is_flying else enemy.ground_range
        enemy_relation: Relation = relation(our_range, our_speed, their_range, enemy.real_speed)
        by_relation.setdefault(enemy_relation, []).append(enemy)
    if (len(by_relation) == 0):
        return None
    return Engagement(unit, by_relation)


@dataclass
class EngagementDecision:
    """What a unit decided this frame, for the debug overlay"""
    game_loop: int
    # a Relation's name (the mode), CHASE, or NO_TRADE when no enemy around could trade shots with it
    label: str
    # what it shot at, or positioned itself around
    reference: Optional[Point2]
    attacking: bool

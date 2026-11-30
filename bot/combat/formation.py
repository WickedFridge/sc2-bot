from __future__ import annotations
import math
from typing import Dict, List, TYPE_CHECKING
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

if TYPE_CHECKING:
    from bot.superbot import Superbot

# axis = blend of the leader's facing (direction of the engine's path) and the trail of the army behind it
# (the followers lag on the path the leader just took, so the trail smooths turns without any memory)
FACING_WEIGHT: float = 0.5
# trails shorter than this are mostly noise (army collapsed on the leader), their weight is reduced
TRAIL_FULL_LENGTH: float = 3

SLOT_SPACING: float = 0.75
RANK_SPACING: float = 0.75
MAX_HALF_WIDTH: float = 5
MAX_RANKS: int = 12
WIDTH_STEP: float = 0.5
# lateral points higher/lower than this compared to the rank center are behind a cliff
MAX_HEIGHT_DIFFERENCE: float = 1

# a follower is late when its slot is this far ahead of it along the axis
LATE_DISTANCE: float = 5
# the leader waits when more than this share of the followers is late
LATE_RATIO_THRESHOLD: float = 0.3

# slow / long range units go in the back ranks
back_rank_types: List[UnitTypeId] = [
    UnitTypeId.SIEGETANK,
    UnitTypeId.SIEGETANKSIEGED,
    UnitTypeId.THOR,
    UnitTypeId.THORAP,
    UnitTypeId.WIDOWMINE,
    UnitTypeId.WIDOWMINEBURROWED,
    UnitTypeId.GHOST,
    UnitTypeId.HELLION
]


class Formation:
    """
    Stateless line formation built around the army leader, recomputed every frame.
    Rank 0 is a line perpendicular to the movement axis, centered on the leader,
    the next ranks are behind it. Ranks shrink in chokes (pathing grid), so the formation
    folds into a column and unfolds by itself.
    """
    bot: Superbot
    leader: Unit
    followers: Units
    axis: Point2
    lateral: Point2
    slots: Dict[int, Point2]

    def __init__(self, bot: Superbot, leader: Unit, followers: Units) -> None:
        self.bot = bot
        self.leader = leader
        self.followers = followers
        self.axis = self._compute_axis()
        self.lateral = Point2((-self.axis.y, self.axis.x))
        self.slots = self._assign_slots()

    @property
    def late_ratio(self) -> float:
        if (len(self.slots) == 0):
            return 0
        late_amount: int = 0
        for follower in self.followers:
            slot: Point2 | None = self.slots.get(follower.tag)
            if (slot is None):
                continue
            if (self._forward(slot) - self._forward(follower.position) > LATE_DISTANCE):
                late_amount += 1
        return late_amount / len(self.slots)

    @property
    def leader_should_wait(self) -> bool:
        # a leader that can't move (sieged tank) has to receive its move order to unsiege
        return self.leader.real_speed > 0 and self.late_ratio > LATE_RATIO_THRESHOLD

    def _compute_axis(self) -> Point2:
        facing: Point2 = Point2((math.cos(self.leader.facing), math.sin(self.leader.facing)))
        if (self.followers.amount == 0):
            return facing
        trail: Point2 = self.leader.position - self.followers.center
        trail_length: float = trail.length
        if (trail_length == 0):
            return facing
        trail_weight: float = (1 - FACING_WEIGHT) * min(1, trail_length / TRAIL_FULL_LENGTH)
        axis: Point2 = facing * FACING_WEIGHT + (trail / trail_length) * trail_weight
        if (axis.length == 0):
            return facing
        return axis / axis.length

    def _forward(self, position: Point2) -> float:
        return (position.x - self.leader.position.x) * self.axis.x + (position.y - self.leader.position.y) * self.axis.y

    def _side(self, position: Point2) -> float:
        return (position.x - self.leader.position.x) * self.lateral.x + (position.y - self.leader.position.y) * self.lateral.y

    def _in_map(self, position: Point2) -> bool:
        grid = self.bot.game_info.pathing_grid
        return 0 <= position.x < grid.width and 0 <= position.y < grid.height

    def _is_pathable(self, position: Point2) -> bool:
        return self._in_map(position) and self.bot.in_pathing_grid(position)

    def _free_half_width(self, rank_center: Point2, direction: int) -> float:
        rank_height: float = self.bot.get_terrain_z_height(rank_center)
        distance: float = WIDTH_STEP
        while (distance <= MAX_HALF_WIDTH):
            point: Point2 = rank_center + self.lateral * (distance * direction)
            if (
                not self._is_pathable(point)
                or abs(self.bot.get_terrain_z_height(point) - rank_height) > MAX_HEIGHT_DIFFERENCE
            ):
                return distance - WIDTH_STEP
            distance += WIDTH_STEP
        return MAX_HALF_WIDTH

    def _rank_slots(self, rank: int, amount: int) -> List[Point2]:
        rank_center: Point2 = self.leader.position - self.axis * (rank * RANK_SPACING)
        if (not self._is_pathable(rank_center)):
            return []
        left_width: float = self._free_half_width(rank_center, -1)
        right_width: float = self._free_half_width(rank_center, 1)

        # offsets sorted by distance to the center: 0, +s, -s, +2s, -2s...
        # the center of rank 0 is the leader's spot
        offsets: List[float] = [] if rank == 0 else [0]
        step: int = 1
        while (step * SLOT_SPACING <= MAX_HALF_WIDTH and len(offsets) < amount):
            for offset in [step * SLOT_SPACING, -step * SLOT_SPACING]:
                if (-left_width <= offset <= right_width):
                    offsets.append(offset)
            step += 1
        return [rank_center + self.lateral * offset for offset in offsets[:amount]]

    def _assign_slots(self) -> Dict[int, Point2]:
        slots: Dict[int, Point2] = {}
        # front-most units fill the front ranks, back rank types go last
        remaining: List[Unit] = sorted(
            self.followers,
            key=lambda unit: (unit.type_id in back_rank_types, -self._forward(unit.position)),
        )
        rank: int = 0
        while (len(remaining) >= 1 and rank < MAX_RANKS):
            rank_slots: List[Point2] = self._rank_slots(rank, len(remaining))
            rank += 1
            if (len(rank_slots) == 0):
                continue
            rank_units: List[Unit] = remaining[:len(rank_slots)]
            remaining = remaining[len(rank_slots):]
            # matching both sides sorted by lateral position: units never cross each other
            rank_units.sort(key=lambda unit: self._side(unit.position))
            rank_slots.sort(key=self._side)
            for unit, slot in zip(rank_units, rank_slots):
                slots[unit.tag] = slot
        # units left without a slot (too many ranks / blocked ranks) keep following the leader
        return slots

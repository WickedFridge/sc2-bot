from __future__ import annotations
import math
from typing import TYPE_CHECKING, Optional

import numpy as np
from bot.macro.map.influence_maps.influence_map import InfluenceMap, Window
from sc2.bot_ai import BotAI
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

if TYPE_CHECKING:
    from bot.macro.map.influence_maps.manager import InfluenceMapManager


class VisionLayer:
    """
    Where a flying unit should stand to give vision to our sieged tanks.
    The zone to cover is the part of the tanks' range facing the enemy, minus what our ground units and buildings
    already see. Their vision is computed from their sight range (not from the visibility grid),
    so the vision the flying unit brings itself doesn't remove the zone it's covering.
    Computed on demand, cached for the frame (every flying unit of an army shares it).
    """
    TANK_RANGE: float = 13
    # enemies walking into range must be seen a bit before
    RANGE_MARGIN: float = 1
    # half angle of the sector facing the enemy
    SECTOR_HALF_ANGLE: float = math.pi / 3
    # ground vision doesn't go uphill: tolerance in raw terrain height (a cliff level is ~16)
    HEIGHT_TOLERANCE: float = 4
    # spots covering at least this ratio of the best coverage are equivalent: the closest to our army is picked
    COVERAGE_RATIO: float = 0.85
    # under this amount of tiles to cover, it's not worth moving
    MIN_COVERAGE_TILES: float = 6
    # air danger (DPS) allowed on the spot
    MAX_AIR_DANGER: float = 0

    bot: BotAI
    manager: InfluenceMapManager

    def __init__(self, bot: BotAI, manager: InfluenceMapManager):
        self.bot = bot
        self.manager = manager
        self._cache_loop: int = -1
        self._zones: dict[tuple, InfluenceMap] = {}
        self._coverages: dict[tuple, InfluenceMap] = {}

    def _clear_cache_if_new_frame(self):
        if (self._cache_loop != self.bot.state.game_loop):
            self._cache_loop = self.bot.state.game_loop
            self._zones.clear()
            self._coverages.clear()

    def _zone_key(self, tanks: Units, enemy_direction: Point2) -> tuple:
        return (tuple(sorted(tanks.tags)), enemy_direction.rounded)

    def zone_to_cover(self, tanks: Units, enemy_direction: Point2) -> InfluenceMap:
        """1 on the tiles our sieged tanks can shoot at towards the enemy that our ground vision doesn't reach"""
        self._clear_cache_if_new_frame()
        key: tuple = self._zone_key(tanks, enemy_direction)
        if (key in self._zones):
            return self._zones[key]

        zone: InfluenceMap = InfluenceMap(self.bot)
        reach: float = self.TANK_RANGE + self.RANGE_MARGIN
        for tank in tanks:
            zone.fill_disk(tank.position, reach + tank.radius, 1, direction=enemy_direction, half_angle=self.SECTOR_HALF_ANGLE)

        # remove what our ground units and buildings already see (not uphill)
        heights: np.ndarray = self.bot.game_info.terrain_height.data_numpy
        seers: Units = self.bot.all_own_units.filter(
            lambda unit: (
                not unit.is_flying
                and unit.sight_range > 0
                and tanks.closest_distance_to(unit) <= reach + unit.sight_range
            )
        )
        for seer in seers:
            sight: float = seer.sight_range
            x1, y1, x2, y2, submap, dist = zone._region(seer.position, sight)
            seer_height: float = float(heights[int(seer.position.y), int(seer.position.x)])
            seen: np.ndarray = (dist <= sight) & (heights[y1:y2, x1:x2] <= seer_height + self.HEIGHT_TOLERANCE)
            submap[seen] = 0

        self._zones[key] = zone
        return zone

    def window(self, tanks: Units, sight: float) -> Optional[Window]:
        """Area where a flying unit with this sight can see part of the zone"""
        if (tanks.amount == 0):
            return None
        reach: float = self.TANK_RANGE + self.RANGE_MARGIN
        # any full-size map gives the bounds
        return self.manager.danger.air.window_around(
            [tank.position for tank in tanks],
            reach + max(tank.radius for tank in tanks) + sight,
        )

    def coverage(self, tanks: Units, enemy_direction: Point2, sight: float) -> tuple[InfluenceMap, Window]:
        """Amount of zone tiles seen from each tile of the window, for a flying unit with this sight"""
        self._clear_cache_if_new_frame()
        key: tuple = (self._zone_key(tanks, enemy_direction), sight)
        window: Window = self.window(tanks, sight)
        if (key not in self._coverages):
            self._coverages[key] = self.zone_to_cover(tanks, enemy_direction).coverage(sight, window)
        return self._coverages[key], window

    def tank_vision_spot(self, flying_unit: Unit, tanks: Units, enemy_direction: Point2, anchor: Point2) -> Optional[Point2]:
        """
        Safe spot seeing (almost) as much of the zone as possible, the closest to anchor (our army) among them.
        None if there are no tanks, nothing worth covering, or no safe spot.
        """
        if (tanks.amount == 0):
            return None
        coverage, window = self.coverage(tanks, enemy_direction, flying_unit.sight_range)
        x1, y1, x2, y2 = window
        covered: np.ndarray = coverage.map[y1:y2, x1:x2]
        air_danger: np.ndarray = self.manager.danger.air.map[y1:y2, x1:x2] + self.manager.effects.air.map[y1:y2, x1:x2]
        safe: np.ndarray = air_danger <= self.MAX_AIR_DANGER
        if (not safe.any()):
            return None

        best_coverage: float = float(covered[safe].max())
        if (best_coverage < self.MIN_COVERAGE_TILES):
            return None

        # among the safe spots covering almost the best, the closest to our army
        candidates: np.ndarray = safe & (covered >= best_coverage * self.COVERAGE_RATIO)
        yy, xx = np.ogrid[y1:y2, x1:x2]
        distance_squared: np.ndarray = (xx + 0.5 - anchor.x) ** 2 + (yy + 0.5 - anchor.y) ** 2
        distance_squared = np.where(candidates, distance_squared, np.inf)
        iy, ix = np.unravel_index(np.argmin(distance_squared), distance_squared.shape)
        # tile center, plain floats
        return Point2((int(x1 + ix) + 0.5, int(y1 + iy) + 0.5))

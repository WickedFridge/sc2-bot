from __future__ import annotations
import math
from bot.macro.map.influence_maps.sub_influence_map import SubInfluenceMap
from sc2.position import Point2

class DangerEvaluator(SubInfluenceMap):
    """
    Evaluates the danger of a trajectory, as the average DPS taken over a fixed time horizon:
    the unit walks the path, then stays on its destination until the horizon ends.
    Every candidate is compared over the same duration, so a short path isn't favored just for being short.
    Only considers tiles inside the given masked array.
    """
    # stay time on the destination added to the longest path, so every candidate ends with a stay
    HORIZON_MARGIN: float = 0.5
    # penalty (in DPS) for a path made only of invalid tiles (unpathable / out of the window)
    INVALID_TILE_PENALTY: float = 5.0

    def read_tile(self, point: Point2) -> tuple[bool, float]:
        """(is the tile valid, its danger), 0 danger for an invalid tile"""
        local: Point2 = self.world_to_local(point)
        if (not self.is_valid_local(local)):
            return False, 0.0
        return True, float(self.map[local.y, local.x])

    @classmethod
    def horizon(cls, longest_path: float, seconds_per_tile: float) -> float:
        """Horizon (seconds) for candidates up to longest_path tiles away"""
        return longest_path * seconds_per_tile + cls.HORIZON_MARGIN

    def evaluate_path(self, path: list[Point2], seconds_per_tile: float, horizon: float) -> float:
        """
        Average DPS taken over horizon (seconds) along path, inf if the destination is invalid.
        The start tile isn't counted: it's the same for every candidate.
        """
        if (len(path) == 0 or horizon <= 0):
            return math.inf

        if (len(path) == 1):
            valid, value = self.read_tile(path[0])
            return value if valid else math.inf

        damage: float = 0
        elapsed: float = 0
        invalid_tiles: int = 0
        valid: bool = True
        value: float = 0
        previous: Point2 = path[0]
        for point in path[1:]:
            # diagonal steps are longer
            step_time: float = math.hypot(point.x - previous.x, point.y - previous.y) * seconds_per_tile
            previous = point
            valid, value = self.read_tile(point)
            if (not valid):
                invalid_tiles += 1
            # the travel beyond the horizon doesn't count: the unit will have decided again by then
            if (elapsed < horizon):
                damage += value * min(step_time, horizon - elapsed)
            elapsed += step_time

        # the last tile read is the destination
        if (not valid):
            return math.inf
        damage += value * max(0, horizon - elapsed)

        invalid_ratio: float = invalid_tiles / (len(path) - 1)
        return damage / horizon + self.INVALID_TILE_PENALTY * invalid_ratio

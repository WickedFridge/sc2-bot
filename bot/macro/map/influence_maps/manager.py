from typing import Callable, Optional

import numpy as np
from bot.macro.map.influence_maps.danger.danger_evaluator import DangerEvaluator
from bot.macro.map.influence_maps.danger_map import DangerMap
from bot.macro.map.influence_maps.influence_map import InfluenceMap
from bot.macro.map.influence_maps.layers.buildings_layer import BuildingLayer
from bot.macro.map.influence_maps.layers.creep_layer import CreepLayer
from bot.macro.map.influence_maps.layers.detection_layer import DetectionLayer
from bot.macro.map.influence_maps.layers.effect_layer import EffectLayer
from bot.macro.map.influence_maps.layers.static_layer import StaticLayer
from bot.macro.map.influence_maps.layers.vision_layer import VisionLayer
from bot.utils.point2_functions.utils import sample_tile_path
from sc2.bot_ai import BotAI
from sc2.position import Point2
from sc2.unit import Unit


class InfluenceMapManager:
    static: StaticLayer
    danger: DangerMap
    effects: EffectLayer
    creep: CreepLayer
    detection: DetectionLayer
    buildings: BuildingLayer
    vision: VisionLayer

    def __init__(self, bot: BotAI) -> None:
        self.bot = bot
        
    
    def init_influence_maps(self):
        self.static = StaticLayer(self.bot)
        self.effects = EffectLayer(self.bot)
        # precompute wall_distance and dynamic block grid
        self.static.compute_wall_distance()
        self.static.update_dynamic_block_grid()
        self.creep = CreepLayer(self.bot)
        self.detection = DetectionLayer(self.bot)
        self.buildings = BuildingLayer(self.bot)
        self.buildings.initialize()
        # computed on demand, not in update()
        self.vision = VisionLayer(self.bot, self)

        ground_map: np.ndarray = self.bot.game_info.pathing_grid.data_numpy.astype(np.float32)
        self.danger = DangerMap(self.bot, map=ground_map)

    def update(self):
        # 1) static data (walls & blocks)
        self.static.update_dynamic_block_grid()
        self.creep.update()
        self.detection.update()
        self.buildings.update()

        # 2) unit-based danger
        self.danger.update(include_structures=True)

        # 3) apply wall & block effects (danger depends on wall/block)
        self.danger.apply_wall_and_blocking(self.static.wall_distance, self.static.dynamic_block_grid.map)

        # 4) effects
        self.effects.update()
    
    # ---- Query helpers ----
    def read(
        self,
        pos: Point2,
        radius: float,
        air: bool = False,
        include_danger: bool = True,
        include_terrain_penalty: bool = True,
        include_effects: bool = True,
        include_creep: bool = True
    ) -> tuple[int, int, np.ma.MaskedArray]:
        """
        Return x1,y1, masked_values from the combined map for reading/picking.
        """
        height, width = self.bot.game_info.pathing_grid.data_numpy.shape
        temporary_map: np.ndarray = np.zeros((height, width), dtype=np.float32)
        if (air):
            if (include_danger):
                temporary_map += self.danger.air.map
            if (include_effects):
                temporary_map += self.effects.air.map
        else:
            # mask unwalkable tiles explicitly instead of relying on the 999 sentinel,
            # which no longer equals 999 once danger/effects/creep are combined
            pathing: np.ndarray = self.bot.game_info.pathing_grid.data_numpy
            blocked: np.ndarray = (pathing == 0) | self.static.dynamic_block_grid.map
            temporary_map = np.ma.masked_where(blocked, temporary_map)
            if (include_danger):
                if (include_terrain_penalty):
                    temporary_map += self.danger.ground_terrain.map
                else:
                    temporary_map += self.danger.ground.map
            if (include_effects):
                temporary_map += self.effects.ground.map
        
        if (include_creep):
            temporary_map *= self.creep.bonus.map
        
        tmp: InfluenceMap = InfluenceMap(self.bot, temporary_map)
        return tmp.read_values(pos, radius)
    
    def pick_tile(
        self,
        pos: Point2 | Unit,
        radius: float,
        air: bool,
        score_fn: callable,
        prefer_direction: Point2 | None = None,
        danger: bool = True,
        terrain: bool = True,
        effects: bool = True,
        trajectory: bool = True,
        tile_filter: Optional[Callable[[Point2], bool]] = None,
        seconds_per_tile: Optional[float] = None,
        path_start: Optional[Point2] = None,
    ) -> tuple[Point2, float]:
        """
        Best scored tile around pos. tile_filter, if given, excludes the tiles it rejects:
        if it rejects them all, the returned score is -inf.
        With trajectory and seconds_per_tile (the unit's speed), the value given to score_fn is the average DPS
        taken going from path_start (default pos) to the tile, then staying there (see DangerEvaluator).
        Otherwise it's the tile's own value.
        """

        # Get the masked window: returns x1, y1, masked_values
        x1, y1, masked_values = self.read(pos.position, radius, air, include_danger=danger, include_terrain_penalty=terrain, include_effects=effects)

        # Build candidate tiles (masked values auto-skip)
        ys, xs = np.where(~masked_values.mask)

        # Precompute direction vector if provided
        if (prefer_direction is not None):
            vec: Point2 = prefer_direction - pos.position
            length: float = (vec.x * vec.x + vec.y * vec.y) ** 0.5

            if (length < 1e-6):
                Dx = Dy = None
            else:
                Dx = vec.x / length
                Dy = vec.y / length
        else:
            Dx = Dy = None

        # Base position
        # TODO why are we rounding here ?
        rounded: Point2 = pos.position.rounded
        x: int = int(rounded.x)
        y: int = int(rounded.y)

        # trajectories need the unit's speed
        evaluator: Optional[DangerEvaluator] = None
        start: Point2 = Point2((x, y)) if path_start is None else path_start.rounded
        if (trajectory and seconds_per_tile is not None):
            # the window must hold the paths: a circle around pos containing path_start and every candidate
            start_distance: float = start.distance_to(Point2((x, y)))
            ex1, ey1, path_values = self.read(pos.position, radius + start_distance + 1, air, include_danger=danger, include_terrain_penalty=terrain, include_effects=effects)
            evaluator = DangerEvaluator(self.bot, path_values, ex1, ey1)
            horizon: float = DangerEvaluator.horizon(radius + start_distance, seconds_per_tile)

        best_point: Point2 = pos.position
        best_score: float = -np.inf

        for iy, ix in zip(ys, xs):
            
            # plain ints, so the returned Point2 doesn't carry numpy types
            px: int = int(x1 + ix)
            py: int = int(y1 + iy)
            # the tile's center is the actual destination
            tile_center: Point2 = Point2((px + 0.5, py + 0.5))

            if (tile_filter is not None and not tile_filter(tile_center)):
                continue

            dx: int = px - x
            dy: int = py - y

            value: float = masked_values[iy, ix]
            path_value: float = value
            if (evaluator is not None):
                path: list[Point2] = sample_tile_path(start, Point2((px, py)))
                path_value = evaluator.evaluate_path(path, seconds_per_tile, horizon)

            if (Dx is not None):
                # 1. Forward/backward component
                towards: float = dx * Dx + dy * Dy  # dot product

                # 2. Perpendicular spreading component
                proj_x: float = towards * Dx
                proj_y: float = towards * Dy
                perp_x: float = dx - proj_x
                perp_y: float = dy - proj_y
                extend: float = (perp_x * perp_x + perp_y * perp_y) ** 0.5
            else:
                towards: float = 0.0
                extend: float = 0.0

            # Compute score
            score: float = (
                score_fn(path_value, towards, extend)
                if trajectory == True
                else score_fn(value, towards, extend)
            )

            if (score > best_score):
                best_score = score
                best_point = tile_center

        return best_point, best_score

    @staticmethod
    def seconds_per_tile(unit: Unit) -> Optional[float]:
        """None for a unit that can't move (no trajectory to evaluate)"""
        speed: float = unit.real_speed
        return 1 / speed if speed > 0 else None

    def best_grenade_target(self, reaper: Unit) -> tuple[Point2, float]:
        # assume most units have the same range as the reaper
        RANGE: float = 5 + reaper.radius * 2

        return self.pick_tile(
            reaper.position,
            radius=RANGE,
            score_fn=lambda value, towards, extend: value,
            air=False,
            danger=True,
            terrain=False,
            effects=False
        )
        
    def average_danger_around(self, pos: Point2 | Unit, radius: int = 5, air: bool = False):
        _, _, masked_values = self.read(pos, radius, air, include_danger=True, include_effects=True)

        return masked_values.mean()

    def max_danger_around(self, pos: Point2 | Unit, radius: float = 5, air: bool = False) -> float:
        """Highest raw enemy danger (no terrain penalty, effects or creep) on the tiles around pos."""
        _, _, masked_values = self.read(
            pos, radius, air,
            include_danger=True,
            include_terrain_penalty=False,
            include_effects=False,
            include_creep=False,
        )
        if (masked_values.count() == 0):
            return 0
        return float(masked_values.max())

    def most_dangerous_point(self, pos: Point2 | Unit, radius: int = 5, air: bool = False):
        x1, y1, masked_values = self.read(pos, radius, air, include_danger=True, include_effects=True)
        
        # Find safest (minimum danger)
        iy, ix = np.unravel_index(masked_values.argmax(), masked_values.shape)

        # center of the tile, plain floats
        return Point2((int(x1 + ix) + 0.5, int(y1 + iy) + 0.5))
    
    
    def best_attacking_spot(
        self,
        unit: Unit,
        target: Unit,
        risk: float = 0.7,
        tile_filter: Optional[Callable[[Point2], bool]] = None,
        prefer_direction: Optional[Point2] = None,
    ) -> Optional[Point2]:
        """
        None only if tile_filter rejected every tile.
        prefer_direction: the side of the target to stand on (default: the unit's side)
        """
        MIN_DISTANCE: float = 1.5
        target_air: bool = target.is_flying
        distance: float = unit.radius + target.radius
        if (target_air):
            distance += unit.air_range
        else:
            distance += unit.ground_range
        
        target_range: float = unit.radius + target.radius
        if (unit.is_flying):
            target_range += target.air_range
        else:
            target_range += target.ground_range
        
        escape_range: float = target.real_speed * 1.4
        distance = max(MIN_DISTANCE, distance - escape_range * risk)

        # we want to be in range, but not too close from melee unit, but still out of range of ranged units
        ideal_range: float = min(target_range + 2, distance)
        range_bias: float = -(abs(distance - ideal_range))
        weight_t: float = 1.0
        weight_r: float = 0.8

        position, score = self.pick_tile(
            target.position,
            distance,
            target_air,
            score_fn=lambda value, towards, extend: (-value + extend / 2 + towards * weight_t + range_bias * weight_r),
            prefer_direction=prefer_direction if prefer_direction is not None else unit.position,
            tile_filter=tile_filter,
            seconds_per_tile=self.seconds_per_tile(unit),
            # tiles are searched around the target, but the unit walks from its own position
            path_start=unit.position,
        )
        if (tile_filter is not None and score == -np.inf):
            return None
        return position
    
    def safest_spot_around_point(self, spot: Point2, radius: float = 4, air: bool = False) -> Point2:
        position, score = self.pick_tile(
            spot,
            radius,
            air,
            score_fn=lambda value, towards, extend: (-value - extend),
            prefer_direction=None,
        )
        return position
    
    def safest_spot_around_unit(self, unit: Unit, radius: Optional[float] = None) -> Point2:
        radius: int = round(unit.real_speed * 1.4) if radius is None else round(radius)
        air: bool = unit.is_flying

        position, score = self.pick_tile(
            unit.position,
            radius,
            air,
            score_fn=lambda value, towards, extend: (-value - extend),
            prefer_direction=None,
            seconds_per_tile=self.seconds_per_tile(unit),
        )
        return position
    
    
    def safest_spot_towards(self, unit: Unit, direction: Point2 | Unit) -> Point2:
        radius: int = round(unit.real_speed * 1.4)
        air: bool = unit.is_flying

        position, score = self.pick_tile(
            unit.position,
            radius,
            air,
            score_fn=lambda value, towards, extend: (-value + towards),
            prefer_direction=direction.position,
            seconds_per_tile=self.seconds_per_tile(unit),
        )
        return position
    
    def safest_spot_away(
        self,
        unit: Unit,
        direction: Point2 | Unit,
        range_modifier: float = 1,
        tile_filter: Optional[Callable[[Point2], bool]] = None,
    ) -> Optional[Point2]:
        """None only if tile_filter rejected every tile"""
        radius: int = max(2, round(unit.real_speed * 1.4 * range_modifier))
        air: bool = unit.is_flying

        position, score = self.pick_tile(
            unit.position,
            radius,
            air,
            score_fn=lambda value, towards, extend: (-value - 2 * towards + extend),
            prefer_direction=direction.position,
            tile_filter=tile_filter,
            seconds_per_tile=self.seconds_per_tile(unit),
        )
        if (tile_filter is not None and score == -np.inf):
            return None
        return position
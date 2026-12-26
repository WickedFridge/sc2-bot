import math
from typing import Dict, List, Optional, Set, TYPE_CHECKING

import numpy as np
from bot.analytics.match_record import TRIGGER_DEBUG
from bot.army_composition.composition import Composition
from bot.combat.engagement import EngagementDecision
from bot.combat.target_scoring import compute_shot
from bot.macro.bunker_mining import BunkerLock, BunkerMining, MiningStatus
from bot.macro.expansion_manager import Expansions
from bot.scouting.ghost_units.ghost_units import GhostUnits
from bot.strategy.build_order.addon_swap import SwapState
from bot.macro.map.influence_maps.danger.danger_evaluator import DangerEvaluator
from bot.macro.expansion import Expansion
from bot.macro.map.influence_maps.influence_map import InfluenceMap
from bot.macro.map.influence_maps.layers.buildings_layer import BuildingTile
from bot.strategy.build_order.bo_names import BuildOrderName
from bot.strategy.build_order.build_order import BuildOrder
from bot.strategy.build_order.builds.defensive_reaction_builds.conservative_rax_expand import ConservativeRaxExpand
from bot.strategy.build_order.builds.defensive_reaction_builds.cyclone_tank_3_rax import CycloneTank3Rax
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_cyclone_tank import DefensiveCycloneTank
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_mistral_211 import DefensiveMistral211
from bot.strategy.build_order.builds.unused.defensive_cyclone import DefensiveCyclone
from bot.strategy.build_order.builds.macro_builds.koka_build import KokaBuild
from bot.strategy.build_order.builds.test_builds.cyclone_tank_test import CycloneTankTest
from bot.superbot import Superbot
from bot.technology.upgrades.mech_upgrades import MechUpgrade
from bot.utils.army import Army
from bot.utils.colors import BLACK, BLUE, GREEN, LIGHTBLUE, ORANGE, PURPLE, RED, WHITE, YELLOW
from bot.utils.defend_worker_rush import wall_is_up
from bot.utils.point2_functions.utils import center, evaluate_path_debug, grid_offsets, sample_tile_path
from bot.utils.unit_functions import calculate_bunker_range, find_by_tag, is_being_constructed, scv_build_progress
from sc2.game_state import EffectData
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2, Point3
from sc2.unit import Unit, UnitOrder
from sc2.units import Units

if TYPE_CHECKING:
    from bot.combat.micro import Micro
    from bot.combat.micro_units.micro_unit import MicroUnit


class Debug:
    bot: Superbot
    rush_started: bool = False
    
    def __init__(self, bot: Superbot) -> None:
        self.bot = bot

    def draw_sphere_on_world(self, pos: Point2, radius: float = 2, draw_color: tuple = (255, 0, 0)):
        z_height: float = self.bot.get_terrain_z_height(pos)
        self.bot.client.debug_sphere_out(
            Point3((pos.x, pos.y, z_height)), 
            radius, color=draw_color
        )

    def draw_flying_box(self, pos: Point2, size: float = 0.25, draw_color: tuple = (255, 0, 0)):
        self.bot.client.debug_box2_out(
            Point3((pos.x, pos.y, 5)),
            size,
            draw_color,
        )
    
    def draw_box_on_world(self, pos: Point2, size: float = 0.25, draw_color: tuple = (255, 0, 0)):
        z_height: float = self.bot.get_terrain_z_height(pos)
        self.bot.client.debug_box2_out(
            Point3((pos.x, pos.y, z_height-0.4)),
            size,
            draw_color,
        )

    def draw_grid_on_world(self, pos: Point2, size: int = 3, text: str = ""):
        # if the grid is even, a 2x2 should be rounded first
        point_positions: List[Point2] = []
        self.draw_text_on_world(pos.rounded_half, text, font_size=10)
        match(size):
            case 2:
                point_positions = grid_offsets(0.5, initial_position = pos.rounded)
            case 3:
                point_positions = grid_offsets(1, initial_position = pos.rounded_half)
            case 5:
                point_positions = grid_offsets(2, initial_position = pos.rounded_half)
            case 7:
                point_positions = grid_offsets(3, initial_position = pos.rounded_half)
        for i, point_position in enumerate(point_positions):
            tile: BuildingTile = self.bot.map.influence_maps.buildings.get_tile(point_position)
            draw_color: tuple = RED if tile.blocked else GREEN
            if (not tile.blocked and tile.reserved_for is not None):
                text: str = ''
                draw_color = YELLOW
                if (tile.reserved_for == set()):
                    draw_color = BLACK
                    text = 'XX'
                elif (UnitTypeId.COMMANDCENTER in tile.reserved_for):
                    draw_color = BLUE
                    text = 'CC'
                elif (UnitTypeId.SUPPLYDEPOT in tile.reserved_for):
                    draw_color = PURPLE
                    text = 'Dpt'
                elif (UnitTypeId.MISSILETURRET in tile.reserved_for):
                    draw_color = ORANGE
                    text = 'MT'
                elif (UnitTypeId.BARRACKSREACTOR in tile.reserved_for):
                    draw_color = YELLOW
                    text = 'Ad'
                elif (UnitTypeId.BARRACKS in tile.reserved_for):
                    draw_color = YELLOW
                    text = 'Prd'
                elif (UnitTypeId.BUNKER in tile.reserved_for):
                    draw_color = ORANGE
                    text = 'Bkr'
                self.draw_text_on_world(point_position, text, draw_color, 10)
            self.draw_box_on_world(point_position, 0.45, draw_color)


    def draw_text_on_world(self, pos: Point2, text: str, draw_color: tuple = (255, 102, 255), font_size: int = 14) -> None:
        z_height: float = self.bot.get_terrain_z_height(pos)
        self.bot.client.debug_text_world(
            text,
            Point3((pos.x, pos.y, z_height)),
            color=draw_color,
            size=font_size,
        )

    def draw_line_world(self, p0: Point2, p1: Point2, draw_color: tuple = (255, 102, 255)) -> None:
        z_height: float = self.bot.get_terrain_z_height(p0)
        self.bot.client.debug_line_out(
            Point3((p0.x, p0.y, z_height)),
            Point3((p1.x, p1.y, z_height)),
            color=draw_color,
        )

    def draw_text_on_screen(self, text: str, pos: Point2 = Point2((0.01, 0.01)), draw_color: tuple = WHITE, font_size: int = 12) -> None:
        self.bot.client.debug_text_screen(
            text,
            pos,
            color=draw_color,
            size=font_size,
        )


    async def colorize_bunkers(self):
        for bunker in self.bot.structures(UnitTypeId.BUNKER).ready:
            enemy_units_in_sight: Units = self.bot.enemy_units.filter(
                lambda unit: unit.distance_to(bunker) <= 11
            )
            if (enemy_units_in_sight.amount == 0):
                self.draw_sphere_on_world(bunker.position, radius=7, draw_color=GREEN)
                self.draw_text_on_world(bunker.position, "No unit detected", GREEN)
                return
            if (bunker.cargo_left == 0):
                self.draw_sphere_on_world(bunker.position, radius=7, draw_color=WHITE)
                self.draw_text_on_world(bunker.position, "Bunker Full", WHITE)
                return
            bio_close_by: Units = self.bot.units.filter(
                lambda unit: unit.type_id in bin and unit.distance_to(bunker) <= 10
            )
            if (bio_close_by.amount == 0):
                self.draw_sphere_on_world(bunker.position, radius=7, draw_color=RED)
                self.draw_text_on_world(bunker.position, "No ally unit closeby", RED)
                return
            bio_in_range: List[Unit] = bio_close_by.filter(lambda unit: unit.distance_to(bunker) <= 3)[:4]
            if (bio_in_range.__len__() == 0):
                bio_close_by.sort(key = lambda unit: unit.distance_to(bunker))
                bio_moving_towards_bunker: List[Unit] = bio_close_by.copy()[:4]
                for bio_unit in bio_moving_towards_bunker:
                    self.draw_sphere_on_world(bio_unit.position, draw_color=BLUE)
                    self.draw_text_on_world(bio_unit.position, "moving towards bunker", draw_color=BLUE)
                    self.draw_sphere_on_world(bunker.position, radius=7, draw_color=BLUE)
                    self.draw_text_on_world(bunker.position, "Units closeby", BLUE)
                    return
                
    async def drop_path(self):
        for center in self.bot.map.centers:
            self.draw_flying_box(center, 5)

    async def unscouted_b2(self):
        for point in self.bot.expansions.b2.unscouted_points:
            center: Point2 = Point2((point.x + 0.5, point.y + 0.5))
            self.draw_box_on_world(center, 0.5)

    async def bases_content(self):
        for expansion in self.bot.expansions.taken:
            below_expansion_point: Point2 = Point2((expansion.position.x, expansion.position.y - 0.5))
            self.draw_text_on_world(expansion.position, f'[{expansion.mineral_worker_count}/{expansion.optimal_mineral_workers.__round__(1)}] Minerals', LIGHTBLUE)
            self.draw_text_on_world(below_expansion_point, f'[{expansion.vespene_worker_count}/{expansion.optimal_vespene_workers.__round__(1)}] Gas[{expansion.vespene_geysers_refinery.amount}]', GREEN)

    async def bases_bunkers(self):
        for expansion in self.bot.expansions.taken:
            below_expansion_point: Point2 = Point2((expansion.position.x, expansion.position.y - 0.5))
            self.draw_text_on_world(expansion.position, f'defensive structure [{expansion.has_defensive_structure}] defended [{expansion.is_defended}]', LIGHTBLUE)
            defending_bunker: Unit = expansion.defending_structure
            if (defending_bunker):
                self.draw_text_on_world(below_expansion_point, f'[{defending_bunker.position}]', GREEN)
                self.draw_grid_on_world(defending_bunker.position, 3, "Bunker")

    async def bases_distance(self):
        last_expansion: Expansion = self.bot.expansions.last_taken
        for expansion in self.bot.expansions.taken:
            is_last: bool = last_expansion and expansion.position == last_expansion.position
            text: str = f'[LAST : {is_last}] : {expansion.distance_from_main}'
            self.draw_text_on_world(expansion.position, text)

    def unit_type(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            self.draw_text_on_world(unit.position, f'{unit.name} [{unit.type_id}]')
    
    def building(self):
        selected_structures: Units = self.bot.structures.selected
        for structure in selected_structures:
            constructing: bool = is_being_constructed(self.bot, structure)
            progress: float = scv_build_progress(self.bot, self.bot.workers.closest_to(structure))
            self.draw_text_on_world(structure.position, f'Constructing: {constructing}, Progress: {progress:.2f}')

    def wall(self):
        main_base_wall_positions: List[Point2] = list(self.bot.main_base_ramp.corner_depots)
        main_base_wall_positions.append(self.bot.main_base_ramp.barracks_correct_placement)
        for position in main_base_wall_positions:
            self.draw_text_on_world(position, 'wall', font_size=10)
        wall_status: str = "up" if wall_is_up(self.bot) else "down"
        self.draw_text_on_screen(f"Wall : {wall_status}", Point2((0.5, 0.01)))
    
    def buffs(self):
        """Buffs and buff timer (remaining / max frames) of the selected units and of every enemy unit with a buff"""
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected + self.bot.enemy_units.selected
        buffed_enemies: Units = self.bot.enemy_units.filter(lambda enemy: len(enemy.buffs) >= 1)
        for unit in selected_units + buffed_enemies.tags_not_in(selected_units.tags):
            buffs: List[str] = [str(buff) for buff in unit.buffs]
            self.draw_text_on_world(
                unit.position.offset(Point2((0, -0.8))),
                f'{unit.name} {buffs} timer {unit.buff_duration_remain}/{unit.buff_duration_max}',
                YELLOW,
                font_size=12,
            )

    def upgrades(self):
        """Attack / armor / shield upgrade levels of the selected units (ours and the enemy's)"""
        selected_units: Units = (
            self.bot.units.selected
            + self.bot.structures.selected
            + self.bot.enemy_units.selected
            + self.bot.enemy_structures.selected
        )
        for unit in selected_units:
            self.draw_text_on_world(
                unit.position,
                f'{unit.name} attack: {unit.attack_upgrade_level}, armor: {unit.armor_upgrade_level}, shield: {unit.shield_upgrade_level}',
            )

    def target_scores(self, micro: 'Micro'):
        """
        For each selected unit: how it scores every enemy in range (see bot/combat/target_scoring.py),
        and a red line towards the target pick_best_target chooses
        """
        for unit in self.bot.units.selected:
            handler: Optional['MicroUnit'] = micro.handlers.get(unit.type_id)
            if (handler is None):
                continue
            enemies: Units = handler.get_enemy_units_in_range(unit)
            if (enemies.amount == 0):
                continue
            for enemy in enemies:
                effective_damage, killed = compute_shot(
                    handler.damage_vs_target(unit, enemy),
                    enemy.health + enemy.shield,
                    enemy.has_buff(BuffId.PROTECTIVEBARRIER),
                )
                tier, is_sniped, negative_value, *_ = handler.target_score(enemy, unit, handler.filter_bonus_damage)
                text: str = f'{effective_damage:.0f} dmg{" KILL" if killed else ""} | value {-negative_value:.2f} | {tier.name}'
                if (is_sniped):
                    text += ' | SNIPED'
                self.draw_text_on_world(enemy.position, text, font_size=12)
            best_target: Unit = handler.pick_best_target(enemies, unit)
            self.draw_line_world(unit.position, best_target.position, RED)
            self.draw_box_on_world(best_target.position, 0.5, RED)

    def engagement_modes(self, micro: 'Micro'):
        """
        On every bio unit, a letter for its engagement mode (see bot/combat/engagement.py):
        K kite back, E even, P pickup, H hopeless, C chase, - no enemy to trade with, . not fighting.
        Selected units also get a red line towards what they shoot, a yellow one towards the enemy they position around.
        """
        # decisions older than this aren't from the current fight
        MAX_AGE: int = 8
        letters: dict = {
            'OUTRANGE': ('K', GREEN),
            'EVEN': ('E', YELLOW),
            'PICKUP': ('P', ORANGE),
            'HOPELESS': ('H', RED),
            'CHASE': ('C', PURPLE),
            'NO_TRADE': ('-', WHITE),
        }
        selected_tags: Set[int] = self.bot.units.selected.tags
        for unit in self.bot.units:
            handler: Optional['MicroUnit'] = micro.handlers.get(unit.type_id)
            decisions: Optional[Dict[int, EngagementDecision]] = getattr(handler, 'engagement_decisions', None)
            if (decisions is None):
                continue
            decision: Optional[EngagementDecision] = decisions.get(unit.tag)
            if (decision is None or self.bot.state.game_loop - decision.game_loop > MAX_AGE):
                self.draw_text_on_world(unit.position, '.', WHITE, font_size=12)
                continue
            letter, color = letters.get(decision.label, ('?', WHITE))
            self.draw_text_on_world(unit.position, letter, color, font_size=14)
            if (unit.tag in selected_tags and decision.reference is not None):
                self.draw_line_world(unit.position, decision.reference, RED if decision.attacking else YELLOW)

    def height(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected + self.bot.enemy_units.selected
        for unit in selected_units:
            height: int = self.bot.get_terrain_height(unit.position)
            self.draw_text_on_world(unit.position, f'{unit.name} height: {height}')

        points: List[Point2] = [
            self.bot.main_base_ramp.top_center,
            self.bot.main_base_ramp.bottom_center,
        ]
        for point in points:
            height: int = self.bot.get_terrain_height(point)
            self.draw_text_on_world(point, f'height: {height}')
        
        choke_center: Point2 = (self.bot.main_base_ramp.top_center + self.bot.main_base_ramp.bottom_center) / 2
        choke_height: float = (
            self.bot.get_terrain_height(self.bot.main_base_ramp.top_center)
            + self.bot.get_terrain_height(self.bot.main_base_ramp.bottom_center)
        ) / 2
        self.draw_text_on_world(choke_center, f'height: {choke_height}', WHITE)

    def orders(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            order: str = "idle" if unit.is_idle else ""
            for unit_order in unit.orders:
                order += str(unit_order.ability.exact_id) + " "
            target: str = "none" if unit.is_idle or unit.orders[0].target is None else str(unit.orders[0].target)
            
            self.draw_text_on_world(unit.position, f'{unit.name} [{order}] target: {target} (cooldown : {unit.weapon_cooldown:.2f})')

            # draw target
            if (unit.is_idle):
                break
            target: int|Point2 = unit.orders[0].target
            if (isinstance(target, Point2)):
                self.draw_box_on_world(target)
            else:
                # find target unit
                target_unit: Unit = find_by_tag(self.bot, target)
                if (target_unit):
                    self.draw_box_on_world(target_unit.position)
    
    async def selection(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        selected_positions: List[Point2] = []
        for unit in selected_units:
            self.draw_text_on_world(unit.position, f'id: {unit.tag}, type: {unit.type_id}')
            tile: BuildingTile = self.bot.map.influence_maps.buildings.get_tile(unit.position)
            color: tuple = RED if tile.blocked else GREEN
            if (tile.reserved_for is not None):
                color = ORANGE if tile.reserved_for is not None else color
                self.draw_text_on_world(unit.position, tile.reserved_for, 0.5, color)
            self.draw_box_on_world(unit.position, 0.5, color)
            selected_positions.append(unit.position)

    def type_id(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            self.draw_text_on_world(unit.position, f'type_id: {unit.type_id}')
    
    def weapon_cooldown(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            self.draw_text_on_world(unit.position, f'cooldown: {unit.weapon_cooldown}')

    def range(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        if (selected_units.amount == 0):
            selected_units = self.bot.enemy_units
        for unit in selected_units:
            ground_range: float = unit.ground_range
            radius: float = unit.radius
            footprint: float = unit.footprint_radius
            if (unit.type_id == UnitTypeId.BUNKER):
                ground_range, air_range = calculate_bunker_range(self.bot, unit)
            self.draw_sphere_on_world(unit.position, radius=ground_range, draw_color=YELLOW)
            self.draw_text_on_world(unit.position, f'range: {ground_range}, radius: {radius}, footprint: {footprint}')
    
    def danger_map(self):
        selected_units: Units = self.bot.units.selected
        if (selected_units.amount == 0):
            return
        
        center: Point2 = selected_units.center
        flying_only: bool = all(u.is_flying for u in selected_units)
        # Read a region of size radius=8 around the center
        x1, y1, masked = self.bot.map.influence_maps.read(
            center,
            radius=8,
            air=flying_only,
            include_terrain_penalty=False,
        )
        
        # Iterate only over valid unmasked cells
        ys, xs = np.where(~masked.mask)

        for iy, ix in zip(ys, xs):
            danger = float(masked[iy, ix])
            # if (danger <= 0 or danger >= 999):
            #     continue

            # Convert tile coords back to world coords
            world_x = x1 + ix
            world_y = y1 + iy
            world_pos = Point2((world_x, world_y))

            # Build a readable color scale
            red = min(255, int(danger * 255 / 40))
            color = (red, 255 - red, 128)

            # Draw on SC2 world
            self.draw_text_on_world(world_pos, f"{danger:.1f}", color)

    def danger_trajectories(self):
        selected_units: Units = self.bot.units.selected
        if (selected_units.amount == 0):
            return

        start: Point2 = selected_units.center
        flying_only: bool = all(u.is_flying for u in selected_units)

        x1, y1, masked = self.bot.map.influence_maps.read(
            start,
            radius=8,
            air=flying_only,
            include_terrain_penalty=False,
        )

        evaluator = DangerEvaluator(self.bot, masked, x1, y1)
        # the slowest selected unit sets the pace
        speed: float = min(unit.real_speed for unit in selected_units)
        if (speed <= 0):
            return
        seconds_per_tile: float = 1 / speed
        horizon: float = DangerEvaluator.horizon(8, seconds_per_tile)

        ys, xs = np.where(~masked.mask)

        for iy, ix in zip(ys, xs):
            end = Point2((x1 + ix, y1 + iy))

            path = sample_tile_path(start, end)
            danger: float = evaluator.evaluate_path(path, seconds_per_tile, horizon)

            # Build a readable color scale
            red = min(255, int(danger * 255 / 40))
            color = (red, 255 - red, 128)

            self.draw_text_on_world(
                end,
                f"{danger:.1f}",
                color,
            )
    
    def creep_map(self):
        selected_units: Units = self.bot.units.selected
        if (selected_units.amount == 0):
            return
        center: Point2 = selected_units.center
        # Read a region of size radius=8 around the center
        x1, y1, masked = self.bot.map.influence_maps.creep.density.read_values(center, radius=10)
        
        # Iterate only over valid unmasked cells
        ys, xs = np.where(~masked.mask)

        for iy, ix in zip(ys, xs):
            creep = float(masked[iy, ix])
            if (creep <= 0):
                continue

            # Convert tile coords back to world coords
            world_x = x1 + ix
            world_y = y1 + iy
            world_pos = Point2((world_x, world_y))

            # Build a readable color scale
            red = min(255, int(creep * 255))
            color = (red, 255 - red, 128)

            # Draw on SC2 world
            self.draw_text_on_world(world_pos, f"{creep:.1f}", color)

    def detection_map(self):
        selected_units: Units = self.bot.units.selected
        if (selected_units.amount == 0):
            return
        center: Point2 = selected_units.center
        # Read a region of size radius=8 around the center
        x1, y1, masked = self.bot.map.influence_maps.detection.detected.read_values(center, radius=15)
        
        # Iterate only over valid unmasked cells
        ys, xs = np.where(~masked.mask)

        for iy, ix in zip(ys, xs):
            detected = masked[iy, ix]
            if (detected == 0):
                continue

            # Convert tile coords back to world coords
            world_x = x1 + ix
            world_y = y1 + iy
            world_pos = Point2((world_x, world_y))

            # Draw on SC2 world
            self.draw_text_on_world(world_pos, 'X', GREEN)

        if (self.bot.map.influence_maps.detection.detected[center] == 1):
            self.draw_text_on_world(center, 'X', GREEN)
        else:
            self.draw_text_on_world(center, 'O', RED)

    
    def free_bases(self):
        for expansion in self.bot.expansions:
            label: str = (
                "Free" if expansion.is_free
                else "Probably Free" if expansion.is_probably_free
                else "Taken"
            )
            color: tuple = (
                GREEN if expansion.is_free
                else YELLOW if expansion.is_probably_free
                else RED
            )
            self.draw_text_on_world(expansion.position, label, color)
    
    def effects(self):
        for effect in self.bot.state.effects:
            for position in effect.positions:
                effect_label: str = f'{effect.id if isinstance(effect.id, str) else effect.id.name}'
                self.draw_box_on_world(position, size=effect.radius, draw_color=RED)
                self.draw_text_on_world(position, effect_label, RED)
    
    def full_composition(self, iteration: int):
        if (iteration % 10 != 0):
            return
        units: Units = self.bot.units + self.bot.structures
        army: Army = Army(units, self.bot)
        print("full units")
        print(army.recap)
    
    async def loaded_stuff(self, iteration: int):
        if (iteration % 10 != 0):
            return
        print("units amount: ", self.bot.units.amount)
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            if (unit.has_cargo):
                passengers: Units = Units(unit.passengers, self.bot)
                print("loaded units: ", passengers)

    def tag(self):
            selected_units: Units = self.bot.units.selected + self.bot.structures.selected
            for unit in selected_units:
                self.draw_text_on_world(unit.position, f'Tag: {unit.tag}', ORANGE)
    
    def build_progress(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            self.draw_text_on_world(unit.position, f'Build Progress: {unit.build_progress}', ORANGE)
    
    def order_progress(self):
            selected_units: Units = self.bot.units.selected + self.bot.structures.selected
            for unit in selected_units:
                if (unit.orders):
                    self.draw_text_on_world(unit.position, f'Order Progress: {unit.orders[0].progress}', ORANGE)


    def radius(self):
        selected_units: Units = self.bot.units.selected + self.bot.structures.selected
        for unit in selected_units:
            self.draw_text_on_world(unit.position, f'radius: {unit.radius}', ORANGE)
            self.draw_text_on_world(Point2((unit.position.x, unit.position.y - 1)), f'footprint: {unit.footprint_radius}', ORANGE)

    def addon_position(self):
        selected_units: Units = self.bot.structures.selected
        for unit in selected_units:
            position: Point2 = unit.add_on_position
            self.draw_text_on_world(unit.position, f'Addon Pos: {position}', ORANGE)

    async def bunker_positions(self):
        for expansion in self.bot.expansions.without_defensive_structure:
            bunker_position: Point2 = expansion.bunker_position
            self.draw_grid_on_world(bunker_position, 3, "Bunker")
            
            bunker_position: Point2 = expansion.bunker_forward_in_pathing
            self.draw_grid_on_world(bunker_position, 3, "Bunker forward")
            
    async def wall_placement(self):
        self.draw_grid_on_world(self.bot.map.wall_placement[0], 2, "Depot")
        self.draw_grid_on_world(self.bot.map.wall_placement[1], 3, "Barracks")
        self.draw_grid_on_world(self.bot.map.wall_placement[2], 2, "Depot")
        # self.draw_grid_on_world(self.bot.main_base_ramp.barracks_correct_placement, 3, "Barracks")

    async def pathing_grid(self):
        radius: float = 12
        position: Point2 = self.bot.expansions.main.position
        # Iterate over the bounding square of the circle
        for x in range(int(position.x) - radius, int(position.x) + radius + 1):
            for y in range(int(position.y) - radius, int(position.y) + radius + 1):
                # Check if the point lies within the circle
                if math.sqrt((x - position.x)**2 + (y - position.y)**2) <= radius:
                    point = Point2((x, y))
                    if (not self.bot.in_pathing_grid(point)):
                        center: Point2 = Point2((point.x + 0.5, point.y + 0.5))
                        self.draw_box_on_world(center, 0.5, RED)                    

    async def placement_grid(self):
        radius: float = 12
        position: Point2 = self.bot.expansions.main.position
        # Iterate over the bounding square of the circle
        for x in range(int(position.x) - radius, int(position.x) + radius + 1):
            for y in range(int(position.y) - radius, int(position.y) + radius + 1):
                # Check if the point lies within the circle
                if math.sqrt((x - position.x)**2 + (y - position.y)**2) <= radius:
                    point = Point2((x, y))
                    if (not self.bot.in_placement_grid(point)):
                        center: Point2 = Point2((point.x + 0.5, point.y + 0.5))
                        self.draw_box_on_world(center, 0.5, PURPLE)

    async def building_grid(self):
        selected_units: Units = self.bot.units.selected
        if (selected_units.amount == 0):
            return
        position: Point2 = selected_units.center.rounded_half
        radius: float = 7
        # Read a region of size radius=8 around the center
        self.draw_grid_on_world(position, radius)
        
    def parse_build_order(self, name:str) -> BuildOrderName | None:
        try:
            # normalize to uppercase, remove spaces if needed
            return BuildOrderName[name.upper()]
        except KeyError:
            return None

    def parse_unit_type(self, name: str) -> UnitTypeId | None:
        try:
            # normalize to uppercase, remove spaces if needed
            return UnitTypeId[name.upper()]
        except KeyError:
            return None

    async def _create_units(
        self,
        amount: int,
        unit_id: UnitTypeId,
        player_id: int = 1,
        pos: Optional[Point2] = None
    ) -> None:  # pragma: no cover
        """Create units at player camera location.

        Parameters
        ----------
        amount :
            Number of units to create
        unit_id :
            What type of unit to create
        player_id :
            Which player should be controlling the unit

        Returns
        -------

        """

        if (pos is None):
            player_camera = self.bot.state.observation_raw.player.camera
            pos = Point2((player_camera.x, player_camera.y))
        await self.bot.client.debug_create_unit([[unit_id, amount, pos, player_id]])
    
    async def spawn_creep(self):
        tumor_count: int = 100
        pathing: np.ndarray = self.bot.game_info.pathing_grid.data_numpy
        # Step 1: find all coordinates where pathing is True
        ys, xs = np.where(pathing == True)
        
        for i in range(tumor_count):
            # Step 2: pick a random index
            idx: int = np.random.randint(0, len(xs))

            # Step 3: construct a Point2
            pos: Point2 = Point2((xs[idx], ys[idx]))
            tumor_type: UnitTypeId = UnitTypeId.CREEPTUMORBURROWED
            await self._create_units(1, tumor_type, 2, pos)

    async def spawn_test_units(self, message: str):
        parts = message.split(" ", 2)  # split into at most 3 parts
        amount_str: str = parts[0]
        unit_str: str = parts[1] if len(parts) > 1 else ""
        player_str: str = parts[2] if len(parts) > 2 else ""
        
        amount: int = int(amount_str)
        unit: str = unit_str
        player: int = 1 if player_str else 2
        
        print(f'Spawning {amount} {unit}')
        unit_type: UnitTypeId | None = self.parse_unit_type(unit)
        if (unit_type is None):
            print(f'Unknown unit type: {unit} !')
            return
        await self._create_units(amount, unit_type, player)

    async def set_enemy_life(self, message: str):
        """'hp <value>': sets the life of the enemy units around the camera (capped to their max life)"""
        RADIUS: float = 10
        parts: List[str] = message.split(" ")
        try:
            value: float = float(parts[1])
        except (IndexError, ValueError):
            print('Usage: hp <value>')
            return
        camera = self.bot.state.observation_raw.player.camera
        enemies: Units = self.bot.enemy_units.closer_than(RADIUS, Point2((camera.x, camera.y)))
        for enemy in enemies:
            # life can't be set to 0 (use debug_kill_unit) nor above the max
            await self.bot.client.debug_set_unit_value(enemy, 2, max(1, min(value, enemy.health_max)))

    async def switch_build_order(self, message: str):
        parts = message.split(" ", 1)  # split into at most 2 parts
        build: str = parts[1]
        build_order_name: BuildOrderName | None = self.parse_build_order(build)
        if (build_order_name is None):
            print(f'Unknown build order: {build} !')
            return
        print(f'Switching to {build_order_name} !')
        new_build: BuildOrder | None = None
        match (build_order_name):
            case BuildOrderName.TEST:
                new_build = CycloneTankTest(self.bot)
            case BuildOrderName.KOKA_BUILD:
                new_build = KokaBuild(self.bot)
            case BuildOrderName.DEFENSIVE_CYCLONE:
                new_build = DefensiveCyclone(self.bot)
            case BuildOrderName.DEFENSIVE_CYCLONE_TANK:
                new_build = DefensiveCycloneTank(self.bot)
            case BuildOrderName.CYCLONE_TANK_3RAX:
                new_build = CycloneTank3Rax(self.bot)
            case BuildOrderName.CONSERVATIVE_RAX_EXPAND:
                new_build = ConservativeRaxExpand(self.bot)
            case BuildOrderName.DEFENSIVE_MISTRAL_211:
                new_build = DefensiveMistral211(self.bot)
            case _:
                print(f'switch to {build_order_name} not implemented')
        if (new_build is not None):
            await self.bot.build_order.switch_build(new_build, TRIGGER_DEBUG)
    
    async def spawn_orbitals(self):
        expansions_amount: int = self.bot.expansions.amount
        for i in range(round(expansions_amount / 2)):
            position: Point2 = self.bot.expansions[i].position
            await self._create_units(1, UnitTypeId.ORBITALCOMMAND, pos=position)

    async def spawn_defenses(self):
        expansions_amount: int = self.bot.expansions.amount
        for i in range(round(expansions_amount / 2)):
            bunker_position: Point2 = self.bot.expansions[i].bunker_position
            turret_wall_position: Point2 = self.bot.expansions[i].turret_wall_position
            turret_position: Point2 = self.bot.expansions[i].turret_mineral_line
            await self._create_units(1, UnitTypeId.BUNKER, pos=bunker_position)
            await self._create_units(1, UnitTypeId.MISSILETURRET, pos=turret_wall_position)
            await self._create_units(1, UnitTypeId.MISSILETURRET, pos=turret_position)
    
    async def chat_commands(self):
        if (len(self.bot.state.chat) == 0 or self.bot.state.chat[0].player_id != self.bot.player_id):
            return
        message: str = self.bot.state.chat[0].message
        print(f'message: {message}')

        if (message.startswith("BO")):
            print(f'Build Order Switch')
            await self.switch_build_order(message)
            return
        
        if (message.startswith("hp")):
            print(f'Setting enemy life')
            await self.set_enemy_life(message)
            return

        if (message[0].isdigit()):
            print(f'Spawning test units')
            await self.spawn_test_units(message)
            return
        
        if (message.startswith("tumors")):
            print(f'Spawning creep')
            await self.spawn_creep()
            return

        if (message.startswith("orbitals")):
            print(f'Spawning orbitals')
            await self.spawn_orbitals()

        if (message.startswith("defenses")):
            print(f'Spawning defenses')
            await self.spawn_defenses()
            return
        print(f'No command recognized')


    def bunker_data(self):
        if (self.bot.time % 10 != 0):
            return
        bunker_tech_requirements: float = self.bot.tech_requirement_progress(UnitTypeId.BUNKER)
        reaper_amount: int = self.bot.units(UnitTypeId.REAPER).amount + self.bot.already_pending(UnitTypeId.REAPER)
        marine_amount: int = self.bot.units(UnitTypeId.MARINE).amount + self.bot.already_pending(UnitTypeId.MARINE)
        defense_count: float = self.bot.structures([UnitTypeId.BUNKER, UnitTypeId.PLANETARYFORTRESS]).ready.amount + max(
            self.bot.already_pending(UnitTypeId.BUNKER),
            self.bot.structures(UnitTypeId.BUNKER).not_ready.amount
        )
        bunker_to_construct_amount: int = self.bot.already_pending(UnitTypeId.BUNKER) - self.bot.structures(UnitTypeId.BUNKER).not_ready.amount
        expansions_count: int = self.bot.expansions.amount_taken
        bunker_amount_target: int = expansions_count - 1
        useless_bunker_count: int = (
            0 if expansions_count == 0
            else self.bot.structures(UnitTypeId.BUNKER).filter(
                lambda bunker: not self.bot.expansions.closest_to(bunker).is_taken
            ).amount
        )
        precarious: bool = self.bot.scouting.situation.is_precarious
        
        # place a bunker in the main if we're under attack on b2
        ramp_bunkers: Units = self.bot.structures(UnitTypeId.BUNKER).filter(lambda bunker: bunker.distance_to(self.bot.main_base_ramp.top_center) < 8)
        if (
            ramp_bunkers.amount >= 1 or (
                precarious and self.bot.expansions.taken.amount < 3
            )
        ):
            bunker_amount_target += 1

        expansions: Expansions = self.bot.expansions.taken.without_main
        
        # build a bunker in the main if we're getting proxy'd
        if (
            precarious
            and self.bot.expansions.taken.amount < 3
        ):
            expansions.add(self.bot.expansions.main)

        expansions_without_defense: Expansions = expansions.filter(
            lambda expansion: (
                self.bot.structures([UnitTypeId.BUNKER, UnitTypeId.PLANETARYFORTRESS]).amount == 0
                or self.bot.structures([UnitTypeId.BUNKER, UnitTypeId.PLANETARYFORTRESS]).closest_distance_to(expansion.position) > 12
            )
        )

        print(f'### Bunker data ###')
        print(f'bunker_tech_requirements: {bunker_tech_requirements}')
        print(f'reaper_amount >= 1 ({reaper_amount}) or marine_amount >= 2 ({marine_amount})')
        print(f'self.expansions_without_defense.amount >= 1 ({expansions_without_defense.amount}) or self.precarious ({precarious})')
        print(f'defense_count ({defense_count}) - useless_bunker_count ({useless_bunker_count}) < bunker_amount_target ({bunker_amount_target})')
        print(f'bunker_to_construct_amount == 0 ({bunker_to_construct_amount})')
        print(f'### Bunker data ###')
    
    async def zerg_rush(self):
        time: int = 4*60 + 20  # 4:20
        zerglings_count: int = 58
        if (self.bot.time != time):
            return
        if (self.rush_started):
            return
        await self.bot.chat_send(f'Zerg Rush [{zerglings_count}] started at {time}!')
        self.rush_started = True
        spawn_position: Point2 = self.bot.expansions.b2.position.towards(self.bot.expansions.enemy_main.position, 10)
        await self.bot.client.debug_create_unit([[UnitTypeId.ZERGLING, zerglings_count, spawn_position, 2]])
        await self.bot.client.debug_control_enemy()
        await self.bot.client.debug_show_map()
            

    TRACE_LOG_PATH: str = 'bo_trace.log'
    _trace_build_id: Optional[int] = None
    _trace_steps: dict[int, tuple[bool, bool]] = {}

    def trace(self, tag: str, message: str) -> None:
        """TEMP: one-line event, printed and appended to TRACE_LOG_PATH."""
        line: str = f"[{tag}] {self.bot.time_formatted} (loop {self.bot.state.game_loop}) {message}"
        print(line)
        try:
            with open(self.TRACE_LOG_PATH, 'a', encoding='utf-8') as log_file:
                log_file.write(line + '\n')
        except OSError:
            pass

    def build_order_trace(self) -> None:
        """
        TEMP: logs build order events only:
        - build switches
        - each step going pending / blocked (with the reason) / done
        """
        build_order: BuildOrder = self.bot.build_order.build
        if (id(build_order) != self._trace_build_id):
            self._trace_build_id = id(build_order)
            self._trace_steps = {}
            self.trace('bo', f"build: {build_order.name.name}")
        if (build_order.is_completed):
            return

        for step in build_order.steps:
            available, why = step.is_available_debug()
            state: tuple[bool, bool] = (step.is_satisfied, available)
            previous: Optional[tuple[bool, bool]] = self._trace_steps.get(id(step))
            self._trace_steps[id(step)] = state
            if (state == previous):
                continue
            if (step.is_satisfied):
                self.trace('bo', f"{step.name}: done")
            elif (available):
                self.trace('bo', f"{step.name}: pending")
            elif (previous is not None):
                # only report blocks that happen after the step was ready/done
                self.trace('bo', f"{step.name}: blocked {why}")

    async def build_order(self):
        build_order: BuildOrder = self.bot.build_order.build
        screen_y: float = 0.15
        position: Point2 = Point2((0, screen_y))
        build_color = GREEN if build_order.is_completed else ORANGE
        title: str = build_order.name.value.capitalize()
        for unit_id in self.bot.build_order.build.buildings_cut:
            title += f' (cut {unit_id.name})'
        self.draw_text_on_screen(title, position, build_color, font_size=16)
        if (build_order.is_completed):
            return
        
        # linebreak
        screen_y += 0.015
        for step in build_order.steps:
            screen_y += 0.015
            position: Point2 = Point2((0, screen_y))
            why: str = ''
            if (step.is_satisfied):
                color = GREEN
            else:
                can_check, why = step.is_available_debug()
                color = YELLOW if can_check else RED
            self.draw_text_on_screen(f'{step.name} {why}', position, color, font_size=14)
        # linebreak
        screen_y += 0.015
        for swap in build_order.swap_plans:
            screen_y += 0.015
            position: Point2 = Point2((0, screen_y))
            color: tuple = (
                GREEN if swap.state == SwapState.DONE else
                RED if swap.state in [SwapState.ABORTED, SwapState.CONDITION_NOT_MET] else
                YELLOW
            )
            self.draw_text_on_screen(f'{swap.name} : {swap.state}', position, color, font_size=14)
            screen_y += 0.015
            position = Point2((0, screen_y))
            color = GREEN if swap.donor_tag is not None else RED
            self.draw_text_on_screen(f'Donor : {swap.donor_type}', position, color, font_size=14)
            screen_y += 0.015
            position = Point2((0, screen_y))
            color = GREEN if swap.recipient_tag is not None else RED
            self.draw_text_on_screen(f'Recipient : {swap.recipient_type}', position, color, font_size=14)
            
    
    def composition_manager(self):
        composition: Composition = self.bot.composition_manager.composition
        for i, (string, color) in enumerate(composition.debug_info):
            position: Point2 = Point2((0.01, 0.01 + 0.015 * (i + 1)))
            self.draw_text_on_screen(string, position, color)

    def composition_priorities(self):
        for i, unit_type in enumerate(self.bot.trainer.ordered_unit_types):
            position: Point2 = Point2((0.92, 0.03 + 0.015 * (i + 1)))
            self.draw_text_on_screen(unit_type.name, position)

    def search_priorities(self):
        # displayed below the unit priorities
        start_position: float = 0.03 + 0.015 * (len(self.bot.trainer.army_trainers) + 1)
        i: int = 0
        for upgrade_id, score in self.bot.search.ordered_mech_upgrade_scores:
            upgrade: MechUpgrade = self.bot.search.mech_upgrades[upgrade_id]
            if (not upgrade._upgrade_requirements_met or self.bot.already_pending(upgrade_id) == 1):
                continue
            position: Point2 = Point2((0.89, start_position + 0.015 * (i + 1)))
            color: tuple = GREEN if score >= upgrade.min_score else RED
            self.draw_text_on_screen(f'{upgrade.short_name} : {score:.1f} / {upgrade.min_score}', position, color)
            i += 1

    def enemy_composition(self):
        start_position: float = 0.65 - 0.015 * len(self.bot.scouting.possible_enemy_composition)
        for i, unit_type in enumerate(self.bot.scouting.possible_enemy_composition):
            position: Point2 = Point2((0.9, start_position + 0.015 * (i + 1)))
            color = GREEN if unit_type in self.bot.scouting.known_enemy_composition else YELLOW
            self.draw_text_on_screen(unit_type.name, position, color)

    def changelings(self):
        changelings_enemy: Units = self.bot.enemy_units([UnitTypeId.CHANGELING, UnitTypeId.CHANGELINGMARINE])
        for unit in changelings_enemy:
            color: tuple = RED if unit.can_attack else YELLOW
            self.draw_box_on_world(unit.position, size=1, draw_color = color)
            self.draw_text_on_world(unit.position, f'{unit.type_id}', color)
    
    def burrowed_units(self):
        burrowed_units: Units = self.bot.enemy_units.filter(
            lambda unit: unit.is_burrowed
        )
        for unit in burrowed_units:
            unit_label: str = f'{unit.type_id.name}'
            if (not unit.is_visible):
                unit_label += ' (not visible)'
            if (unit.is_cloaked):
                unit_label += ' (cloaked)'
            if (unit.is_burrowed):
                unit_label += ' (burrowed)'
            self.draw_box_on_world(unit.position, size=1, draw_color=RED)
            self.draw_text_on_world(unit.position, unit_label, RED)
    
    def anchors(self):
        # covered zone of each anchor for a marine-sized unit: green if it shelters units, grey otherwise
        MARINE_RADIUS: float = 0.375
        OUTLINE_SAMPLES: int = 32
        for anchor in self.bot.anchors.all:
            color: tuple = GREEN if anchor.is_valid else WHITE
            z: float = self.bot.get_terrain_z_height(anchor.position) + 0.2

            # outline of the real (possibly directional) covered zone, sampled around the anchor
            if (anchor.cover_radius(MARINE_RADIUS) > 0):
                edge_points: List[Point2] = []
                for i in range(OUTLINE_SAMPLES):
                    angle: float = 2 * math.pi * i / OUTLINE_SAMPLES
                    far_point: Point2 = anchor.position + Point2((math.cos(angle), math.sin(angle))) * 20
                    edge_points.append(anchor.closest_covered_point(far_point, MARINE_RADIUS))
                for start, end in zip(edge_points, edge_points[1:] + edge_points[:1]):
                    self.bot.client.debug_line_out(Point3((start.x, start.y, z)), Point3((end.x, end.y, z)), color=color)

            # threat direction
            if (anchor.threat_direction is not None):
                arrow_end: Point2 = anchor.position + anchor.threat_direction * 4
                self.bot.client.debug_line_out(
                    Point3((anchor.position.x, anchor.position.y, z)),
                    Point3((arrow_end.x, arrow_end.y, z)),
                    color=RED,
                )

            label: str = f'R_e: {anchor.enemy_range:.1f} depth: {anchor.depth:.1f}'
            if (anchor.threat_direction is None):
                label += ' (no direction)'
            if (anchor.air_threatened):
                label += ' (air threat)'
            self.draw_text_on_world(anchor.position, label, color)

    def bunker_mining(self, bunker_mining: BunkerMining):
        # bunker direction + passengers, CC <-> bunker <-> refineries links, status of each bunker miner
        returning_statuses: Set[MiningStatus] = {
            MiningStatus.MINE_BACK,
            MiningStatus.MINE_BACK_IN_BUNKER,
            MiningStatus.MINE_BACK_OUT_BUNKER,
        }
        for expansion in self.bot.expansions.bunker_mining_ready:
            bunker: Optional[Unit] = expansion.bunker_mining_unit
            if (bunker is None):
                continue
            lock: BunkerLock = bunker_mining.locks.get(bunker.tag, BunkerLock())
            self.draw_text_on_world(
                bunker.position,
                f'{lock.direction.value} [{len(bunker.passengers)}/{bunker.cargo_max}]',
                ORANGE,
            )
            townhall: Optional[Unit] = expansion.cc
            if (townhall is not None):
                self.draw_line_world(townhall.position, bunker.position, WHITE)
            for refinery in expansion.refineries:
                self.draw_line_world(bunker.position, refinery.position, WHITE)
            # unload points
            if (lock.outbound_point is not None):
                self.draw_box_on_world(lock.outbound_point, 0.3, GREEN)
            if (lock.inbound_point is not None):
                self.draw_box_on_world(lock.inbound_point, 0.3, YELLOW)

            # bunker orders queue and reservations (tags shortened to their last 4 digits)
            bunker_orders: str = ', '.join(
                f'{order.ability.id.name}'
                + (f'>{str(order.target)[-4:]}' if isinstance(order.target, int) else '')
                for order in bunker.orders
            )
            reserved: str = ', '.join(str(tag)[-4:] for tag in lock.reserved_tags)
            self.draw_text_on_world(
                bunker.position + Point2((0, -0.6)),
                f'orders: [{bunker_orders}]\nreserved: [{reserved}]',
                ORANGE,
                10,
            )

            for trio in bunker_mining.trios_of_bunker(bunker.tag):
                for worker_tag, status in trio.workers.items():
                    worker: Optional[Unit] = self.bot.workers.find_by_tag(worker_tag)
                    # loaded workers aren't visible: draw their status on the bunker
                    position: Point2 = worker.position if worker is not None else bunker.position
                    color: tuple = YELLOW if status in returning_statuses else GREEN
                    # current order of the worker: is it heading to the bunker, the refinery, the CC... or idle
                    order: str = ''
                    if (worker is not None):
                        order = (
                            f' {worker.orders[0].ability.id.name}'
                            + (f'>{str(worker.order_target)[-4:]}' if isinstance(worker.order_target, int) else '')
                            if len(worker.orders) >= 1 else ' IDLE'
                        )
                    self.draw_text_on_world(position, f'{str(worker_tag)[-4:]} {status.value}{order}', color, 10)

    def ghost_units(self):
        ghost_units: GhostUnits = self.bot.ghost_units.assumed_enemy_units
        for unit in ghost_units:
            unit_label: str = f'{unit.type_id.name}'
            if (not unit.is_visible):
                unit_label += ' (not visible)'
            if (unit.is_cloaked):
                unit_label += ' (cloaked)'
            if (unit.is_burrowed):
                unit_label += ' (burrowed)'
            self.draw_box_on_world(unit.position, size=1, draw_color = ORANGE)
            self.draw_text_on_world(unit.position, unit_label, ORANGE)
    
    
    def invisible_units(self):
        invisible_units: Units = self.bot.enemy_units.filter(
            lambda unit: (
                unit.is_visible == False
            )
        )
        for unit in invisible_units:
            self.draw_box_on_world(unit.position, size=1, draw_color=YELLOW)
            self.draw_text_on_world(unit.position, f'invisible', YELLOW)

    def log_ability(self):
        ra = self.bot.game_data.upgrades[UpgradeId.TERRANVEHICLEANDSHIPARMORSLEVEL1.value].research_ability
        print("game_data:", ra.exact_id, ra.exact_id.value)
        for armory in self.bot.structures(UnitTypeId.ARMORY):
            print("armory", armory.tag, "idle" if armory.is_idle else "", [(o.ability.exact_id, o.ability.exact_id.value) for o in armory.orders])

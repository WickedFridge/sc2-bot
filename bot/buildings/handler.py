from typing import List, Set
from bot.macro.expansion import Expansion
from bot.macro.expansion_manager import Expansions
from bot.macro.map.influence_maps.layers.buildings_layer import PRODUCTION_RADIUS, BuildingLayer
from bot.scouting.ghost_units.ghost_units import GhostUnit, GhostUnits, target_in_range
from bot.strategy.strategy_types import Situation
from bot.superbot import Superbot
from bot.utils.ability_tags import AbilityRepair
from bot.utils.defend_worker_rush import wall_is_up
from bot.utils.fake_order import FakeOrder
from bot.utils.matchup import Matchup
from bot.utils.point2_functions.dfs_positions import dfs_in_pathing
from bot.utils.point2_functions.utils import addon_offset, points_to_build_addon
from bot.utils.unit_functions import is_being_constructed
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units
from ..utils.unit_tags import must_repair, add_ons, worker_types, menacing, creep, cloaked_units, burrowed_units, production_flying

TOWNHALL_UPGRADES: dict[AbilityId, UnitTypeId] = {
    AbilityId.UPGRADETOORBITAL_ORBITALCOMMAND: UnitTypeId.ORBITALCOMMAND,
    AbilityId.UPGRADETOPLANETARYFORTRESS_PLANETARYFORTRESS: UnitTypeId.PLANETARYFORTRESS,
}

# morph durations in game loops (22.4 loops per second)
TOWNHALL_UPGRADE_DURATIONS: dict[UnitTypeId, float] = {
    UnitTypeId.ORBITALCOMMAND: 25 * 22.4,
    UnitTypeId.PLANETARYFORTRESS: 36 * 22.4,
}

TOWNHALL_UPGRADE_CANCELS: dict[UnitTypeId, AbilityId] = {
    UnitTypeId.ORBITALCOMMAND: AbilityId.CANCEL_MORPHORBITAL,
    UnitTypeId.PLANETARYFORTRESS: AbilityId.CANCEL_MORPHPLANETARYFORTRESS,
}

class BuildingsHandler:
    bot: Superbot
    DANGER_THRESHOLD: float = 8
    # closer than this to its target, a townhall is touching down and shouldn't be redirected
    LANDING_COMMIT_DISTANCE: float = 3
    # tag -> game loop at which the townhall morph started
    townhall_upgrades_start: dict[int, int]

    def __init__(self, bot) -> None:
        super().__init__()
        self.bot = bot
        self.townhall_upgrades_start = {}

    def update_townhall_upgrades(self) -> None:
        """Track when Command Centers start morphing, since the API doesn't report morph progress."""
        upgrading_tags: Set[int] = set()
        for command_center in self.bot.townhalls(UnitTypeId.COMMANDCENTER):
            if (self.upgrade_type(command_center) is None):
                continue
            upgrading_tags.add(command_center.tag)
            self.townhall_upgrades_start.setdefault(command_center.tag, self.bot.state.game_loop)

        # morph completed, cancelled or CC destroyed
        for tag in list(self.townhall_upgrades_start):
            if (tag not in upgrading_tags):
                del self.townhall_upgrades_start[tag]

    def upgrade_type(self, command_center: Unit) -> UnitTypeId | None:
        """Return ORBITALCOMMAND or PLANETARYFORTRESS if the Command Center is morphing, None otherwise."""
        if (len(command_center.orders) == 0):
            return None
        return TOWNHALL_UPGRADES.get(command_center.orders[0].ability.id)

    def upgrade_progress(self, command_center: Unit) -> float:
        """Return the morph progress between 0 and 1, 1 if no morph is in progress."""
        upgrade_type: UnitTypeId | None = self.upgrade_type(command_center)
        if (upgrade_type is None):
            return 1
        start: int = self.townhall_upgrades_start.get(command_center.tag, self.bot.state.game_loop)
        elapsed: int = self.bot.state.game_loop - start
        return min(1, elapsed / TOWNHALL_UPGRADE_DURATIONS[upgrade_type])

    def cancel_upgrade(self, command_center: Unit) -> bool:
        """Cancel the Orbital / Planetary Fortress morph if any. Returns True if a cancel was issued."""
        upgrade_type: UnitTypeId | None = self.upgrade_type(command_center)
        if (upgrade_type is None):
            return False
        print(f'Canceling morph of {upgrade_type.name}')
        command_center(TOWNHALL_UPGRADE_CANCELS[upgrade_type])
        return True

    async def finish_construction(self):
        if (self.bot.workers.collecting.amount == 0):
            return
        
        incomplete_buildings: Units = self.bot.structures.filter(
            lambda structure: (
                structure.build_progress < 1
                and structure.type_id not in add_ons
                and structure.type_id != UnitTypeId.ORBITALCOMMAND
                and structure.type_id != UnitTypeId.PLANETARYFORTRESS
                and is_being_constructed(self.bot, structure) == False
            )
        )


        for incomplete_building in incomplete_buildings:
            units_around: Units = self.bot.units.closer_than(10, incomplete_building)
            danger_around: float = self.bot.map.influence_maps.average_danger_around(incomplete_building.position, radius=10, air=False)
            if (
                units_around.amount == 0
                and danger_around >= self.DANGER_THRESHOLD
            ):
                print(f"don't finish {incomplete_building.name}, danger around [{danger_around:.2f}]")
                continue
            closest_worker: Unit = self.bot.workers.collecting.closest_to(incomplete_building)
            print("ordering SCV to finish", incomplete_building.name)
            closest_worker.smart(incomplete_building)
            
    async def repair_buildings(self):
        if (self.bot.minerals == 0):
            return
        workers = self.bot.workers + self.bot.units(UnitTypeId.MULE)
        available_workers: Units = workers.filter(
            lambda worker: (
                worker.is_moving
                or worker.is_collecting
                or worker.is_idle
                or worker.is_attacking
            )
        )
        workers_repairing: Units = workers.filter(
            lambda worker: (
                len(worker.orders) >= 1
                and worker.orders[0].ability.id in AbilityRepair
            )
        )
        max_workers_repairing: int = min(round(self.bot.supply_workers / 2), self.bot.supply_workers - 6)

        # we don't want under 6 workers mining
        # we don't want over 1/2 of our workers repairing
        if (available_workers.amount <= 6 or workers_repairing.amount >= self.bot.supply_workers / 2):
            print(f'max amount of repairnig workers reached [{workers_repairing.amount}/{max_workers_repairing}]')
            return
        
        burning_buildings_in_pathing = self.bot.structures.ready.filter(
            lambda unit: (
                (
                    unit.is_flying == False or
                    self.bot.in_pathing_grid(unit)
                ) and (
                    unit.health_percentage < 0.6 or
                    (unit.type_id in must_repair and unit.health_percentage < 1)
                )
            )
        )
        # When in danger we don't repair stuff that's too far
        REPAIR_RANGE_DANGER: float = 6
        REPAIR_RANGE_SAFE: float = 20
        for burning_building in burning_buildings_in_pathing:
            building_in_main_base: bool = self.bot.get_terrain_height(burning_building.position) == self.bot.get_terrain_height(self.bot.start_location)
            workers_repairing_building: Units = workers_repairing.filter(
                lambda unit: unit.order_target == burning_building.tag
            )
            repair_ratio: float = min(1, self.bot.supply_workers / 10)
            # make the pull ratio vary between 0.5 and 1.5 depending on how much health the building has left
            repair_ratio *= 1.5 - burning_building.health_percentage
            max_workers_repairing_building: int = int((
                15 if burning_building.type_id == UnitTypeId.PLANETARYFORTRESS
                else 8 if burning_building.type_id in must_repair and self.bot.scouting.situation != Situation.CHEESE_WORKER_RUSH
                else 3
            ) * repair_ratio)
            local_available_workers: Units = (
                available_workers.closer_than(REPAIR_RANGE_DANGER, burning_building)
                if (
                    burning_building.type_id not in must_repair
                    and self.bot.scouting.situation.is_precarious
                )
                else available_workers.closer_than(REPAIR_RANGE_SAFE, burning_building)
            )

            # if the building is not in the main and the wall is up, we exclude workers from the main
            if (
                    not building_in_main_base
                    and wall_is_up(self.bot)
            ):
                print("Excluding workers from main to repair building outside of main")
                local_available_workers = local_available_workers.filter(
                    lambda worker: self.bot.get_terrain_height(worker.position) < self.bot.get_terrain_height(self.bot.start_location)
                )
            
            # if we reach the max amount of workers repairing, we skip
            if (
                workers_repairing_building.amount >= max_workers_repairing_building
                or workers_repairing.amount >= max_workers_repairing
                or local_available_workers.amount == 0
            ):
                return
            
            print(f'pulling worker to repair {burning_building.name} [{workers_repairing_building.amount}/{max_workers_repairing}]')
            # use SCV in priority then Mules
            repairer: Unit = available_workers.sorted(lambda worker: (worker.type_id != UnitTypeId.SCV, worker.distance_to(burning_building))).first
            repairer.repair(burning_building)
            available_workers.remove(repairer)
            workers_repairing.append(repairer)
            workers_repairing_building.append(repairer)
    
    async def cancel_buildings(self):
        main_base_wall_positions: List[Point2] = list(self.bot.main_base_ramp.corner_depots)
        main_base_wall_positions.append(self.bot.main_base_ramp.barracks_correct_placement)
        main_base_wall_positions.append(self.bot.main_base_ramp.depot_in_middle)
        incomplete_buildings: Units = self.bot.structures.filter(
            lambda structure: (
                structure.health_percentage < structure.build_progress < 0.95
                and structure.position not in main_base_wall_positions
                and structure.type_id not in add_ons
                and (
                    (structure.health < 100 and structure.health_percentage < 0.1)
                    or (
                        structure.health_percentage < 0.3
                        and self.bot.scouting.situation.is_precarious
                    )
                )
            )
        )
        for building in incomplete_buildings:
            print("Canceling building", building.name)
            building(AbilityId.CANCEL_BUILDINPROGRESS)
        
        unfinished_upgraded_ccs: Units = self.bot.structures(UnitTypeId.COMMANDCENTER).filter(
            lambda structure: (
                self.upgrade_type(structure) is not None
                and self.upgrade_progress(structure) < 1
                and (
                    (structure.health < 100 and structure.health_percentage < 0.1)
                    or (
                        structure.health_percentage < 0.3
                        and self.bot.scouting.situation.is_precarious
                    )
                )
            )
        )
        for cc in unfinished_upgraded_ccs:
            self.cancel_upgrade(cc)

    async def cancel_bunkers(self):
        if (self.bot.scouting.situation.is_precarious):
            return

        def should_cancel(position: Point2) -> bool:
            same_height_expansions: Expansions = self.bot.expansions.taken.with_same_height(position)
            if (same_height_expansions.amount == 0):
                return True
            closest_expansion: Expansion = same_height_expansions.closest_to(position)
            if (self.bot.expansions.is_bunker_mining_position(position)):
                return False
            
            return (
                closest_expansion.position == self.bot.expansions.main.position
                or closest_expansion.has_defensive_structure
            )

        bunkers_in_constructions: Units = self.bot.structures(UnitTypeId.BUNKER).filter(lambda structure: structure.build_progress < 0.1)
        for bunker in bunkers_in_constructions.filter(lambda bunker: should_cancel(bunker.position)):
            print("Canceling bunker, no expansion to defend")
            bunker(AbilityId.CANCEL_BUILDINPROGRESS)

        # SCVs ordered to build a bunker that isn't placed yet (target is still a position, not a structure tag)
        scvs_ordered_to_build_bunker: Units = self.bot.workers.filter(
            lambda worker: len(worker.orders) >= 1 and worker.orders[0].ability.id == AbilityId.TERRANBUILD_BUNKER
        )
        for scv in scvs_ordered_to_build_bunker:
            target = scv.orders[0].target
            if (isinstance(target, Point2) and should_cancel(target)):
                print("Canceling bunker order, no expansion to defend")
                scv.stop()

    async def morph_orbitals(self):
        if (self.bot.tech_requirement_progress(UnitTypeId.ORBITALCOMMAND) >= 0.9):
            for cc in self.bot.townhalls(UnitTypeId.COMMANDCENTER).ready.idle:
                if(self.bot.can_afford(AbilityId.UPGRADETOORBITAL_ORBITALCOMMAND)):
                    print("Morph Orbital Command")
                    cc(AbilityId.UPGRADETOORBITAL_ORBITALCOMMAND)

    @property
    def scan_amount_to_bank(self) -> int:
        WORKER_THRESHOLD: int = 30
        scan_to_bank: int = 0
        orbital_command_amount: int = self.bot.structures(UnitTypeId.ORBITALCOMMAND).ready.amount
        
        # if we're playing vs Zerg bank 1 scan once we reach worker threshold and 3 orbitals
        if (self.bot.matchup == Matchup.TvZ and self.bot.supply_workers >= WORKER_THRESHOLD and orbital_command_amount >= 3):
            scan_to_bank += 1

        # if we've know the enemy has cloaked units, bank more scans
        if (UpgradeId.BURROW in self.bot.scouting.known_enemy_upgrades and self.bot.supply_workers >= WORKER_THRESHOLD):
            scan_to_bank += 1

        if (self.bot.enemy_units(cloaked_units).amount >= 1):
            scan_to_bank += 1
        
        if (self.bot.enemy_units(burrowed_units).amount >= 1):
            scan_to_bank += 1
        
        # never bank more than 1 scan per orbital
        return min(scan_to_bank, orbital_command_amount)
    
    async def drop_mules(self):
        # find biggest mineral fields near a full base
        safe_mineral_fields: Units = self.bot.expansions.ready.without_enemy.mineral_fields
        if (safe_mineral_fields.amount == 0):
            safe_mineral_fields = self.bot.expansions.ready.safe.mineral_fields
        if (safe_mineral_fields.amount == 0):
            return    
        richest_mineral_field: Unit = max(safe_mineral_fields, key=lambda x: x.mineral_contents)

        # bank scans if we have 3 or more orbitals and enough SCVs
        scan_to_bank: int = self.scan_amount_to_bank
        scan_banked: int = 0
        
        # call down a mule on this guy
        for orbital_command in self.bot.townhalls(UnitTypeId.ORBITALCOMMAND).filter(lambda x: x.energy >= 50):
            if (
                orbital_command.energy >= 100
                or scan_banked >= scan_to_bank
            ):
                orbital_command(AbilityId.CALLDOWNMULE_CALLDOWNMULE, richest_mineral_field)
            else:
                scan_banked += 1

    def scan_enemy_cheese(self, orbitals_with_energy: Units) -> bool:
        SCOUT_THRESHOLD: int = 60
        MINIMUM_WORKERS: int = 20

        if (self.bot.scouting.situation != Situation.CHEESE_UNKNOWN or self.bot.workers.amount < MINIMUM_WORKERS):
            return False
            
        if (
            self.bot.scouting.known_enemy_army.supply < 12
            and not self.bot.expansions.enemy_b2.is_unknown
            and (
                self.bot.expansions.enemy_main.is_unknown
                or self.bot.time - self.bot.expansions.enemy_main.last_scouted >= SCOUT_THRESHOLD
            )
        ):
            position_to_scan: Point2 = self.bot.expansions.enemy_main.position.towards(self.bot.expansions.enemy_b2, 2)
            orbitals_with_energy.random(AbilityId.SCANNERSWEEP_SCAN, position_to_scan)
            print("Scan enemy main for cheese")
            return True
        
        if (self.bot.time - self.bot.expansions.enemy_b2.last_scouted >= SCOUT_THRESHOLD):
            position_to_scan: Point2 = self.bot.expansions.enemy_b2.position
            orbitals_with_energy.random(AbilityId.SCANNERSWEEP_SCAN, position_to_scan)
            print("Scan enemy b2 for cheese")
            return True
        
        return False

    
    def scan_creep(self, orbitals_with_energy: Units, creep_cleaners: Units) -> bool:
        CREEP_DENSITY_THRESHOLD: float = 0.5
        MIN_FIGHTING_UNITS: int = 2
        BASE_RADIUS: int = 12
        GROUP_RADIUS: int = 15
        CLEAN_RADIUS: int = 10  # distance max entre le point scanné et nos unités
        creep_layer = self.bot.map.influence_maps.creep
        # covers turrets, active scans, and ravens with a margin (they will detect it soon anyway)
        soon_detected = self.bot.map.influence_maps.detection.soon_detected

        def try_scan(position: Point2 | None, density: float) -> bool:
            if (position is None or density < CREEP_DENSITY_THRESHOLD or soon_detected[position] != 0):
                return False
            if (creep_cleaners.closer_than(CLEAN_RADIUS, position).amount < MIN_FIGHTING_UNITS):
                return False
            orbitals_with_energy.random(AbilityId.SCANNERSWEEP_SCAN, position)
            return True

        # creep around our bases
        expansions_to_check: Expansions = self.bot.expansions.taken.copy()
        expansions_to_check.add(self.bot.expansions.next)
        for expansion in expansions_to_check:
            # visible tumors can be killed without scanning
            if (self.bot.enemy_structures(creep).closer_than(BASE_RADIUS, expansion.position).amount >= 1):
                continue
            if (creep_cleaners.closer_than(BASE_RADIUS, expansion.position).amount < MIN_FIGHTING_UNITS):
                continue
            density, position = creep_layer.max_density_in_radius(expansion.position, BASE_RADIUS, creep_layer.tumor_density)
            if (try_scan(position, density)):
                print("scanning creep around base")
                return True

        # creep under our army, away from enemy buildings (hatchery creep)
        enemy_buildings: Units = self.bot.enemy_structures
        best_density: float = 0
        best_position: Point2 | None = None
        for unit in creep_cleaners:
            if (enemy_buildings.amount >= 1 and enemy_buildings.closest_distance_to(unit) <= GROUP_RADIUS):
                continue
            if (creep_cleaners.closer_than(GROUP_RADIUS, unit).amount < MIN_FIGHTING_UNITS):
                continue
            density, position = creep_layer.max_density_in_radius(unit.position, unit.ground_range, creep_layer.tumor_density)
            if (density > best_density):
                best_density = density
                best_position = position

        if (try_scan(best_position, best_density)):
            print("scanning creep under army")
            return True
        return False
    
    def scan_invisible_units(self, orbitals_with_energy: Units) -> bool:
        detection_layer = self.bot.map.influence_maps.detection
        # find invisible enemy unit that we should kill
        enemy_units_to_scan: Units = self.bot.enemy_units.filter(
            lambda unit: (
                (unit.is_cloaked or unit.is_burrowed)
                and detection_layer.detected[unit.position] == 0
            )
        )
        ghost_units_to_scan: GhostUnits = self.bot.ghost_units.assumed_enemy_units.filter(
             lambda unit: (
                (unit.is_cloaked or unit.is_burrowed)
                and detection_layer.detected[unit.position] == 0
            )
        )
        aggregated_enemis_to_scan: List[Unit | GhostUnit] = list(enemy_units_to_scan) + list(ghost_units_to_scan)
        
        # invisible enemy units we should scan are in range of our fighting units
        for enemy_unit in aggregated_enemis_to_scan:
            local_fighting_units: Units = self.bot.units.closer_than(10, enemy_unit.position).filter(
                lambda unit: (
                    unit.type_id not in worker_types
                    and target_in_range(unit, enemy_unit)
                )
            )
            local_enemy_units: Units = self.bot.enemy_units.closer_than(8, enemy_unit.position).filter(
                lambda unit: unit.tag != enemy_unit.tag
            )
            if (local_fighting_units.amount == 0):
                print(f'no fighting unit close to {enemy_unit.name}')
                continue
            if (local_enemy_units.amount > local_fighting_units.amount + 5):
                print(f'too much enemy units close to {enemy_unit.name}')
                continue
            print(f'scan enemy unit {enemy_unit.name}')
            orbitals_with_energy.random(AbilityId.SCANNERSWEEP_SCAN, enemy_unit.position)
            return True
        return False

    async def scan(self):
        orbitals_with_energy: Units = self.bot.townhalls(UnitTypeId.ORBITALCOMMAND).ready.filter(lambda x: x.energy >= 50)
        if (orbitals_with_energy.amount == 0):
            return
        
        # if we don't know much about what's happening, scan the main
        if (self.scan_enemy_cheese(orbitals_with_energy)):
            return
        
        if (self.scan_invisible_units(orbitals_with_energy)):
            return
        
        # don't scan creep while fighting (ignore overlords, larvae, eggs...)
        armed_enemy_units: Units = self.bot.enemy_units.filter(
            lambda unit: unit.can_attack or unit.type_id in menacing
        )
        creep_cleaners: Units = self.bot.units.filter(
            lambda unit: (
                unit.type_id not in worker_types
                and unit.can_attack_ground
                and (
                    armed_enemy_units.amount == 0
                    or armed_enemy_units.closer_than(10, unit).amount == 0
                )
            )
        )

        # if we have no fighting units we can't clean creep
        if (creep_cleaners.amount == 0):
            return
        self.scan_creep(orbitals_with_energy, creep_cleaners)
   
    async def handle_supplies(self):
        supplies_raised: Units = self.bot.structures(UnitTypeId.SUPPLYDEPOT).ready
        supplies_lowered: Units = self.bot.structures(UnitTypeId.SUPPLYDEPOTLOWERED)
        minimal_distance: float = 6
        ground_enemy_units: Units = self.bot.enemy_units.filter(lambda unit: unit.is_flying == False)
        for supply in supplies_raised:
            if (ground_enemy_units.amount == 0 or ground_enemy_units.closest_distance_to(supply) > minimal_distance):
                print("Lower Supply Depot")
                supply(AbilityId.MORPH_SUPPLYDEPOT_LOWER)
        for supply in supplies_lowered:
            if (ground_enemy_units.amount >= 1 and ground_enemy_units.closest_distance_to(supply) <= minimal_distance):
                print("Raise Supply Depot")
                supply(AbilityId.MORPH_SUPPLYDEPOT_RAISE)

    async def rally_points(self):
        rally_production_building_ids: List[UnitTypeId] = [
            UnitTypeId.BARRACKS,
            UnitTypeId.FACTORY,
            UnitTypeId.STARPORT,
        ]
        production_buildings: Units = self.bot.structures.ready.filter(
            lambda structure: structure.type_id in rally_production_building_ids
        )
        for production_building in production_buildings:
            bunkers: Units = self.bot.structures(UnitTypeId.BUNKER).ready.closer_than(10, production_building)
            rally_point: Point2
            if (bunkers.amount >= 1):
                rally_point: Point2 = bunkers.closest_to(production_building).position
            else:
                rally_point: Point2 = self.bot.expansions.closest_to(production_building.position).retreat_position
            if (len(production_building.rally_targets) == 0 or production_building.rally_targets[0].point.distance_to(rally_point) > 1):
                if (len(production_building.rally_targets) == 0):
                    print(f"setting rally point : {rally_point}")
                else:
                    current_rally_point: Point2 = production_building.rally_targets[0].point
                    print(f"switching rally point : {current_rally_point} -> {rally_point}")
                production_building(AbilityId.RALLY_BUILDING, rally_point)
            
    async def lift_townhalls(self):
        townhalls_lifted: Units = self.bot.structures([UnitTypeId.COMMANDCENTERFLYING, UnitTypeId.ORBITALCOMMANDFLYING])
        # never lift more than 2 CCs at once
        if (townhalls_lifted.amount >= 2):
            return
        
        # if every mineral field is depleted and every geyser is depleted, we return an empty list
        if (self.bot.mineral_field.amount == 0 and self.bot.vespene_geyser.filter(lambda vespene: vespene.has_vespene).amount == 0):
            return
        
        townhalls_not_on_slot: Units = self.bot.expansions.townhalls_not_on_slot.ready.idle.not_flying
        townhalls_depleted: Units = self.bot.expansions.taken.depleted.townhalls.idle.not_flying([UnitTypeId.COMMANDCENTER, UnitTypeId.ORBITALCOMMAND])
        townhalls_to_move: Units = (
            townhalls_not_on_slot
            if townhalls_not_on_slot.amount >= 1
            else townhalls_depleted
        )
        if (townhalls_to_move.amount == 0):
            return

        if (not self.bot.expansions.taken.are_saturated):
            return

        command_centers_to_move: Units = townhalls_to_move(UnitTypeId.COMMANDCENTER)
        if (command_centers_to_move.amount >= 1):
            townhalls_to_move = command_centers_to_move
        elif (
            self.bot.structures(UnitTypeId.COMMANDCENTER).not_ready.amount >= 1
            and self.bot.expansions.taken.amount >= 4
        ):
            return

        if (self.bot.expansions.probably_free.amount == 0):
            return
        
        landing_spot: Point2 = self.bot.expansions.probably_free.next.position
        danger_around: float = self.bot.map.influence_maps.average_danger_around(landing_spot, radius=10, air=False)
        # enemy_units_around_spot: Units = self.bot.enemy_units.filter(lambda unit: unit.distance_to(landing_spot) < SAFETY_DISTANCE)
        
        if (
            danger_around >= self.DANGER_THRESHOLD
            or (
                self.bot.townhalls.ready.amount == 3
                and (
                    self.bot.scouting.situation.is_precarious
                    or (
                        self.bot.matchup == Matchup.TvP
                        and not self.bot.stim_completed
                        and Situation.UNDER_ATTACK in self.bot.strategy.situation_history
                    )
                )
            ) or (
                self.bot.townhalls.ready.amount == 2
                and self.bot.scouting.situation == Situation.CHEESE_PROXY_RAX
                and self.bot.units([UnitTypeId.CYCLONE, UnitTypeId.SIEGETANK, UnitTypeId.SIEGETANKSIEGED]).amount == 0
            )
        ):
            print("too much danger")
            return

        townhall: Unit = townhalls_to_move.closest_to(landing_spot)
        if (townhall.type_id == UnitTypeId.COMMANDCENTER):
            print("Lift Command Center")
            townhall(AbilityId.LIFT_COMMANDCENTER)
            return
        print("Lift Orbital")
        townhall(AbilityId.LIFT_ORBITALCOMMAND)
        return

    
    async def land_townhalls(self):
        flying_townhalls: Units = self.bot.structures([UnitTypeId.ORBITALCOMMANDFLYING, UnitTypeId.COMMANDCENTERFLYING]).ready.filter(
            # townhalls with another order (still lifting) are left alone until it's done
            lambda townhall: townhall.is_idle or self.landing_target(townhall) is not None
        )
        slots: dict[int, Expansion] = self.assign_landing_slots(flying_townhalls)
        expansion_positions: List[Point2] = self.bot.expansions.positions

        for townhall in flying_townhalls:
            target: Point2 | None = self.landing_target(townhall)
            slot: Expansion | None = slots.get(townhall.tag)
            is_landing_off_slot: bool = target is not None and target not in expansion_positions

            # no slot available : land next to a safe base while waiting for one
            if (slot is None):
                if (not is_landing_off_slot):
                    print("No expansion slot available, land townhall on a safe spot")
                    self.land_on_safe_spot(townhall, townhall.position)
                continue

            # townhall is landing on a safe spot (not an expansion slot) : redirect it to the expansion if it became safe
            if (is_landing_off_slot):
                if (self.is_visible_and_safe(slot)):
                    print("Expansion is safe again, redirect townhall")
                    self.land_townhall(townhall, slot.position)
                continue

            if (self.landing_danger(slot) >= self.DANGER_THRESHOLD):
                self.land_on_safe_spot(townhall, slot.position)
                continue

            if (target == slot.position):
                continue
            if (target is not None):
                print(f"Redirect townhall in flight: {target} -> {slot.position}")
            self.land_townhall(townhall, slot.position)

    def assign_landing_slots(self, flying_townhalls: Units) -> dict[int, Expansion]:
        """
        Pick the expansion slot of each flying townhall (tag -> expansion), re-evaluated every frame:
        - a townhall keeps its slot as long as it's available and no better one shows up
        - a townhall whose slot isn't available anymore gets a new one
        - two townhalls never get the same slot
        Expansions are ordered from the best one to the worst one.
        """
        slots: dict[int, Expansion] = {}
        order: dict[Point2, int] = {position: index for index, position in enumerate(self.bot.expansions.positions)}

        # 1) keep the current slots that are still available (the closest townhall has priority)
        heading: List[tuple[float, Unit, Expansion]] = []
        for townhall in flying_townhalls:
            target: Point2 | None = self.landing_target(townhall)
            if (target is not None and target in self.bot.expansions.positions):
                heading.append((townhall.distance_to(target), townhall, self.bot.expansions.closest_to(target)))
        heading.sort(key=lambda entry: entry[0])

        redirectable: List[Unit] = []
        for distance, townhall, expansion in heading:
            if (expansion in slots.values()):
                continue
            # when touching down, the townhall itself may block its slot
            is_touching_down: bool = distance <= self.LANDING_COMMIT_DISTANCE
            if (not is_touching_down and not expansion.is_landable):
                continue
            slots[townhall.tag] = expansion
            if (not is_touching_down):
                redirectable.append(townhall)

        available: List[Expansion] = [
            expansion for expansion in self.bot.expansions.with_resources.probably_free
            if expansion.is_landable
        ]

        # 2) townhalls without a slot share the best available ones
        without_slot: List[Unit] = [townhall for townhall in flying_townhalls if townhall.tag not in slots]
        best_available: List[Expansion] = available[:len(without_slot)]
        for townhall in without_slot:
            if (len(best_available) == 0):
                break
            slot: Expansion = min(best_available, key=lambda expansion: townhall.distance_to(expansion.position))
            slots[townhall.tag] = slot
            best_available.remove(slot)
            available.remove(slot)

        # 3) redirect townhalls if a better slot is available
        # as for retreating townhalls, only trust a slot that we see
        # the townhall with the worst slot takes the best one, so the others don't have to shift
        redirectable.sort(key=lambda townhall: order[slots[townhall.tag].position], reverse=True)
        for townhall in redirectable:
            current_order: int = order[slots[townhall.tag].position]
            better_slot: Expansion | None = next(
                (
                    expansion for expansion in available
                    if order[expansion.position] < current_order and self.is_visible_and_safe(expansion)
                ),
                None,
            )
            if (better_slot is None):
                continue
            slots[townhall.tag] = better_slot
            available.remove(better_slot)

        return slots

    def landing_target(self, townhall: Unit) -> Point2 | None:
        """Position where the townhall is landing, None if it isn't landing."""
        if (
            len(townhall.orders) >= 1
            and townhall.orders[0].ability.id == AbilityId.LAND
            and isinstance(townhall.orders[0].target, Point2)
        ):
            return townhall.orders[0].target
        return None

    def landing_danger(self, expansion: Expansion) -> float:
        return self.bot.map.influence_maps.average_danger_around(expansion.position, radius=10, air=False)

    def is_visible_and_safe(self, expansion: Expansion) -> bool:
        return expansion.is_visible and self.landing_danger(expansion) < self.DANGER_THRESHOLD

    def land_townhall(self, townhall: Unit, position: Point2) -> None:
        if (townhall.type_id == UnitTypeId.COMMANDCENTERFLYING):
            townhall(AbilityId.LAND_COMMANDCENTER, position)
        else:
            townhall(AbilityId.LAND_ORBITALCOMMAND, position)

    def land_on_safe_spot(self, townhall: Unit, preferred_direction: Point2) -> None:
        # only bases with a landed townhall: the slot we're flying to isn't a safe base
        safe_bases: Expansions = self.bot.expansions.ready.safe
        safest_base: Expansion = (
            self.bot.expansions.main
            if safe_bases.amount == 0
            else safe_bases.closest_to(townhall.position)
        )
        safe_spot: Point2 = dfs_in_pathing(self.bot, safest_base.position, UnitTypeId.COMMANDCENTER, preferred_direction, 2.5)
        self.land_townhall(townhall, safe_spot)

    async def reposition_buildings(self) -> None:
        """
        Lift production buildings that cannot build an addon at their current
        position (blocked by creep, enemy structures, or a misplaced own
        building), and land flying production buildings that are not being
        managed by the AddonSwapManager.

        Responsibility split:
        - This method handles the *reposition* concern: a building ended up
          somewhere it cannot build its addon → lift it so it can find a
          better spot.
        - AddonSwapManager handles the *swap* concern: a building needs to
          vacate its addon for another building type.

        Buildings that are mid-swap (tracked by AddonSwapManager.managed_tags)
        are explicitly excluded so the two systems never fight each other.
        """
        # Tags currently managed by an active swap — we must not touch these.
        swap_managed_tags: set[int] = self.bot.addon_swap.managed_tags

        production_building_ids: list[UnitTypeId] = [
            UnitTypeId.BARRACKS,
            UnitTypeId.FACTORY,
            UnitTypeId.STARPORT,
        ]

        # --- Lift grounded buildings that cannot build their addon ----------
        # Never reposition the very first barracks (it walls the ramp).
        production_buildings_without_addon: Units = self.bot.structures.ready.idle.filter(
            lambda structure: (
                structure.type_id in production_building_ids
                and structure.has_add_on == False
                and structure.tag not in swap_managed_tags
                and structure.position != self.bot.main_base_ramp.barracks_correct_placement
            )
        )

        # --- Land flying buildings that are idle and not mid-swap -----------
        flying_building_ids: dict[UnitTypeId, UnitTypeId] = {
            UnitTypeId.BARRACKSFLYING: UnitTypeId.BARRACKS,
            UnitTypeId.FACTORYFLYING: UnitTypeId.FACTORY,
            UnitTypeId.STARPORTFLYING: UnitTypeId.STARPORT,
        }
        
        flying_production: Units = self.bot.structures(production_flying)
        add_on_steal_candidates: Units = flying_production.idle.filter(
            lambda building: building.tag not in swap_managed_tags
        )
        free_addons: Units = self.bot.structures([UnitTypeId.TECHLAB, UnitTypeId.REACTOR]).filter(
            lambda building: (
                building.tag not in swap_managed_tags
                and self.bot.map.influence_maps.buildings.can_build(building.add_on_land_position, UnitTypeId.BARRACKS)
                and flying_production.filter(
                    lambda f_building: len(f_building.orders) >= 1 and f_building.orders[0].target == building.add_on_land_position
                ).amount == 0
                and (
                    production_buildings_without_addon.amount == 0
                    or production_buildings_without_addon.closest_distance_to(building) > 1
                )
            )
        )
        free_addons_count: int = free_addons.amount

        for flying_building in add_on_steal_candidates:
            land_type: UnitTypeId = flying_building_ids.get(flying_building.type_id)

            # Les factories ne peuvent voler qu'un techlab, pas de reactor
            stealable: list[Unit] = [
                addon for addon in free_addons
                if (
                    flying_building.type_id != UnitTypeId.FACTORYFLYING
                    or addon.type_id == UnitTypeId.TECHLAB
                )
            ]
            if (stealable):
                addon_to_land: Unit = min(stealable, key=lambda addon: addon.distance_to(flying_building))
                free_addons.remove(addon_to_land)
                free_addons_count = free_addons.amount
                print(f"[reposition_buildings] Landing {flying_building.name} (stealing add-on {addon_to_land.type_id})")
                flying_building(AbilityId.LAND, addon_to_land.add_on_land_position)
                continue

            # factory shouldn't steal reactors, so we prevent them all stealing
            if (free_addons_count >= 1 and flying_building.type_id != UnitTypeId.FACTORYFLYING):
                addon_to_land: Unit = free_addons.pop()
                free_addons_count -= 1
                print(f"[reposition_buildings] Landing {flying_building.name} (stealing add-on {addon_to_land.type_id})")
                flying_building(AbilityId.LAND, addon_to_land.add_on_land_position)
                continue

            existing_addons: Units = self.bot.structures(add_ons)

            wall_position: Point2 = self.bot.main_base_ramp.barracks_correct_placement
            # une factory ne doit pas se reposer sur un réacteur laissé au wall (sinon elle le reprend, se relève, etc.)
            wall_addon_position: Point2 = addon_offset(wall_position)
            reactor_on_wall: bool = existing_addons.of_type(UnitTypeId.REACTOR).filter(
                lambda addon: addon.position.distance_to(wall_addon_position) < 1
            ).amount >= 1
            # un addon en cours de swap peut être au wall (son bâtiment vient de décoller) :
            # l'emplacement est réservé au recipient du swap, on ne doit pas s'y poser
            wall_reserved_by_swap: bool = existing_addons.filter(
                lambda addon: (
                    addon.tag in swap_managed_tags
                    and abs(addon.add_on_land_position.x - wall_position.x) < 3
                    and abs(addon.add_on_land_position.y - wall_position.y) < 3
                )
            ).amount >= 1
            # toute l'empreinte 3x3 doit être libre : la rax du wall posée en barracks_in_middle
            # ne chevauche barracks_correct_placement que sur une colonne (le centre reste libre),
            # et elle ne pose aucune réservation autour d'elle (cf. BuildingLayer.on_building_created)
            if (
                self.bot.map.influence_maps.buildings.should_build_building(wall_position, land_type, PRODUCTION_RADIUS)
                and not (flying_building.type_id == UnitTypeId.FACTORYFLYING and reactor_on_wall)
                and not wall_reserved_by_swap
            ):
                print(f"[reposition_buildings] finishing the wall with {flying_building.name}")
                flying_building(AbilityId.LAND, wall_position)
                continue

            def addon_already_there(building_position: Point2) -> bool:
                # l'addon (2x2) du bâtiment candidat chevaucherait/rejoindrait un addon existant
                candidate_addon: Point2 = addon_offset(building_position)
                return any(
                    abs(candidate_addon.x - addon.position.x) < 2
                    and abs(candidate_addon.y - addon.position.y) < 2
                    for addon in existing_addons
                )
            
            land_position: Point2 = dfs_in_pathing(
                self.bot,
                flying_building.position,
                land_type,
                self.bot.game_info.map_center,
                1.5,
                True,
                reject=addon_already_there,
            )
            print(f"[reposition_buildings] Landing {flying_building.name}")
            flying_building(AbilityId.LAND, land_position)
        
        
        # never open the wall while enemy ground units (workers included) are around the ramp
        WALL_DANGER_RADIUS: int = 5
        ramp = self.bot.main_base_ramp
        enemies_near_wall: bool = self.bot.enemy_units.filter(
            lambda unit: (
                not unit.is_flying
                and (
                    unit.distance_to(ramp.top_center) < WALL_DANGER_RADIUS
                    or unit.distance_to(ramp.bottom_center) < WALL_DANGER_RADIUS
                )
            )
        ).amount >= 1

        for production_building in production_buildings_without_addon:
            if (enemies_near_wall and production_building.position == ramp.barracks_in_middle):
                continue
            if (free_addons_count >= 1 and production_building.type_id == UnitTypeId.BARRACKS):
                free_addons_count -= 1
                print(f"[reposition_buildings] Lifting {production_building.type_id} to take the free {free_addons.first.type_id}")
                production_building(AbilityId.LIFT)
                production_building.orders.append(FakeOrder(AbilityId.LIFT))
                continue
            addon_pos: Point2 = production_building.add_on_position
            
            # if we can build addon, no need to lift
            if (self.bot.map.influence_maps.buildings.should_build_building(addon_pos, UnitTypeId.BARRACKSTECHLAB, 1)):
                continue
            
            # if we're on the wall and either the next step isn't an addon or the situation needs an early wall we don't lift
            if (
                production_building.position == ramp.barracks_in_middle
                and ((
                        not self.bot.build_order.build.is_completed
                        and UnitTypeId.BARRACKSREACTOR not in self.bot.build_order.build.pending_ids
                        and UnitTypeId.BARRACKSTECHLAB not in self.bot.build_order.build.pending_ids
                    )
                    or self.bot.scouting.situation in [
                        Situation.CHEESE_WORKER_RUSH,
                        Situation.CHEESE_CANNON_RUSH,
                        Situation.CHEESE_LING_FLOOD
                    ]
                )
            ):
                continue
            
            print(f"[reposition_buildings] Cannot build addon — {production_building.type_id}) lifts")
            production_building.orders.append(FakeOrder(AbilityId.LIFT))
            production_building(AbilityId.LIFT)

        # bug-catch
        # lift factories with reactor once the build is completed when we shouldn't have one
        if (
            not self.bot.build_order.build.is_completed
            or self.bot.structures(UnitTypeId.FACTORYTECHLAB).amount >= 1
            or self.bot.structures(UnitTypeId.FACTORYREACTOR).amount == 0
        ):
            return

        factories_with_reactor: Units = self.bot.structures(UnitTypeId.FACTORY).filter(
            lambda factory: (
                factory.has_add_on
                and self.bot.structures(UnitTypeId.FACTORYREACTOR).closest_to(factory).position == factory.add_on_position                
            )
        )
        for factory in factories_with_reactor:
            print(f"[reposition_buildings] Factory shouldn't have a Reactor once the build is completed so far — {factory.type_id}) lifts")
            factory(AbilityId.LIFT)

    async def salvage_bunkers(self) -> None:
        # mining bunkers: salvaged once both refineries are empty, whatever the situation
        # (the trios are released as soon as the refineries are empty, the bunker unloads its workers first)
        for bunker in self.bot.expansions.bunker_mining_to_salvage.ready.filter(
            lambda bunker: bunker.cargo_used == 0 and not bunker.is_using_ability(AbilityId.SALVAGEEFFECT_SALVAGE)
        ):
            print(f'[BunkerMining] refineries empty, salvage bunker {bunker.tag}')
            bunker(AbilityId.SALVAGEEFFECT_SALVAGE)

        if (
            self.bot.scouting.situation != Situation.STABLE
            or self.bot.expansions.taken.amount < 3
            or self.bot.expansions.enemy_b2.is_free
        ):
            return

        # bunker mining bunkers are only salvaged once their refineries are empty (above)
        bunkers: Units = self.bot.structures(UnitTypeId.BUNKER).tags_not_in(
            self.bot.expansions.bunker_mining_bunkers.tags
        )

        # Salvage main bunker and second bunkers at bases once we're stable
        main_ramp_bunkers: Units = bunkers.closer_than(8, self.bot.main_base_ramp.top_center)
        if (main_ramp_bunkers.amount >= 1):
            main_ramp_bunkers.first(AbilityId.SALVAGEEFFECT_SALVAGE)
        natural_bunkers: Units = bunkers.closer_than(8, self.bot.expansions.b2.position).filter(
            lambda bunker: (
                not bunker.is_using_ability(AbilityId.SALVAGEEFFECT_SALVAGE)
            )
        )
        if (natural_bunkers.amount >= 2):
            natural_bunkers.first(AbilityId.SALVAGEEFFECT_SALVAGE)
        
        planetaries: Units = self.bot.structures(UnitTypeId.PLANETARYFORTRESS)
        if (planetaries.amount == 0):
            return
        
        BASE_SIZE: int = 12
        bunkers_to_salvage: Units = bunkers.filter(
            lambda unit: (
                unit.cargo_used == 0
                and planetaries.closest_distance_to(unit) <= BASE_SIZE
                and self.bot.enemy_units.closer_than(7, unit).amount == 0
            )
        )
        for bunker in bunkers_to_salvage:
            bunker(AbilityId.SALVAGEEFFECT_SALVAGE)
    
    def reserve_bunkers(self):
        buildings_layer: BuildingLayer = self.bot.map.influence_maps.buildings
        for expansion in self.bot.expansions.taken:
            bunkers: Units = self.bot.structures(UnitTypeId.BUNKER)
            if (bunkers.closer_than(12, expansion.position).amount >= 1):
                continue
            bunker_position: Point2 = expansion.bunker_position
            if (bunker_position is None):  # CC not yet reserved, skip this frame
                continue
            if (bunker_position not in buildings_layer.reservations):
                buildings_layer.reserve_bunker(bunker_position)
    
    async def find_land_position(self, building: Unit):
        possible_land_positions_offset = sorted(
            (Point2((x, y)) for x in range(-10, 10) for y in range(-10, 10)),
            key=lambda point: point.x**2 + point.y**2,
        )
        offset_point: Point2 = Point2((-0.5, -0.5))
        possible_land_positions = (building.position.rounded + offset_point + p for p in possible_land_positions_offset)
        for target_land_position in possible_land_positions:
            land_and_addon_points: List[Point2] = self.building_land_positions(target_land_position)
            if all(await self.bot.can_place(UnitTypeId.SUPPLYDEPOT, land_and_addon_points)):
                print(building.name, " found a position to land")
                building(AbilityId.LAND, target_land_position)
                break

    def building_land_positions(self, sp_position: Point2) -> List[Point2]:
        """ Return all points that need to be checked when trying to land at a location where there is enough space to build an addon. Returns 13 points. """
        land_positions = [(sp_position + Point2((x, y))).rounded for x in range(-1, 2) for y in range(-1, 2)]
        return land_positions + points_to_build_addon(sp_position)
 
    
    def scv_build_progress(self, scv: Unit) -> float:
        if (not scv.is_constructing_scv):
            return 1
        building: Unit = self.bot.structures.closest_to(scv)
        return 1 if building.is_ready else building.build_progress
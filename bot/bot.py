from time import perf_counter
from typing import Awaitable, Callable, List, override
from bot.analytics.analytics import Analytics
from bot.army_composition.army_composition_manager import ArmyCompositionManager, get_composition_manager
from bot.buildings.builder import Builder
from bot.buildings.handler import BuildingsHandler
from bot.combat.anchors import Anchors
from bot.combat.select_orders import SelectOrders
from bot.debug import Debug
from bot.macro.bunker_mining import BunkerMining
from bot.macro.expansion_manager import Expansions, get_expansions
from bot.macro.macro import Macro
from bot.macro.map.map import MapData, get_map
from bot.macro.resources import Resources
from bot.scouting.ghost_units.manager import GhostUnitsManager, get_ghost_units
from bot.scouting.scouting import Scouting, get_scouting
from bot.strategy.build_order.manager import BuildOrderManager, get_build_order
from bot.strategy.handler import StrategyHandler, get_strategy
from bot.strategy.strategy_types import Situation
from bot.superbot import Superbot
from bot.technology.search import Search
from bot.units.trainer import Trainer
from bot.strategy.build_order.addon_swap import AddonSwapManager
from bot.utils.matchup import Matchup, get_matchup
from bot.utils.step_profiler import StepProfiler
from sc2.bot_ai import Race
from sc2.data import ActionResult, Result
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.unit import Unit
from sc2.units import Units
from .utils.unit_tags import zerg_townhalls, creep

VERSION: str = "16.5.0"

class WickedBot(Superbot):
    NAME: str = "WickedBot"
    RACE: Race = Race.Terran # type: ignore
    builder: Builder
    buildings: BuildingsHandler
    search: Search
    combat: SelectOrders
    trainer: Trainer
    macro: Macro
    debug: Debug
    structures_memory: Units
    analytics: Analytics
    opponent_random: bool = False
    tag_to_update: bool = False

    def __init__(self) -> None:
        super().__init__()
        self.raw_affects_selection = False
        self.enable_feature_layer = False
        self.builder = Builder(self)
        self.buildings = BuildingsHandler(self)
        self.addon_swap = AddonSwapManager(self)
        self.anchors = Anchors(self)
        self.search = Search(self)
        self.combat = SelectOrders(self)
        self.trainer = Trainer(self, self.combat)
        self.macro = Macro(self)
        self.debug = Debug(self)
        self.analytics = Analytics(self)
        self.structures_memory: Units = Units([], self)
        self.profiler: StepProfiler = StepProfiler()

    @property
    @override
    def matchup(self) -> Matchup:
        matchup: Matchup = get_matchup(self)
        if (matchup == Matchup.TvR):
            self.opponent_random = True
        if (self.opponent_random == True and matchup != Matchup.TvR):
            self.tag_to_update = True
            self.opponent_random = False
        return matchup
    
    @property
    @override
    def expansions(self) -> Expansions:
        return get_expansions(self)
    
    @property
    @override
    def map(self) -> MapData:
        return get_map(self)

    @property
    @override
    def scouting(self) -> Scouting:
        return get_scouting(self)

    @property
    @override
    def strategy(self) -> StrategyHandler:
        return get_strategy(self)

    @property
    @override
    def composition_manager(self) -> ArmyCompositionManager:
        return get_composition_manager(self)

    @property
    @override
    def build_order(self) -> BuildOrderManager:
        return get_build_order(self)

    @property
    @override
    def ghost_units(self) -> GhostUnitsManager:
        return get_ghost_units(self)

    @property
    @override
    def bunker_mining(self) -> BunkerMining:
        return self.macro.bunker_mining

    @override
    async def on_start(self):
        """
        This code runs once at the start of the game
        Do things here before the game starts
        """

        print(f'Game started, version {VERSION}')
        await self.macro.split_workers()

    @property
    def should_build_cc(self) -> bool:
        # priority for a CC if bases are saturated
        are_bases_saturated: bool = self.expansions.taken.are_saturated
        has_additional_townhalls: bool = self.townhalls.amount > self.expansions.taken.ready.amount
        
        return (
            self.build_order.build.is_completed
            and self.scouting.situation == Situation.STABLE
            and are_bases_saturated
            and not has_additional_townhalls
        )

    async def debug_setup(self):
            # await self.client.debug_fast_build()
            # await self.client.debug_all_resources()
            # await self.client.debug_show_map()
            await self.client.debug_control_enemy()
            # await self.client.debug_upgrade()
            # await self.client.debug_create_unit([[UnitTypeId.REAPER, 3, self.townhalls.random.position, 1]])
            # await self.client.debug_create_unit([[UnitTypeId.MARINE, 4, self.townhalls.random.position, 1]])
            # await self.client.debug_create_unit([[UnitTypeId.MEDIVAC, 1, self.townhalls.random.position, 1]])
            # await self.client.debug_create_unit([[UnitTypeId.GHOST, 20, self._game_info.map_center.towards(self.townhalls.random.position, 3), 1]])
            # await self.client.debug_create_unit([[UnitTypeId.ROACH, 14, self._game_info.map_center.towards(self.enemy_start_locations[0], 1.5), 2]])
            # await self.client.debug_create_unit([[UnitTypeId.ROACH, 6, self._game_info.map_center.towards(self.enemy_start_locations[0], 2), 2]])
            # await self.client.debug_create_unit([[UnitTypeId.QUEEN, 2, self._game_info.map_center.towards(self.enemy_start_locations[0], 2.5), 2]])
    
    async def debug_step(self, iteration: int, step_time: float):
        await self.debug.drop_path()
        # await self.debug.unscouted_b2()
        # await self.debug.colorize_bunkers()
        # await self.debug.placement_grid()
        # await self.debug.pathing_grid()
        # await self.debug.building_grid()
        # await self.macro.debug_bases_threat()
        # await self.debug.bases_content()
        # await self.debug.bases_bunkers()
        # self.debug.bunker_data()
        # await self.debug.bases_distance()
        # await self.debug.selection()
        # self.debug.type_id()
        # self.debug.weapon_cooldown()
        # self.debug.orders()
        # self.debug.buffs()
        # self.debug.upgrades()
        # self.debug.target_scores(self.combat.execute.micro)
        self.debug.engagement_modes(self.combat.execute.micro)
        # self.debug.wall()
        # self.debug.height()
        # self.debug.building()
        # await self.debug.invisible_units()
        # await self.debug.loaded_stuff(iteration)
        # await self.debug.bunker_positions()
        # await self.debug.wall_placement()
        # self.debug.log_ability()
        # self.debug.full_composition(iteration)
        # self.debug.effects()
        # self.debug.danger_map()
        self.debug.free_bases()
        # self.debug.order_progress()
        # self.debug.danger_trajectories()
        # self.debug.invisible_units()
        # self.debug.tag()
        # self.debug.radius()
        # self.debug.addon_position()
        # self.debug.range()
        # self.debug.creep_map()
        # self.debug.unit_type()
        # self.debug.detection_map()
        # self.macro.supply_block_update()
        # self.debug.changelings()
        # self.debug.enemy_composition()
        # self.debug.burrowed_units()
        self.debug.ghost_units()
        self.debug.anchors()
        # self.debug.bunker_mining(self.macro.bunker_mining)
        await self.combat.debug_army_orders()
        await self.combat.debug_drop_target()
        await self.combat.debug_formations()
        await self.debug.chat_commands()
        await self.debug.build_order()
        self.debug.build_order_trace()  # TEMP: concussive / factory investigation
        self.debug.composition_manager()
        self.debug.composition_priorities()
        self.debug.search_priorities()
        self.client.debug_text_screen(
            f'Step Time: {step_time*1000:.2f} ms',
            (0.01, 0.01),
        )
    
    @override
    async def on_step(self, iteration: int):
        """
        This code runs continually throughout the game
        Populate this function with whatever your bot should do!
        """
        if (iteration < 1):
            return
        # General Game Stuff
        if (iteration == 1):
            await self.greetings()
            await self.expansions.set_expansion_list()
            self.map.initialize()
            await self.macro.speed_mining.start()
            self.map.influence_maps.init_influence_maps()
            # the previous game must be in the history before using it to select the build
            self.analytics.recover_crashed_match()
            self.build_order.select_build(self.matchup)
            await self.tag_game()
            self.analytics.start_match()
            self.scouting.opponent_profile = self.analytics.opponent_profile()
            await self.analytics.announce_stats()
            if (not self.is_ladder):
                await self.debug_setup()

        start_time: float = perf_counter()
        profiler: StepProfiler = self.profiler
        profiler.start()
        self.log_action_errors()
        await self.check_surrend_condition()
        # Update random tag
        if (self.tag_to_update):
            await self.tag_game()
        
        # Update Building grid and last known enemy positions
        self.structures_memory = self.structures.copy()
        self.expansions.update_scout_status()
        self.map.influence_maps.update()
        self.ghost_units.update_ghost_units()
        self.buildings.update_townhall_upgrades()
        profiler.mark('update_maps')
        
        # General Worker management
        await self.macro.speed_mining.execute()
        await self.macro.bunker_mining.execute()
        await self.macro.gas_test.execute()
        await self.macro.distribute_workers(iteration)
        await self.macro.mule_idle()
        await self.macro.unbug_workers()
        profiler.mark('workers')
        
        # Assement of the situation
        self.scouting.detect_enemy_army()
        self.scouting.detect_enemy_workers()
        self.scouting.detect_enemy_buildings()
        await self.scouting.detect_enemy_upgrades()
        await self.strategy.update_situation()
        self.analytics.record_situation()
        await self.macro.update_threat_level()
        self.composition_manager.update_composition()
        self.composition_manager.log_composition()
        profiler.mark('situation')
        
        # Specific Townhall/Worker Management & Strategy updates
        await self.macro.townhalls_response_to_threat()
        await self.macro.workers_response_to_threat()
        await self.strategy.cheese_response()
        await self.buildings.repair_buildings()
        await self.buildings.cancel_buildings()
        await self.buildings.cancel_bunkers()
        await self.buildings.finish_construction()
        await self.builder.supply_depot.move_worker_first()
        await self.builder.command_center.move_worker_expand()
        await self.scouting.scout_proxy_and_cheese()
        profiler.mark('strategy')

        # Control buildings
        self.buildings.reserve_bunkers()
        await self.buildings.scan()
        await self.buildings.drop_mules()
        await self.buildings.handle_supplies()
        await self.buildings.rally_points()
        await self.buildings.lift_townhalls()
        await self.buildings.land_townhalls()
        profiler.mark('buildings')
        self.addon_swap.on_step()
        profiler.mark('addon_swap')
        await self.buildings.reposition_buildings()
        profiler.mark('reposition_buildings')
        await self.buildings.salvage_bunkers()
        profiler.mark('salvage_bunkers')
        
        # Control Attacking Units
        await self.combat.select_orders(iteration)
        profiler.mark('combat.select_orders')
        await self.combat.execute_orders()
        profiler.mark('combat.execute_orders')
        await self.combat.bunker_micro.handle_bunkers()
        await self.combat.planetary_micro.handle_planetary_fortresses()
        profiler.mark('combat.misc')

        
        # Spend Money
        money_spenders: List[Callable[[Resources], Awaitable[Resources]]] = []
        

        money_spenders.extend([
            # basic economy
            self.builder.orbital_command.upgrade,
            self.builder.supply_depot.build,
            self.trainer.scv.train,
            self.builder.refinery.build,
        ])
        
        profiler.mark('spend.should_build_cc')
        should_build_cc: bool = self.should_build_cc
        if (should_build_cc):
            money_spenders.extend([
                self.builder.command_center.build
            ])
        
        money_spenders.extend([
            # add ons
            self.builder.barracks_techlab.build,
            self.builder.barracks_reactor.build,
            self.builder.factory_techlab.build,
            self.builder.factory_reactor.build,
            self.builder.starport_techlab.build,
            self.builder.starport_reactor.build,
        ])
        money_spenders.extend([
            # defense
            self.builder.planetary_fortress.upgrade,
            self.builder.bunker.build,
            self.builder.missile_turret.build,
        ])
        money_spenders.extend([
            # very important tech
            self.search.stimpack.search,
            self.search.combat_shield.search,
            self.search.magfield_accelerator.search,
            self.search.infantry_attack_level_1.search,
            self.search.infantry_armor_level_1.search,
            self.search.interference_maxtrix.search,
            self.search.concussive_shells.search,
            self.builder.armory.build,
            self.search.infantry_attack_level_2.search,
            self.search.infantry_armor_level_2.search,
            self.search.infantry_attack_level_3.search,
            self.search.infantry_armor_level_3.search,
            self.search.caduceus_reactor.search,
            self.search.banshee_cloak.search,
        ])
        # army
        money_spenders.append(self.trainer.train_army)
        money_spenders.extend([
            # advanced tech
            self.builder.ebay.build,
            self.builder.ghost_academy.build,
            self.search.blueflame.search,
        ])
        # mech upgrades, sorted by score
        money_spenders.extend(self.search.ordered_mech_upgrades)
        money_spenders.extend([
            # production buildings
            self.builder.starport.build,
            self.builder.factory.build,
            self.builder.barracks.build,
        ])
        money_spenders.extend([
            # late game tech
            self.builder.fusion_core.build,
            self.search.building_armor.search,
            self.search.building_range.search,
        ])
        money_spenders.extend([
            # expands
            self.builder.command_center.build,
        ])
        
        resources: Resources = Resources.from_tuples(
            (self.minerals, False),
            (self.vespene, False)
        )
        profiler.mark('spend.setup')

        for money_spender in money_spenders:
            if (resources.is_short_both):
                break
            resources = await money_spender(resources)
            profiler.mark(f'spend.{type(getattr(money_spender, "__self__", money_spender)).__name__}')


        end_time: float = perf_counter()
        profiler.mark('spend')

        # Debug stuff
        if (not self.is_ladder):
            await self.debug_step(iteration, end_time - start_time)
            profiler.mark('debug')
        profiler.end(iteration, self.time)
        
                    
    def log_action_errors(self) -> None:
        """Log every order rejected by the game during the previous step."""
        # current observation only: state.action_errors also repeats the previous frame's errors
        for error in self.state.response_observation.action_errors:
            unit: Unit | None = self.all_units.find_by_tag(error.unit_tag)
            unit_name: str = unit.type_id.name if unit is not None else "unknown"
            print(f"[ActionError] [{self.time_formatted}] {unit_name} (tag={error.unit_tag}) — {AbilityId(error.ability_id).name} rejected: {ActionResult(error.result).name}")

    async def check_surrend_condition(self):
        landed_buildings: Units = self.structures.filter(lambda unit: unit.is_flying == False)
        if (landed_buildings.amount == 0):
            await self.client.chat_send("gg !", False)
            await self.client.leave()

    async def greetings(self):
        await self.client.chat_send("Good Luck & Have fun !", False)
        await self.client.chat_send(f'I am Wickedbot by WickedFridge (v{VERSION})', False)
    
    async def tag_game(self):
        await self.client.chat_send(f'Tag:{self.matchup}', False)
        print(f'Matchup : {self.matchup}')
        await self.build_order.announce_build()
        self.analytics.update_opponent_race(self.matchup)
        self.tag_to_update = False

    @override
    async def on_unit_took_damage(self, unit: Unit, amount_damage_taken: int):
        pass
    
    @override
    async def on_unit_destroyed(self, unit_tag: int):
        self.addon_swap.on_unit_destroyed(unit_tag)
        self.macro.bunker_mining.on_unit_destroyed(unit_tag)
        if (unit_tag in self.scouting.known_enemy_buildings.tags):
            destroyed_building: Unit = self.scouting.known_enemy_buildings.by_tag(unit_tag)
            if (destroyed_building.type_id in zerg_townhalls or destroyed_building.type_id in creep):
                self.map.influence_maps.creep.detect_destroyed_tumor(destroyed_building)
                print("killed creep tumor")
        self.scouting.unit_died(unit_tag)
        if (unit_tag in self.structures_memory.tags):
            print('structure destroyed - Removing it from grid')
            dead_structure: Unit = self.structures_memory.by_tag(unit_tag)
            self.map.influence_maps.buildings.on_building_destroyed(dead_structure)

    @override
    async def on_building_construction_started(self, unit):
        self.map.influence_maps.buildings.on_building_created(unit)

    @override
    async def on_end(self, result: Result):
        """
        This code runs once at the end of the game
        Do things here after the game ends
        """
        self.analytics.end_match(result)
        print("Game ended.")

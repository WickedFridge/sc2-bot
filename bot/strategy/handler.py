from __future__ import annotations
from typing import Callable, List, Optional, TYPE_CHECKING
from bot.macro.expansion import Expansion
from bot.macro.macro import BASE_SIZE
from bot.strategy.build_order.bo_names import BuildOrderName
from bot.strategy.build_order.build_order import BuildOrder
from bot.strategy.build_order.builds.defensive_reaction_builds.conservative_rax_expand import ConservativeRaxExpand
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_cyclone_tank import DefensiveCycloneTank
from bot.strategy.build_order.builds.macro_builds.macro_cyclone import MacroCyclone
from bot.strategy.build_order.builds.macro_builds.two_rax_reapers_kokabuild import TwoRaxReapersKokabuild
from bot.strategy.strategy_types import Priority, Situation, Strategy
from bot.utils.army import Army
from bot.utils.defend_worker_rush import buildings_missing_from_wall, wall_is_up
from bot.utils.matchup import Matchup
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.units import Units
from ..utils.unit_tags import tower_types, worker_types, townhalls, production, enemy_production, creep, upgrade_buildings

if TYPE_CHECKING:
    from bot.superbot import Superbot  # only imported for type hints

strategy: StrategyHandler | None = None

class StrategyHandler:
    bot: Superbot
    strategy: Strategy
    priorities: List[Priority]
    situation_history: List[Situation] = []
    last_reacted_situation: Optional[Situation] = None
    confirmed_cheese: Optional[Situation] = None
    confirmed_cheese_time: Optional[float] = None
    BASE_SIZE: int = 20
    CHEESE_MIN_DURATION: float = 10.0

    def __init__(self, bot: Superbot) -> None:
        self.bot = bot
        self.strategy = Strategy.MACRO_SAFE
        self.priorities = [
            Priority.ECONOMY,
            Priority.BUILD_DEFENSE,
            Priority.TECH,
            Priority.BUILD_ARMY
        ]
        self.cheese_exit_conditions: dict[Situation, Callable[[], bool]] = {
            Situation.CHEESE_PROXY_BUILDINGS: self._proxy_buildings_cleared,
            Situation.CHEESE_PROXY_RAX: lambda: self._proxy_buildings_cleared([UnitTypeId.BARRACKS]),
            Situation.CHEESE_CANNON_RUSH: lambda: self._proxy_buildings_cleared([UnitTypeId.PHOTONCANNON, UnitTypeId.PYLON]),
            Situation.CHEESE_BUNKER_RUSH: lambda: self._proxy_buildings_cleared([UnitTypeId.BUNKER]),
            Situation.CHEESE_WORKER_RUSH: self._enemy_workers_cleared,
            Situation.CHEESE_LING_DRONE: self._enemy_units_cleared,
            Situation.CHEESE_LING_FLOOD: self._enemy_units_cleared,
            Situation.CHEESE_MASS_MARINES: self._push_ended,
            Situation.CHEESE_3_GATES: self._push_ended,
            Situation.CHEESE_1_1_1: self._push_ended,
            Situation.CHEESE_ROACH_RUSH: self._push_ended,
            Situation.CHEESE_REAPER_RUSH: self._push_ended,
            Situation.CHEESE_IMMORTAL_BUST: self._push_ended,
            Situation.CHEESE_UNKNOWN: self._enemy_took_b2,
        }

    async def update_situation(self):
        new_situation: Situation = self.assess_situation()
        if (new_situation == self.bot.scouting.situation):
            return
        print(f'Situation update : {new_situation}')
        print(f'Situation history : {self.situation_history}')
        if (new_situation not in self.situation_history):
            await self.bot.client.chat_send(f'Situation update : {new_situation}', False)
        self.situation_history.append(new_situation)
        self.bot.scouting.situation = new_situation

    def assess_situation(self) -> Situation:
        # a confirmed cheese doesn't stop being true just because our production/army ratio changed later
        if (self.confirmed_cheese is not None and self._is_cheese_resolved(self.confirmed_cheese)):
            self.confirmed_cheese = None
            self.confirmed_cheese_time = None

        situation: Situation = self.detect_situation()
        # once a specific cheese has been identified, we shouldn't fall back to an unknown cheese
        if (situation == Situation.CHEESE_UNKNOWN and self._specific_cheese_identified()):
            situation = Situation.STABLE
        if (situation.is_cheese):
            if (situation != self.confirmed_cheese):
                self.confirmed_cheese_time = self.bot.time
            self.confirmed_cheese = situation

        if (self.confirmed_cheese is not None):
            return self.confirmed_cheese
        return situation

    def _specific_cheese_identified(self) -> bool:
        return any(
            situation.is_cheese and situation != Situation.CHEESE_UNKNOWN
            for situation in self.situation_history + [self.confirmed_cheese]
            if situation is not None
        )

    def _exit_condition_met(self, situation: Situation) -> bool:
        if (self._default_cheese_exit):
            return True
        specific_condition: Optional[Callable[[], bool]] = self.cheese_exit_conditions.get(situation)
        return specific_condition is not None and specific_condition()

    def _is_cheese_resolved(self, situation: Situation) -> bool:
        if (
            self.confirmed_cheese_time is not None
            and self.bot.time - self.confirmed_cheese_time < self.CHEESE_MIN_DURATION
        ):
            return False
        return self._exit_condition_met(situation)

    def _entry_blocked_by_exit(self, situation: Situation) -> bool:
        return situation in self.situation_history and self._is_cheese_resolved(situation)

    @property
    def _default_cheese_exit(self) -> bool:
        return (
            self.bot.expansions.taken.amount >= 3
            or self.bot.townhalls.amount >= 4
            or self.bot.time >= 600
            or self.bot.expansions.enemy_b3.is_enemy
            or self.bot.enemy_structures(upgrade_buildings).amount >= 2
            or (
                self.bot.structures(UnitTypeId.ORBITALCOMMAND).amount >= 3
                and self.bot.scouting.known_enemy_army.fighting_supply < 10
                and self.bot.stim_completed
            )
        
        )

    @property
    def _nearby_enemy_buildings(self) -> Units:
        main: Point2 = self.bot.expansions.main.position
        enemy_main: Point2 = self.bot.expansions.enemy_main.position
        return self.bot.enemy_structures.filter(
            lambda building: (
                building.type_id not in creep
                and building.distance_to(main) < building.distance_to(enemy_main)
            )
        )

    def _proxy_buildings_cleared(self, building_type: List[UnitTypeId] = []) -> bool:
        enemy_buildings: Units = (
            self._nearby_enemy_buildings(building_type)
            if len(building_type) >= 1
            else self._nearby_enemy_buildings
        )
        return enemy_buildings.amount == 0
    
    def _enemy_workers_cleared(self) -> bool:
        return self.bot.enemy_units.filter(
            lambda unit: (
                unit.type_id in worker_types
                and unit.distance_to(self.bot.expansions.main.position) * 2 < unit.distance_to(self.bot.expansions.enemy_main.position)
            )
        ).amount < 3
    
    def _enemy_units_cleared(self) -> bool:
        return self.bot.enemy_units.filter(
            lambda unit: (
                unit.distance_to(self.bot.expansions.main.position) * 2 < unit.distance_to(self.bot.expansions.enemy_main.position)
            )
        ).amount < 3
    
    def _push_ended(self) -> bool:
        return self.bot.scouting.known_enemy_army.supply == 0

    def _enemy_took_b2(self) -> bool:
        return self.bot.expansions.enemy_b2.is_enemy or self.bot.enemy_structures(townhalls).amount >= 2

    def detect_situation(self) -> Situation:
        # identify various early game cheese
        if (self.bot.expansions.taken.amount <= 2):
            tower_rush_situation: Optional[Situation] = self.detect_tower_rush()
            if (tower_rush_situation):
                return tower_rush_situation

            early_cheese_situation: Optional[Situation] = self.detect_early_cheese()
            if (early_cheese_situation):
                return early_cheese_situation
            
            techno_cheese_situation: Optional[Situation] = self.detect_techno_cheese()
            if (techno_cheese_situation):
                return techno_cheese_situation

        # enemy has more than twice our army supply (1.5 times once the build order is over)
        fighting_units: Units = self.bot.units.filter(lambda unit: unit.type_id not in worker_types)
        army: Army = Army(fighting_units, self.bot)
        enemy_supply: int = self.bot.scouting.known_enemy_army.fighting_supply
        OVER_POWERED_RATIO: float = 1.5 if self.bot.build_order.build.is_completed else 2
        BASIC_THRESHOLD: int = 6

        if (
            enemy_supply > BASIC_THRESHOLD
            and enemy_supply >= OVER_POWERED_RATIO * army.supply + 1
        ):
            return Situation.UNDER_ATTACK
        
        return Situation.STABLE
    
    def detect_early_cheese(self) -> Optional[Situation]:
        if (self.bot.structures(UnitTypeId.ORBITALCOMMAND).amount >= 2):
            return None
        
        main: Point2 = self.bot.expansions.main.position
        b2: Point2 = self.bot.expansions.b2.position
        enemy_main: Point2 = self.bot.expansions.enemy_main.position
        SAFETY_DISTANCE: int = 25

        menacing_enemy_units: Units = self.bot.enemy_units.filter(
            lambda unit: (
                unit.distance_to(main) < SAFETY_DISTANCE
                or unit.distance_to(b2) < SAFETY_DISTANCE
            )
        )

        proxy_buildings: Units = self._nearby_enemy_buildings

        close_workers: Units = self.bot.enemy_units.filter(
            lambda unit: (
                unit.type_id in worker_types
                and unit.distance_to(main) < unit.distance_to(enemy_main)
            )
        )
        
        # checked before proxy buildings: a worker pull (e.g. after a proxy gate) is the more urgent threat,
        # once it's cleared we fall back on the proxy situation if the buildings are still there
        if (
            close_workers.amount >= 3
            and not self._exit_condition_met(Situation.CHEESE_WORKER_RUSH)
        ):
            return Situation.CHEESE_WORKER_RUSH

        if (proxy_buildings.amount >= 1):
            for building in proxy_buildings:
                match (building.type_id):
                    case UnitTypeId.BARRACKS | UnitTypeId.BARRACKSTECHLAB | UnitTypeId.BARRACKSREACTOR:
                        if (not self._exit_condition_met(Situation.CHEESE_PROXY_RAX)):
                            return Situation.CHEESE_PROXY_RAX
                    case _:
                        pass
            if (not self._exit_condition_met(Situation.CHEESE_PROXY_BUILDINGS)):
                return Situation.CHEESE_PROXY_BUILDINGS

        # detect ling drone rush
        zerglings: Units = menacing_enemy_units(UnitTypeId.ZERGLING)
        drones: Units = menacing_enemy_units(UnitTypeId.DRONE)
        if (
            zerglings.amount >= 2
            and drones.amount >= 2
            and not self._exit_condition_met(Situation.CHEESE_LING_DRONE)
        ):
            return Situation.CHEESE_LING_DRONE
        
        # detect ling flood
        if (
            zerglings.amount >= 6
            and not self._exit_condition_met(Situation.CHEESE_LING_FLOOD)
        ):
            return Situation.CHEESE_LING_FLOOD
        
        reapers: Units = menacing_enemy_units(UnitTypeId.REAPER)
        # detect reaper rush
        if (
            reapers.amount >= 3
            and not self._exit_condition_met(Situation.CHEESE_REAPER_RUSH)
        ):
            return Situation.CHEESE_REAPER_RUSH

        # detect 1 base push
        # first 1 base marine
        if (
            not self._exit_condition_met(Situation.CHEESE_MASS_MARINES)
            and (
                self.bot.expansions.enemy_b2.is_free
                and self.bot.enemy_structures([UnitTypeId.BARRACKS, UnitTypeId.BARRACKSFLYING]).amount >= 3
            )
        ):
            return Situation.CHEESE_MASS_MARINES

        # 1/1/1
        if (
            not self._exit_condition_met(Situation.CHEESE_1_1_1)
            and (
                self.bot.expansions.enemy_b2.is_free
                and self.bot.enemy_structures(production).amount >= 3
            )
        ):
            return Situation.CHEESE_1_1_1

        # detect 3/4 gate push
        if (
            not self._exit_condition_met(Situation.CHEESE_3_GATES)
            and (
                self.bot.expansions.enemy_b2.is_free
                and self.bot.enemy_structures([UnitTypeId.GATEWAY, UnitTypeId.WARPGATE]).amount >= 3
            )
        ):
            return Situation.CHEESE_3_GATES

        # detect roach rush
        # enemy has roach tech and has either no B2
        # or we're not sure they have a b2 and it's before 3"30
        roach_tech: bool = UnitTypeId.ROACH in self.bot.scouting.possible_enemy_composition
        roach_tech_completed: bool = (
            self.bot.enemy_structures(UnitTypeId.ROACHWARREN).ready.amount >= 1 or 
            self.bot.enemy_units([UnitTypeId.ROACH, UnitTypeId.RAVAGER]).amount >= 1
        )
        if (
            roach_tech
            and not self._exit_condition_met(Situation.CHEESE_ROACH_RUSH)
            and (
                self.bot.expansions.enemy_b2.is_free
                or (roach_tech_completed and self.bot.time <= 160)
                or (
                    self.bot.time <= 210
                    and (
                        self.bot.enemy_units(UnitTypeId.ROACH).amount >= 4
                        or (
                            self.bot.expansions.enemy_b2.is_unknown
                            and not self.bot.expansions.enemy_b2.has_enemy_buildings_around
                        ) 
                    )
                )
            )
        ):
            return Situation.CHEESE_ROACH_RUSH
        
        return None

    def detect_techno_cheese(self) -> Optional[Situation]:
        # detect immortal bust
        # enemy has immortal tech and has either no B2
        # or we're not sure they have a b2 and it's before 3"30
        # or they have at least 2 immortals
        immortal_tech: bool = UnitTypeId.IMMORTAL in self.bot.scouting.possible_enemy_composition

        if (
            immortal_tech
            and not self._exit_condition_met(Situation.CHEESE_IMMORTAL_BUST)
            and (
                self.bot.time <= 180
                or self.bot.expansions.enemy_b2.is_free
                or (
                    self.bot.time <= 270
                    and (
                        self.bot.scouting.known_enemy_army.units(UnitTypeId.IMMORTAL).amount >= 1
                        or (
                            self.bot.expansions.enemy_b2.is_unknown
                            and not self.bot.expansions.enemy_b2.has_enemy_buildings_around
                        ) 
                    )
                )
            )
        ):
            return Situation.CHEESE_IMMORTAL_BUST
        
        skytoss_tech: bool = UnitTypeId.MOTHERSHIP in self.bot.scouting.possible_enemy_composition
        stargate_amount: int = self.bot.enemy_structures(UnitTypeId.STARGATE).amount
        if (
            not self._exit_condition_met(Situation.CHEESE_SKYTOSS)
            and (
                skytoss_tech
                or stargate_amount >= 2
                or (
                    stargate_amount == 1
                    and (
                        self.bot.expansions.enemy_b2.is_free
                        or (
                            self.bot.time <= 210
                            and (
                                self.bot.expansions.enemy_b2.is_unknown
                                and not self.bot.expansions.enemy_b2.has_enemy_buildings_around
                            ) 
                        )
                    )
                )
            ) 
        ):
            return Situation.CHEESE_SKYTOSS
        
        bc_tech: bool = UnitTypeId.BATTLECRUISER in self.bot.scouting.possible_enemy_composition
        if (
            bc_tech
            and not self._exit_condition_met(Situation.CHEESE_BATTLECRUISER)
            and (
                self.bot.expansions.enemy_b2.is_free
                or (
                    self.bot.time <= 210
                    or (
                        self.bot.expansions.enemy_b2.is_unknown
                        and not self.bot.expansions.enemy_b2.has_enemy_buildings_around
                    ) 
                )
            )
        ):
            return Situation.CHEESE_BATTLECRUISER

        # enemy has no b2 while our b3 is started
        # or enemy has way more production than us
        # or enemy has photon cannons in the main
        if (
            not self._exit_condition_met(Situation.CHEESE_UNKNOWN)
            and (
                (
                    self.bot.expansions.enemy_b2.is_free
                    and self.bot.time >= 160
                ) or (
                    self.bot.time >= 240
                    and self.bot.expansions.enemy_b2.is_unknown
                    and not self.bot.expansions.enemy_b2.has_enemy_buildings_around
                )
            )
            and (
                (
                    self.bot.townhalls.amount == 3
                    and self.bot.time >= 240
                )
                or (
                    self.bot.enemy_structures(enemy_production).amount >= 3
                    and self.bot.enemy_structures(enemy_production).amount >= 2 * self.bot.structures(production).amount
                )
                or (
                    self.bot.enemy_structures(UnitTypeId.PHOTONCANNON).amount >= 1
                    and self.bot.enemy_structures(UnitTypeId.PHOTONCANNON).closer_than(self.BASE_SIZE, self.bot.expansions.enemy_main.position).amount >= 1
                )
            )
        ):
            return Situation.CHEESE_UNKNOWN
        return None

    async def cheese_response(self):
        situation: Situation = self.bot.scouting.situation
        if (situation == self.last_reacted_situation):
            return
        previous_situation: Optional[Situation] = self.last_reacted_situation
        self.last_reacted_situation = situation

        defensive_response: Optional[BuildOrder] = self.bot.build_order.dispatcher.get_defensive_response(situation)
        if (defensive_response is not None and defensive_response.name != self.bot.build_order.build.name):
            await self.bot.build_order.switch_build(defensive_response, situation.name)
        
        # cancel incoming worker during worker rushes if we don't have enough to build a wall
        if (situation == Situation.CHEESE_WORKER_RUSH):
            if (
                not(wall_is_up(self.bot))
                and buildings_missing_from_wall(self.bot) >= self.bot.minerals / 100
                and self.bot.already_pending(UnitTypeId.SCV) >= 1
            ):
                townhalls_producing: Units = self.bot.townhalls.filter(lambda th: th.orders[0].ability.id == AbilityId.COMMANDCENTERTRAIN_SCV)
                for th in townhalls_producing:
                    th.stop()

        
        dont_cancel_b2_b3: bool = situation in [
            Situation.CHEESE_SKYTOSS,
            Situation.CHEESE_BATTLECRUISER,
            Situation.CHEESE_IMMORTAL_BUST,
            Situation.CHEESE_UNKNOWN,
        ]

        if (not situation.is_cheese or dont_cancel_b2_b3):
            return
        
        # cancel gas against Canon rush and Worker rush
        if (situation in [Situation.CHEESE_CANNON_RUSH, Situation.CHEESE_WORKER_RUSH]):
            if (self.bot.already_pending(UnitTypeId.REFINERY) > 0):
                refineries_in_progress: Units = self.bot.structures(UnitTypeId.REFINERY).not_ready
                for refinery in refineries_in_progress:
                    refinery(AbilityId.CANCEL_BUILDINPROGRESS)
                scv_building_refinery: Units = self.bot.workers.filter(
                    lambda worker: (
                        len(worker.orders) > 0
                        and worker.orders[0].ability.id == AbilityId.TERRANBUILD_REFINERY
                    )
                )
                for scv in scv_building_refinery:
                    scv.stop()

        # only cancel expansions/bunkers when entering a cheese, not when switching from one cheese to another
        # (e.g. proxy gate -> worker pull -> back to proxy gate), otherwise we'd cancel what we rebuilt in between
        if (previous_situation is not None and previous_situation.is_cheese):
            return

        # cancel B2/B3 and switch towards Conservative Expand, don't cancel indoor CCs
        expand_in_construction: Units = self.bot.townhalls.not_ready.filter(
            lambda th: (
                th.build_progress < 0.66
                and (
                    th.position == self.bot.expansions.b2.position
                    or self.bot.townhalls.amount >= 3
                )
            )
        )
        if (expand_in_construction):
            expand_in_construction.first(AbilityId.CANCEL_BUILDINPROGRESS)
        
        b2_bunker_in_construction: Units = self.bot.structures(UnitTypeId.BUNKER).filter(
            lambda bunker: bunker.build_progress < 0.5 and bunker.distance_to(self.bot.expansions.b2.position) < 10
        )
        fighting_units: Units = self.bot.units.filter(lambda unit: unit.type_id not in worker_types)
        fighting_army: Army = Army(fighting_units, self.bot)
        if (b2_bunker_in_construction and fighting_army.supply < 10 and self.bot.expansions.taken.amount < 2):
            b2_bunker_in_construction.first(AbilityId.CANCEL_BUILDINPROGRESS)

        worker_building_bunker: Units = self.bot.workers.filter(
            lambda worker: (
                len(worker.orders) > 0
                and worker.orders[0].ability.id == AbilityId.TERRANBUILD_BUNKER
                and worker.orders[0].target == self.bot.expansions.b2.bunker_position
            )
        )
        if (worker_building_bunker):
            worker_building_bunker.first.stop()
        
        
    
    def detect_tower_rush(self) -> Optional[Situation]:
        if (self.bot.townhalls.amount >= 3):
            return None
        # we only detect towers in the main and b2 as canon rush
        enemy_towers: Units = self.bot.enemy_structures.filter(
            lambda unit: (
                (unit.type_id in tower_types or unit.type_id == UnitTypeId.PYLON)
                and (
                    unit.distance_to(self.bot.expansions.b2.position) <= self.BASE_SIZE
                    or unit.distance_to(self.bot.expansions.main.position) <= self.BASE_SIZE
                )
            )
        )
        if (enemy_towers.amount >= 1):
            match(enemy_towers.first.type_id):
                case UnitTypeId.PYLON:
                    return Situation.CHEESE_CANNON_RUSH
                case UnitTypeId.PHOTONCANNON:
                    return Situation.CHEESE_CANNON_RUSH
                case UnitTypeId.BUNKER:
                    return Situation.CHEESE_BUNKER_RUSH
                case _:
                    return Situation.UNDER_ATTACK
                
def get_strategy(bot: Superbot) -> StrategyHandler:
    global strategy
    if (strategy is None):
        strategy = StrategyHandler(bot)
    return strategy
from __future__ import annotations
import math
import random
from typing import Any, Callable, Generator, List, Optional
from bot.macro.expansion import Expansion
from bot.macro.map.map import MapData, get_map
from sc2.bot_ai import BotAI
from sc2.cache import CachedClass, custom_cache_once_per_frame
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

expansions: Expansions | None = None

class Expansions(CachedClass):
    bot: BotAI
    expansions: List[Expansion]

    def __init__(self, bot: BotAI, expansions: Optional[List[Expansion]] = None) -> None:
        super().__init__(bot)
        self.expansions = expansions if expansions is not None else []

    def __iter__(self) -> Generator[Expansion, None, None]:
        return iter(self.expansions)

    def __getitem__(self, index: int) -> Expansion:
        return self.expansions[index]

    def __len__(self) -> int:
        return len(self.expansions)

    def add(self, expansion: Expansion) -> None:
        self.expansions.append(expansion)
    
    def take(self, amount: int) -> Expansions:
        if (amount >= self.amount):
            return self
        return Expansions(self.bot, self.expansions[:amount])
    
    def extended(self, expansion_list: List[Expansion]) -> Expansions:
        return Expansions(self.bot, self.expansions.copy() + expansion_list)
    
    def filter(self, pred: Callable[[Expansion], Any]) -> Expansions:
        return Expansions(self.bot, list(filter(pred, self)))
    
    def copy(self) -> Expansions:
        return Expansions(self.bot, self.expansions.copy())

    def sort(self, key: Optional[Callable[[Expansion], Any]] = None, reverse: bool = False) -> None:
        self.expansions.sort(key=key, reverse=reverse)
    
    def sorted(self, key: Optional[Callable[[Expansion], Any]] = None, reverse: bool = False) -> Expansions:
        # Return a new Expansions object with the list sorted, without mutating the original.
        sorted_expansions = sorted(self.expansions, key=key, reverse=reverse)
        return Expansions(self.bot, sorted_expansions)
    
    def sorted_by_oldest_scout(self) -> Expansions:
        return self.sorted(lambda expansion: expansion.last_scouted)
    
    def update_scout_status(self):
        for expansion in self.expansions:
            expansion.update_scout_status() 

    def with_same_height(self, position: Point2) -> Expansions:
        height: float = self.bot.get_terrain_height(position)
        return self.filter(lambda expansion: self.bot.get_terrain_height(expansion.position) == height)
    
    @property
    def amount(self) -> int:
        return self.expansions.__len__()
    
    @property
    def first(self) -> Expansion:
        return self.expansions[0]
    
    @property
    def last(self) -> Expansion:
        return self.expansions[self.amount -1]
    
    @property
    def amount_taken(self) -> int:
        expansion_count: int = 0
        for expansion in self.expansions:
            if (expansion.is_taken):
                expansion_count += 1
        return expansion_count
    
    @property
    def positions(self) -> List[Point2]:
        return [expansion.position for expansion in self.expansions]
    
    @custom_cache_once_per_frame
    def taken(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_taken == True)
    
    @custom_cache_once_per_frame
    def populated(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_populated == True)
    
    @custom_cache_once_per_frame
    def detecting(self) -> Expansions:
        return self.filter(lambda expansion: expansion.detects == True)
    
    @custom_cache_once_per_frame
    def not_detecting(self) -> Expansions:
        return self.filter(lambda expansion: expansion.detects == False)

    @custom_cache_once_per_frame
    def ready(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_ready == True)

    @custom_cache_once_per_frame
    def under_attack(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_safe == False)
    
    @custom_cache_once_per_frame
    def safe(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_safe == True)

    @custom_cache_once_per_frame
    def calm(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_calm == True)

    @custom_cache_once_per_frame
    def without_enemy(self) -> Expansions:
        return self.filter(lambda expansion: expansion.no_enemy_around == True)

    @custom_cache_once_per_frame
    def not_enemy(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_enemy == False)
    
    @custom_cache_once_per_frame
    def not_taken(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_taken == False)
    
    @custom_cache_once_per_frame
    def probably_free(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_probably_free == True)

    @custom_cache_once_per_frame
    def free(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_free == True)

    @custom_cache_once_per_frame
    def with_defensive_structure(self) -> Expansions:
        return self.filter(lambda expansion: expansion.has_defensive_structure == True)

    @custom_cache_once_per_frame
    def without_defensive_structure(self) -> Expansions:
        return self.filter(lambda expansion: expansion.has_defensive_structure == False)

    @custom_cache_once_per_frame
    def defended(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_defended == True)
    
    @custom_cache_once_per_frame
    def not_defended(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_defended == False)
    
    @custom_cache_once_per_frame
    def without_main(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_main == False)
    
    @custom_cache_once_per_frame
    def depleted(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_depleted == True)

    @custom_cache_once_per_frame
    def with_resources(self) -> Expansions:
        return self.filter(lambda expansion: expansion.is_depleted == False)

    @custom_cache_once_per_frame
    def are_saturated(self) -> bool:
        """
        True when the workers mining in these expansions reach the optimal amount (minus a margin of 5),
        based on the resources left in each base.
        Extra Orbitals (from the 3rd one) count as MULE equivalents, so saturation is reached sooner.
        """
        optimal_worker_count: float = sum(
            expansion.optimal_mineral_workers + expansion.optimal_vespene_workers
            for expansion in self.expansions
        )
        current_worker_count: int = sum(
            expansion.mineral_worker_count + expansion.vespene_worker_count
            for expansion in self.expansions
        )
        return current_worker_count + self.mule_worker_equivalent >= optimal_worker_count - 5

    @custom_cache_once_per_frame
    def bunker_mining_bunkers(self) -> Units:
        """Bunkers (in construction or ready) placed on a bunker mining position, excluded from salvage and bunker micro"""
        bunkers: List[Unit] = [
            expansion.bunker_mining_unit
            for expansion in self.expansions
            if expansion.bunker_mining_unit is not None
        ]
        return Units(bunkers, self.bot)

    def is_bunker_mining_position(self, position: Point2) -> bool:
        """The position is a bunker mining slot (bunker or build order target)"""
        return any(
            expansion.bunker_mining_position is not None
            and expansion.bunker_mining_position.distance_to(position) < 1
            for expansion in self.expansions
        )

    @custom_cache_once_per_frame
    def defense_bunkers(self) -> Units:
        """Bunkers (in construction or ready) that aren't bunker mining bunkers"""
        return self.bot.structures(UnitTypeId.BUNKER).tags_not_in(self.bunker_mining_bunkers.tags)

    @custom_cache_once_per_frame
    def bunker_build_order_targets(self) -> List[Point2]:
        """Targets of the SCVs on their way to build a bunker (not placed yet: target is still a position)"""
        return [
            order.target
            for worker in self.bot.workers
            for order in worker.orders
            if order.ability.id == AbilityId.TERRANBUILD_BUNKER and isinstance(order.target, Point2)
        ]

    @custom_cache_once_per_frame
    def pending_defense_bunker_orders(self) -> List[Point2]:
        """Bunker build order targets that aren't bunker mining slots"""
        return [
            target for target in self.bunker_build_order_targets
            if not self.is_bunker_mining_position(target)
        ]

    @custom_cache_once_per_frame
    def bunker_mining_to_build(self) -> Expansions:
        """Bases whose both refineries exist (in construction included) but without their mining bunker yet"""
        return self.filter(
            lambda expansion: (
                expansion.can_bunker_mine
                and expansion.bunker_mining_position is not None
                and expansion.bunker_mining_unit is None
                # a worker is already on its way to build it
                and not any(
                    target.distance_to(expansion.bunker_mining_position) < 1
                    for target in self.bunker_build_order_targets
                )
                and self.bot.gas_buildings.closer_than(10, expansion.position).amount == 2
                # don't build it back once salvaged
                and expansion.vespene_geysers.filter(lambda geyser: geyser.has_vespene).amount >= 1
            )
        )

    @custom_cache_once_per_frame
    def bunker_mining_to_salvage(self) -> Units:
        """Mining bunkers of bases whose both refineries are empty"""
        bunkers: List[Unit] = [
            expansion.bunker_mining_unit
            for expansion in self.expansions
            if (
                expansion.bunker_mining_unit is not None
                and expansion.vespene_geysers.filter(lambda geyser: geyser.has_vespene).amount == 0
            )
        ]
        return Units(bunkers, self.bot)

    @custom_cache_once_per_frame
    def bunker_mining_ready(self) -> Expansions:
        # refineries are already filtered on ready + vespene left
        return self.filter(
            lambda expansion: (
                expansion.can_bunker_mine
                and expansion.is_ready
                and expansion.refineries.amount == 2
                and expansion.bunker_mining_unit is not None
                and expansion.bunker_mining_unit.is_ready
            )
        )
        
    @property
    def mule_worker_equivalent(self) -> float:
        """
        SCV equivalent of the MULEs provided by our extra Orbitals:
        each Orbital from the 3rd one counts as 0.7 MULE, each MULE as 4 SCVs
        """
        orbital_amount: int = self.bot.townhalls([UnitTypeId.ORBITALCOMMAND, UnitTypeId.ORBITALCOMMANDFLYING]).ready.amount
        extra_orbital_amount: int = max(0, orbital_amount - 2)
        return extra_orbital_amount * 0.7 * 4
    
    @property
    def random(self) -> Optional[Expansion]:
        if (len(self.expansions) == 0):
            return None
        return random.choice(self.expansions)
    
    @property
    def ccs(self) -> Units:
        return Units([expansion.cc for expansion in self.expansions if expansion.cc is not None], self.bot)
    
    @property
    def main(self) -> Expansion:
        return self.expansions[0]
    
    @property
    def b2(self) -> Expansion:
        return self.expansions[1]

    @property
    def b3(self) -> Expansion:
        return self.expansions[2]

    @property
    def b4(self) -> Expansion:
        return self.expansions[3]
    
    @property
    def enemy_main(self) -> Optional[Expansion]:
        return self.expansions[self.expansions.__len__() - 1]
    
    @property
    def enemy_b2(self) -> Optional[Expansion]:
        return self.expansions[self.expansions.__len__() - 2]
    
    @property
    def enemy_b3(self) -> Optional[Expansion]:
        return self.expansions[self.expansions.__len__() - 3]

    @property
    def enemy_b4(self) -> Optional[Expansion]:
        return self.expansions[self.expansions.__len__() - 4]
    
    @property
    def enemy_bases(self) -> Optional[Expansions]:
        return self.filter(lambda expansion: expansion.is_enemy == True)

    @custom_cache_once_per_frame
    def potential_enemy_bases(self) -> Optional[Expansions]:
        # every 3 min of game, assume another base is taken if not scouted
        
        if (self.bot.time / 60 >= 3):
            if (self.enemy_b2.is_unknown):
                self.enemy_b2._potentially_enemy = True
        
        # add b3 + b4 at the same time because we're not sure which base they'll take
        if (self.bot.time / 60 >= 6):
            if (self.enemy_b3.is_unknown):
                self.enemy_b3._potentially_enemy = True
            if (self.enemy_b4.is_unknown):
                self.enemy_b4._potentially_enemy = True
        
        potential_bases: Expansions = self.filter(lambda expansion: expansion.is_potentially_enemy)
        return self.enemy_bases.extended(potential_bases.expansions)
    
    @property
    def last_taken(self) -> Optional[Expansion]:
        taken_expansions: Expansions = self.taken
        if (taken_expansions.amount == 0):
            return None
        return taken_expansions.expansions[taken_expansions.amount - 1]
    
    
    @property
    def next(self) -> Expansion:
        if (len(self.not_taken) >= 1):
            return self.not_taken[0]
        return self.last_taken

    @property
    def townhalls(self) -> Units:
        return Units([expansion.cc for expansion in self.taken.expansions], self.bot)
    
    @custom_cache_once_per_frame
    def mineral_fields(self) -> Units:
        mineral_fields: List[Units] = []
        for expansion in self.taken.expansions:
            for mineral_field in expansion.mineral_fields:
                mineral_fields.append(mineral_field)
        return Units(mineral_fields, self.bot)

    @custom_cache_once_per_frame
    def vespene_geysers(self) -> Units:
        vespene_geysers: List[Units] = []
        for expansion in self.taken.expansions:
            for vespene_geyser in expansion.vespene_geysers:
                vespene_geysers.append(vespene_geyser)
        return Units(vespene_geysers, self.bot)

    @property
    def minerals(self) -> int:
        return sum(expansion.minerals for expansion in self.expansions)

    @property
    def vespene(self) -> int:
        return sum(expansion.vespene for expansion in self.expansions)

    @custom_cache_once_per_frame
    def oldest_scout(self) -> Expansion:
        return self.sorted_by_oldest_scout().first
    
    @custom_cache_once_per_frame
    def townhalls_not_on_slot(self) -> Units:
        return self.bot.townhalls.filter(lambda townhall: townhall.position not in self.positions)

    def closest_to(self, unit: Unit | Point2) -> Expansion:
        expansions: List[Expansion] = self.expansions.copy()
        expansions.sort(key = lambda expo: expo.position.distance_to(unit))
        return expansions[0]

    async def set_expansion_list(self):
        expansions: List[Expansion] = []
        for location in self.bot.expansion_locations_list:
            player_start: Point2 = self.bot.game_info.player_start_location
            enemy_start: Point2 = self.bot.enemy_start_locations[0]
            d = await self.bot.client.query_pathing(player_start, location)
            enemy_d = await self.bot.client.query_pathing(enemy_start, location)
            if (d is None or enemy_d is None):
                continue
            expansions.append(Expansion(self.bot, location, d - enemy_d))
        expansions.append(Expansion(self.bot, player_start, -math.inf))
        expansions.append(Expansion(self.bot, enemy_start, math.inf))
        expansions.sort(key = lambda expansion: expansion.distance_from_main)
        
        self.expansions = expansions

def get_expansions(bot: BotAI) -> Expansions:
    global expansions
    if (expansions is None):
        expansions = Expansions(bot)
    return expansions
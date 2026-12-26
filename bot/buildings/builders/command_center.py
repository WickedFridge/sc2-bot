import random
from typing import List, Optional, override
from bot.buildings.building import Building
from bot.macro.expansion import Expansion
from bot.macro.expansion_manager import Expansions
from bot.strategy.build_order.bo_names import BuildOrderName
from bot.utils.matchup import Matchup
from sc2.cache import custom_cache_once_per_frame
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units


class CommandCenter(Building):
    def __init__(self, build):
        super().__init__(build)
        self.unitId = UnitTypeId.COMMANDCENTER
        self.name = "Command Center"
        self.radius = 2.5
        self.worker_building_expand_tag: Optional[int] = None

    @property
    def max_pending(self) -> int:
        max: int = 2
        if (self.bot.minerals >= 800):
            max += 1
        if (self.bot.minerals >= 1200):
            max += 1
        return max;
    
    @property
    @override
    def override_conditions(self) -> bool:
        return (
            self.custom_conditions 
            and self.bot.minerals >= 600
        )
    
    @property
    @override
    def custom_conditions(self) -> bool:
        base_count: int = self.bot.expansions.amount
        townhall_amount: int = self.bot.townhalls.amount

        match(townhall_amount):
            # build order handles that
            case 0 | 1 | 2:
                return True
            case _:
                return (
                    townhall_amount <= base_count + 3 and
                    self.pending_amount < self.max_pending
                    # no calm spot: don't build (and don't book the money)
                    and self.late_game_position is not None
                )

    @custom_cache_once_per_frame
    def late_game_position(self) -> Optional[Point2]:
        """
        Spot for an extra CC (3+ townhalls), next to a safe and calm base, then flown to its slot.
        Computed once per frame so the conditions and the placement agree. None if no base is calm.
        """
        cc_position: Point2 = self.bot.expansions.next.position
        # a high HP PF counts as safe even while attacked: calm rules those out with the danger map
        calm_expansions: Expansions = self.bot.expansions.taken.safe.calm
        are_bases_saturated: bool = self.bot.expansions.taken.are_saturated

        if (calm_expansions.amount > 1):
            if (are_bases_saturated):
                return calm_expansions.closest_to(cc_position).position.towards(cc_position, random.randrange(2, 5))
            min_range: int = 0 if self.bot.townhalls.amount < 4 else 1
            return calm_expansions.sorted(
                lambda expansion: self.bot.townhalls.closer_than(15, expansion.position).amount
            )[random.randrange(min_range, min(2, calm_expansions.amount))].position.towards_with_random_angle(cc_position, random.randrange(2, 5))
        main: Expansion = self.bot.expansions.main
        if (main.is_calm):
            return main.position
        return None

    @property
    @override
    def position(self) -> Optional[Point2]:
        townhall_amount: int = self.bot.townhalls.amount
        cc_position: Point2 = self.bot.expansions.next.position
        next_expansion: Expansion = self.bot.expansions.next
        near_cc_position: Point2 = self.bot.expansions.main.position.towards_with_random_angle(cc_position, random.randrange(2, 5))

        match (townhall_amount):
            case 0:
                return self.bot.expansions.main.position
            case 1:
                if (
                    self.bot.build_order.build.in_base_cc
                    or not next_expansion.is_safe
                ):
                    return near_cc_position
                return next_expansion.position
            case 2:
                return near_cc_position
            case _:
                return self.late_game_position
    
    async def move_worker_expand(self):
        # move SCV for first expand
        if (self.bot.time >= 180 or self.bot.townhalls.amount >= 2):
            return
        reaper_expand_builds: List[BuildOrderName] = [
            BuildOrderName.KOKA_BUILD,
            BuildOrderName.MACRO_CYCLONE,
            BuildOrderName.GREEDY_2_2_TIMING,
            BuildOrderName.BANSHEESEBURGER,
            BuildOrderName.CYCLONE_3_RAVEN,
        ]
        main: Expansion = self.bot.expansions.main
        natural: Expansion = self.bot.expansions.b2
        if (self.bot.build_order.build.name in reaper_expand_builds):
            rax_builder: Units = self.bot.workers.filter(
                lambda unit: (
                    len(unit.orders) == 1
                    and unit.orders[0].ability.id == AbilityId.TERRANBUILD_BARRACKS
                )
            )
            if (rax_builder.amount == 0):
                return
            print("queue gather command for expand")
            mineral_field: Unit = natural.mineral_fields.random
            rax_builder.first.gather(mineral_field, True)
        elif (self.bot.build_order.build.name == BuildOrderName.CC_FIRST_TWO_RAX):
            b2: Point2 = natural.position
            supply_builder: Units = self.bot.workers.filter(
                lambda unit: (
                    len(unit.orders) == 1
                    and unit.orders[0].ability.id == AbilityId.TERRANBUILD_SUPPLYDEPOT
                )
            )
            if (supply_builder.amount == 0):
                return
            print("queue gather command for expand")
            mineral_field: Unit = natural.mineral_fields.random
            supply_builder.first.gather(mineral_field, True)
            supply_builder.first.move(b2, True)
            supply_builder.first.patrol(b2.towards(main.position), True)
        elif (
            UnitTypeId.COMMANDCENTER in self.bot.build_order.build.pending_ids
            and not self.bot.build_order.build.in_base_cc
            and self.bot.minerals >= 320
        ):
            if (self.worker_building_expand_tag is not None):
                return
            closest_worker: Unit = self.bot.workers.filter(
                lambda worker: worker.is_gathering and not worker.is_carrying_resource
            ).closest_to(natural.position)
            print("move worker towards expand")
            self.worker_building_expand_tag = closest_worker.tag
            closest_worker.move(natural.position)
            closest_worker.patrol(natural.position.towards(main.position, 2), True)
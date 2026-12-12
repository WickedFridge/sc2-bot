from __future__ import annotations

from typing import TYPE_CHECKING, override

from bot.army_composition.composition import Composition
from bot.strategy.build_order.addon_swap import AddonSwap
from bot.strategy.build_order.addon_swap.detach_swap import AddonDetachSwap
from bot.strategy.build_order.bo_names import BuildOrderName
from bot.strategy.build_order.build_order import BuildOrder
from bot.strategy.build_order.build_order_step import BuildOrderStep
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_cyclone_tank import DefensiveCycloneTank
from bot.strategy.build_order.builds.macro_build import MacroBuild
from bot.strategy.build_order.builds.macro_builds.bansheeseburger import Bansheeseburger
from bot.strategy.strategy_types import Situation
if TYPE_CHECKING:
    from bot.superbot import Superbot
from bot.strategy.build_order.production_queue import ProductionQueue
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId

# Build origin
# Clem vs Reynor
# Big gabe XperionCraft 3 Finals, game 4
# https://youtu.be/xwjKSOqq10s?si=R7U2CDLfLFwbONGY&t=2759

class Greedy22Timing(MacroBuild):
    name: BuildOrderName = BuildOrderName.GREEDY_2_2_TIMING

    def __init__(self, bot: Superbot):
        super().__init__(bot)
        self.default_defensive_response = DefensiveCycloneTank(bot)
        self.defensive_responses[Situation.CHEESE_ROACH_RUSH] = Bansheeseburger(bot)
        
        self.steps = [
            BuildOrderStep(bot, self, 'rax', UnitTypeId.BARRACKS),
            BuildOrderStep(bot, self, 'gas', UnitTypeId.REFINERY, requirements=[(UnitTypeId.BARRACKS, 1, False)], workers=15),
            BuildOrderStep(bot, self, 'expand', UnitTypeId.COMMANDCENTER, target_count=2, requirements=[(UnitTypeId.ORBITALCOMMAND, 1, False)]),
            BuildOrderStep(bot, self, 'facto', UnitTypeId.FACTORY, army_supply=2, townhalls=2),
            BuildOrderStep(bot, self, 'reactor', UnitTypeId.BARRACKSREACTOR, requirements=[(UnitTypeId.FACTORY, 1, False)]),
            BuildOrderStep(bot, self, '3rd CC', UnitTypeId.COMMANDCENTER, target_count=3, requirements=[(UnitTypeId.BARRACKSREACTOR, 1, False)]),
            BuildOrderStep(bot, self, '2 Ebays', UnitTypeId.ENGINEERINGBAY, target_count=2, townhalls=3, units_produced_required=[(UnitTypeId.HELLION, 2)]),
            BuildOrderStep(bot, self, 'techlab', UnitTypeId.BARRACKSTECHLAB, requirements=[(UnitTypeId.ENGINEERINGBAY, 2, False)]),
            BuildOrderStep(bot, self, 'gas #2', UnitTypeId.REFINERY, target_count=2, workers=28),
            BuildOrderStep(bot, self, '+1 atk', UpgradeId.TERRANINFANTRYWEAPONSLEVEL1, requirements=[(UnitTypeId.ENGINEERINGBAY, 1, True)]),
            BuildOrderStep(bot, self, '+1 def', UpgradeId.TERRANINFANTRYARMORSLEVEL1, requirements=[(UnitTypeId.ENGINEERINGBAY, 2, True)]),
            BuildOrderStep(bot, self, 'Rax 2', UnitTypeId.BARRACKS, target_count=2, requirements=[(UnitTypeId.ENGINEERINGBAY, 2, True)]),
            BuildOrderStep(bot, self, 'Rax 3', UnitTypeId.BARRACKS, target_count=3, upgrades_required=[UpgradeId.TERRANINFANTRYARMORSLEVEL1]),
            BuildOrderStep(bot, self, 'stim', UpgradeId.STIMPACK, requirements=[(UnitTypeId.BARRACKS, 3, False)]),
            BuildOrderStep(bot, self, 'Reactor #2 (from facto)', UnitTypeId.FACTORYREACTOR, target_count=2, requirements=[(UnitTypeId.BARRACKS, 3, False)]),
            BuildOrderStep(bot, self, 'gas #3', UnitTypeId.REFINERY, target_count=3, upgrades_required=[UpgradeId.STIMPACK], workers=35),
            BuildOrderStep(bot, self, 'gas #4', UnitTypeId.REFINERY, target_count=4, upgrades_required=[UpgradeId.STIMPACK], workers=42),
            BuildOrderStep(bot, self, 'starport', UnitTypeId.STARPORT, requirements=[(UnitTypeId.BARRACKS, 3, True)]),
            BuildOrderStep(bot, self, 'Reactor #3 (from facto)', UnitTypeId.FACTORYREACTOR, target_count=3, requirements=[(UnitTypeId.STARPORT, 1, False)]),
            BuildOrderStep(bot, self, 'Armory', UnitTypeId.ARMORY, target_count=1, requirements=[(UnitTypeId.REACTOR, 3, False), (UnitTypeId.STARPORT, 1, False)]),
            BuildOrderStep(bot, self, 'facto techlab', UnitTypeId.FACTORYTECHLAB, target_count=2, requirements=[(UnitTypeId.ARMORY, 1, False)]),
        ]

        self.production_queues = [
            ProductionQueue(
                bot,
                UnitTypeId.BARRACKS,
                [(UnitTypeId.REAPER, 1), (UnitTypeId.MARINE, 1)],
                hold_until=lambda: self.bot.structures(UnitTypeId.BARRACKSTECHLAB).amount >= 1,
                hold_composition={ UnitTypeId.MARINE: 1 }
            ),
            ProductionQueue(
                bot,
                UnitTypeId.FACTORY,
                [(UnitTypeId.HELLION, 4)],
            ),
        ]
        
        self.swap_plans = [
            AddonSwap(
                bot,
                UnitTypeId.BARRACKS,
                UnitTypeId.FACTORY,
                UnitTypeId.REACTOR,
            ),
            AddonDetachSwap(
                bot,
                UnitTypeId.FACTORY,
                UnitTypeId.REACTOR,
                condition=lambda: (
                    self.bot.composition_manager.should_train(UnitTypeId.HELLION) == False
                ),
            ),
            AddonSwap(
                bot,
                UnitTypeId.FACTORY,
                UnitTypeId.BARRACKS,
                UnitTypeId.REACTOR,
                condition=lambda: (
                    self.bot.structures(UnitTypeId.BARRACKS).amount >= 3
                ),
            ),
            AddonSwap(
                bot,
                UnitTypeId.FACTORY,
                UnitTypeId.STARPORT,
                UnitTypeId.REACTOR,
            )
        ]
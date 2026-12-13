from __future__ import annotations
from typing import TYPE_CHECKING, List, Type
import random
from bot.strategy.build_order.build_order import BuildOrder
from bot.strategy.build_order.build_selector import BuildSelector
from bot.strategy.build_order.builds.defensive_reaction_builds.conservative_rax_expand import ConservativeRaxExpand
from bot.strategy.build_order.builds.defensive_reaction_builds.cyclone_tank_3_rax import CycloneTank3Rax
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_cyclone_tank import DefensiveCycloneTank
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_double_cyclone_magfield import DefensiveDoubleCycloneMagfield
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_mistral_211 import DefensiveMistral211
from bot.strategy.build_order.builds.macro_builds.bansheeseburger import Bansheeseburger
from bot.strategy.build_order.builds.macro_builds.cc_first_two_rax import CCFirstTwoRax
from bot.strategy.build_order.builds.macro_builds.cyclone_3_raven import Cyclone3Raven
from bot.strategy.build_order.builds.macro_builds.macro_banshee_cloak import BansheeCloak3CC
from bot.strategy.build_order.builds.macro_builds.macro_concussive import MacroConcussive
from bot.strategy.build_order.builds.macro_builds.two_rax_reapers_hellbat_push import TwoRaxReapersHellbatPush
from bot.strategy.build_order.builds.test_builds.macro_cyclone_test import CycloneTest
from bot.strategy.build_order.builds.test_builds.two_rax_reapers_test import TwoRaxTest
from bot.strategy.build_order.builds.unused.defensive_cyclone import DefensiveCyclone
from bot.strategy.build_order.builds.macro_builds.macro_cyclone import MacroCyclone
from bot.strategy.build_order.builds.unused.dummy_build import Dummybuild
from bot.strategy.build_order.builds.macro_builds.koka_build import KokaBuild
from bot.strategy.build_order.builds.macro_builds.reactor_hellion_3cc_1_1 import Greedy22Timing
from bot.strategy.build_order.builds.defensive_reaction_builds.defensive_2_rax_reapers import DefensiveTwoRax
from bot.strategy.build_order.builds.macro_builds.two_rax_reapers_kokabuild import TwoRaxReapersKokabuild
from bot.strategy.build_order.builds.macro_builds.threecc_5rax_plus1 import ThreeCC5RaxPlus1
from bot.utils.matchup import Matchup
from sc2.bot_ai import BotAI

if TYPE_CHECKING:
    from bot.bot import WickedBot

build_order_manager: BuildOrderManager | None = None

class BuildOrderManager:
    bot: BotAI
    build: BuildOrder
    dispatcher: BuildOrder

    def __init__(self, bot: BotAI) -> None:
        self.bot = bot
        self.build = KokaBuild(self.bot)
        self.dispatcher = self.build

    @property
    def wicked(self) -> WickedBot:
        return self.bot  # type: ignore
    
    def candidates(self, matchup: Matchup) -> List[Type[BuildOrder]]:
        match(matchup):
            case Matchup.TvT:
                return [
                    # Dummybuild,
                    # MacroCyclone,
                    Cyclone3Raven,
                    DefensiveTwoRax,
                    # DefensiveMistral211,
                ]
            case Matchup.TvZ:
                return [
                    TwoRaxReapersKokabuild,
                    TwoRaxReapersHellbatPush,
                    Greedy22Timing,
                    Bansheeseburger,
                    # DefensiveCyclone,
                    # KokaBuild,
                    # CCFirstTwoRax,
                ]
            case Matchup.TvP:
                return [
                    MacroCyclone,
                    BansheeCloak3CC,
                    ThreeCC5RaxPlus1,
                    MacroConcussive,
                    # ConservativeRaxExpand,
                    # DefensiveDoubleCycloneMagfield,
                    # DefensiveCycloneTank,
                    # CycloneTank3Rax,
                    # Dummybuild,
                    # KokaBuild,
                    # CCFirstTwoRax,
                ]
            case _:
                return [KokaBuild]

    def select_build(self, matchup: Matchup):
        self.build = self.choose_build(self.candidates(matchup), matchup)(self.wicked)
        # self.build = TwoRaxTest(self.bot)
        self.dispatcher = self.build

    def choose_build(self, candidates: List[Type[BuildOrder]], matchup: Matchup) -> Type[BuildOrder]:
        if (len(candidates) == 1):
            return candidates[0]
        try:
            selector = BuildSelector(self.wicked.analytics.history, self.wicked.analytics.source)
            return selector.select(candidates, str(self.bot.opponent_id), matchup, self.bot.game_info.map_name)
        except Exception as e:
            # build selection must never crash a game
            print(f"[BuildOrderManager] Build selection failed, picking a random build: {e}")
            return random.choice(candidates)

    async def switch_build(self, new_build_order: BuildOrder, trigger: str) -> None:
        """trigger: why we switch, a Situation name or TRIGGER_DEBUG. Recorded to learn which reactions work."""
        print(f"[BuildOrderManager] Switching {self.build.name.value} order to {new_build_order.name.value} ({trigger})")
        previous_swap_plans = self.build.swap_plans
        self.build = new_build_order
        self.wicked.analytics.record_build_switch(
            new_build_order.name.name, new_build_order.version, self.bot.time, trigger
        )
        await self.announce_build()
        self.build.reconcile(previous_swap_plans)

    async def announce_build(self):
        await self.bot.client.chat_send(f'Tag: {self.build.name.value}', False)

def get_build_order(bot: BotAI) -> BuildOrderManager:
    global build_order_manager
    if (build_order_manager is None):
        build_order_manager = BuildOrderManager(bot)
    return build_order_manager
from __future__ import annotations
import math
from typing import List, TYPE_CHECKING
from bot.army_composition.composition import Composition
from bot.utils.army import Army
from bot.utils.matchup import Matchup
from bot.utils.unit_supply import get_unit_supply
from sc2.bot_ai import BotAI
from sc2.cache import CachedClass, custom_cache_once_per_frame
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId
from sc2.units import Units
from bot.utils.unit_tags import cloaked_units, burrowed_units, flying_units, massive_flyers
from bot.strategy.situations import precarious_situations

if TYPE_CHECKING:
    from bot import WickedBot  # only imported for type hints

composition_manager: ArmyCompositionManager | None = None

LOG_INTERVAL: float = 30

class ArmyCompositionManager(CachedClass):
    composition: Composition
    last_log_time: float

    def __init__(self, bot: BotAI) -> None:
        super().__init__(bot)
        self.composition = Composition(bot, 0)
        self.last_log_time = 0

    def __is_available(self, unit_upgrade_type: UnitTypeId|UpgradeId) -> bool:
        if (isinstance(unit_upgrade_type, UnitTypeId)):
            return self.bot.structures(unit_upgrade_type).ready.amount >= 1
        else:
            return self.bot.already_pending(unit_upgrade_type) > 0

    @property
    def wicked(self) -> WickedBot:
        return self.bot  # type: ignore

    @custom_cache_once_per_frame
    def available_units(self) -> List[UnitTypeId]:
        available_units: List[UnitTypeId] = []
        
        unlocks: dict[UnitTypeId, List[UnitTypeId|UpgradeId]] = {
            UnitTypeId.REAPER: [UnitTypeId.BARRACKS],
            UnitTypeId.MARINE: [UnitTypeId.BARRACKS],
            UnitTypeId.MARAUDER: [UnitTypeId.BARRACKSTECHLAB, UnitTypeId.BARRACKS],
            UnitTypeId.GHOST: [UnitTypeId.GHOSTACADEMY, UnitTypeId.BARRACKSTECHLAB, UnitTypeId.BARRACKS],
            UnitTypeId.HELLION: [UnitTypeId.FACTORY],
            UnitTypeId.CYCLONE: [UnitTypeId.FACTORYTECHLAB, UnitTypeId.FACTORY],
            UnitTypeId.SIEGETANK: [UnitTypeId.FACTORYTECHLAB, UnitTypeId.FACTORY],
            UnitTypeId.THOR: [UnitTypeId.FACTORYTECHLAB, UnitTypeId.FACTORY, UnitTypeId.ARMORY],
            UnitTypeId.MEDIVAC: [UnitTypeId.STARPORT],
            UnitTypeId.VIKINGFIGHTER: [UnitTypeId.STARPORT],
            UnitTypeId.BANSHEE: [UnitTypeId.STARPORTTECHLAB, UnitTypeId.STARPORT],
            UnitTypeId.RAVEN: [UnitTypeId.STARPORTTECHLAB, UnitTypeId.STARPORT],
        }

        for unit_type, requirements in unlocks.items():
            if all(self.__is_available(req) for req in requirements):
                available_units.append(unit_type)
        return available_units
    
    @property
    def vikings_amount(self) -> int:
        # so far we max our viking amount at 10 in TvZ, 20 otherwise
        max_viking_amount: int = 10 if self.bot.matchup == Matchup.TvZ else 20

        # we want pretty much matching air supply
        viking_response: dict[UnitTypeId, float] = {
            UnitTypeId.CARRIER: 4,
            UnitTypeId.COLOSSUS: 4,
            UnitTypeId.VIKINGFIGHTER: 0.8,
            UnitTypeId.VIKINGASSAULT: 0.8,
            UnitTypeId.LIBERATOR: 0.8,
            UnitTypeId.LIBERATORAG: 0.8,
            UnitTypeId.BATTLECRUISER: 3,
            UnitTypeId.TEMPEST: 2.5,
            UnitTypeId.OBSERVER: 0,
            UnitTypeId.BROODLORD: 3,
            UnitTypeId.MOTHERSHIP: 3.5,
            UnitTypeId.WARPPRISM: 0.33,
            UnitTypeId.MUTALISK: 0,
            UnitTypeId.OBSERVER: 0,
        }
        
        viking_amount: float = 0
        for unit_type in self.wicked.scouting.possible_enemy_composition:
            if (unit_type not in flying_units):
                continue
            enemy_units: Units = self.wicked.scouting.known_enemy_army.units(unit_type)
            viking_response_amount: float = viking_response.get(unit_type, get_unit_supply(unit_type) / 2)
            if (enemy_units.amount > 0):
                viking_amount += viking_response_amount * enemy_units.amount
            else:
                viking_amount += viking_response_amount / 2

        # round, because 2.3 vikings = 2 vikings in practice
        return min(max_viking_amount, round(viking_amount))
    
    @property
    def thor_amount(self) -> int:
        # so far we max our thor amount at 2 if low on pop, 3 if almost maxed
        max_thor_amount: int = 2 if self.bot.supply_used < 160 else 3
        
        # we want thor amount for specific enemy units
        thor_amount: float = 0
        light_units: List[UnitTypeId] = [
            # thors proved ineffective against mass mutalisks
            # UnitTypeId.MUTALISK,
            UnitTypeId.VIKINGFIGHTER,
            UnitTypeId.LIBERATOR
        ]
        no_thors_units: List[UnitTypeId] = [UnitTypeId.BATTLECRUISER, UnitTypeId.TEMPEST]
        for unit_type in self.wicked.scouting.possible_enemy_composition:
            if (
                unit_type in no_thors_units or (
                    unit_type not in massive_flyers and unit_type not in light_units
                )
            ):
                continue
            enemy_units: Units = self.wicked.scouting.known_enemy_army.units(unit_type)
            thor_response_amount: float = get_unit_supply(unit_type) / 4
            if (enemy_units.amount > 0):
                thor_amount += thor_response_amount * enemy_units.amount
            elif (unit_type != UnitTypeId.VIKINGFIGHTER):
                thor_amount += thor_response_amount / 2

        # round, because 2.3 thors = 2 thors in practice
        return min(max_thor_amount, round(thor_amount))
    
    @property
    def hellion_amount(self) -> int:
        if (UnitTypeId.HELLION not in self.available_units or self.bot.matchup != Matchup.TvZ):
            return 0
        lingbane_types: List[UnitTypeId] = [
            UnitTypeId.ZERGLING,
            UnitTypeId.BANELING,
            UnitTypeId.ZERGLINGBURROWED,
            UnitTypeId.BANELINGCOCOON
        ]
        enemy_lingbane_amount: int = self.wicked.scouting.known_enemy_army.units(lingbane_types).amount
        
        if (enemy_lingbane_amount < 30 and enemy_lingbane_amount < 2 * self.wicked.scouting.known_enemy_army.units.amount):
            return 0
        
        # we want 1 hellion for every 6 zerglings, up to a max of 12 hellions
        max_hellion_amount: int = 12
        return min(max_hellion_amount, round(enemy_lingbane_amount / 6))

    @property
    def cyclone_amount(self) -> int:
        # so far we max our cyclone amount at 12
        max_cyclone_amount: int = 12
        
        # we want cyclones against speicifc enemy units
        # we want pretty much matching air supply
        cyclone_response: dict[UnitTypeId, float] = {
            UnitTypeId.TEMPEST: 2.5,
            UnitTypeId.CARRIER: 2,
            UnitTypeId.MOTHERSHIP: 3.5,
            UnitTypeId.VOIDRAY: 1.5,
            UnitTypeId.VIKINGFIGHTER: 0.8,
            UnitTypeId.VIKINGASSAULT: 0.8,
            UnitTypeId.LIBERATOR: 0.8,
            UnitTypeId.LIBERATORAG: 0.8,
            UnitTypeId.BATTLECRUISER: 2,
            UnitTypeId.ORACLE: 1,
            UnitTypeId.MUTALISK: 1 if UnitTypeId.GHOST not in self.available_units else 0,
        }
        cyclone_amount: float = 0

        for unit_type in self.wicked.scouting.possible_enemy_composition:
            if (unit_type not in cyclone_response.keys()):
                continue
            enemy_units: Units = self.wicked.scouting.known_enemy_army.units(unit_type)
            cyclone_response_amount: float = cyclone_response.get(unit_type, 0)
            if (enemy_units.amount > 0):
                cyclone_amount += cyclone_response_amount * enemy_units.amount
            else:
                cyclone_amount += cyclone_response_amount / 3

        # round, because 2.3 cyclones = 2 cyclones in practice
        return min(max_cyclone_amount, round(cyclone_amount))

    @property
    def extra_tanks_amount(self) -> int:
        if (self.bot.matchup == Matchup.TvP):
            return 0
        # remove extra tanks if the opponent has brood lords
        if (UnitTypeId.BROODLORD in self.wicked.scouting.known_enemy_composition):
            return 0
        
        min_extra: int = 0
        max_extra: int = 10
        ratio: float = self.wicked.scouting.known_enemy_army.armored_ground_ratio
        if (ratio < 0.35):
            return min_extra
        if (UnitTypeId.LURKERMP in self.wicked.scouting.known_enemy_composition):
            min_extra = 5
        # linear progression from 0 to max_extra in function of armored enemy ratio
        
        
        return round(max(min_extra, ratio * max_extra))
    
    @property
    def marauders_ratio(self) -> float:
        max_marauder_ratio: float = 0.4
        default_marauder_ratio: dict[Matchup, float] = {
            Matchup.TvT: 0,
            Matchup.TvZ: 0.1,
            Matchup.TvP: 0.3,
            Matchup.TvR: 0,
        }
        default_ratio: float = default_marauder_ratio[self.wicked.matchup]
        is_precarious: bool = self.wicked.scouting.situation in precarious_situations

        # no marauders before stim unless we're in danger (build orders can still override through their composition)
        if (self.bot.already_pending(UpgradeId.STIMPACK) == 0 and not is_precarious):
            return 0

        army_without_immortals: Army = Army(self.wicked.scouting.known_enemy_army.units.filter(lambda unit: unit.type_id != UnitTypeId.IMMORTAL), self.wicked)
        if (army_without_immortals.supply < 10):
            # default is 0 if we can't make medivacs yet and we're not in a precarious situation
            if (UnitTypeId.MEDIVAC not in self.available_units and not is_precarious):
                return 0
            return default_ratio
        return min(max_marauder_ratio, max(default_ratio, army_without_immortals.armored_ground_ratio))
    
    def default_amount(self, unit_type: UnitTypeId) -> int | bool:
        match unit_type:
            case UnitTypeId.MEDIVAC:
                return 4
            case UnitTypeId.MARINE:
                return 20
            case UnitTypeId.SIEGETANK:
                if (
                    self.bot.matchup == Matchup.TvT
                    or (
                        self.bot.matchup == Matchup.TvZ
                        and self.bot.townhalls.amount >= 3
                    )
                ):
                    return 5
                return 0
            case UnitTypeId.RAVEN:
                return 1
            case _:
                return False

    def calculate_composition(self) -> Composition:
        available_units: List[UnitTypeId] = self.available_units
        units: Units = self.wicked.units_with_passengers

        max_army_supply: int = 200 - self.wicked.trainer.scv.max_amount
        composition: Composition = Composition(self.bot, max_army_supply)
        marine_count: int = int(units(UnitTypeId.MARINE).amount + self.wicked.already_pending(UnitTypeId.MARINE))

        for unit_type in available_units:
            if (self.default_amount(unit_type)):
                composition.set(unit_type, self.default_amount(unit_type))
        
        # build order specific modifications: production queues lock their building's units
        # (applied first so the regular composition and the fills can't change them,
        # and the remaining supply accounts for them)
        build_order_driven: bool = self.wicked.build_order.build.modify_composition(composition)
        if (build_order_driven):
            return composition
        
        # TvT marine heavy specific
        if (self.wicked.matchup == Matchup.TvT):
            composition.set(UnitTypeId.MARINE, 30)
        
        if (UnitTypeId.VIKINGFIGHTER in available_units):
            composition.add(UnitTypeId.VIKINGFIGHTER, self.vikings_amount)
        
        if (UnitTypeId.SIEGETANK in available_units):
            composition.add(UnitTypeId.SIEGETANK, self.extra_tanks_amount)
            # max at 3 tanks when opponent has a bunch of mutalisks
            if (self.wicked.scouting.known_enemy_army.units(UnitTypeId.MUTALISK).amount >= 10):
                composition.set(UnitTypeId.SIEGETANK, 3)
        
        if (UnitTypeId.THOR in available_units):
            composition.add(UnitTypeId.THOR, self.thor_amount)

        if (UnitTypeId.CYCLONE in available_units):
            composition.add(UnitTypeId.CYCLONE, self.cyclone_amount)
        
        if (UnitTypeId.HELLION in available_units):
            composition.add(UnitTypeId.HELLION, self.hellion_amount)

        # only start making marauders once we have at least 8 marines unless we're in danger
        if (UnitTypeId.MARAUDER in available_units and (marine_count >= 8 or self.wicked.scouting.known_enemy_army.armored_ground_ratio >= 0.7)):
            marauder_supply: int = int(composition.supply_remaining * self.marauders_ratio)
            marauder_count: int = marauder_supply // 2
            MAX_MARAUDER_COUNT: int = (
                6 if self.bot.matchup == Matchup.TvT else
                15 if self.bot.matchup == Matchup.TvZ else
                18
            )
            
            # TvT is a special case: the cap always applies, regardless of Ghost availability
            if (self.bot.matchup == Matchup.TvT or UnitTypeId.GHOST in self.available_units):
                marauder_count = min(MAX_MARAUDER_COUNT, marauder_count)
            
            # reduce marauders if opponent has Brood Lords or Tempests
            if (
                UnitTypeId.BROODLORD in self.wicked.scouting.known_enemy_composition
                or UnitTypeId.TEMPEST in self.wicked.scouting.known_enemy_composition
            ):
                marauder_count = round(marauder_count * 0.75)
            
            composition.add(UnitTypeId.MARAUDER, marauder_count)
        
        # always add a minimum of the Ghost we own so far
        ghost_count: int = units(UnitTypeId.GHOST).amount
        composition.add(UnitTypeId.GHOST, ghost_count)
        
        # if we have at least 3 bases and are playing TvZ, we want 1 Raven
        # Also true if we need detection against cloaked/burrowed units
        if (
            self.wicked.structures(UnitTypeId.ORBITALCOMMAND).ready.amount >= 3
            and (
                self.wicked.matchup == Matchup.TvZ 
                or cloaked_units in self.wicked.scouting.known_enemy_composition
                or burrowed_units in self.wicked.scouting.known_enemy_composition
            ) 
        ):
            composition.set(UnitTypeId.RAVEN, 1)
            # also if there's creep covering a lot of the map, we want more Ravens for the anti-creep coverage
            for base in self.wicked.expansions.taken:
                if (self.wicked.map.influence_maps.creep.density[base.position] > 0):
                    composition.add(UnitTypeId.RAVEN, 1)
            if (self.wicked.map.influence_maps.creep.density[self.wicked.expansions.next.position] > 0):
                composition.add(UnitTypeId.RAVEN, 1)
            if (UnitTypeId.LURKERMP in self.wicked.scouting.known_enemy_composition):
                additional_ravens: int = (
                    2
                    if self.wicked.scouting.known_enemy_army.units([UnitTypeId.LURKERMP, UnitTypeId.LURKERMPBURROWED]).amount >= 10
                    else 1
                )
                composition.add(UnitTypeId.RAVEN, additional_ravens)
            
        # if we're playing late game TvT, we want Ravens, depending on the amount of powerful enemy units
        if (
            self.wicked.matchup == Matchup.TvT
            and (
                UnitTypeId.BATTLECRUISER in self.wicked.scouting.known_enemy_composition
                or (
                    self.wicked.expansions.amount_taken >= 4
                    and self.wicked.structures(UnitTypeId.REFINERY).amount >= 8
                )
            )
        ):
            powerful_unit_amount: int = self.wicked.scouting.known_enemy_army.units.filter(lambda unit: get_unit_supply(unit.type_id) >= 3).amount
            raven_amount: int = int(self.bot.units(UnitTypeId.RAVEN).amount + self.bot.already_pending(UnitTypeId.RAVEN))
            composition.set(UnitTypeId.RAVEN, min(max([3, raven_amount, powerful_unit_amount]), 10))


        # if we have medivacs and a lot of bio, get the medivac count up to 10
        if (UnitTypeId.MEDIVAC in available_units):
            # add up to 4 Medivac if we already have a lot of bio
            MAX_MEDIVAC_AMOUNT: int = (
                6
                if (self.bot.matchup == Matchup.TvT or self.bot.already_pending(UpgradeId.MEDIVACCADUCEUSREACTOR) > 0)
                else 10
            )
            bio_supply: float = (
                Army(self.wicked.units([UnitTypeId.MARINE, UnitTypeId.MARAUDER, UnitTypeId.GHOST]), self.wicked).supply
                + self.bot.already_pending(UnitTypeId.MARINE) * 1
                + self.bot.already_pending(UnitTypeId.MARAUDER) * 2
                + self.bot.already_pending(UnitTypeId.GHOST) * 3
            )
            if (bio_supply >= 8 * self.default_amount(UnitTypeId.MEDIVAC)):
                composition.set(UnitTypeId.MEDIVAC, min(MAX_MEDIVAC_AMOUNT, round(bio_supply / 8)))

        # always fill the rest of the composition with 1/2 of Marines
        composition.fill(UnitTypeId.MARINE, 1/2)
        
        # Then, finish with either Ghost or Marines
        if (
            UnitTypeId.GHOST in self.available_units
            and (
                self.bot.supply_army >= 80
                or self.bot.vespene >= 300
            )
        ):
            if (self.bot.matchup == Matchup.TvP):
                composition.fill(UnitTypeId.GHOST, max=8)
                composition.fill(UnitTypeId.MARINE)
            else:
                composition.fill(UnitTypeId.GHOST)
        else:
            composition.fill(UnitTypeId.MARINE)
        return composition

    def update_composition(self) -> None:
        self.composition = self.calculate_composition()

    def log_composition(self) -> None:
        """Log the target composition every LOG_INTERVAL seconds of game time."""
        if (self.bot.time - self.last_log_time < LOG_INTERVAL):
            return
        self.last_log_time = self.bot.time
        units: str = ', '.join(
            f'{unit_type.name} {self.wicked.total_unit_amount(unit_type)}/{count}'
            for unit_type, count in self.composition.units.items()
            if count > 0
        )
        print(f'[Composition] [{self.bot.time_formatted}] supply cap {self.composition.supply_cap} — {units}')

    def get(self, unit_type: UnitTypeId) -> int:
        return self.composition[unit_type]

    def should_train(self, unit_type: UnitTypeId) -> bool:
        return self.amount_to_train(unit_type) >= 1
    
    def amount_to_train(self, unit_type: UnitTypeId) -> int:
        if (unit_type not in self.available_units):
            return 0
        
        unit_type_amount: int = self.wicked.total_unit_amount(unit_type)
        return max(0, self.composition[unit_type] - unit_type_amount)
    
    def training_priority(self, unit_type: UnitTypeId) -> float:
        """
        Sainte-Laguë key (lower = train first): position of the next unit of this type
        in an ideal interleaved production sequence. Avoids small targets (0/2 Thor)
        hogging resources ahead of large ones (1/15 tank).
        """
        if (unit_type not in self.available_units or self.composition[unit_type] == 0):
            return math.inf
        unit_type_amount: int = self.wicked.total_unit_amount(unit_type)
        return (unit_type_amount + 0.5) / self.composition[unit_type]

def get_composition_manager(bot: BotAI) -> ArmyCompositionManager:
    global composition_manager
    if (composition_manager is None):
        composition_manager = ArmyCompositionManager(bot)
    return composition_manager
from typing import Optional

from bot.combat.micro_units.micro_unit import MicroUnit
from bot.superbot import Superbot
from sc2.ids.unit_typeid import UnitTypeId
from sc2.unit import Unit
from sc2.units import Units

class PlanetaryMicro:
    bot: Superbot
    # shared targeting logic (target filters, priorities)
    targeting: MicroUnit
    WEAPON_READY_THRESHOLD: float = 6.0

    def __init__(self, bot: Superbot):
        self.bot = bot
        self.targeting = MicroUnit(bot)

    def select_target(self, pf: Unit, enemy_units_in_range: Units) -> Optional[Unit]:
        """Same targeting as the units (priority targets, buffs)"""
        targets: Units = enemy_units_in_range.filter(
            lambda enemy: self.targeting.is_valid_enemy(enemy) and self.targeting.is_targetable(enemy)
        )
        if (targets.amount == 0):
            return None
        return self.targeting.pick_best_target(targets, pf)

    async def handle_planetary_fortresses(self):
        for pf in self.bot.structures(UnitTypeId.PLANETARYFORTRESS):
            if (pf.weapon_cooldown > self.WEAPON_READY_THRESHOLD):
                continue
            enemy_units_in_range: Units = (self.bot.enemy_units + self.bot.enemy_structures).filter(
                lambda unit: pf.target_in_range(unit)
            )
            enemy: Optional[Unit] = self.select_target(pf, enemy_units_in_range)
            if (enemy is not None):
                pf.attack(enemy)

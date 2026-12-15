from typing import Optional, override

from bot.combat.micro_units.micro_unit import MicroUnit
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units


class MicroViking(MicroUnit):
    bonus_against_air_armored: bool = True
    bonus_against_ground_mechanical: bool = True

    @override
    async def fight(self, viking: Unit, local_units: Units, chase: bool = False):
        # find a target
        potential_targets: Units = self.enemy_all.filter(
            lambda unit: (
                unit.can_be_attacked and (
                    unit.is_flying
                    or unit.type_id == UnitTypeId.COLOSSUS
                )
                and unit.distance_to(viking) <= 20
            )
        ).sorted(
            lambda unit: unit.health + unit.shield
        )
        # if we can shoot
        if (viking.weapon_cooldown <= self.WEAPON_READY_THRESHOLD):
            enemy_in_range: Units = self.get_enemy_units_in_range(viking)
            if (enemy_in_range.amount >= 1):
                target: Unit = self.pick_best_target(enemy_in_range, viking)
                viking.attack(target)
            elif (potential_targets.amount >= 1):
                viking.attack(potential_targets.closest_to(viking))
            else:
                # if (self.bot.scouting.known_enemy_army.flying_fighting_supply == 0):
                #     viking(AbilityId.MORPH_VIKINGASSAULTMODE)
                if (not self.safety_disengage(viking)):
                    # nothing to shoot: give vision to our sieged tanks if they need it
                    self.move_to_vision_spot(viking, local_units)

        # if we can't shoot either disengage or keep attacking
        # TODO: don't use safety disengage when engaging Tempests, we should chase even if it's risky
        elif (not self.safety_disengage(viking)):
            threats: Units = self.enemies_threatening_air_in_range(viking, safety_distance=2, range_override=20)
            if (
                potential_targets.amount >= 1
                and (
                    threats.amount == 0
                    or chase
                )
            ):
                best_attacking_spot: Point2 = self.bot.map.influence_maps.best_attacking_spot(viking, potential_targets.closest_to(viking), risk=1)
                viking.move(best_attacking_spot)
            elif (potential_targets.amount == 0):
                # nothing to shoot: give vision to our sieged tanks if they need it
                self.move_to_vision_spot(viking, local_units)
            else:
                viking.move(local_units.center)

    def move_to_vision_spot(self, viking: Unit, local_units: Units):
        vision_spot: Optional[Point2] = self.tank_vision_spot(viking, local_units)
        viking.move(vision_spot if vision_spot is not None else local_units.center)

    @override
    async def harass(self, unit: Unit, local_units: Units, workers: Units):
        unit.move(local_units.center)
    
    @override
    async def retreat(self, viking: Unit, local_units: Units):
        if (viking.weapon_cooldown > self.WEAPON_READY_THRESHOLD):
            await super().retreat(viking, local_units)
            return

        # find a target if our weapon isn't on cooldown
        enemy_in_range: Units = self.get_enemy_units_in_range(viking)
        if (enemy_in_range.amount >= 1):
            target: Unit = self.pick_best_target(enemy_in_range, viking)
            viking.attack(target)
        else:
            await super().retreat(viking, local_units)
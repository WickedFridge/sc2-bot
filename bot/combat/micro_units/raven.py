from typing import List, Optional, Set, override

from bot.combat.micro_units.micro_unit import MicroUnit
from bot.utils.unit_supply import get_unit_supply
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units


class MicroRaven(MicroUnit):
    anti_armor_missile_targets: dict[int, int] = {}
    
    async def raven_interference_matrix(self, raven: Unit) -> bool:
        INTERFERENCE_MATRIX_RANGE: int = 9
        MINIMAL_HEALTH_TARGET: int = 100
        MINIMAL_HEALTH_PERCENTAGE: float = 0.5

        primary_targets: List[UnitTypeId] = [
            UnitTypeId.SIEGETANKSIEGED,
            UnitTypeId.SIEGETANK,
            UnitTypeId.BATTLECRUISER,
        ]
        
        close_enemy_units: Units = self.get_local_enemy_units(raven.position, INTERFERENCE_MATRIX_RANGE + 3, only_menacing=True, include_structures=False)
        potential_targets: Units = close_enemy_units.filter(
            lambda enemy_unit: (
                get_unit_supply(enemy_unit.type_id) > 2
                and not enemy_unit.has_buff(BuffId.RAVENSCRAMBLERMISSILE)
                and (
                    enemy_unit.health + enemy_unit.shield >= MINIMAL_HEALTH_TARGET or enemy_unit.type_id == UnitTypeId.SIEGETANKSIEGED
                    or enemy_unit.health + enemy_unit.shield >= (enemy_unit.health_max + enemy_unit.shield_max) * MINIMAL_HEALTH_PERCENTAGE
                )
            )
        )

        # if the enemy army is known to have primary targets, save the matrix for them
        if (self.bot.scouting.known_enemy_army.units(primary_targets).amount >= 1):
            potential_targets = potential_targets(primary_targets)

        if (potential_targets.amount == 0):
            return False

        best_target: Unit = potential_targets.sorted(
            lambda enemy_unit: (
                get_unit_supply(enemy_unit.type_id),
                enemy_unit.health + enemy_unit.shield,
            ),
            reverse=True
        ).first
        print("Casting interference matrix on ", best_target.type_id)
        raven(AbilityId.EFFECT_INTERFERENCEMATRIX, best_target)
        return True
    
    async def raven_antiarmor_missile(self, raven: Unit) -> bool:
        ANTIARMOR_MISSILE_RANGE: int = 10

        close_enemy_units: Units = self.get_local_enemy_units(raven.position, ANTIARMOR_MISSILE_RANGE, only_menacing=True, include_structures=False).filter(
            lambda enemy_unit: (
                not enemy_unit.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTION)
                and not enemy_unit.has_buff(BuffId.RAVENSHREDDERMISSILETINT)
                and enemy_unit.tag not in self.anti_armor_missile_targets
            )
        )
        if (close_enemy_units.amount < 3):
            return False
        # find the best position to cast anti armor missile
        best_target: Optional[Unit] = None
        best_hit_count: int = 0
        HEALTH_THRESHOLD: int = 200
        for enemy_unit in close_enemy_units:
            enemy_hits: Units = close_enemy_units.closer_than(1.5, enemy_unit.position)
            ally_hits: Units = self.bot.units.closer_than(1.5, enemy_unit.position)
            hit_count: int = sum([enemy.health + enemy.shield for enemy in enemy_hits])
            ally_hit_count: int = sum([ally.health + ally.shield for ally in ally_hits])
            if (hit_count - ally_hit_count > best_hit_count):
                best_hit_count = hit_count - ally_hit_count
                best_target = enemy_unit
        if (best_hit_count >= HEALTH_THRESHOLD and best_target):
            print("Casting anti armor missile")
            raven(AbilityId.EFFECT_ANTIARMORMISSILE, best_target)
            enemy_hits: Units = close_enemy_units.closer_than(1.5, best_target.position)
            for target in enemy_hits:
                if (target.tag in self.anti_armor_missile_targets):
                    self.anti_armor_missile_targets[target.tag] += 1
                else:
                    self.anti_armor_missile_targets[target.tag] = 1
            return True
        return False

    async def raven_autoturret(self, raven: Unit, defending: bool = False) -> bool:
        CASTING_RANGE: int = 2
        AUTOTURRET_RADIUS: float = 1
        AUTOTURRET_RANGE: int = 7 if self.bot.already_pending_upgrade(UpgradeId.HISECAUTOTRACKING) == 1 else 6
        enemy_range: float = AUTOTURRET_RANGE + CASTING_RANGE
        potential_targets: Units = self.get_local_enemy_units(raven.position, enemy_range, only_menacing=defending, include_structures=True).filter(
            lambda enemy_unit: not self.is_creep_tumor(enemy_unit)
        )
        if (potential_targets.amount == 0):
            return False
        
        # find a position to cast auto turret
        target_enemy: Unit = potential_targets.sorted(
            lambda enemy_unit: (
                -(enemy_unit.health + enemy_unit.shield),
                enemy_unit.distance_to(raven)
            )
        ).first
        
        # cast as close as possible to the target without moving, but not on top of it (placement would be blocked)
        distance_to_target: float = raven.distance_to(target_enemy)
        cast_distance: float = max(0, min(CASTING_RANGE, distance_to_target - target_enemy.radius - AUTOTURRET_RADIUS))
        theoric_target: Point2 = raven.position.towards(target_enemy.position, cast_distance)
        location: Point2 = await self.bot.find_placement(UnitTypeId.AUTOTURRET, near=theoric_target, max_distance=3)
        if (location is not None):
            print("Casting auto turret")
            raven(AbilityId.BUILDAUTOTURRET_AUTOTURRET, location)
            return True
        else:
            print("No valid location found for auto turret")
            return False
    
    @override
    async def fight(self, raven: Unit, local_units: Units, chase: bool = False, defending: bool = False):
        # if we have enough energy, cast anti armor missile on the closest group of enemy units
        ANTI_ARMOR_MISSILE_ENERGY_COST: int = 75
        INTERFERENCE_MATRIX_ENERGY_COST: int = 75
        AUTO_TURRET_ENERGY_COST: int = 50

        raven_abilities: Set[AbilityId] = {
            AbilityId.EFFECT_INTERFERENCEMATRIX,
            AbilityId.EFFECT_ANTIARMORMISSILE,
            AbilityId.BUILDAUTOTURRET_AUTOTURRET,
        }
        
        if (raven.is_using_ability(raven_abilities)):
            return
        available_abilities = (await self.bot.get_available_abilities([raven]))[0]
        if (AbilityId.EFFECT_INTERFERENCEMATRIX in available_abilities and raven.energy >= INTERFERENCE_MATRIX_ENERGY_COST):
            if (await self.raven_interference_matrix(raven)):
                return

        if (AbilityId.EFFECT_ANTIARMORMISSILE in available_abilities and raven.energy >= ANTI_ARMOR_MISSILE_ENERGY_COST):
            if (await self.raven_antiarmor_missile(raven)):
                return
        
        if (AbilityId.BUILDAUTOTURRET_AUTOTURRET in available_abilities and raven.energy >= AUTO_TURRET_ENERGY_COST):
            if (await self.raven_autoturret(raven, defending=defending)):
                return
        
        if (not self.safety_disengage(raven)):
            # nothing to cast: give vision to our sieged tanks if they need it
            vision_spot: Optional[Point2] = self.tank_vision_spot(raven, local_units)
            raven.move(vision_spot if vision_spot is not None else local_units.center)

    @override
    async def fight_defense(self, unit: Unit, local_units: Units):
        await self.fight(unit, local_units, defending=True)
    
    @override
    async def harass(self, unit: Unit, local_units: Units, workers: Units):
        await self.fight(unit, local_units)

    @override
    async def kill_buildings(self, unit: Unit, local_units: Units, enemy_buildings: Units):
        await self.fight(unit, local_units)
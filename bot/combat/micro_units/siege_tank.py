from __future__ import annotations
from typing import List, Optional, override

from bot.combat.micro_units.micro_unit import MicroUnit
from bot.scouting.ghost_units.ghost_units import GhostUnit, GhostUnits
from bot.utils.army import Army
from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units
from bot.utils.unit_tags import changelings

class MicroSiegeTank(MicroUnit):
    SIEGE_RANGE: int = 13
    MIN_RANGE_SIEGED: int = 2
    MIN_SIEGE_SPACE: float = 1.5
    THRESHOLD: int = 1
    UNSIEGE_MARGIN: int = 2
    HOLD_POSITION_DISTANCE: float = 5
    HOLD_POSITION_THREAT_RADIUS: float = 20
    bonus_against_ground_armored: bool = True
    dont_siege_against: List[UnitTypeId] = [
        UnitTypeId.CREEPTUMOR,
        UnitTypeId.CREEPTUMORBURROWED,
        UnitTypeId.BROODLING,
        UnitTypeId.CHANGELING,
        UnitTypeId.CHANGELINGMARINE,
        UnitTypeId.CHANGELINGMARINESHIELD,
        UnitTypeId.SUPPLYDEPOT,
        UnitTypeId.SUPPLYDEPOTLOWERED,
        UnitTypeId.PYLON,
        UnitTypeId.REFINERY,
        UnitTypeId.ASSIMILATOR,
        UnitTypeId.EXTRACTOR,
    ]

    def is_defending(self, tank: Unit) -> bool:
        return self.bot.structures.closest_distance_to(tank.position) < self.SIEGE_RANGE

    def should_hold_defensive_position(self, tank: Unit) -> bool:
        # a tank sieged at its retreat position holds a good defensive spot:
        # unsieging because an enemy stands just outside range gives it an opening
        if (tank.type_id != UnitTypeId.SIEGETANKSIEGED or self.bot.townhalls.amount == 0):
            return False
        if (tank.distance_to(self.retreat_position) > self.HOLD_POSITION_DISTANCE):
            return False
        local_ground_threats: Units = self.get_local_enemy_units(
            tank.position,
            radius=self.HOLD_POSITION_THREAT_RADIUS,
            only_menacing=True,
            include_structures=False,
        ).filter(lambda enemy: enemy.is_flying == False)
        if (local_ground_threats.amount >= 1):
            return True
        # enemies we lost sight of are still lurking around
        local_ground_ghosts: GhostUnits = (
            self.bot.ghost_units.assumed_enemy_units
            .closer_than(self.HOLD_POSITION_THREAT_RADIUS, tank)
            .not_flying
            .filter(self.is_fighting_unit)
        )
        return local_ground_ghosts.amount >= 1

    def enemy_ground_range(self, enemy: Unit) -> float:
        # an unsieged enemy tank can siege anytime, count it with its sieged range
        if (enemy.type_id in [UnitTypeId.SIEGETANK, UnitTypeId.SIEGETANKSIEGED]):
            return self.SIEGE_RANGE
        return enemy.ground_range

    def get_enemies_keeping_siege(self, tank: Unit) -> Units:
        # a sieged tank stays sieged while an enemy is within range + margin
        # the margin protects against mobile units dancing in and out of range,
        # but is dropped when defending against enemies outranging us (tank mirror)
        local_enemies: Units = self.get_local_enemy_units(tank.position, include_structures=False)
        enemy_max_range: float = max((self.enemy_ground_range(enemy) for enemy in local_enemies), default=0)
        margin: float = (
            0
            if self.is_defending(tank) and enemy_max_range >= self.SIEGE_RANGE
            else self.UNSIEGE_MARGIN
        )
        return local_enemies.filter(
            lambda enemy: (
                enemy.type_id not in self.dont_siege_against
                and enemy.is_flying == False
                and enemy.distance_to(tank) <= tank.radius + self.SIEGE_RANGE + enemy.radius + margin
            )
        ) + self.bot.enemy_structures.filter(
            lambda enemy: (
                enemy.is_flying == False
                and enemy.distance_to(tank) <= tank.radius + self.SIEGE_RANGE + enemy.radius + margin
            )
        )

    def get_enemies_close_siege_range(self, tank: Unit) -> Units:
        dont_siege_against: List[UnitTypeId] = self.dont_siege_against
        is_defending: bool = self.is_defending(tank)

        local_enemies: Units = self.get_local_enemy_units(tank.position, include_structures=False).filter(
            lambda enemy: (
                enemy.type_id not in dont_siege_against
            )
        )
        return self.bot.enemy_structures.filter(
            lambda enemy: (
                enemy.is_flying == False
                and enemy.distance_to(tank) <= tank.radius + self.SIEGE_RANGE + enemy.radius - self.THRESHOLD
                and enemy.type_id not in dont_siege_against
            )
        ) + local_enemies.filter(
            lambda enemy: (
                enemy.is_flying == False
                and self.MIN_RANGE_SIEGED <= enemy.distance_to(tank) <= (
                    self.SIEGE_RANGE - self.THRESHOLD
                    if is_defending
                    else tank.radius + self.SIEGE_RANGE + enemy.radius + self.THRESHOLD * enemy.real_speed
                )
            )
        )

    
    def switch_mode(self, tank: Unit, enemies_close: Units, buildings_only: bool = False, visible_only: bool = False) -> bool:
        # don't siege too close to another tank
        local_enemy_tanks: Units = self.bot.enemy_units.closer_than(15, tank)([UnitTypeId.SIEGETANK, UnitTypeId.SIEGETANKSIEGED])
        min_siege_space: float = self.MIN_SIEGE_SPACE if not local_enemy_tanks.amount else 0
        
        other_tank_sieged_close: Units = self.bot.units.filter(
            lambda other: (
                other.tag != tank.tag
                and tank.distance_to(other) <= min_siege_space + tank.radius + other.radius
                and (
                    other.type_id == UnitTypeId.SIEGETANKSIEGED
                    or (
                        other.type_id == UnitTypeId.SIEGETANK
                        and len(other.orders) >= 1
                        and other.orders[0].ability.id == AbilityId.SIEGEMODE_SIEGEMODE
                    ) 
                )
            )
        )

        # don't siege against creep or changelings
        enemies_close = enemies_close.filter(
            lambda unit: (
                not self.is_creep_tumor(unit)
                and not unit.is_flying
                and unit.type_id not in changelings
                and (unit.is_visible or not visible_only)
            )
        )

        # buildings_only only gates entering siege mode, not staying sieged:
        # a sieged tank must keep fighting any close enemy, not just buildings
        siege_targets: Units = enemies_close.filter(
            lambda unit: (
                unit.is_structure or not buildings_only
            )
        )

        if (
            tank.type_id == UnitTypeId.SIEGETANK
            and siege_targets.amount >= 1
            and other_tank_sieged_close.amount == 0
        ):
            tank(AbilityId.SIEGEMODE_SIEGEMODE)
            return True
        if (tank.type_id == UnitTypeId.SIEGETANKSIEGED and enemies_close.amount == 0):
            tank(AbilityId.UNSIEGE_UNSIEGE)
            return True
        return False

    
    @override
    async def fight(self, tank: Unit, local_units: Units, chase: bool = False):
        enemies_in_range: Units = self.get_enemy_units_in_range(tank).sorted(
            lambda unit: (unit.is_armored == False, unit.health + unit.shield)
        )
        if (tank.type_id == UnitTypeId.SIEGETANKSIEGED):
            dont_attack: List[UnitTypeId] = [UnitTypeId.BROODLING]
            enemies_to_attack: Units = enemies_in_range.filter(lambda unit: unit.type_id not in dont_attack)
            if (enemies_to_attack.amount >= 1):
                tank.attack(enemies_to_attack.first)
                return

        enemies_close_siege_range: Units = (
            self.get_enemies_keeping_siege(tank)
            if tank.type_id == UnitTypeId.SIEGETANKSIEGED
            else self.get_enemies_close_siege_range(tank)
        )
        # when chasing, the army moves on: don't leave the tank behind
        if (not chase and enemies_close_siege_range.amount == 0 and self.should_hold_defensive_position(tank)):
            return
        if (self.switch_mode(tank, enemies_close_siege_range, buildings_only=chase)):
            return

        # if we shouldn't siege but we can hit enemy, do it
        if (tank.weapon_cooldown <= 4 and enemies_in_range.amount >= 1):
            tank.attack(enemies_in_range.first)
            return

        # only follow other ground units: flyers (medivacs, ravens) follow the ground army themselves,
        # so following them would leave the whole army waiting on each other
        not_tanks: Units = local_units.filter(
            lambda unit: (
                unit.type_id not in [UnitTypeId.SIEGETANK, UnitTypeId.SIEGETANKSIEGED]
                and unit.is_flying == False
            )
        )
        if (not_tanks.amount >= 1):
            local_ground_units: Units = local_units.filter(lambda unit: not unit.is_flying)
            tank.move(local_ground_units.center)
            return

        if (self.bot.enemy_units.amount >= 1):
            closest_enemy: Unit = self.bot.enemy_units.closest_to(tank)
            tank.move(closest_enemy.position)
            return

        closest_ghost: Optional[GhostUnit] = self.closest_local_ghost(tank)
        if (closest_ghost is not None):
            tank.move(closest_ghost.position)
            return


    @override
    async def kill_buildings(self, unit: Unit, local_units: Units, enemy_buildings: Units):
        self.switch_mode(unit, enemy_buildings)
        await self.fight(unit, local_units)

    @override
    async def harass(self, unit: Unit, local_units: Units, workers: Units):
        enemies_close_siege_range: Units = self.get_enemies_close_siege_range(unit)
        if (self.switch_mode(unit, enemies_close_siege_range, buildings_only=True, visible_only=True)):
            return
        await super().harass(unit, local_units, workers)
    
    @override
    async def defend(self, unit: Unit, local_units: Units, target: Point2):
        self.switch_mode(unit, Units([], self.bot))
        await super().defend(unit, local_units, target)
    
    @override
    async def a_move(self, unit: Unit, target: Point2):
        self.switch_mode(unit, Units([], self.bot))
        await super().a_move(unit, target)
    
    @override
    async def attack_nearest_base(self, unit: Unit, army: Army, target: Point2):
        self.switch_mode(unit, Units([], self.bot))
        await super().attack_nearest_base(unit, army, target)

    @override
    async def chase_buildings(self, unit: Unit, army: Army, target: Point2):
        self.switch_mode(unit, Units([], self.bot))
        await super().chase_buildings(unit, army, target)

    @override
    async def retreat(self, unit: Unit, local_units: Units):
        # Don't get in the way of flying townhalls
        if (self.bot.townhalls.amount == 0):
            return
        local_flying_townhall: Units = self.bot.structures([UnitTypeId.ORBITALCOMMANDFLYING, UnitTypeId.COMMANDCENTERFLYING]).in_distance_between(unit.position, 0, 10)
        retreat_position: Point2 = self.retreat_position if local_flying_townhall.amount == 0 else self.retreat_position.towards(local_flying_townhall.center, -5)

        if (unit.distance_to(retreat_position) > self.HOLD_POSITION_DISTANCE):
            # saving the tank matters more than the shots it could still take
            if (unit.type_id == UnitTypeId.SIEGETANKSIEGED):
                unit(AbilityId.UNSIEGE_UNSIEGE)
                return
            await super().retreat(unit, local_units)
            return
        
        if (unit.type_id == UnitTypeId.SIEGETANK and local_flying_townhall.amount == 0):
            unit(AbilityId.SIEGEMODE_SIEGEMODE)

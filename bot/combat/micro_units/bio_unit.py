from __future__ import annotations
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple, override

from bot.combat.engagement import Engagement, EngagementDecision, Relation, evaluate_engagement
from bot.combat.micro_units.micro_unit import MicroUnit
from bot.utils.army import Army
from sc2.constants import SPEED_ALTERING_BUFFS
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units
from bot.utils.unit_tags import building_priorities, worker_types

if TYPE_CHECKING:
    from bot.superbot import Superbot  # only imported for type hints

class MicroBioUnit(MicroUnit):
    stimmable: bool = True
    WITH_MEDIVAC_HEALTH_THRESHOLD: int = 30
    WITHOUT_MEDIVAC_HEALTH_THRESHOLD: int = 45
    RANGE_BUFFER: int = 2
        
    # enemies this close to any unit of our army decide how it fights (see bot/combat/engagement.py)
    LOCAL_ENGAGEMENT_RADIUS: float = 12

    def __init__(self, bot: Superbot):
        super().__init__(bot)
        # last decision of each unit, for the debug overlay
        self.engagement_decisions: Dict[int, EngagementDecision] = {}
        # per army and frame (see refresh_army_engagement)
        self._army_engagement_key: Tuple[int, int] = (-1, 0)
        self._engaged_enemies: Units = Units([], bot)
        self._our_side: Optional[Point2] = None

    def can_stim(self, bio_unit: Unit) -> bool:
        """Stim researched, not already stimmed, and enough health to pay for it"""
        if (
            self.bot.already_pending_upgrade(UpgradeId.STIMPACK) < 1
            or bio_unit.has_buff(BuffId.STIMPACK)
            or bio_unit.has_buff(BuffId.STIMPACKMARAUDER)
            or not self.stimmable
        ):
            return False
        if (bio_unit.health >= self.WITHOUT_MEDIVAC_HEALTH_THRESHOLD):
            return True
        if (bio_unit.health < self.WITH_MEDIVAC_HEALTH_THRESHOLD):
            return False

        MEDIVAC_ENERGY_THRESHOLD: int = 25
        MEDIVAC_HEALTH_THRESHOLD: int = 40
        local_usable_medivacs: Units = self.bot.units(UnitTypeId.MEDIVAC).filter(
            lambda medivac: (
                medivac.distance_to(bio_unit) <= 10
                and medivac.energy >= MEDIVAC_ENERGY_THRESHOLD
                and medivac.health >= MEDIVAC_HEALTH_THRESHOLD
            )
        )
        return local_usable_medivacs.amount >= 1

    def stim(self, bio_unit: Unit, force: bool = False):
        DANGER_THRESHOLD: float = 5 if not force else 0
        if (not self.can_stim(bio_unit)):
            return

        always_stim_against: List[UnitTypeId] = [UnitTypeId.TEMPEST, UnitTypeId.BATTLECRUISER]
        targets_in_range: Units = self.get_enemy_units_in_range(bio_unit, include_buildings=True)
        close_enemies: Units = self.bot.enemy_units.closer_than(15, bio_unit)

        if (
            # only stimming if there's enough danger or a target in range
            targets_in_range.amount >= 1
            or (
                close_enemies.amount >= 1 and
                close_enemies.closest_to(bio_unit).type_id in always_stim_against
            ) or (
                self.bot.map.influence_maps.danger.ground[bio_unit.position] >= DANGER_THRESHOLD
                and not bio_unit.weapon_ready
            )
        ):
            bio_unit(AbilityId.EFFECT_STIM)

    def fighting_speed(self, bio_unit: Unit) -> float:
        """
        Our speed once stimmed, if we can stim.
        real_speed already includes an active stim (and can_stim is False then): only a stim to come is added
        """
        if (self.can_stim(bio_unit)):
            return bio_unit.real_speed * SPEED_ALTERING_BUFFS[BuffId.STIMPACK]
        return bio_unit.real_speed

    def refresh_army_engagement(self, local_units: Units):
        """
        Once per army and frame: the enemies engaged with our army (close to any of its units),
        so every unit of the army fights the same enemies, and the direction of our side (from their center to ours)
        """
        key: Tuple[int, int] = (self.bot.state.game_loop, id(local_units))
        if (self._army_engagement_key == key):
            return
        self._army_engagement_key = key
        candidates: Units = self.enemy_fighting.filter(
            lambda enemy: enemy.type_id not in worker_types and self.is_targetable(enemy)
        )
        self._engaged_enemies = candidates.in_distance_of_group(local_units, self.LOCAL_ENGAGEMENT_RADIUS)
        self._our_side = None
        if (self._engaged_enemies.amount >= 1):
            direction: Point2 = local_units.center - self._engaged_enemies.center
            # armies on top of each other: no side
            MIN_LENGTH: float = 0.5
            if (direction.length >= MIN_LENGTH):
                self._our_side = direction

    def engagement(self, bio_unit: Unit, local_units: Units) -> Optional[Engagement]:
        """How we trade shots with the enemies engaged with our army, None if none of them can trade with us (workers, overlords...)"""
        self.refresh_army_engagement(local_units)
        enemies: Units = self._engaged_enemies.filter(
            lambda enemy: (
                self.can_be_attacked(enemy, bio_unit)
                and (enemy.can_attack_air if bio_unit.is_flying else enemy.can_attack_ground)
            )
        )
        return evaluate_engagement(bio_unit, enemies, self.fighting_speed(bio_unit))

    def max_range_spot(self, bio_unit: Unit, target: Unit, cover: bool) -> Point2:
        """
        Spot at our max range from the target (risk 0 : we don't anticipate its moves), on our army's side:
        a unit that went past an enemy comes back instead of kiting deeper into their army
        """
        if (target.type_id in [UnitTypeId.TEMPEST, UnitTypeId.BATTLECRUISER]):
            return self.attacking_spot(bio_unit, target, cover)
        prefer_direction: Optional[Point2] = target.position + self._our_side if self._our_side is not None else None
        return self.pick_covered_spot(
            bio_unit,
            self.covered_filter(bio_unit, cover),
            lambda tile_filter: self.bot.map.influence_maps.best_attacking_spot(
                bio_unit, target, risk=0, tile_filter=tile_filter, prefer_direction=prefer_direction,
            ),
        )

    def record_decision(self, bio_unit: Unit, label: str, reference: Optional[Unit] = None, attacking: bool = False):
        self.engagement_decisions[bio_unit.tag] = EngagementDecision(
            self.bot.state.game_loop,
            label,
            reference.position if reference is not None else None,
            attacking,
        )
    
    @override
    async def fight_defense(self, bio_unit: Unit, local_units: Units):
        # # defend the closest base under attack if it's not too close to us
        # bases_under_attack: Expansions = self.bot.expansions.taken.under_attack
        # if (bases_under_attack.amount >= 1):
        #     closest_base_under_attack: Expansion = bases_under_attack.closest_to(bio)
        #     if (closest_base_under_attack.position.distance_to(bio) > 10):
        #         bio.attack(closest_base_under_attack.retreat_position)
        #         return
        
        enemy_units: Units = self.enemy_all.sorted(lambda enemy_unit: (enemy_unit.distance_to(bio_unit), enemy_unit.health + enemy_unit.shield))
        if (enemy_units.amount == 0):
            print("[Error] no enemy units to attack")
            await self.fight(bio_unit, local_units)
            return
        
        defensive_structures: List[UnitTypeId] = [UnitTypeId.BUNKER, UnitTypeId.PLANETARYFORTRESS]
        # bunker mining bunkers aren't used for defense
        close_defensive_structure: Units = self.bot.structures(defensive_structures).tags_not_in(
            self.bot.expansions.bunker_mining_bunkers.tags
        ).filter(
            lambda defense: defense.distance_to(bio_unit) <= 10 and defense.build_progress >= 0.9
        )
        if (close_defensive_structure.amount >= 1):
            closest_defensive_structure: Unit = (
                close_defensive_structure.sorted(
                    lambda structure: (structure.cargo_used, structure.distance_to(bio_unit))
                ).first
            )            
            self.stim(bio_unit)
            self.fight_around_structure(bio_unit, enemy_units, closest_defensive_structure)
        else:
            await self.fight(bio_unit, local_units)

    @override
    async def fight(self, bio_unit: Unit, local_units: Units, chase: bool = False):
        if (chase):
            self.record_decision(bio_unit, 'CHASE')
            await self.fight_by_targets(bio_unit, local_units, chase=True)
            return
        # no enemy around can trade shots with us (workers, overlords...): go for the best targets
        if (not self.fight_engagement(bio_unit, local_units)):
            await self.fight_by_targets(bio_unit, local_units)

    def fight_engagement(self, bio_unit: Unit, local_units: Units) -> bool:
        """
        Out of chases, we move according to the ranges and speeds of the enemies engaged with our army (see bot/combat/engagement.py):
        - some have a shorter range (zealots, zerglings...): kill them first, kiting back from the closest one
        - same range: stay at max range of the closest enemy
        - they all outrange us, some are slower (concussive shell, sieged tank...): close in on the closest of these
        - they all outrange us and are faster: a fight we can't win (should be avoided upstream), stim and close in
        We only shoot what's in range: we never walk towards a target deep in the enemy army.
        False if no enemy around can trade shots with us.
        """
        engagement: Optional[Engagement] = self.engagement(bio_unit, local_units)
        if (engagement is None):
            self.record_decision(bio_unit, 'NO_TRADE')
            return False

        mode: Relation = engagement.mode
        enemy_units_in_range: Units = self.get_enemy_units_in_range(bio_unit)
        if (enemy_units_in_range.amount >= 1 or self.get_potential_targets(bio_unit).amount >= 1):
            self.stim(bio_unit, force=mode != Relation.OUTRANGE)

        # weapon ready: shoot the best target in range (shorter range enemies first when we kite back)
        if (bio_unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD and enemy_units_in_range.amount >= 1):
            targets: Units = enemy_units_in_range
            if (mode == Relation.OUTRANGE):
                shorter_range_in_range: Units = enemy_units_in_range.tags_in(engagement.units(Relation.OUTRANGE).tags)
                if (shorter_range_in_range.amount >= 1):
                    targets = shorter_range_in_range
            target: Unit = self.pick_best_target(targets, bio_unit)
            bio_unit.attack(target)
            self.record_decision(bio_unit, mode.name, target, attacking=True)
            return True

        # otherwise move, around the closest enemy of the relation that decides how we fight
        reference: Unit = engagement.closest(mode)
        covered = self.covered_filter(bio_unit, cover=True)
        if (bio_unit.weapon_cooldown > self.WEAPON_READY_THRESHOLD and self.kite_from_engaged_anchor(bio_unit, reference, covered)):
            self.record_decision(bio_unit, mode.name, reference)
            return True
        if (mode in [Relation.OUTRANGE, Relation.EVEN]):
            bio_unit.move(self.max_range_spot(bio_unit, reference, cover=True))
        else:
            bio_unit.move(self.attacking_spot(bio_unit, reference, cover=True))
        self.record_decision(bio_unit, mode.name, reference)
        return True

    async def fight_by_targets(self, bio_unit: Unit, local_units: Units, chase: bool = False):
        """
        Moves around the best targets: used for chases (always forward, but kiting melee units back),
        and when no enemy around can trade shots with us
        """
        enemy_units_in_range = self.get_enemy_units_in_range(bio_unit)
        potential_targets: Units = self.get_potential_targets(bio_unit)
        buildings_in_range = self.bot.enemy_structures.filter(
            lambda building: bio_unit.target_in_range(building)
        ).sorted(
            lambda building: (building.type_id not in building_priorities, building.health + building.shield)
        )
        local_medivacs: Units = local_units(UnitTypeId.MEDIVAC)
        loaded_medivacs: Units = local_medivacs.filter(lambda unit: unit.cargo_used > 0)

        # Determine if we should kite back or pressure forward
        # This depends on the enemy range + movement speed
        # If their average range is less than our range, kite back
        # If their average speed is less than our speed, and their range similar, kite back
        # Otherwise, pressure forward
        
        average_ground_range: float = Army(local_units, self.bot).average_ground_range
        shorter_range: bool = any([enemy_unit.ground_range < average_ground_range for enemy_unit in enemy_units_in_range])
        other_enemies: Units = self.enemy_fighting.filter(self.is_targetable).sorted(
            lambda enemy_unit: (enemy_unit.distance_to(bio_unit), enemy_unit.shield, enemy_unit.health + enemy_unit.shield)
        )

        # First, handle all chase-specific fallbacks (no unit targets in range)
        if (chase and potential_targets.amount == 0):
            self.stim(bio_unit)
            if (buildings_in_range.amount >= 1 and bio_unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD):
                bio_unit.attack(buildings_in_range.first)
            else:
                all_enemies: Units = self.enemy_all.sorted(lambda e: e.distance_to(bio_unit))
                attackable_enemies: Units = all_enemies.filter(lambda enemy: self.can_be_attacked(enemy, bio_unit))
                if (attackable_enemies.amount >= 1):
                    target: Unit = attackable_enemies.first
                    if (target.type_id in [UnitTypeId.TEMPEST, UnitTypeId.BATTLECRUISER]):
                        best_position: Point2 = self.bot.map.influence_maps.safest_spot_around_unit(target, 2)
                    else:
                        best_position: Point2 = self.bot.map.influence_maps.best_attacking_spot(bio_unit, target)
                    bio_unit.move(best_position)
                else:
                    await super().fight(bio_unit, local_units, chase)
            return

        if (
            enemy_units_in_range.amount >= 1
            or potential_targets.amount >= 1
        ):
            self.stim(bio_unit, force=not shorter_range)

        # out of chases, moves stay inside the zone covered by our anchors (sieged tanks, PF, loaded bunkers)
        cover: bool = not chase

        # ----- CASE 1: MELEE ENGAGEMENT (kite backward, or stick to them when chasing) -----
        if (shorter_range and self.handle_engagement(
            bio_unit,
            enemy_units_in_range,
            other_enemies,
            cover=cover,
            kite_back=not chase,
        )):
            return


        # ----- CASE 2: PURE RANGED ENGAGEMENT (pressure forward) -----
        if (self.handle_engagement(
            bio_unit,
            potential_targets,
            other_enemies,
            cover=cover,
        )):
            return

        # SECONDARY CASE: No targets, but enemy units exist
        if (buildings_in_range.amount >= 1 and bio_unit.weapon_ready):
            self.stim(bio_unit)
            bio_unit.attack(buildings_in_range.first)
            return

        # if everything isn't unloaded, regroup before attacking
        if (loaded_medivacs):
            bio_unit.move(local_units.center)
            return

        self.stim(bio_unit)
        if (other_enemies.amount == 0):
            bio_unit.move(local_units.center)
            return
        target: Unit = other_enemies.first
        bio_unit.move(self.attacking_spot(bio_unit, target, cover))

    @override
    async def harass(self, unit: Unit, local_units: Units, workers: Units):
        self.stim(unit)
        await super().harass(unit, local_units, workers)
    
    @override
    async def kill_buildings(self, unit: Unit, local_units: Units, enemy_buildings: Units):
        target: Unit = enemy_buildings.first
        if (
            unit.health_percentage >= 0.85 and (
                target.health > 100
                or enemy_buildings.amount >= 2
            )
        ):
            self.stim(unit, force=True)
        await super().kill_buildings(unit, local_units, enemy_buildings)
    
    
    @override
    async def disengage(self, bio_unit: Unit, local_units: Units):
        enemy_units_in_range = self.get_enemy_units_in_range(bio_unit)
        
        # handle stim
        self.stim(bio_unit)

        if (enemy_units_in_range.amount >= 1):
            self.hit_n_run(bio_unit, enemy_units_in_range)
        else:
            await self.retreat(bio_unit, local_units)
    
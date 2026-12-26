from __future__ import annotations
import math
from typing import Callable, List, Optional, Set, TYPE_CHECKING

from bot.combat.anchors import Anchor
from bot.combat.formation import Formation
from bot.macro.expansion import Expansion
from bot.macro.expansion_manager import Expansions
from bot.scouting.ghost_units.ghost_units import GhostUnit, GhostUnits
from bot.utils.army import Army
from bot.utils.point2_functions.utils import center, closest_point
from sc2.cache import CachedClass, custom_cache_once_per_frame
from sc2.constants import TARGET_AIR, TARGET_BOTH, TARGET_GROUND
from sc2.ids.buff_id import BuffId
from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units
from bot.utils.unit_functions import calculate_bunker_range
from bot.combat.target_scoring import compute_shot, shot_value, target_sort_key, target_tier
from bot.utils.unit_supply import get_unit_supply, weighted_units_supply
from bot.utils.unit_tags import dont_attack, menacing, menacing_air, tower_types, creep, building_priorities, priority_targets, untargetable, worker_types

if TYPE_CHECKING:
    from bot.superbot import Superbot  # only imported for type hints

class MicroUnit(CachedClass):
    bot: Superbot
    WEAPON_READY_THRESHOLD: float = 6.0
    bonus_against_ground_light: bool = False
    bonus_against_air_light: bool = False
    bonus_against_ground_armored: bool = False
    bonus_against_air_armored: bool = False
    bonus_against_ground_mechanical: bool = False
    bonus_against_air_massive: bool = False    
    PICKUP_RANGE: int = 3
    # Don't chase ghost units (last known positions) further than this
    GHOST_CHASE_RANGE: float = 20
    # Ground units further than this from any valid anchor zone aren't held back by it
    ANCHOR_SEARCH_DISTANCE: float = 15
    # Anti-Armor Missile: -2 armor (and shield armor)
    SHREDDER_ARMOR_REDUCTION: int = 2
    # damage cache shared by every MicroUnit, cleared each frame (see damage_vs_target)
    _damage_cache: dict[tuple, float] = {}
    _damage_cache_loop: int = -1

    def __init__(self, bot: Superbot):
        super().__init__(bot)
        self.bot = bot

    def is_valid_enemy(self, unit: Unit) -> bool:
        # if (not unit.can_be_attacked):
        #     return False
        if (unit.type_id in dont_attack):
            return False
        return True

    def is_fighting_unit(self, unit: Unit) -> bool:
        return unit.can_attack or unit.type_id in menacing
    
    def can_threaten_air(self, unit: Unit) -> bool:
        return unit.can_attack_air or unit.type_id in menacing_air

    def is_tower(self, unit: Unit) -> bool:
        return unit.type_id in tower_types
    
    def is_creep_tumor(self, unit: Unit) -> bool:
        return unit.type_id in creep
    
    def is_targetable(self, enemy: Unit) -> bool:
        """False for undetected cloaked/burrowed units and untargetable ones (adept shade, purification nova)"""
        return enemy.can_be_attacked and enemy.type_id not in untargetable

    def can_be_attacked(self, enemy: Unit, unit: Unit) -> bool:
        if (not self.is_targetable(enemy)):
            return False
        return (
            (enemy.is_flying == False and unit.can_attack_ground)
            or (enemy.is_flying == True and unit.can_attack_air)
        )

    def closest_local_ghost(self, unit: Unit) -> Optional[GhostUnit]:
        local_ghosts: GhostUnits = self.bot.ghost_units.assumed_enemy_units.closer_than(self.GHOST_CHASE_RANGE, unit)
        if (local_ghosts.amount == 0):
            return None
        return local_ghosts.closest_to(unit)

    def filter_bonus_damage(self, unit: Unit) -> bool:
        if (unit.is_light and unit.is_flying and self.bonus_against_air_light):
            return True
        if (unit.is_light and not unit.is_flying and self.bonus_against_ground_light):
            return True
        if (unit.is_armored and unit.is_flying and self.bonus_against_air_armored):
            return True
        if (unit.is_armored and not unit.is_flying and self.bonus_against_ground_armored):
            return True
        if (unit.is_mechanical and not unit.is_flying and self.bonus_against_ground_mechanical):
            return True
        if (unit.is_massive and unit.is_flying and self.bonus_against_air_massive):
            return True
        return False

    @custom_cache_once_per_frame
    def enemy_all(self) -> Units:
        """Everything worth considering: real units, towers, and creep tumors."""
        units = self.bot.enemy_units.filter(self.is_valid_enemy)
        towers = self.bot.enemy_structures.filter(self.is_tower)
        tumors = self.bot.enemy_structures.filter(self.is_creep_tumor)
        return units + towers + tumors

    @custom_cache_once_per_frame
    def enemy_fighting(self) -> Units:
        return self.enemy_all.filter(self.is_fighting_unit)

    @custom_cache_once_per_frame
    def enemy_targetable(self) -> Units:
        """enemy_all without what can't be shot at, to pick targets (enemy_all stays the reference for threats)"""
        return self.enemy_all.filter(self.is_targetable)
           
    def enemies_threatening_air_in_range(
            self, unit: Unit, safety_distance: float = 0, range_override: float | None = None
        ) -> Units:
        # Step 1: get globally valid combat enemies
        threats = self.enemy_all.filter(self.is_fighting_unit)

        # Step 2: optional proximity filter
        if (range_override):
            threats = threats.closer_than(range_override, unit)
        
        return threats.filter(
            lambda enemy: (
                self.can_threaten_air(enemy) and
                enemy.distance_to(unit) <= unit.radius + enemy.radius + enemy.air_range + safety_distance
            )
        )
    
    def enemies_threatening_ground_in_range(
        self, unit: Unit, safety_distance: float = 0, range_override: float | None = None
    ) -> Units:
        """
        Returns enemy units that can threaten the given unit (ground target logic).
        If range_override is set, only considers enemies within that radius first.
        """
        # Step 1: get globally valid combat enemies
        threats = self.enemy_all.filter(self.is_fighting_unit)

        # Step 2: optional proximity filter
        if (range_override):
            threats = threats.closer_than(range_override, unit)

        # Step 3: threat capability check
        threats = threats.filter(
            lambda enemy: (
                (enemy.can_attack_ground or enemy.type_id in menacing)
                and enemy.distance_to(unit) <= unit.radius + enemy.radius + enemy.ground_range + safety_distance
            )
        )

        return threats
    
    def get_potential_targets(self, unit: Unit) -> Units:
        if (unit is None):
            return Units([], self.bot)
        base_range: float = unit.distance_to_weapon_ready + unit.radius

        return self.enemy_targetable.filter(
            lambda enemy: enemy.distance_to(unit) <= (
                base_range + enemy.radius + 
                (unit.ground_range if not enemy.is_flying else unit.air_range)
            )
        )
    
    def get_enemy_units_in_range(self, unit: Unit, include_buildings: bool = False) -> Units:
        if (unit is None):
            return Units([], self.bot)
        
        enemies: Units = (
            self.enemy_targetable
            if not include_buildings
            else (self.bot.enemy_units + self.bot.enemy_structures).filter(
                lambda enemy: self.is_valid_enemy(enemy) and self.is_targetable(enemy)
            )
        )
        return enemies.filter(
            lambda enemy: unit.target_in_range(enemy) and enemy.is_visible
        )
    
    def get_local_enemy_units(self, position: Point2, radius: float = 20, only_menacing: bool = False, include_structures: bool = True) -> Units:
        enemies: Units = self.enemy_all
        if (only_menacing):
            enemies = enemies.filter(self.is_fighting_unit)

        if (not include_structures):
            enemies = enemies.filter(lambda unit: unit.is_structure == False)

        return enemies.filter(
            lambda enemy: enemy.distance_to(position) <= radius + enemy.radius
        )

    def get_local_enemy_buildings(self, position: Point2) -> Units:
        return self.bot.enemy_structures.filter(
            self.is_valid_enemy
        ).closer_than(
            10, position
        ).sorted(
            lambda building: building.health + building.shield
        )
        
    @custom_cache_once_per_frame
    def guardian_shield_sentry_tags(self) -> Set[int]:
        """
        Sentries currently casting Guardian Shield (the GUARDIANSHIELD buff is also on every unit in the aura,
        so the caster is found as the sentry at the center of the effect)
        """
        MAX_DISTANCE: float = 1
        enemy_sentries: Units = self.bot.enemy_units(UnitTypeId.SENTRY)
        if (enemy_sentries.amount == 0):
            return set()
        tags: Set[int] = set()
        for effect in self.bot.state.effects:
            if (effect.id != EffectId.GUARDIANSHIELDPERSISTENT or not effect.is_enemy):
                continue
            for position in effect.positions:
                caster: Unit = enemy_sentries.closest_to(position)
                if (caster.distance_to(position) <= MAX_DISTANCE):
                    tags.add(caster.tag)
        return tags

    def is_priority_target(self, enemy: Unit) -> bool:
        # first focus the workers that are repairing bunkers or planetary fortresses
        if (enemy.type_id in [UnitTypeId.SCV, UnitTypeId.MULE]):
            # a bunker alone or a planetary alone is enough: check each structure that exists
            THRESHOLD: float = 0.5
            repairable_structures: Units = self.bot.enemy_structures([UnitTypeId.BUNKER, UnitTypeId.PLANETARYFORTRESS])
            for structure in repairable_structures:
                if (structure.distance_to(enemy) <= structure.radius + enemy.radius + THRESHOLD and enemy.is_facing(structure)):
                    return True
        return enemy.type_id in priority_targets or enemy.tag in self.guardian_shield_sentry_tags

    def damage_vs_target(self, attacker: Unit, enemy: Unit) -> float:
        """
        Damage of one full attack (armor included, overkill included), cached per frame:
        it only depends on the unit types, upgrades, the enemy's current shield (shield armor) and armor buffs
        """
        game_loop: int = self.bot.state.game_loop
        if (MicroUnit._damage_cache_loop != game_loop):
            MicroUnit._damage_cache.clear()
            MicroUnit._damage_cache_loop = game_loop
        # sc2 only applies the Anti-Armor Missile through the TINT buff, which enemy units don't show:
        # they only have the UISUBTRUCT (or ARMORREDUCTION) one
        shredded_unaccounted: bool = (
            (
                enemy.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTIONUISUBTRUCT)
                or enemy.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTION)
            )
            and not enemy.has_buff(BuffId.RAVENSHREDDERMISSILETINT)
        )
        key: tuple = (
            attacker.type_id,
            attacker.attack_upgrade_level,
            enemy.type_id,
            enemy.armor_upgrade_level,
            enemy.shield_upgrade_level,
            enemy.shield,
            enemy.has_buff(BuffId.GUARDIANSHIELD),
            enemy.has_buff(BuffId.RAVENSHREDDERMISSILETINT),
            shredded_unaccounted,
        )
        if (key not in MicroUnit._damage_cache):
            damage: float = attacker.calculate_damage_vs_target(enemy)[0]
            if (shredded_unaccounted and damage > 0):
                damage += self.SHREDDER_ARMOR_REDUCTION * self.attacks_per_shot(attacker, enemy)
            MicroUnit._damage_cache[key] = damage
        return MicroUnit._damage_cache[key]

    def attacks_per_shot(self, attacker: Unit, enemy: Unit) -> int:
        """Number of hits of the attacker's weapon that can shoot this enemy (e.g. 2 for a Thor on the ground)"""
        target_types: Set[int] = (
            TARGET_BOTH
            if enemy.type_id == UnitTypeId.COLOSSUS
            else TARGET_AIR
            if enemy.is_flying
            else TARGET_GROUND
        )
        return max((weapon.attacks for weapon in attacker._weapons if weapon.type in target_types), default=1)

    def target_score(
        self,
        enemy: Unit,
        attacker: Optional[Unit],
        bonus_damage_filter: Callable[[Unit], bool],
    ) -> tuple:
        """Sort key of a target (lowest = best), see bot/combat/target_scoring.py"""
        value: float = 0
        if (attacker is not None):
            effective_damage, killed = compute_shot(
                self.damage_vs_target(attacker, enemy),
                enemy.health + enemy.shield,
                enemy.has_buff(BuffId.PROTECTIVEBARRIER),
            )
            value = shot_value(
                get_unit_supply(enemy.type_id),
                effective_damage,
                enemy.health_max + enemy.shield_max,
                killed,
                max(enemy.ground_dps, enemy.air_dps),
            )
        return target_sort_key(
            target_tier(self.is_priority_target(enemy), enemy.has_buff(BuffId.RAVENSCRAMBLERMISSILE)),
            enemy.has_buff(BuffId.GHOSTSNIPEDOT),
            value,
            bonus_damage_filter(enemy),
            enemy.shield,
            enemy.health + enemy.shield,
        )

    def pick_best_target(
        self,
        enemy_units_in_range: Units,
        attacker: Optional[Unit] = None,
        bonus_damage_filter: Optional[Callable[[Unit], bool]] = None,
    ) -> Unit:
        """
        attacker: the unit shooting, to score each shot (damage, kill). Without it, targets are only
        ordered by tier, then bonus damage, shield and life.
        bonus_damage_filter defaults to this unit's bonuses (overridden by bunkers, depending on their passengers)
        """
        if (bonus_damage_filter is None):
            bonus_damage_filter = self.filter_bonus_damage
        return min(
            enemy_units_in_range,
            key=lambda enemy: self.target_score(enemy, attacker, bonus_damage_filter),
        )

    @custom_cache_once_per_frame
    def retreat_position(self) -> Point2:
        if (self.bot.expansions.taken.amount <= 1):
            return self.bot.expansions.main.retreat_position
        if (self.bot.scouting.known_enemy_army.supply == 0):
            if (self.bot.expansions.taken.amount < 3):
                return self.bot.expansions.last_taken.retreat_position
            second_to_last_taken_expansion: Expansion = self.bot.expansions.taken[-2]
            return center([self.bot.expansions.last_taken.position, second_to_last_taken_expansion.position])
        
        # if one of our expand is getting harassed, choose this one
        # (units that can't hurt anything, like an overlord, don't count, but detected burrowed units must be cleaned)
        enemy_fighting_units: Units = self.bot.enemy_units.filter(
            lambda enemy: self.is_fighting_unit(enemy) or (enemy.is_burrowed and enemy.can_be_attacked)
        )
        if (enemy_fighting_units.amount >= 1):
            # select enemy harassing
            enemy_units_harassing: Units = enemy_fighting_units.in_distance_of_group(self.bot.expansions.taken.ccs, 15)
            if (enemy_units_harassing.amount >= 1):
                return self.bot.expansions.taken.closest_to(enemy_units_harassing.center).retreat_position

        # if one of our expand is getting harassed by ghost units (probably Lurkers), choose this one
        enemy_fighting_ghosts: GhostUnits = self.bot.ghost_units.assumed_enemy_units.filter(self.is_fighting_unit)
        if (enemy_fighting_ghosts.amount >= 1):
            # select ghost of enemy harassing
            enemy_ghosts_harassing: GhostUnits = enemy_fighting_ghosts.in_distance_of_group(self.bot.expansions.taken.ccs, 15)
            if (enemy_ghosts_harassing.amount >= 1):
                return self.bot.expansions.taken.closest_to(enemy_ghosts_harassing.center).retreat_position

        return self.bot.expansions.taken.without_main.closest_to(self.bot.scouting.known_enemy_army.center).retreat_position
    
        
    async def a_move(self, unit: Unit, target_position: Point2):
        DISTANCE_THRESHOLD: int = 50
        if (unit.distance_to(target_position) > DISTANCE_THRESHOLD):
            target_position: Point2 = unit.position.towards(target_position, 50)
        enemy_units_in_range: Units = self.get_enemy_units_in_range(unit)
        if (unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD and enemy_units_in_range.amount >= 1):
            target: Unit = self.pick_best_target(enemy_units_in_range, unit)
            unit.attack(target)
        else:
            tanks_around: Units = self.bot.units(UnitTypeId.SIEGETANKSIEGED).closer_than(10, unit.position)
            if (tanks_around.amount >= 1):
                unit.move(tanks_around.center)
            else:
                unit.move(target_position)
    
    def safety_disengage(self, flying_unit: Unit) -> bool:
        safety_distance =  0.5 + 2.5 * (1 - math.pow(flying_unit.health_percentage, 2))
        # if medivac is in danger
        menacing_enemy_units = self.enemies_threatening_air_in_range(flying_unit, safety_distance)
        if (menacing_enemy_units.amount == 0):
            return False
        
        # if flying unit in danger, move towards a better retreat position
        retreat_direction: Point2 = flying_unit.position
        for enemy_unit in menacing_enemy_units:
            margin: float = flying_unit.radius + enemy_unit.radius + enemy_unit.air_range + safety_distance
            excess_distance: float = margin - enemy_unit.distance_to(flying_unit)
            retreat_direction = retreat_direction.towards(enemy_unit, -excess_distance)
        retreat_direction = retreat_direction.towards(self.retreat_position, 5 - safety_distance)
        
        # this should help us avoid splash damage like Storms and Biles
        safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_around_point(retreat_direction, air=True)
        flying_unit.move(safest_spot)
        return True
    
    def tank_vision_spot(self, flying_unit: Unit, local_units: Units) -> Optional[Point2]:
        """
        Spot giving vision on the zone our local sieged tanks can shoot at, towards the enemy, as close as possible
        to our army. None if there's no sieged tank, nothing worth covering, or no safe spot.
        """
        NEARBY_ENEMY_DISTANCE: float = 30
        sieged_tanks: Units = local_units(UnitTypeId.SIEGETANKSIEGED)
        if (sieged_tanks.amount == 0):
            return None

        # tanks only shoot ground units
        hidden_ground_enemies: GhostUnits = self.bot.ghost_units.assumed_enemy_units.not_flying
        tank_reach: float = self.bot.map.influence_maps.vision.TANK_RANGE + self.bot.map.influence_maps.vision.RANGE_MARGIN
        hidden_in_range: GhostUnits = hidden_ground_enemies.in_distance_of_group(sieged_tanks, tank_reach)

        enemy_direction: Optional[Point2] = None
        if (hidden_in_range.amount >= 1):
            # hidden enemies our tanks could shoot at: towards the closest one, the first to shoot / be shot
            enemy_direction = min(hidden_in_range, key=lambda ghost: sieged_tanks.closest_distance_to(ghost.position)).position
        else:
            # otherwise towards the known ground enemies around (visible or not)
            nearby_enemy_positions: List[Point2] = [
                enemy.position for enemy in self.bot.enemy_units
                if not enemy.is_flying and sieged_tanks.closest_distance_to(enemy) <= NEARBY_ENEMY_DISTANCE
            ] + [
                ghost.position for ghost in hidden_ground_enemies
                if sieged_tanks.closest_distance_to(ghost.position) <= NEARBY_ENEMY_DISTANCE
            ]
            enemy_direction = center(nearby_enemy_positions) if len(nearby_enemy_positions) >= 1 else None
        # no enemy around: nothing to give vision on
        if (enemy_direction is None):
            return None

        local_ground_units: Units = local_units.filter(lambda unit: not unit.is_flying)
        anchor: Point2 = local_ground_units.center if local_ground_units.amount >= 1 else sieged_tanks.center
        return self.bot.map.influence_maps.vision.tank_vision_spot(flying_unit, sieged_tanks, enemy_direction, anchor)

    def cover_destination(self, unit: Unit, destination: Point2) -> Point2:
        """
        Keeps a ground unit's move inside the zone covered by our anchors (sieged tanks, PF, loaded bunkers),
        if one is close enough. Shooting isn't constrained, only moving.
        """
        if (unit.is_flying):
            return destination
        cover_point: Optional[Point2] = self.bot.anchors.cover_point(destination, unit, self.ANCHOR_SEARCH_DISTANCE)
        return destination if cover_point is None else cover_point

    def covered_filter(self, unit: Unit, cover: bool) -> Optional[Callable[[Point2], bool]]:
        """Tile filter keeping the unit inside the anchors' covered zone, None if it isn't constrained"""
        if (not cover or unit.is_flying):
            return None
        return self.bot.anchors.covered_filter(unit, self.ANCHOR_SEARCH_DISTANCE)

    def pick_covered_spot(
        self,
        unit: Unit,
        covered: Optional[Callable[[Point2], bool]],
        pick: Callable[[Optional[Callable[[Point2], bool]]], Optional[Point2]],
    ) -> Point2:
        """
        Picks the best tile among the covered ones, so the influence map still chooses where to go.
        If no tile in reach is covered (unit out of the zone), heads to the zone's edge instead.
        """
        if (covered is None):
            return pick(None)
        spot: Optional[Point2] = pick(covered)
        if (spot is not None):
            return spot
        return self.cover_destination(unit, pick(None))

    def outranges(self, unit: Unit, target: Unit) -> bool:
        our_range: float = unit.air_range if target.is_flying else unit.ground_range
        their_range: float = target.air_range if unit.is_flying else target.ground_range
        return their_range < our_range

    def attacking_spot(self, unit: Unit, target: Unit, cover: bool = False, kite_back: bool = False) -> Point2:
        """
        kite_back: against a target we outrange, stay at max range instead of anticipating its escape
        (normal fight: make it walk into us; chases keep the default to stay on it)
        """
        if (target.type_id in [UnitTypeId.TEMPEST, UnitTypeId.BATTLECRUISER]):
            best_position: Point2 = self.bot.map.influence_maps.safest_spot_around_point(target.position, 2, air=unit.is_flying)
            return self.cover_destination(unit, best_position) if cover else best_position
        DEFAULT_RISK: float = 0.7
        risk: float = 0 if kite_back and self.outranges(unit, target) else DEFAULT_RISK
        return self.pick_covered_spot(
            unit,
            self.covered_filter(unit, cover),
            lambda tile_filter: self.bot.map.influence_maps.best_attacking_spot(unit, target, risk=risk, tile_filter=tile_filter),
        )

    def hit_n_run(self, unit: Unit, enemy_units: Units, cover: bool = False, kite_back: bool = False):
        """
        enemy_units can include targets out of range (potential targets).
        Weapon ready: shoot the best target in range, or head to the best attacking spot if none is.
        Weapon on cooldown: reposition towards the best target overall.
        """
        if (enemy_units.amount == 0):
            return
        target: Unit = self.pick_best_target(enemy_units, unit)
        covered: Optional[Callable[[Point2], bool]] = self.covered_filter(unit, cover)

        if (unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD):
            targets_in_range: Units = enemy_units.filter(lambda enemy: unit.target_in_range(enemy))
            if (targets_in_range.amount >= 1):
                unit.attack(self.pick_best_target(targets_in_range, unit))
            else:
                unit.move(self.attacking_spot(unit, target, cover, kite_back))
            return

        if (self.kite_from_engaged_anchor(unit, target, covered)):
            return

        unit.move(self.attacking_spot(unit, target, cover, kite_back))

    def kite_from_engaged_anchor(self, unit: Unit, target: Unit, covered: Optional[Callable[[Point2], bool]]) -> bool:
        """
        The enemy walked into an anchor's range: kite back to make it overcommit.
        False if no anchor is engaged, or if the unit isn't held in the anchors' zone (covered is None).
        """
        if (covered is None):
            return False
        engaged_anchor: Optional[Anchor] = self.bot.anchors.engaged_anchor(unit, target, self.ANCHOR_SEARCH_DISTANCE)
        if (engaged_anchor is None):
            return False
        # safest_spot_away moves away from the given point: give it one on the enemy side
        enemy_side: Point2 = unit.position + engaged_anchor.threat_direction
        unit.move(self.pick_covered_spot(
            unit,
            covered,
            lambda tile_filter: self.bot.map.influence_maps.safest_spot_away(unit, enemy_side, tile_filter=tile_filter),
        ))
        return True

    def handle_engagement(
        self,
        unit: Unit,
        enemy_units_in_range: Units,
        other_enemies: Units,
        cover: bool = False,
        kite_back: bool = False,
    ) -> bool:

        # If someone is in range → hit'n'run
        if (enemy_units_in_range.amount >= 1):
            self.hit_n_run(unit, enemy_units_in_range, cover, kite_back)
            return True

        if (other_enemies.amount >= 1):
            closest_target: Unit = other_enemies.closest_to(unit)
            unit.move(self.attacking_spot(unit, closest_target, cover, kite_back))
            return True
        return False
    
    
    def structure_covers(self, structure: Unit, enemy: Unit) -> bool:
        """True if the defensive structure can shoot the enemy (an empty bunker covers nothing)"""
        if (structure.type_id == UnitTypeId.BUNKER):
            # bunker mining bunkers only carry SCVs
            if (structure.cargo_used == 0 or structure.tag in self.bot.expansions.bunker_mining_bunkers.tags):
                return False
            bunker_ground_range, bunker_air_range = calculate_bunker_range(self.bot, structure)
            bunker_range: float = bunker_air_range if enemy.is_flying else bunker_ground_range
            return structure.distance_to(enemy) <= bunker_range + enemy.radius
        return structure.target_in_range(enemy)

    def wins_local_fight(self, unit: Unit, enemies: Units) -> bool:
        """Compares our fighting units (and loaded bunkers) around the enemies with theirs, weighted by health"""
        LOCAL_RADIUS: float = 10
        enemy_center: Point2 = enemies.center
        local_enemies: Units = self.enemy_fighting.filter(
            lambda enemy: enemy.type_id not in worker_types and enemy.distance_to(enemy_center) <= LOCAL_RADIUS
        )
        defensive_bunkers: Units = self.bot.structures(UnitTypeId.BUNKER).tags_not_in(
            self.bot.expansions.bunker_mining_bunkers.tags
        )
        local_allies: Units = (self.bot.units + defensive_bunkers).filter(
            lambda ally: (
                ally.tag == unit.tag
                or (ally.type_id not in worker_types and ally.distance_to(enemy_center) <= LOCAL_RADIUS)
            )
        )
        return weighted_units_supply(local_allies) >= weighted_units_supply(local_enemies)

    def fight_around_structure(self, unit: Unit, enemy_units: Units, structure: Unit):
        if (not structure):
            return
        close_townhalls: Units = self.bot.townhalls.filter(lambda townhall: townhall.distance_to(unit) <= 20)
        closest_townhall: Unit = close_townhalls.closest_to(unit) if close_townhalls.amount >= 1 else None
        retreat_position: Point2 = structure.position if close_townhalls.amount == 0 else center([structure.position, closest_townhall.position])

        if (enemy_units.amount == 0):
            unit.move(retreat_position)

        enemy_units_in_range: Units = self.get_enemy_units_in_range(unit)

        if (unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD and enemy_units_in_range.amount >= 1):
            target: Unit = self.pick_best_target(enemy_units_in_range, unit)
            unit.attack(target)
        else:
            # if no enemy units are menacing something else than the bunker
            # defend by the bunker
            # otherwise get out and fight
            other_structures_than_bunkers: Units = self.bot.structures.filter(lambda structure: structure.type_id != UnitTypeId.BUNKER)
            menacing_enemy_units: Units = enemy_units.filter(
                lambda enemy_unit: (
                    other_structures_than_bunkers.in_attack_range_of(enemy_unit).amount >= 1
                    or self.bot.workers.in_attack_range_of(enemy_unit).amount >= 1
                )
            )
            # enemies the structure can't shoot kill workers/buildings freely: step out if we win the fight
            # (e.g. an adept in the mineral line, out of an empty bunker's range)
            uncovered_targets: Units = menacing_enemy_units.filter(
                lambda enemy_unit: self.is_targetable(enemy_unit) and not self.structure_covers(structure, enemy_unit)
            )
            if (uncovered_targets.amount >= 1 and self.wins_local_fight(unit, uncovered_targets)):
                self.hit_n_run(unit, uncovered_targets, kite_back=True)
                return

            if (menacing_enemy_units.amount == 0 or menacing_enemy_units.closest_distance_to(structure) <= 8):
                if (structure.cargo_left >= 1):
                    unit.move(structure.position.towards(retreat_position, 2))
                elif (unit.distance_to(retreat_position) > 2):
                    unit.move(self.cover_destination(unit, retreat_position))
                else:
                    safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_around_unit(structure)
                    unit.move(self.cover_destination(unit, safest_spot))
            else:
                # never order an attack on an adept shade / phased disruptor
                targetable_enemy_units: Units = enemy_units.filter(self.is_targetable)
                if (unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD and targetable_enemy_units.amount >= 1):
                    target: Unit = self.pick_best_target(targetable_enemy_units, unit)
                    unit.attack(target)
                else:
                    safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_around_unit(structure)
                    unit.move(safest_spot)
    
    async def fight(self, unit: Unit, local_units: Units, chase: bool = False):
        attackable_enemies: Units = self.bot.enemy_units.filter(lambda enemy: self.can_be_attacked(enemy, unit))
        if (attackable_enemies.amount >= 1):
            closest_enemy_unit: Unit = attackable_enemies.closest_to(unit)
            unit.attack(closest_enemy_unit)
            return
        closest_ghost_unit: Optional[GhostUnit] = self.closest_local_ghost(unit)
        if (closest_ghost_unit is None):
            safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_around_unit(unit)
            unit.move(safest_spot)
            return
        unit.attack(closest_ghost_unit.position)

    async def fight_defense(self, unit: Unit, local_units: Units):
        await self.fight(unit, local_units)

    async def fight_unload(self, unit: Unit, local_units: Units, drop_target: Point2):
        await self.fight(unit, local_units)

    async def harass(self, unit: Unit, local_units: Units, workers: Units):
        # calculate the range of the unit based on its movement speed + range + cooldown
        closest_worker: Unit = workers.closest_to(unit)
        worker_potential_targets: Units = self.get_potential_targets(unit).sorted(
            lambda worker: ((worker.health + worker.shield), worker.distance_to(unit))
        )

        buildings_in_range: Units = self.bot.enemy_structures.filter(
            lambda building: unit.target_in_range(building)
        ).sorted(
            lambda building: (building.type_id not in building_priorities, building.health + building.shield)
        )
        
        # first case : we're dangerously close to a worker + low on life => retreat to a safer spot
        if (unit.health <= 10 and workers.closest_distance_to(unit) <= 1.5):
            unit.move(unit.position.towards(closest_worker, -1))
            # safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_away(unit, workers.closest_to(unit), range_modifier=unit.health_percentage)
            # unit.move(safest_spot)
            return
        
        # in these case we should target a worker
        if (worker_potential_targets.amount >= 1 or unit.weapon_cooldown > self.WEAPON_READY_THRESHOLD or buildings_in_range.amount == 0):
            # define the best target
            target: Unit = worker_potential_targets.first if worker_potential_targets.amount >= 1 else closest_worker
            # if we're not on cooldown and workers are really close, run away
            if (unit.weapon_cooldown > self.WEAPON_READY_THRESHOLD):
                if (workers.closest_distance_to(unit) <= 1.5 and unit.health_percentage < 1):
                    # safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_away(unit, workers.closest_to(unit), range_modifier=unit.health_percentage)
                    # unit.move(safest_spot)
                    unit.move(unit.position.towards(closest_worker, -1))
                else:
                    # move towards the unit but not too close
                    best_position: Point2 = self.bot.map.influence_maps.best_attacking_spot(unit, target, risk=1)
                    unit.move(best_position)
            # if we're on cooldown, shoot at it
            else:
                unit.attack(target)
        else:
            unit.attack(buildings_in_range.first)
    
    async def kill_buildings(self, unit: Unit, local_units: Units, enemy_buildings: Units):
        target: Unit = enemy_buildings.first
        if (unit.weapon_cooldown > self.WEAPON_READY_THRESHOLD):
            unit.move(target.position)
            return
        in_range_enemy_buildings: Units = enemy_buildings.filter(lambda building: unit.target_in_range(building))
        if (in_range_enemy_buildings.amount >= 1):
            target = in_range_enemy_buildings.first
        unit.attack(target)
    
    async def attack_nearest_base(self, unit: Unit, army: Army, target: Point2):
        await self.chase_buildings(unit, army, target)
      
    async def chase_buildings(self, unit: Unit, army: Army, target: Point2):
        enemy_units_in_range = self.get_enemy_units_in_range(unit)
        formation: Optional[Formation] = army.formation
        slot: Optional[Point2] = None if formation is None else formation.slots.get(unit.tag)
        if (unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD and enemy_units_in_range.amount >= 1):
            unit.attack(self.pick_best_target(enemy_units_in_range, unit))
        elif (slot is not None):
            self.move_to_slot(unit, formation, slot)
        elif (army.leader is not None and unit.distance_to(army.leader) > 3):
            unit.move(army.leader)
        else:
            await self.a_move(unit, target)

    def move_to_slot(self, unit: Unit, formation: Formation, slot: Point2):
        # while the formation advances, aim ahead of the slot so units don't stop at each step
        SLOT_LEAD: float = 2
        REORDER_TOLERANCE: float = 0.75
        ARRIVED_DISTANCE: float = 0.5
        destination: Point2 = slot if formation.leader_should_wait else slot + formation.axis * SLOT_LEAD
        if (
            unit.is_moving
            and isinstance(unit.order_target, Point2)
            and unit.order_target.distance_to(destination) < REORDER_TOLERANCE
        ):
            return
        if (unit.distance_to(destination) < ARRIVED_DISTANCE):
            return
        unit.move(destination)

    async def disengage(self, unit: Unit, local_units: Units):
        await self.retreat(unit, local_units)

    async def scout(self, unit: Unit, local_units: Units):
        unit.move(self.bot.expansions.enemy_main.mineral_line)

    async def defend(self, unit: Unit, local_units: Units, target: Point2):
        unit.attack(target)
    
    async def heal_up(self, unit: Unit, local_units: Units):
        if (unit.distance_to(local_units.center) > 5):
            unit.move(local_units.center)
    
    async def retreat(self, unit: Unit, local_units: Units):
        if (self.bot.townhalls.amount == 0):
            return
        await self.retreat_to(unit, local_units, self.retreat_position)

    async def retreat_to(self, unit: Unit, local_units: Units, retreat_position: Point2, regroup: bool = True):
        """
        Moves back to the given position, shooting what's in range on the way.
        With regroup, units too far from their army join it first.
        """
        # attack changelings and stuff
        enemy_units_in_range: Units = self.bot.enemy_units.in_attack_range_of(unit)
        if (enemy_units_in_range.amount >= 1):
            attackable_enemy_units_in_range: Units = enemy_units_in_range.filter(lambda enemy: self.can_be_attacked(enemy, unit))
            # only shoot when the weapon is ready, otherwise keep running away
            if (attackable_enemy_units_in_range.amount >= 1 and unit.weapon_cooldown <= self.WEAPON_READY_THRESHOLD):
                target: Unit = self.pick_best_target(attackable_enemy_units_in_range, unit)
                unit.attack(target)
                return
            # don't run away from units that can't hurt us (undetected burrowed zergling...), or we never settle next to them
            fighting_enemies_in_range: Units = enemy_units_in_range.filter(self.is_fighting_unit)
            if (fighting_enemies_in_range.amount >= 1):
                safest_spot: Point2 = self.bot.map.influence_maps.safest_spot_away(unit, fighting_enemies_in_range.closest_to(unit))
                unit.move(safest_spot)
                return

        # Don't get in the way of flying buildings (townhalls, and production buildings landing
        # after an addon swap: the main's retreat position is the wall's barracks spot)
        flying_buildings: Units = self.bot.structures({
            UnitTypeId.ORBITALCOMMANDFLYING,
            UnitTypeId.COMMANDCENTERFLYING,
            UnitTypeId.BARRACKSFLYING,
            UnitTypeId.FACTORYFLYING,
            UnitTypeId.STARPORTFLYING,
        })
        # only the buildings heading (or hovering) close to us matter, not the ones flying far away
        landing_spots: List[Point2] = [
            flying_building.order_target if isinstance(flying_building.order_target, Point2) else flying_building.position
            for flying_building in flying_buildings
        ]
        close_landing_spots: List[Point2] = [spot for spot in landing_spots if unit.distance_to(spot) < 5]
        if (len(close_landing_spots) >= 1):
            landing_spot: Point2 = closest_point(unit.position, close_landing_spots)
            retreat_position = unit.position.towards(landing_spot, -10)
        
        if (unit.is_flying and self.safety_disengage(unit)):
            return
        if (unit.distance_to(retreat_position) < 5):
            return    
        if (regroup and unit.distance_to(local_units.center) > 8):
            unit.move(local_units.center)
        else:
            unit.move(retreat_position)
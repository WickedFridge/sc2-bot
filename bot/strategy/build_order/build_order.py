from __future__ import annotations

from collections import Counter
from functools import partial
from typing import TYPE_CHECKING, List, Optional, Set
from bot.army_composition.composition import Composition
from bot.strategy.build_order.addon_swap import AddonDetachSwap, AddonSwap, SwapPlan, SwapState
from bot.strategy.build_order.addon_swap.attach_swap import AddonAttachSwap
from bot.strategy.build_order.bo_names import BuildOrderName
from bot.strategy.build_order.build_order_step import BuildOrderStep
from bot.strategy.build_order.production_queue import ProductionQueue
# from sc2.bot_ai import BotAI
from bot.strategy.strategy_types import Situation
from sc2.cache import CachedClass, custom_cache_once_per_frame
from sc2.ids.unit_typeid import UnitTypeId
from sc2.ids.upgrade_id import UpgradeId
from sc2.unit import Unit
from sc2.units import Units
from bot.utils.unit_functions import get_addon_id
from ...utils.unit_tags import reactors, techlab_units, techlabs

if TYPE_CHECKING:
    from bot.superbot import Superbot
    from bot.utils.army import Army

def addon_group(addon_type: UnitTypeId) -> list[UnitTypeId]:
    """Return all addon types functionally equivalent to the given one."""
    if (addon_type in reactors):
        return reactors
    if (addon_type in techlabs):
        return techlabs
    return [addon_type]

# Owning production building for each concrete (non-generic) addon type.
addon_owner: dict[UnitTypeId, UnitTypeId] = {
    UnitTypeId.BARRACKSTECHLAB: UnitTypeId.BARRACKS,
    UnitTypeId.BARRACKSREACTOR: UnitTypeId.BARRACKS,
    UnitTypeId.FACTORYTECHLAB: UnitTypeId.FACTORY,
    UnitTypeId.FACTORYREACTOR: UnitTypeId.FACTORY,
    UnitTypeId.STARPORTTECHLAB: UnitTypeId.STARPORT,
    UnitTypeId.STARPORTREACTOR: UnitTypeId.STARPORT,
}

class BuildOrder(CachedClass):
    steps: List[BuildOrderStep]
    name: BuildOrderName
    # "major.minor", recorded with each game. Bump the minor for a tweak, the major for a rework :
    # the build selector ignores games played with another major, so a reworked build is re-explored
    version: str = "1.0"
    swap_plans: List[SwapPlan]
    production_queues: List[ProductionQueue]
    equivalences: dict[UnitTypeId, List[UnitTypeId]] = {
        UnitTypeId.SUPPLYDEPOT: [UnitTypeId.SUPPLYDEPOTLOWERED],
        UnitTypeId.BARRACKS: [UnitTypeId.BARRACKSFLYING],
        UnitTypeId.FACTORY: [UnitTypeId.FACTORYFLYING],
        UnitTypeId.STARPORT: [UnitTypeId.STARPORTFLYING],
        UnitTypeId.COMMANDCENTER: [
            UnitTypeId.COMMANDCENTERFLYING,
            UnitTypeId.ORBITALCOMMAND,
            UnitTypeId.ORBITALCOMMANDFLYING,
            UnitTypeId.PLANETARYFORTRESS,
        ],
        UnitTypeId.TECHLAB:[UnitTypeId.BARRACKSTECHLAB, UnitTypeId.FACTORYTECHLAB, UnitTypeId.STARPORTTECHLAB],
        UnitTypeId.REACTOR: [UnitTypeId.BARRACKSREACTOR, UnitTypeId.FACTORYREACTOR, UnitTypeId.STARPORTREACTOR],
        UnitTypeId.BARRACKSTECHLAB: [UnitTypeId.FACTORYTECHLAB, UnitTypeId.STARPORTTECHLAB, UnitTypeId.TECHLAB],
        UnitTypeId.BARRACKSREACTOR: [UnitTypeId.FACTORYREACTOR, UnitTypeId.STARPORTREACTOR, UnitTypeId.REACTOR],
        UnitTypeId.FACTORYTECHLAB: [UnitTypeId.BARRACKSTECHLAB, UnitTypeId.STARPORTTECHLAB, UnitTypeId.TECHLAB],
        UnitTypeId.FACTORYREACTOR: [UnitTypeId.BARRACKSREACTOR, UnitTypeId.STARPORTREACTOR, UnitTypeId.REACTOR],
        UnitTypeId.STARPORTTECHLAB: [UnitTypeId.BARRACKSTECHLAB, UnitTypeId.FACTORYTECHLAB, UnitTypeId.TECHLAB],
        UnitTypeId.STARPORTREACTOR: [UnitTypeId.BARRACKSREACTOR, UnitTypeId.FACTORYREACTOR, UnitTypeId.REACTOR],
    }
    in_base_cc: bool = False
    is_defensive_response: bool = False
    default_defensive_response: Optional[BuildOrder] = None
    defensive_responses: dict[Situation, BuildOrder | None] = {}
    # Army units trained before the others (in this order) while the build order isn't completed,
    # whatever their composition priority. The others keep following the composition priority.
    priority_units: List[UnitTypeId] = []

    def __init__(self, bot: Superbot):
        super().__init__(bot)
        self.swap_plans = []
        self.production_queues = []
        self._completed = False

    @property
    def addon_transfer_map(self) -> dict[int, UnitTypeId]:
        """
        Maps addon_tag → desired_addon_type for every swap that is past PENDING.
        During and after a transfer, the addon's real in-game type may differ
        (e.g. REACTOR instead of FACTORYREACTOR) — this map lets unit_amount
        count it under the type the build order originally requested.
        """
        return {
            plan.addon_tag: plan.desired_addon_type
            for plan in self.swap_plans
            if plan.addon_tag is not None and plan.state != SwapState.PENDING
        }

    def unit_amount(self, unit_id: UnitTypeId, include_pending: bool = True) -> int:
        unit_ids: list[UnitTypeId] = [unit_id]
        if (unit_id in self.equivalences):
            unit_ids.extend(self.equivalences[unit_id])

        count: int = (
            self.bot.structures(unit_ids).ready.amount
            + self.bot.units(unit_ids).ready.amount
        )

        # For each transferring addon, adjust the count:
        # - its real in-game type may already be counted under unit_ids → subtract 1
        # - if its desired_addon_type matches unit_id → add 1 back
        if (include_pending):
            count += int(max(self.bot.already_pending(unit_id), self.bot.structures(unit_ids).not_ready.amount))

        return count

    def reconcile(self, previous_swap_plans: list[SwapPlan] = []) -> None:
        plans_to_prepend: list[SwapPlan] = []
        current_addons: list[UnitTypeId] = [addon.type_id for addon in self.bot.structures(reactors + techlabs)]
        print("[reconcile] current addons:", current_addons)
        print("[reconcile] target addons:", self.current_addons)

        # Multiset diff: only addons present in the target but missing from
        # the concrete state are blocking. Surplus addons are not an issue
        # on their own — they become donors for a matching shortage below.
        current_counts: Counter[UnitTypeId] = Counter(current_addons)
        target_counts: Counter[UnitTypeId] = Counter(self.current_addons)
        missing_addons: list[UnitTypeId] = list((target_counts - current_counts).elements())
        surplus_addons: list[UnitTypeId] = list((current_counts - target_counts).elements())
        print("[reconcile] missing addons:", missing_addons)
        print("[reconcile] surplus addons:", surplus_addons)

        # For each missing addon, look for a surplus addon of the same
        # functional family (reactor/techlab) to reroute via an AddonSwap.
        for missing_type in missing_addons:
            recipient_type: Optional[UnitTypeId] = addon_owner.get(missing_type)
            if (recipient_type is None):
                continue  # generic addon target — no specific building to route it to

            group: list[UnitTypeId] = addon_group(missing_type)
            surplus_type: Optional[UnitTypeId] = next(
                (addon for addon in surplus_addons if addon in group and addon in addon_owner),
                None,
            )
            if (surplus_type is None):
                continue  # no spare donor addon of this family

            donor_type: UnitTypeId = addon_owner[surplus_type]
            surplus_addons.remove(surplus_type)

            addon_family: UnitTypeId = UnitTypeId.REACTOR if (missing_type in reactors) else UnitTypeId.TECHLAB
            # Un swap identique encore PENDING dans le build précédent : on le reprend
            # tel quel plutôt que d'en créer un second pour le même addon.
            carried_plan: Optional[SwapPlan] = next(
                (p for p in previous_swap_plans
                if isinstance(p, AddonSwap)
                and p.state == SwapState.PENDING
                and p.donor_type == donor_type
                and p.recipient_type == recipient_type
                and addon_group(p.desired_addon_type) == group
                and p not in plans_to_prepend),
                None,
            )
            if (carried_plan is not None):
                print(f"[reconcile] Carrying over pending swap {carried_plan.name} — covers missing {missing_type.name}.")
                plans_to_prepend.append(carried_plan)
                continue
            print(
                f"[reconcile] surplus {surplus_type.name} ({donor_type.name}) covers missing "
                f"{missing_type.name} ({recipient_type.name}) — injecting AddonSwap."
            )
            plans_to_prepend.append(AddonSwap(self.bot, donor_type, recipient_type, addon_family))

        # In-progress swaps carried over from a previous build order (BO switch):
        # abort the ones this build order no longer needs, but keep driving the
        # ones that still deliver something this build order's target requires —
        # otherwise the donor/recipient are left stranded mid-transfer.
        for plan in previous_swap_plans:
            # only swaps with a building actually mid-transfer: a plan still waiting on
            # its condition would be evaluated against the previous build's context.
            # PENDING plans still useful were already carried over by the diff above.
            if (plan.is_finished or not plan.is_active or plan in plans_to_prepend):
                continue

            group: list[UnitTypeId] = addon_group(plan.desired_addon_type)
            addon_family_needed: bool = any(addon in group for addon in self.current_addons)
            
            if (not addon_family_needed):
                print(f"[reconcile] Aborting in-progress swap {plan.name} — family no longer needed.")
                plan.state = SwapState.ABORTED
                continue

            # La famille est toujours voulue, mais le swap déplacerait l'addon
            # d'un donor qui doit le garder (ex: BARRACKSREACTOR dans la cible,
            # aucun FACTORYREACTOR manquant) : tant que le donor est encore au
            # sol avec son addon, on interrompt plutôt que de le faire décoller.
            if (isinstance(plan, AddonSwap) and plan.donor_tag is not None and plan.donor is not None):
                donor_addon: UnitTypeId = plan.desired_addon_type
                addon_family: UnitTypeId = UnitTypeId.REACTOR if (donor_addon in reactors) else UnitTypeId.TECHLAB
                recipient_addon: Optional[UnitTypeId] = get_addon_id(addon_family, plan.recipient_type)
                donor_addon_has_surplus: bool = current_counts[donor_addon] > target_counts[donor_addon]
                recipient_addon_missing: bool = (
                    recipient_addon is not None
                    and target_counts[recipient_addon] > current_counts[recipient_addon]
                )
                if (not donor_addon_has_surplus and not recipient_addon_missing):
                    print(f"[reconcile] Aborting in-progress swap {plan.name} — donor must keep its addon.")
                    plan.state = SwapState.ABORTED
                    continue

            # La famille est toujours voulue. Cherche si CE build order déclare
            # un swap PENDING pour la même famille (= dit qui doit la recevoir).
            matching_declared_plan = next(
                (p for p in self.swap_plans
                if p.state == SwapState.PENDING
                and addon_group(p.desired_addon_type) == group),
                None,
            )

            if (matching_declared_plan is not None and plan.recipient_tag is None):
                # Le donor a déjà décollé mais pas encore choisi de recipient :
                # on redirige le swap en cours vers le nouveau destinataire
                # au lieu de le laisser partir dans le vide.
                print(f"[reconcile] Retargeting in-progress swap {plan.name} -> {matching_declared_plan.recipient_type.name}")
                plan.recipient_type = matching_declared_plan.recipient_type
                plan.recipient_flying_type = plan.flying_correspondances.get(matching_declared_plan.recipient_type)
                plan.desired_addon_type = matching_declared_plan.desired_addon_type
                # on retire le plan déclaré doublon pour ne pas créer 2 swaps pour 1 addon
                self.swap_plans.remove(matching_declared_plan)
                plans_to_prepend.append(plan)
                continue

            # recipient déjà committé (Path B, ou déjà en RECIPIENT_LANDING) :
            # trop tard pour rediriger proprement, on laisse finir puis ça sera
            # rattrapé par reposition_buildings/detach normalement.
            plans_to_prepend.append(plan)

        # --- NOUVEAU : addons libres (génériques, orphelins) non trackés par un
        # swap actif. Le diff multiset ci-dessus ne les voit jamais : un addon
        # générique satisfait fictivement une step côté "target" (via
        # equivalences) ET compte identiquement côté "réel", donc missing/surplus
        # restent vides même si personne ne va réellement l'attacher.
        owned_addon_tags: set[int] = {
            plan.addon_tag
            for plan in plans_to_prepend + self.swap_plans
            if (plan.addon_tag is not None and not plan.is_finished)
        }
        free_addons: Units = self.bot.structures([UnitTypeId.REACTOR, UnitTypeId.TECHLAB]).filter(
            lambda a: a.tag not in owned_addon_tags and a.is_ready
        )

        for addon in free_addons:
            addon_family: UnitTypeId = (
                UnitTypeId.REACTOR if addon.type_id == UnitTypeId.REACTOR else UnitTypeId.TECHLAB
            )
            group: list[UnitTypeId] = addon_group(addon_family)

            matching_declared_plan: Optional[SwapPlan] = next(
                (p for p in self.swap_plans
                if p.state == SwapState.PENDING
                and addon_group(p.desired_addon_type) == group),
                None,
            )
            if (matching_declared_plan is None):
                continue  # rien n'en a besoin actuellement — reposition_buildings s'en chargera

            print(
                f"[reconcile] Free-standing {addon.type_id.name} (tag={addon.tag}) found — "
                f"injecting AddonAttachSwap for {matching_declared_plan.recipient_type.name}."
            )
            plans_to_prepend.append(AddonAttachSwap(
                self.bot,
                recipient_type=matching_declared_plan.recipient_type,
                desired_addon_type=addon_family,
            ))
            self.swap_plans.remove(matching_declared_plan)

        # Swaps still delivering an addon: their recipient has no addon yet, but it's on its way.
        in_flight_swaps: list[SwapPlan] = [
            plan for plan in plans_to_prepend
            if isinstance(plan, AddonSwap) and plan.is_active
        ]
        # A recipient only satisfies one plan: 2 identical swaps target 2 different buildings.
        satisfied_recipient_tags: Set[int] = set()
        # Addons of the donors, each one can only be given once.
        donor_addons: Counter[UnitTypeId] = Counter(
            addon.type_id for addon in self.bot.structures(reactors + techlabs)
            if addon.tag not in owned_addon_tags
        )

        for index, plan in enumerate(self.swap_plans):
            if (plan.state != SwapState.PENDING):
                continue

            desired_group: list[UnitTypeId] = addon_group(plan.desired_addon_type)

            # Case 0: a swap carried over from the previous build already delivers this addon → DONE
            covering_swap: Optional[SwapPlan] = next(
                (
                    swap for swap in in_flight_swaps
                    if swap.recipient_type == plan.recipient_type
                    and addon_group(swap.desired_addon_type) == desired_group
                ),
                None,
            )
            if (covering_swap is not None):
                print(f"[reconcile] {plan.name} covered by in-progress swap {covering_swap.name} — DONE.")
                in_flight_swaps.remove(covering_swap)
                plan.state = SwapState.DONE
                continue

            # Case 1: recipient already has a functionally equivalent addon → DONE
            recipient_with_equivalent_addon: Optional[Unit] = next(
                (
                    structure for structure in self.bot.structures(plan.recipient_type)
                    if structure.tag not in satisfied_recipient_tags
                    and structure.has_add_on
                    and self.bot.structures.find_by_tag(structure.add_on_tag) is not None
                    and self.bot.structures.find_by_tag(structure.add_on_tag).type_id in desired_group
                ),
                None,
            )
            if (recipient_with_equivalent_addon is not None):
                print(f"[reconcile] {plan.name} already satisfied (equivalent addon) — DONE.")
                satisfied_recipient_tags.add(recipient_with_equivalent_addon.tag)
                plan.state = SwapState.DONE
                continue

            # Case 2: donor exists with a non-equivalent addon → inject detach swap
            donor_with_wrong_addon: bool = any(
                structure.has_add_on
                and self.bot.structures.find_by_tag(structure.add_on_tag) is not None
                and self.bot.structures.find_by_tag(structure.add_on_tag).type_id not in desired_group
                for structure in self.bot.structures(plan.donor_type)
            )
            # No detach if another swap of this build already moves the wrong addon elsewhere:
            # the detach would run first and leave that swap without a donor. A swap towards
            # the same recipient type doesn't count, it would take the recipient of this plan.
            wrong_addon_already_moving: bool = any(
                other is not plan
                and other.state == SwapState.PENDING
                and other.donor_type == plan.donor_type
                and other.recipient_type != plan.recipient_type
                and addon_group(other.desired_addon_type) != desired_group
                for other in self.swap_plans
            )
            if (donor_with_wrong_addon and not wrong_addon_already_moving):
                print(f"[reconcile] {plan.name} donor has wrong addon — injecting AddonDetachSwap.")
                # the wrong addon is necessarily of the other family
                wrong_addon_family: UnitTypeId = (
                    UnitTypeId.REACTOR if (desired_group == techlabs) else UnitTypeId.TECHLAB
                )
                plans_to_prepend.append(AddonDetachSwap(
                    self.bot,
                    donor_type=plan.donor_type,
                    addon_type=wrong_addon_family,
                ))
                continue

            # Case 3: donor has the addon, or a step will build it → stay PENDING
            if (not isinstance(plan, AddonSwap)):
                continue
            if (donor_addons[plan.desired_addon_type] >= 1):
                donor_addons[plan.desired_addon_type] -= 1
                continue
            if (self._step_builds_addon(plan.donor_type, desired_group)):
                continue

            # Case 4: the donor will never get the addon, as the steps are already satisfied
            # by an addon sitting on another building type → take it from there if it's spare
            spare_addon: Optional[Unit] = self._find_spare_addon(plan, desired_group, owned_addon_tags)
            if (spare_addon is None):
                # never finishing this swap would prevent the build order from completing
                print(f"[reconcile] {plan.name} has no donor and no spare addon — aborting.")
                plan.state = SwapState.ABORTED
                continue

            spare_donor_type: UnitTypeId = addon_owner[spare_addon.type_id]
            print(f"[reconcile] {plan.name} has no donor — rerouting from spare {spare_addon.type_id.name}.")
            owned_addon_tags.add(spare_addon.tag)
            self.swap_plans[index] = AddonSwap(
                self.bot,
                spare_donor_type,
                plan.recipient_type,
                UnitTypeId.REACTOR if (desired_group == reactors) else UnitTypeId.TECHLAB,
                # the donor would otherwise lift as soon as the recipient is placed,
                # and stop producing until its construction is over.
                # A recipient carrying an addon is already ready: keep the declared condition.
                condition=(
                    plan.condition if (plan.recipient_addon is not None)
                    else partial(self._has_ready_recipient, plan.recipient_type)
                ),
                # recipient_addon is stored as the specific type (e.g. BARRACKSREACTOR): pass its family
                recipient_addon=(
                    None if (plan.recipient_addon is None)
                    else UnitTypeId.REACTOR if (plan.recipient_addon in reactors)
                    else UnitTypeId.TECHLAB
                ),
            )

        self.swap_plans = plans_to_prepend + self.swap_plans

    def _step_builds_addon(self, building_type: UnitTypeId, group: list[UnitTypeId]) -> bool:
        """True if an unsatisfied step will build an addon of this family on `building_type`."""
        return any(
            not step.is_satisfied
            and step.step_id in group
            and addon_owner.get(step.step_id) == building_type
            for step in self.steps
        )

    def _find_spare_addon(self, plan: SwapPlan, group: list[UnitTypeId], owned_addon_tags: Set[int]) -> Optional[Unit]:
        """
        Find a completed addon of this family, sitting on another building type,
        that this build order doesn't need there.
        """
        def is_spare(addon: Unit) -> bool:
            owner_type: Optional[UnitTypeId] = addon_owner.get(addon.type_id)
            return (
                owner_type not in (None, plan.donor_type, plan.recipient_type)
                and addon.is_ready
                # a techlab can be researching an upgrade
                and addon.is_idle
                and addon.tag not in owned_addon_tags
                and not any(step.step_id == addon.type_id for step in self.steps)
                and not any(
                    other is not plan
                    and not other.is_finished
                    and owner_type in (other.donor_type, other.recipient_type)
                    and addon_group(other.desired_addon_type) == group
                    for other in self.swap_plans
                )
                and not (group == techlabs and self._queue_needs_techlab(owner_type))
            )

        return next((addon for addon in self.bot.structures(group) if is_spare(addon)), None)

    def _queue_needs_techlab(self, building_type: UnitTypeId) -> bool:
        """True if an unfinished production queue of this building has techlab units."""
        return any(
            queue.building_type == building_type
            and queue.current is not None
            and any(unit_type in techlab_units for unit_type, _ in queue.units)
            for queue in self.production_queues
        )

    def _has_ready_recipient(self, recipient_type: UnitTypeId) -> bool:
        return self.bot.structures(recipient_type).ready.filter(lambda b: not b.has_add_on).amount >= 1

    @custom_cache_once_per_frame
    def steps_completed(self) -> List[BuildOrderStep]:
        return [step for step in self.steps if step.is_satisfied]

    @custom_cache_once_per_frame
    def steps_remaining(self) -> List[BuildOrderStep]:
        return [step for step in self.steps if not step.is_satisfied]
    
    @custom_cache_once_per_frame
    def pending_steps(self) -> List[BuildOrderStep]:
        return [step for step in self.steps if not step.is_satisfied and step.is_available]
    
    @custom_cache_once_per_frame
    def current_addons(self) -> List[UnitTypeId]:
        # A satisfied addon step's step_id is only a nominal type — the
        # `equivalences` table (e.g. BARRACKSTECHLAB ~ FACTORYTECHLAB) is what
        # actually made the step satisfied, so a step can be fulfilled by an
        # addon of a different concrete type than its step_id (e.g. a prior
        # build already put the techlab on a Factory). Report the real type
        # that satisfies each step instead of the nominal one, otherwise
        # reconcile() thinks a perfectly correct addon is misplaced and
        # swaps it away.
        real_addons: Counter[UnitTypeId] = Counter(
            addon.type_id for addon in self.bot.structures(reactors + techlabs)
        )
        addons: List[UnitTypeId] = []
        for step in self.steps:
            if not (step.is_satisfied and step.step_id in reactors + techlabs):
                continue
            # A step can look satisfied only through equivalences while its own
            # prerequisites are not met (ex: 'Starport Reactor' x2 counted from the
            # Barracks + Factory reactors while the Starport techlab step is still
            # pending). The build hasn't reached it yet: it is not a target addon,
            # otherwise reconcile() routes a reactor to the Starport too early.
            if (not step.requirements_met):
                continue
            equivalent_types: List[UnitTypeId] = [step.step_id] + self.equivalences.get(step.step_id, [])
            matched_type: Optional[UnitTypeId] = next(
                (
                    addon_type for addon_type in equivalent_types
                    if real_addons.get(addon_type, 0) > 0
                    and (addon_type == step.step_id or not self._addon_blocks_owner(addon_type))
                ),
                None,
            )
            if (matched_type is not None):
                real_addons[matched_type] -= 1
                addons.append(matched_type)
            else:
                addons.append(step.step_id)
        return addons

    def _addon_blocks_owner(self, addon_type: UnitTypeId) -> bool:
        """
        True if an addon of `addon_type` sitting on its owner building prevents an
        unsatisfied addon step of the other family on that same building type
        (ex: BARRACKSTECHLAB alors que le build attend encore un BARRACKSREACTOR),
        with no addon-less owner building left to host it. Such an addon must not
        be reported under its real type: it is meant to move elsewhere.
        """
        owner_type: Optional[UnitTypeId] = addon_owner.get(addon_type)
        if (owner_type is None):
            return False
        other_family: list[UnitTypeId] = reactors if (addon_type in techlabs) else techlabs
        owner_needs_other_family: bool = any(
            not step.is_satisfied
            and step.step_id in other_family
            and addon_owner.get(step.step_id) == owner_type
            for step in self.steps
        )
        if (not owner_needs_other_family):
            return False
        owner_addons: int = self.bot.structures(
            [addon for addon, owner in addon_owner.items() if owner == owner_type]
        ).amount
        free_owners: int = self.bot.structures(owner_type).amount - owner_addons
        return free_owners <= 0

    @custom_cache_once_per_frame
    def next(self) -> BuildOrderStep | None:
        return next((step for step in self.steps if not step.is_satisfied), None)
    
    @custom_cache_once_per_frame
    def pending_ids(self) -> List[UnitTypeId | UpgradeId]:
        return [step.step_id for step in self.pending_steps]
    
    @custom_cache_once_per_frame
    def is_completed(self) -> bool:
        # Once completed, a BO stays completed: losing a townhall or a building
        # must not hand the composition back to the build order mid-game
        if (not self._completed):
            # Default that 4 bases = BO completed (to avoid weird bugs)
            self._completed = (
                self.bot.townhalls.amount >= 4
                or (
                    all(step.is_satisfied for step in self.steps)
                    and all(plan.is_finished for plan in self.swap_plans)
                )
            )
        return self._completed
    
    @property
    def buildings_cut(self) -> List[UnitTypeId]:
        return []
    
    def modify_composition(self, composition: Composition) -> bool:
        """
        Applies the production queues: each active queue locks the units of its building,
        the other buildings keep following the regular composition.
        Once the build order is completed, only the queues flagged `outlives_build` are applied
        (they deactivate by themselves once exhausted).
        Returns True only if the build fully drives the composition (`_modify_composition`),
        in which case the regular composition is skipped.
        """
        if (self.is_completed):
            for queue in self.production_queues:
                queue.apply_lingering(composition)
            return False
        for queue in self.production_queues:
            queue.apply(composition)
        return self._modify_composition(composition)

    def _modify_composition(self, composition: Composition) -> bool:
        return False

    def is_army_ready_to_attack(self, army: Army) -> Optional[bool]:
        """
        Build-specific attack condition, checked while the build order isn't completed.
        True forces the attack, False holds the army back,
        None falls back to the default criteria.
        """
        return None

    def get_defensive_response(self, situation: Situation) -> BuildOrder | None:
        # an explicit None means we keep the current build
        if (situation in self.defensive_responses):
            return self.defensive_responses[situation]
        
        if (situation.is_cheese):
            return self.default_defensive_response
        
        return None
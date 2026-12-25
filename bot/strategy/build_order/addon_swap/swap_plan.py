from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional, Set

from bot.strategy.build_order.addon_swap.abilities import ADDON_BUILD_ABILITIES
from bot.strategy.build_order.addon_swap.state import SwapState
from bot.utils.unit_functions import get_addon_id
from bot.utils.unit_tags import add_ons
from sc2.ids.unit_typeid import UnitTypeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

if TYPE_CHECKING:
    from sc2.bot_ai import BotAI
    from bot.strategy.build_order.addon_swap.manager import AddonSwapManager


class SwapPlan(ABC):
    """
    Abstract base for all addon swap plans.

    Subclasses implement process() to drive their own state machine,
    and may delegate individual state handlers back to AddonSwapManager.
    """
    flying_correspondances: dict[UnitTypeId, UnitTypeId] = {
        UnitTypeId.BARRACKS: UnitTypeId.BARRACKSFLYING,
        UnitTypeId.FACTORY: UnitTypeId.FACTORYFLYING,
        UnitTypeId.STARPORT: UnitTypeId.STARPORTFLYING,
    }
    # minimum progress of a building's current production for it to be picked by a swap:
    # once picked, both buildings stop producing until the lift, so the other one would
    # sit idle for the whole remaining time of a long unit
    MIN_PRODUCTION_PROGRESS: float = 0.5
    donor_flying_type: UnitTypeId
    recipient_flying_type: UnitTypeId
    desired_addon_type: UnitTypeId

    def __init__(
        self,
        bot: BotAI,
        donor_type: UnitTypeId,
        recipient_type: UnitTypeId,
        desired_addon_type: UnitTypeId,
        condition: Optional[callable[[], bool]] = None,
        recipient_addon: Optional[UnitTypeId] = None,
    ) -> None:
        self.bot: BotAI = bot

        # Static parameters
        self.donor_type: UnitTypeId = donor_type
        self.donor_flying_type: UnitTypeId = self.flying_correspondances.get(donor_type)
        self.recipient_type: UnitTypeId = recipient_type
        self.recipient_flying_type: UnitTypeId = self.flying_correspondances.get(recipient_type)
        self.desired_addon_type: UnitTypeId = get_addon_id(desired_addon_type, donor_type)
        # Addon (TECHLAB / REACTOR) the recipient must carry and leave behind to take the
        # desired one. None means the recipient must have no addon.
        self.recipient_addon: Optional[UnitTypeId] = (
            get_addon_id(recipient_addon, recipient_type) if (recipient_addon is not None) else None
        )

        # Runtime state — set via commit(), cleared via reset()
        self.donor_tag: Optional[int] = None
        self.recipient_tag: Optional[int] = None
        self.addon_tag: Optional[int] = None
        self.donor_original_position: Optional[Point2] = None
        self.recipient_original_position: Optional[Point2] = None
        self.reserved_donor_tag: Optional[int] = None
        self.state: SwapState = SwapState.PENDING if (condition is None) else SwapState.CONDITION_NOT_MET

        self.condition: callable[[], bool] = condition if (condition is not None) else lambda: True

    # ------------------------------------------------------------------
    # Display
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        recipient_suffix: str = f' w/ {self.recipient_addon.name}' if (self.recipient_addon is not None) else ''
        return f'{self.desired_addon_type.name} ({self.donor_type.name} -> {self.recipient_type.name}{recipient_suffix})'

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"{self.donor_type.name} → {self.recipient_type.name} "
            f"via {self.desired_addon_type.name}, "
            f"state={self.state.value}, "
            f"donor={'OK' if self.donor_tag is not None else 'X'}, "
            f"recipient={'OK' if self.recipient_tag is not None else 'X'})"
        )

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------

    @property
    def is_active(self) -> bool:
        """True while the swap is in progress (at least one building is flying)."""
        return self.state not in (SwapState.CONDITION_NOT_MET, SwapState.PENDING, SwapState.DONE, SwapState.ABORTED)

    @property
    def is_finished(self) -> bool:
        return self.state in (SwapState.DONE, SwapState.ABORTED)

    def commit(self, donor: Unit, recipient: Optional[Unit], addon_tag: Optional[int]) -> None:
        """
        Assign all runtime fields at the moment the swap is initiated.
        recipient may be None for detach-only swaps.
        """
        self.reserved_donor_tag = donor.tag
        self.donor_tag = donor.tag
        self.recipient_tag = recipient.tag if (recipient is not None) else None
        self.addon_tag = addon_tag
        self.donor_original_position = donor.position
        self.recipient_original_position = recipient.position if (recipient is not None) else donor.position

    def reset(self) -> None:
        """Clear all runtime state so the swap can be retried from PENDING."""
        self.reserved_donor_tag = None
        self.donor_tag = None
        self.recipient_tag = None
        self.addon_tag = None
        self.donor_original_position = None
        self.recipient_original_position = None
        self.state = SwapState.PENDING

    # ------------------------------------------------------------------
    # Unit properties (require commit() to have been called)
    # ------------------------------------------------------------------

    @property
    def donor(self) -> Optional[Unit]:
        """The grounded donor unit, or None if not currently on the ground."""
        assert self.donor_tag is not None, "donor_tag must be set before resolving"
        return self.bot.structures(self.donor_type).find_by_tag(self.donor_tag)

    @property
    def donor_flying(self) -> Optional[Unit]:
        """The airborne donor unit, or None if not currently flying."""
        assert self.donor_tag is not None, "donor_tag must be set before resolving"
        return self.bot.structures(self.donor_flying_type).find_by_tag(self.donor_tag)

    @property
    def recipient(self) -> Optional[Unit]:
        """The grounded recipient unit, or None if not currently on the ground."""
        assert self.recipient_tag is not None, "recipient_tag must be set before resolving"
        return self.bot.structures(self.recipient_type).find_by_tag(self.recipient_tag)

    @property
    def recipient_flying(self) -> Optional[Unit]:
        """The airborne recipient unit, or None if not currently flying."""
        assert self.recipient_tag is not None, "recipient_tag must be set before resolving"
        return self.bot.structures(self.recipient_flying_type).find_by_tag(self.recipient_tag)

    @property
    def addon(self) -> Optional[Unit]:
        """The tracked addon unit (any build state), or None if destroyed."""
        assert self.addon_tag is not None, "addon_tag must be set before resolving"
        return self.bot.structures.find_by_tag(self.addon_tag)

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @abstractmethod
    def process(self, manager: AddonSwapManager) -> None:
        """Advance the swap by one step. Called every game frame by the manager."""
        ...

    # ------------------------------------------------------------------
    # Search methods (used while PENDING — no tags set yet)
    # ------------------------------------------------------------------

    def find_donor(self, busy_tags: Set[int]) -> Optional[Unit]:
        """
        Search for an eligible donor: a grounded donor_type building that either
        has the desired addon attached or is currently building it.
        """
        # Case 1: donor has the completed addon attached.
        candidates: Units = self.bot.structures(self.donor_type).filter(
            lambda b: (
                b.tag not in busy_tags
                and self._addon_attached_matches(b)
                and self.production_advanced_enough(b)
            )
        )
        if (candidates):
            return candidates.first

        # Case 2: donor is currently building the addon (build_progress < 1).
        pending_addons: Units = self.bot.structures(self.desired_addon_type).filter(
            lambda a: a.build_progress < 1
        )
        for pending_addon in pending_addons:
            owner_candidates: Units = self.bot.structures(self.donor_type).filter(
                lambda b: (
                    b.tag not in busy_tags
                    and b.position.distance_to(pending_addon.add_on_land_position) < 1
                    and self.production_advanced_enough(b)
                )
            )
            if (owner_candidates):
                return owner_candidates.first

        return None

    def find_recipient(self, busy_tags: Set[int]) -> Optional[Unit]:
        """
        Search for an eligible recipient: a grounded recipient_type building
        with no addon (nor one being started), not already managed by another swap.
        Prefers completed buildings, then the most advanced construction.

        With recipient_addon set, the recipient must instead carry a completed
        addon of that type, which it leaves behind when lifting.
        """
        if (self.recipient_addon is not None):
            candidates_with_addon: Units = self.bot.structures(self.recipient_type).filter(
                lambda b: (
                    b.tag not in busy_tags
                    and b.is_ready
                    and not b.is_flying
                    and self._recipient_addon_matches(b)
                    and self.production_advanced_enough(b)
                )
            )
            return candidates_with_addon.first if candidates_with_addon else None

        candidates: Units = self.bot.structures(self.recipient_type).filter(
            lambda b: (
                b.tag not in busy_tags
                and not b.has_add_on
                and not self.is_building_addon(b)
                and not b.is_flying
                and not self.has_addon_in_slot(b)
                and self.production_advanced_enough(b)
            )
        )
        if (not candidates):
            return None
        return max(candidates, key=lambda b: b.build_progress)

    def can_lift_as_recipient(self, building: Unit) -> bool:
        """
        True if the committed recipient can still lift for the swap: it must carry
        exactly the expected addon (none, or recipient_addon) and not be building one,
        otherwise lifting would abandon an addon the swap doesn't plan to leave.
        """
        if (self.is_building_addon(building)):
            return False
        if (self.recipient_addon is None):
            return not building.has_add_on
        return self._recipient_addon_matches(building)

    def has_addon_in_slot(self, building: Unit) -> bool:
        """
        True if an addon already stands at the building's addon position. A building
        built next to a free addon attaches to it on completion, but has_add_on stays
        False until then: picking it as recipient would detach it from that addon.
        """
        return self.bot.structures(add_ons).closer_than(1, building.add_on_position).amount > 0

    @classmethod
    def production_advanced_enough(cls, building: Unit) -> bool:
        """
        True if every production order of the building (both slots with a reactor,
        including one queued behind) is at least MIN_PRODUCTION_PROGRESS done.
        Addon construction orders are ignored: a donor building its addon stays eligible.
        """
        return all(
            order.progress >= cls.MIN_PRODUCTION_PROGRESS
            for order in building.orders
            if order.ability.id not in ADDON_BUILD_ABILITIES
        )

    @staticmethod
    def is_building_addon(building: Unit) -> bool:
        """
        True if the building has been ordered to build an addon. The addon unit only
        appears a few frames later, so has_add_on is still False meanwhile.
        """
        return any(order.ability.id in ADDON_BUILD_ABILITIES for order in building.orders)

    def detect_addon_tag(self, donor: Unit) -> Optional[int]:
        """
        Find the tag of the addon (complete or in-progress) associated with
        the given donor unit. Returns None if no addon is found.
        """
        # Case 1: addon is complete and attached.
        if (donor.has_add_on):
            attached: Optional[Unit] = self.bot.structures.find_by_tag(donor.add_on_tag)
            if (attached is not None and attached.type_id == self.desired_addon_type):
                return attached.tag

        # Case 2: addon is under construction — find by expected position.
        nearby: Units = self.bot.structures(self.desired_addon_type).filter(
            lambda a: a.position.distance_to(donor.add_on_position) < 1
        )
        return nearby.first.tag if nearby else None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _addon_attached_matches(self, building: Unit) -> bool:
        """True if the building has a completed attached addon of desired_addon_type."""
        if (not building.has_add_on):
            return False
        attached: Optional[Unit] = self.bot.structures.find_by_tag(building.add_on_tag)
        if (attached is None):
            return False
        return attached.type_id == self.desired_addon_type

    def _recipient_addon_matches(self, building: Unit) -> bool:
        """True if the building has a completed attached addon of recipient_addon type."""
        if (self.recipient_addon is None or not building.has_add_on):
            return False
        attached: Optional[Unit] = self.bot.structures.find_by_tag(building.add_on_tag)
        return attached is not None and attached.is_ready and attached.type_id == self.recipient_addon
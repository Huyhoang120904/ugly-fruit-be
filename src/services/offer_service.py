"""Business logic for matching lots to demands and for whole-lot offers.

Writes lock the lot, then the demand, then the offer, and check again under those locks.
"""

import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import (
    Cultivar,
    DemandStatus,
    LotStatus,
    OfferAction,
    OfferCloseReason,
    OfferGroup,
    OfferInitiator,
    OfferStatus,
    ProcessType,
    UserRole,
)
from src.core.exceptions import ConflictError, NotFoundError
from src.models.demand import FactoryDemand
from src.models.identity import CollectionPoint
from src.models.lot import GradingCardRevision, Lot
from src.models.offer import LotOffer
from src.models.user import User
from src.repositories.demand_repository import FactoryDemandRepository
from src.repositories.identity_repository import CollectionPointRepository
from src.repositories.lot_repository import GradingCardRepository, LotRepository
from src.repositories.offer_repository import LotOfferRepository
from src.schemas.consolidation import RipenessProfile
from src.schemas.offer import (
    LotBrief,
    LotMatch,
    LotMatchOffer,
    OfferCreate,
    OfferDemand,
    OfferRead,
    OfferStatusRead,
)
from src.services import matching_rules as rules
from src.services.demand_service import DemandService
from src.services.factory_scope import member_factory_ids
from src.services.lot_service import can_grower_access_lot
from src.utils import clock
from src.utils.pagination import PaginatedResponse, calculate_offset

MAX_MATCHES = 100


def _offer_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy lượt chào lô.", code="OFFER_NOT_FOUND")


def _lot_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy lô.", code="LOT_NOT_FOUND")


def _demand_not_found() -> NotFoundError:
    return NotFoundError("Không tìm thấy nhu cầu thu mua.", code="DEMAND_NOT_FOUND")


def _ensure_demand_open(demand: FactoryDemand, *, allow_past_respond_by: bool) -> None:
    closed = demand.status != DemandStatus.OPEN.value
    expired = (
        demand.receiving_date < clock.vn_today()
        if allow_past_respond_by
        else rules.is_demand_expired(demand)
    )
    if closed or expired:
        raise ConflictError(
            "Nhu cầu đã đóng hoặc đã hết hạn.",
            code="DEMAND_NOT_OPEN",
        )


def _ensure_match(lot: Lot, demand: FactoryDemand, confirmed_kg: Decimal) -> None:
    failure = rules.check_match(lot, demand, demand.factory, confirmed_kg)
    if failure is not None:
        raise ConflictError(failure.message, code=failure.code)


def _to_lot_brief(lot: Lot) -> LotBrief:
    return LotBrief(
        id=lot.id,
        lot_code=lot.lot_code,
        cultivar=Cultivar(lot.cultivar),
        ripeness=cast(RipenessProfile | None, lot.ripeness),
        farm_name=lot.farm_name,
        province=lot.province,
        harvest_date=lot.harvest_date,
        harvested_at=lot.harvested_at,
        crates_total=lot.crates_total,
    )


def _to_offer_read(
    offer: LotOffer,
    user: User,
    card: GradingCardRevision | None,
    point: CollectionPoint | None,
) -> OfferRead:
    demand = offer.demand
    expired = rules.is_offer_expired(offer.status, demand)
    quality = rules.assess_quality(card, demand)
    total = (offer.weight_kg * offer.unit_price_vnd_kg).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return OfferRead(
        id=offer.id,
        status=cast(OfferStatusRead, "expired" if expired else offer.status),
        initiated_by=OfferInitiator(offer.initiated_by),
        closed_reason=offer.closed_reason,
        demand=OfferDemand(
            id=demand.id,
            demand_code=demand.demand_code,
            factory_id=demand.factory_id,
            factory_name=demand.factory.name,
            factory_province=demand.factory.province,
            process_type=ProcessType(demand.process_type),
            receiving_date=demand.receiving_date,
            window_start=demand.window_start,
            window_end=demand.window_end,
            respond_by=demand.respond_by,
            status=DemandStatus(demand.status),
        ),
        lot=_to_lot_brief(offer.lot),
        weight_kg=offer.weight_kg,
        unit_price_vnd_kg=offer.unit_price_vnd_kg,
        total_value_vnd=total,
        distance_km=rules.distance_km(point, demand.factory),
        quality=quality,
        allowed_actions=rules.allowed_actions(
            user.role, offer.status, expired=expired, quality=quality
        ),
        confirmed_at=offer.confirmed_at,
        created_at=offer.created_at,
        updated_at=offer.updated_at,
    )


class OfferService:
    """Application service for matches and offers."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.offer_repo = LotOfferRepository(db)
        self.lot_repo = LotRepository(db)
        self.card_repo = GradingCardRepository(db)
        self.demand_repo = FactoryDemandRepository(db)
        self.point_repo = CollectionPointRepository(db)

    async def _signed_cards(
        self, lot_ids: set[uuid.UUID], factory_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, list[GradingCardRevision]]:
        cards: dict[uuid.UUID, list[GradingCardRevision]] = {}
        for card in await self.card_repo.list_signed(lot_ids, factory_ids):
            cards.setdefault(card.lot_id, []).append(card)
        return cards

    async def _points(self, lots: list[Lot]) -> dict[uuid.UUID, CollectionPoint]:
        point_ids = {lot.collection_point_id for lot in lots if lot.collection_point_id}
        if not point_ids:
            return {}
        return {point.id: point for point in await self.point_repo.list_by_ids(point_ids)}

    async def _to_reads(self, offers: list[LotOffer], user: User) -> list[OfferRead]:
        """Map offers (relations preloaded) with a fixed number of extra queries."""
        if not offers:
            return []
        lots = [offer.lot for offer in offers]
        cards = await self._signed_cards(
            {lot.id for lot in lots}, {offer.factory_id for offer in offers}
        )
        points = await self._points(lots)
        return [
            _to_offer_read(
                offer,
                user,
                # A confirmed offer keeps the card it was confirmed on.
                offer.grading_card
                if offer.status == OfferStatus.CONFIRMED.value
                else rules.newest_factory_card(cards.get(offer.lot_id, []), offer.factory_id),
                points.get(offer.lot.collection_point_id)
                if offer.lot.collection_point_id
                else None,
            )
            for offer in offers
        ]

    async def _read_one(self, offer_id: uuid.UUID, user: User) -> OfferRead:
        offer = await self.offer_repo.get_view(offer_id)
        if offer is None:  # pragma: no cover - defensive guard
            raise _offer_not_found()
        return (await self._to_reads([offer], user))[0]

    async def list_matches(self, demand_id: uuid.UUID, user: User) -> list[LotMatch]:
        """Lots that could be offered for the demand. Growers get only their own."""
        demand = await DemandService(self.db).find(demand_id, user)
        if demand.status != DemandStatus.OPEN.value or rules.is_demand_expired(demand):
            return []

        confirmed_kg = await self.offer_repo.confirmed_kg(demand.id)
        owner = (user.id, user.primary_org_id) if user.role == UserRole.GROWER.value else None
        candidates = await self.lot_repo.list_matchable(
            cultivar=demand.cultivar,
            ripeness=demand.accepted_ripeness,
            harvested_on_or_before=demand.receiving_date,
            statuses=rules.MATCHABLE_LOT_STATUSES,
            owner=owner,
        )
        lots = [
            lot
            for lot in candidates
            if rules.check_match(lot, demand, demand.factory, confirmed_kg) is None
        ]
        if not lots:
            return []

        cards = await self._signed_cards({lot.id for lot in lots}, {demand.factory_id})
        points = await self._points(lots)
        live = {
            offer.lot_id: offer for offer in await self.offer_repo.list_live_for_demand(demand.id)
        }

        matches: list[LotMatch] = []
        for lot in lots:
            point = points.get(lot.collection_point_id) if lot.collection_point_id else None
            offer = live.get(lot.id)
            card = rules.newest_factory_card(cards.get(lot.id, []), demand.factory_id)
            matches.append(
                LotMatch(
                    lot=_to_lot_brief(lot),
                    weight_kg=lot.declared_weight_kg,
                    distance_km=rules.distance_km(point, demand.factory),
                    quality=rules.assess_quality(card, demand),
                    offer=LotMatchOffer.model_validate(offer, from_attributes=True)
                    if offer is not None
                    else None,
                )
            )
        matches.sort(
            key=lambda match: (
                match.quality.status == "fail",
                match.lot.ripeness != "soft_ripe",
                match.distance_km is None,
                match.distance_km or 0.0,
                match.lot.lot_code,
            )
        )
        return matches[:MAX_MATCHES]

    async def list_offers(
        self,
        user: User,
        *,
        group: OfferGroup | None = None,
        demand_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[OfferRead]:
        """Offers visible to the user, newest first."""
        factory_ids: list[uuid.UUID] | None = None
        owner: tuple[uuid.UUID, uuid.UUID | None] | None = None
        if user.role == UserRole.GROWER.value:
            owner = (user.id, user.primary_org_id)
        elif user.role != UserRole.ADMIN.value:
            factory_ids = await member_factory_ids(self.db, user)
        offers, total = await self.offer_repo.list_paginated(
            group=group,
            demand_id=demand_id,
            factory_ids=factory_ids,
            owner=owner,
            offset=calculate_offset(page, page_size),
            limit=page_size,
        )
        return PaginatedResponse(
            items=await self._to_reads(offers, user),
            total=total,
            page=page,
            page_size=page_size,
        )

    async def create_offer(self, payload: OfferCreate, user: User) -> OfferRead:
        """A grower offers their lot; a buyer invites a lot for their factory's demand."""
        user_id = user.id
        from_grower = user.role == UserRole.GROWER.value
        # A grower's stale screen should hear "no longer open", so only buyers are scoped here.
        if from_grower:
            if await self.demand_repo.get_scoped(payload.demand_id) is None:
                raise _demand_not_found()
        else:
            await DemandService(self.db).find(payload.demand_id, user)

        lot = await self.lot_repo.get_for_update(payload.lot_id)
        if lot is None or (from_grower and not can_grower_access_lot(user, lot)):
            raise _lot_not_found()
        demand = await self.demand_repo.get_scoped(payload.demand_id, for_update=True)
        if demand is None:  # pragma: no cover - demands are never deleted
            raise _demand_not_found()

        _ensure_demand_open(demand, allow_past_respond_by=False)
        duplicate = ConflictError(
            "Lô này đã có một lượt chào còn hiệu lực cho nhu cầu này.",
            code="OFFER_ALREADY_EXISTS",
        )
        if await self.offer_repo.find_live_pair(lot.id, demand.id) is not None:
            raise duplicate
        _ensure_match(lot, demand, await self.offer_repo.confirmed_kg(demand.id))

        offer = LotOffer(
            lot_id=lot.id,
            demand_id=demand.id,
            factory_id=demand.factory_id,
            initiated_by=(OfferInitiator.GROWER if from_grower else OfferInitiator.FACTORY).value,
            status=(OfferStatus.OFFERED if from_grower else OfferStatus.INVITED).value,
            weight_kg=lot.declared_weight_kg,
            unit_price_vnd_kg=demand.price_vnd_kg,
            created_by_user_id=user_id,
        )
        self.offer_repo.add(offer)
        try:
            await self.offer_repo.commit()
        except IntegrityError as exc:
            await self.offer_repo.rollback()
            raise duplicate from exc
        return await self._read_one(offer.id, user)

    async def _lock_for_action(
        self, offer_id: uuid.UUID, user: User, action: OfferAction
    ) -> tuple[Lot, FactoryDemand, LotOffer]:
        """Scope-check, lock lot, demand and offer, then check the action against fresh state."""
        seen = await self.offer_repo.get_view(offer_id)
        if seen is None:
            raise _offer_not_found()
        if user.role == UserRole.GROWER.value:
            if not can_grower_access_lot(user, seen.lot):
                raise _offer_not_found()
        elif seen.factory_id not in await member_factory_ids(self.db, user):
            raise _offer_not_found()

        lot = await self.lot_repo.get_for_update(seen.lot_id)
        demand = await self.demand_repo.get_scoped(seen.demand_id, for_update=True)
        offer = await self.offer_repo.get_for_update(offer_id)
        if lot is None or demand is None or offer is None:  # pragma: no cover - never deleted
            raise _offer_not_found()

        expired = rules.is_offer_expired(offer.status, demand)
        if action not in rules.actions_for(user.role, offer.status, expired=expired):
            raise ConflictError(
                "Lượt chào đã đổi trạng thái hoặc hết hạn nên không thực hiện được.",
                code="OFFER_NOT_ACTIONABLE",
            )
        return lot, demand, offer

    async def accept(self, offer_id: uuid.UUID, user: User) -> OfferRead:
        """The grower accepts an invite, which then waits for the factory like any offer."""
        lot, demand, offer = await self._lock_for_action(offer_id, user, OfferAction.ACCEPT)
        _ensure_demand_open(demand, allow_past_respond_by=False)
        _ensure_match(lot, demand, await self.offer_repo.confirmed_kg(demand.id))
        offer.status = OfferStatus.OFFERED.value
        await self.offer_repo.commit()
        return await self._read_one(offer_id, user)

    async def confirm(self, offer_id: uuid.UUID, user: User) -> OfferRead:
        """The factory takes the whole lot. This cannot be undone."""
        user_id = user.id
        lot, demand, offer = await self._lock_for_action(offer_id, user, OfferAction.CONFIRM)
        _ensure_demand_open(demand, allow_past_respond_by=True)
        _ensure_match(lot, demand, await self.offer_repo.confirmed_kg(demand.id))
        card = rules.newest_factory_card(lot.grading_cards, demand.factory_id)
        quality = rules.assess_quality(card, demand)
        if card is None or quality.status != "pass":
            raise ConflictError(
                " ".join(["Lô chưa đạt kiểm định để chốt.", *quality.reasons]),
                code="QUALITY_NOT_PASSED",
            )

        offer.status = OfferStatus.CONFIRMED.value
        offer.grading_card_id = card.id
        offer.confirmed_at = clock.now()
        offer.confirmed_by_user_id = user_id
        lot.available_weight_kg = Decimal(0)
        lot.status = LotStatus.FULLY_ALLOCATED.value
        try:
            await self.offer_repo.void_live(
                OfferCloseReason.LOT_TAKEN, lot_id=lot.id, keep_id=offer.id
            )
            await self.offer_repo.commit()
        except IntegrityError as exc:
            await self.offer_repo.rollback()
            raise ConflictError(
                "Lô vừa được chốt cho nhu cầu khác.",
                code="LOT_NOT_MATCHING",
            ) from exc
        return await self._read_one(offer_id, user)

    async def _end(
        self, offer_id: uuid.UUID, user: User, action: OfferAction, status: OfferStatus
    ) -> OfferRead:
        _, _, offer = await self._lock_for_action(offer_id, user, action)
        offer.status = status.value
        await self.offer_repo.commit()
        return await self._read_one(offer_id, user)

    async def decline(self, offer_id: uuid.UUID, user: User) -> OfferRead:
        """Turn down what the other side proposed."""
        return await self._end(offer_id, user, OfferAction.DECLINE, OfferStatus.DECLINED)

    async def withdraw(self, offer_id: uuid.UUID, user: User) -> OfferRead:
        """Take back what this side proposed."""
        return await self._end(offer_id, user, OfferAction.WITHDRAW, OfferStatus.WITHDRAWN)

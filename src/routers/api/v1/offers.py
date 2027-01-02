"""API v1 HTTP routes for whole-lot offers."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from src.core.enums import OfferGroup, UserRole
from src.dependencies.auth import get_current_user, require_roles
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.offer import OfferCreate, OfferRead
from src.services.offer_service import OfferService
from src.utils.pagination import PaginatedResponse

router = APIRouter(prefix="/offers", tags=["Offers"])

SignedInUser = Annotated[User, Depends(get_current_user)]
GrowerUser = Annotated[User, Depends(require_roles(UserRole.GROWER))]
BuyerUser = Annotated[User, Depends(require_roles(UserRole.FACTORY_BUYER))]
# Admins and KCS read offers but never act on them.
OfferParty = Annotated[
    User,
    Depends(require_roles(UserRole.GROWER, UserRole.FACTORY_BUYER)),
]


@router.get("", response_model=PaginatedResponse[OfferRead])
async def get_offers(
    db: DbSession,
    current_user: SignedInUser,
    group: OfferGroup | None = None,
    demand_id: uuid.UUID | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[OfferRead]:
    """List offers: growers see their lots', factory users their factories'."""
    return await OfferService(db).list_offers(
        current_user,
        group=group,
        demand_id=demand_id,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=OfferRead, status_code=status.HTTP_201_CREATED)
async def post_offer(payload: OfferCreate, db: DbSession, current_user: OfferParty) -> OfferRead:
    """A grower offers a lot (`offered`) or a buyer invites it (`invited`)."""
    return await OfferService(db).create_offer(payload, current_user)


@router.post("/{offer_id}/accept", response_model=OfferRead)
async def post_accept_offer(
    offer_id: uuid.UUID, db: DbSession, current_user: GrowerUser
) -> OfferRead:
    """Accept a factory's invite."""
    return await OfferService(db).accept(offer_id, current_user)


@router.post("/{offer_id}/confirm", response_model=OfferRead)
async def post_confirm_offer(
    offer_id: uuid.UUID, db: DbSession, current_user: BuyerUser
) -> OfferRead:
    """Lock the whole lot for the factory."""
    return await OfferService(db).confirm(offer_id, current_user)


@router.post("/{offer_id}/decline", response_model=OfferRead)
async def post_decline_offer(
    offer_id: uuid.UUID, db: DbSession, current_user: OfferParty
) -> OfferRead:
    """Turn down an invite (grower) or an offer (buyer)."""
    return await OfferService(db).decline(offer_id, current_user)


@router.post("/{offer_id}/withdraw", response_model=OfferRead)
async def post_withdraw_offer(
    offer_id: uuid.UUID, db: DbSession, current_user: OfferParty
) -> OfferRead:
    """Take back an invite (buyer) or an offer (grower)."""
    return await OfferService(db).withdraw(offer_id, current_user)

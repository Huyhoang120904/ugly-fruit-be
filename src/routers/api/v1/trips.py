import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from src.dependencies.db import DbSession
from src.routers.api.v1.offers import GrowerUser, SignedInUser
from src.schemas.trip import TripCreate, TripRead, TripStatus
from src.services.trip_service import TripService
from src.utils.pagination import PaginatedResponse

router = APIRouter(prefix="/trips", tags=["Trips"])


@router.post("", status_code=201)
async def create_trip(payload: TripCreate, db: DbSession, current_user: GrowerUser) -> TripRead:
    return await TripService(db).create(payload, current_user)


@router.get("")
async def list_trips(
    db: DbSession,
    current_user: SignedInUser,
    status: TripStatus | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[TripRead]:
    return await TripService(db).list_trips(current_user, status, page, page_size)


@router.get("/{trip_id}")
async def get_trip(trip_id: uuid.UUID, db: DbSession, current_user: SignedInUser) -> TripRead:
    return await TripService(db).read(trip_id, current_user)


@router.post("/{trip_id}/confirm")
async def confirm_trip(trip_id: uuid.UUID, db: DbSession, current_user: GrowerUser) -> TripRead:
    return await TripService(db).change(trip_id, current_user, "confirm")


@router.post("/{trip_id}/decline")
async def decline_trip(trip_id: uuid.UUID, db: DbSession, current_user: GrowerUser) -> TripRead:
    return await TripService(db).change(trip_id, current_user, "decline")


@router.post("/{trip_id}/cancel")
async def cancel_trip(trip_id: uuid.UUID, db: DbSession, current_user: GrowerUser) -> TripRead:
    return await TripService(db).change(trip_id, current_user, "cancel")

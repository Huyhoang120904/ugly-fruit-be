"""API v1 HTTP routes for role-specific user onboarding (Domain 1 Identity)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from src.core.enums import UserRole
from src.dependencies.auth import get_current_user, require_roles
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.onboarding import (
    FactoryOnboardingRequest,
    GrowerOnboardingRequest,
    OnboardingStatusResponse,
    ProfileOnboardingRequest,
)
from src.services.onboarding_service import OnboardingService

router = APIRouter(prefix="/onboarding", tags=["Onboarding"])


@router.get("/status", response_model=OnboardingStatusResponse)
async def get_onboarding_status(
    current_user: Annotated[User, Depends(get_current_user)],
    db: DbSession,
) -> OnboardingStatusResponse:
    """Return onboarding progress and Domain 1 identity records for the signed-in user."""
    service = OnboardingService(db)
    return await service.get_status(current_user)


@router.post(
    "/grower", response_model=OnboardingStatusResponse, status_code=status.HTTP_201_CREATED
)
async def post_grower_onboarding(
    payload: GrowerOnboardingRequest,
    response: Response,
    db: DbSession,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.GROWER, UserRole.ADMIN)),
    ],
) -> OnboardingStatusResponse:
    """Complete or update grower organization + primary collection_point."""
    service = OnboardingService(db)
    result, is_new = await service.complete_grower_onboarding(current_user, payload)
    if not is_new:
        response.status_code = status.HTTP_200_OK
    return result


@router.post(
    "/factory",
    response_model=OnboardingStatusResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_factory_onboarding(
    payload: FactoryOnboardingRequest,
    response: Response,
    db: DbSession,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.FACTORY_BUYER, UserRole.ADMIN)),
    ],
) -> OnboardingStatusResponse:
    """Complete or update factory organization + primary receiving factory."""
    service = OnboardingService(db)
    result, is_new = await service.complete_factory_onboarding(current_user, payload)
    if not is_new:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/profile", response_model=OnboardingStatusResponse)
async def post_profile_onboarding(
    payload: ProfileOnboardingRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OnboardingStatusResponse:
    """Confirm user contact profile for internal/scoped roles."""
    service = OnboardingService(db)
    return await service.complete_profile_onboarding(current_user, payload)

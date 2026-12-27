"""API v1 HTTP routes for consolidation candidates and automated trip planning."""

from typing import Annotated

from fastapi import APIRouter, Depends

from src.dependencies.auth import get_current_user
from src.dependencies.db import DbSession
from src.models.user import User
from src.schemas.consolidation import (
    ConsolidationCandidatesResponse,
    ConsolidationPlanRequest,
    ConsolidationPlanResponse,
)
from src.services.consolidation_service import ConsolidationService

router = APIRouter(prefix="/consolidation", tags=["Consolidation"])


@router.get("/candidates", response_model=ConsolidationCandidatesResponse)
async def get_consolidation_candidates(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ConsolidationCandidatesResponse:
    """List eligible lots, active factories, and grower's own collection point."""
    service = ConsolidationService(db)
    return await service.get_candidates(current_user)


@router.post("/plan", response_model=ConsolidationPlanResponse)
async def post_consolidation_plan(
    payload: ConsolidationPlanRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ConsolidationPlanResponse:
    """Run auto-consolidation clustering, routing, constraint checks, and freight split."""
    service = ConsolidationService(db)
    return await service.plan(current_user, payload)

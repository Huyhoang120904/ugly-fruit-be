"""Liveness and readiness probe HTTP routes."""

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from src.core.config import get_settings
from src.dependencies.db import DbSession
from src.schemas.health import LiveResponse, ReadyResponse
from src.services.health_service import check_database_readiness

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("/live", response_model=LiveResponse)
async def liveness() -> LiveResponse:
    """Return process liveness metadata without hitting external dependencies."""
    settings = get_settings()
    return LiveResponse(service=settings.APP_NAME, version=settings.APP_VERSION)


@router.get("/ready", response_model=ReadyResponse)
async def readiness(db: DbSession) -> ReadyResponse | JSONResponse:
    """Verify database connectivity via lightweight SELECT 1 probe."""
    is_ready, result = await check_database_readiness(db)
    if not is_ready:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=result.model_dump(),
        )
    return result

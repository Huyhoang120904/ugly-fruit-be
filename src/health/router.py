"""Liveness and readiness probe endpoints."""

import time
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.core.database import get_db
from src.core.logging import get_logger

router = APIRouter(prefix="/health", tags=["Health"])
logger = get_logger(__name__)


@router.get("/live")
async def liveness() -> dict[str, str]:
    """Return process liveness metadata without hitting external dependencies."""
    settings = get_settings()
    return {
        "status": "ok",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
    }


@router.get("/ready", response_model=None)
async def readiness(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, str | float] | JSONResponse:
    """Verify database connectivity via lightweight SELECT 1 probe."""
    start = time.perf_counter()
    try:
        await db.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.warning("readiness_db_unavailable", error=str(exc), latency_ms=latency_ms)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unavailable",
                "database": "disconnected",
                "latency_ms": latency_ms,
            },
        )

    latency_ms = round((time.perf_counter() - start) * 1000, 2)
    return {
        "status": "ok",
        "database": "connected",
        "latency_ms": latency_ms,
    }

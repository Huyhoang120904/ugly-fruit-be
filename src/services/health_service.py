"""Database readiness check service."""

import time

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.logging import get_logger
from src.schemas.health import ReadyResponse

logger = get_logger(__name__)


async def check_database_readiness(db: AsyncSession) -> tuple[bool, ReadyResponse]:
    """Run a lightweight SELECT 1 probe and report connection status + latency."""
    start = time.perf_counter()
    try:
        await db.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError) as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        logger.warning("readiness_db_unavailable", error=str(exc), latency_ms=latency_ms)
        return False, ReadyResponse(
            status="unavailable",
            database="disconnected",
            latency_ms=latency_ms,
        )

    latency_ms = round((time.perf_counter() - start) * 1000, 2)
    return True, ReadyResponse(
        status="ok",
        database="connected",
        latency_ms=latency_ms,
    )

"""FastAPI application factory and entrypoint."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.auth.router import router as auth_router
from src.core.config import get_settings
from src.core.database import engine
from src.core.exceptions import register_exception_handlers
from src.core.logging import configure_logging, get_logger
from src.core.middleware import RequestIdMiddleware
from src.health.router import router as health_router
from src.lots.router import router as lots_router

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application startup and clean async engine disposal on shutdown."""
    settings = get_settings()
    logger.info("application_startup", service=settings.APP_NAME, env=settings.APP_ENV)
    try:
        yield
    finally:
        await engine.dispose()
        logger.info("application_shutdown", service=settings.APP_NAME)


def create_app() -> FastAPI:
    """Build and configure the FastAPI application instance."""
    settings = get_settings()
    configure_logging(log_level=settings.LOG_LEVEL, app_env=settings.APP_ENV)

    app = FastAPI(
        title="UglyFruit Supply API",
        version=settings.APP_VERSION,
        description=(
            "MVP backend API for UglyFruit Supply traceability, QA grading, and allocation."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(RequestIdMiddleware)

    register_exception_handlers(app)

    app.include_router(health_router)
    app.include_router(auth_router, prefix=settings.API_V1_PREFIX)
    app.include_router(lots_router, prefix=settings.API_V1_PREFIX)

    return app


app = create_app()

"""API v1 router aggregator."""

from fastapi import APIRouter

from src.routers.api.v1.auth import router as auth_router
from src.routers.api.v1.consolidation import router as consolidation_router
from src.routers.api.v1.demands import router as demands_router
from src.routers.api.v1.locations import router as locations_router
from src.routers.api.v1.lots import router as lots_router
from src.routers.api.v1.media import router as media_router
from src.routers.api.v1.offers import router as offers_router
from src.routers.api.v1.onboarding import router as onboarding_router
from src.routers.api.v1.trips import router as trips_router
from src.routers.api.v1.vietmap import router as vietmap_router

api_v1_router = APIRouter()
api_v1_router.include_router(auth_router)
api_v1_router.include_router(locations_router)
api_v1_router.include_router(media_router)
api_v1_router.include_router(onboarding_router)
api_v1_router.include_router(lots_router)
api_v1_router.include_router(demands_router)
api_v1_router.include_router(offers_router)
api_v1_router.include_router(trips_router)
api_v1_router.include_router(vietmap_router)
api_v1_router.include_router(consolidation_router)

__all__ = ["api_v1_router"]

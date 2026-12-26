"""Pydantic v2 schemas for health probe responses."""

from typing import Literal

from pydantic import BaseModel


class LiveResponse(BaseModel):
    """Liveness probe response."""

    status: Literal["ok"] = "ok"
    service: str
    version: str


class ReadyResponse(BaseModel):
    """Readiness probe response."""

    status: Literal["ok", "unavailable"]
    database: Literal["connected", "disconnected"]
    latency_ms: float

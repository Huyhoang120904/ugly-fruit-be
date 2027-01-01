"""Pydantic v2 schemas for matching and whole-lot offers."""

import uuid
from datetime import date, time
from typing import Literal

from pydantic import BaseModel

from src.core.enums import (
    Cultivar,
    DemandStatus,
    OfferAction,
    OfferInitiator,
    ProcessType,
)
from src.schemas.common import UtcDateTime
from src.schemas.consolidation import RipenessProfile
from src.schemas.demand import JsonInteger, JsonNumber

OfferStatusRead = Literal[
    "invited", "offered", "confirmed", "declined", "withdrawn", "voided", "expired"
]


class OfferCreate(BaseModel):
    """A grower offers, or a buyer invites, one whole lot for one demand."""

    demand_id: uuid.UUID
    lot_id: uuid.UUID


class Quality(BaseModel):
    """A lot's standing against one demand, from the card signed for its factory."""

    status: Literal["pass", "awaiting", "fail"]
    reasons: list[str]
    warnings: list[str]


class LotBrief(BaseModel):
    id: uuid.UUID
    lot_code: str
    cultivar: Cultivar
    ripeness: RipenessProfile | None
    farm_name: str
    province: str
    harvest_date: date
    harvested_at: UtcDateTime | None
    crates_total: int


class LotMatchOffer(BaseModel):
    """The standing offer between a matching lot and the demand."""

    id: uuid.UUID
    status: Literal["invited", "offered", "confirmed"]


class LotMatch(BaseModel):
    lot: LotBrief
    weight_kg: JsonNumber
    distance_km: float | None
    quality: Quality
    offer: LotMatchOffer | None


class OfferDemand(BaseModel):
    """The demand behind an offer, with its factory's public identity."""

    id: uuid.UUID
    demand_code: str
    factory_id: uuid.UUID
    factory_name: str
    factory_province: str
    process_type: ProcessType
    receiving_date: date
    window_start: time | None
    window_end: time | None
    respond_by: UtcDateTime | None
    status: DemandStatus


class OfferRead(BaseModel):
    id: uuid.UUID
    status: OfferStatusRead
    initiated_by: OfferInitiator
    closed_reason: str | None
    demand: OfferDemand
    lot: LotBrief
    weight_kg: JsonNumber
    unit_price_vnd_kg: JsonInteger
    total_value_vnd: JsonInteger
    distance_km: float | None
    quality: Quality
    allowed_actions: list[OfferAction]
    confirmed_at: UtcDateTime | None
    created_at: UtcDateTime
    updated_at: UtcDateTime

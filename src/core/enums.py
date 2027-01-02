"""Shared domain enumerations."""

from enum import StrEnum


class UserRole(StrEnum):
    """Active UglyFruit platform roles (HTX, factory buyer, QC/QA, internal admin)."""

    GROWER = "grower"
    FACTORY_BUYER = "factory_buyer"
    FACTORY_KCS = "factory_kcs"
    ADMIN = "admin"


PUBLIC_SIGNUP_ROLES: frozenset[UserRole] = frozenset(
    {
        UserRole.GROWER,
        UserRole.FACTORY_BUYER,
    }
)


class OrgType(StrEnum):
    """Legal/operational organization classifications."""

    COLLECTION_POINT = "collection_point"
    COOPERATIVE = "cooperative"
    FACTORY = "factory"
    PLATFORM_OPS = "platform_ops"


class OrgStatus(StrEnum):
    """Lifecycle status of an organization."""

    PENDING_VERIFICATION = "pending_verification"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


class CollectionPointType(StrEnum):
    """Collection point archetypes for mango aggregation."""

    VUA = "vua"
    HTX = "htx"
    FARM = "farm"
    AGGREGATION_HUB = "aggregation_hub"


class ProcessType(StrEnum):
    """Factory processing lines."""

    PUREE = "puree"
    JUICE = "juice"
    DRIED = "dried"
    FROZEN = "frozen"
    FRESH_CUT = "fresh_cut"


class MemberRole(StrEnum):
    """Scoped membership role inside an organization."""

    OWNER = "owner"
    MANAGER = "manager"
    FIELD_STAFF = "field_staff"
    BUYER = "buyer"
    KCS_REMOTE = "kcs_remote"
    KCS_GATE = "kcs_gate"
    KCS_LEAD = "kcs_lead"
    ADMIN = "admin"


class Cultivar(StrEnum):
    """Supported MVP mango cultivars."""

    XOAI_KEO = "xoai_keo"
    XOAI_DAI_LOAN = "xoai_dai_loan"


class DemandStatus(StrEnum):
    """Lifecycle of a factory demand."""

    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class LotStatus(StrEnum):
    """Operational lifecycle statuses for an intake lot."""

    DRAFT = "draft"
    SYNCING = "syncing"
    AWAITING_QA = "awaiting_qa"
    GRADED = "graded"
    PARTIALLY_ALLOCATED = "partially_allocated"
    FULLY_ALLOCATED = "fully_allocated"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class OfferStatus(StrEnum):
    """Stored states of a whole-lot offer. `expired` is derived and never stored."""

    INVITED = "invited"
    OFFERED = "offered"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"
    VOIDED = "voided"


class OfferInitiator(StrEnum):
    """Which side opened the offer."""

    GROWER = "grower"
    FACTORY = "factory"


class OfferAction(StrEnum):
    """What a caller may do with an offer right now."""

    ACCEPT = "accept"
    CONFIRM = "confirm"
    DECLINE = "decline"
    WITHDRAW = "withdraw"


class OfferGroup(StrEnum):
    """Tabs of the offer list."""

    OPEN = "open"
    CONFIRMED = "confirmed"
    CLOSED = "closed"


class OfferCloseReason(StrEnum):
    """Why the system voided an offer."""

    LOT_CHANGED = "lot_changed"
    LOT_CANCELLED = "lot_cancelled"
    LOT_TAKEN = "lot_taken"
    DEMAND_CHANGED = "demand_changed"
    DEMAND_CLOSED = "demand_closed"


class GradingCardStatus(StrEnum):
    """Append-only lifecycle for grading card revisions."""

    DRAFT = "draft"
    SIGNED = "signed"
    SUPERSEDED = "superseded"


class SpecEvaluationStatus(StrEnum):
    """Factory specification evaluation outcome."""

    ELIGIBLE = "eligible"
    AWAITING_MEASUREMENT = "awaiting_measurement"
    INELIGIBLE = "ineligible"

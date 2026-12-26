"""Shared domain enumerations."""

from enum import StrEnum


class UserRole(StrEnum):
    """Seven UglyFruit MVP operational roles."""

    GROWER = "grower"
    QA_REVIEWER = "qa_reviewer"
    DISPATCHER = "dispatcher"
    BUYER = "buyer"
    GATE_RECEIVER = "gate_receiver"
    DRIVER_TOKEN = "driver_token"
    ADMIN = "admin"


class Cultivar(StrEnum):
    """Supported MVP mango cultivars."""

    XOAI_KEO = "xoai_keo"
    XOAI_DAI_LOAN = "xoai_dai_loan"


class LotStatus(StrEnum):
    """Operational lifecycle statuses for an intake lot."""

    DRAFT = "draft"
    SYNCING = "syncing"
    AWAITING_QA = "awaiting_qa"
    GRADED = "graded"
    PARTIALLY_ALLOCATED = "partially_allocated"
    FULLY_ALLOCATED = "fully_allocated"
    CLOSED = "closed"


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

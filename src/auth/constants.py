"""Role definitions for UglyFruit Supply RBAC."""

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

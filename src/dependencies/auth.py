"""FastAPI authentication and RBAC dependencies backed by repositories."""

import secrets
import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.core.config import get_settings
from src.core.enums import UserRole
from src.core.exceptions import ForbiddenError, UnauthorizedError
from src.core.security import decode_token
from src.dependencies.db import DbSession
from src.models.user import User
from src.repositories.user_repository import RevokedTokenRepository, UserRepository

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DbSession,
) -> User:
    """Validate Bearer access JWT, check revocation list, and load the active user."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing bearer token.", code="MISSING_TOKEN")

    payload = decode_token(credentials.credentials, expected_type="access")
    jti = str(payload["jti"])
    revoked_repo = RevokedTokenRepository(db)
    if await revoked_repo.is_revoked(jti):
        raise UnauthorizedError("Access token has been revoked.", code="TOKEN_REVOKED")

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid token subject.", code="INVALID_TOKEN") from exc

    user_repo = UserRepository(db)
    user = await user_repo.get_by_uuid(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User not found or inactive.", code="USER_INACTIVE")
    return user


def require_roles(
    *roles: UserRole,
) -> Callable[[User], Coroutine[Any, Any, User]]:
    """Return a dependency enforcing that the authenticated user holds an allowed role."""
    allowed = {role.value for role in roles}

    async def _check_role(
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if current_user.role not in allowed:
            raise ForbiddenError(
                f"Role '{current_user.role}' is not permitted for this operation.",
                code="INSUFFICIENT_ROLE",
            )
        return current_user

    return _check_role


async def require_provision_secret(
    x_provision_secret: Annotated[
        str | None,
        Header(
            alias="X-Provision-Secret",
            description="Secret key required to bootstrap or provision user accounts.",
        ),
    ] = None,
) -> None:
    """Validate the X-Provision-Secret header using constant-time comparison."""
    configured = (get_settings().USER_PROVISION_SECRET_KEY or "").strip()
    if not configured:
        raise ForbiddenError(
            "Secret-key user provisioning is disabled.",
            code="PROVISIONING_DISABLED",
        )
    provided = (x_provision_secret or "").strip()
    if not provided:
        raise UnauthorizedError(
            "Missing X-Provision-Secret header.",
            code="MISSING_PROVISION_SECRET",
        )
    if not secrets.compare_digest(provided.encode("utf-8"), configured.encode("utf-8")):
        raise ForbiddenError(
            "Invalid provisioning secret key.",
            code="INVALID_PROVISION_SECRET",
        )

"""FastAPI authentication and RBAC dependencies."""

import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.constants import UserRole
from src.auth.models import User
from src.auth.service import get_user_by_id, is_token_revoked
from src.core.database import get_db
from src.core.exceptions import ForbiddenError, UnauthorizedError
from src.core.security import decode_token

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """Validate Bearer access JWT, check revocation list, and load the active user."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing bearer token.", code="MISSING_TOKEN")

    payload = decode_token(credentials.credentials, expected_type="access")
    jti = str(payload["jti"])
    if await is_token_revoked(db, jti):
        raise UnauthorizedError("Access token has been revoked.", code="TOKEN_REVOKED")

    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedError("Invalid token subject.", code="INVALID_TOKEN") from exc

    user = await get_user_by_id(db, user_id)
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

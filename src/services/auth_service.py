"""Authentication business logic delegating persistence to repositories."""

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.core.exceptions import ConflictError, UnauthorizedError
from src.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from src.models.user import RevokedToken, User
from src.repositories.user_repository import RevokedTokenRepository, UserRepository
from src.schemas.auth import TokenPair, UserCreate, UserRead


class AuthService:
    """User registration, credential login, JWT refresh rotation, and logout."""

    def __init__(self, db: AsyncSession) -> None:
        self.user_repo = UserRepository(db)
        self.revoked_repo = RevokedTokenRepository(db)

    async def get_user_by_email(self, email: str) -> User | None:
        """Look up a user by normalized email."""
        return await self.user_repo.get_by_email(email)

    async def register(self, payload: UserCreate) -> User:
        """Register a new user with an Argon2 hashed password."""
        normalized_email = str(payload.email).strip().lower()
        existing = await self.user_repo.get_by_email(normalized_email)
        if existing is not None:
            raise ConflictError(
                f"An account with email '{normalized_email}' already exists.",
                code="EMAIL_ALREADY_EXISTS",
            )

        user = User(
            email=normalized_email,
            full_name=payload.full_name.strip(),
            hashed_password=hash_password(payload.password),
            role=payload.role.value,
            is_active=True,
        )
        self.user_repo.add(user)
        try:
            await self.user_repo.commit()
        except IntegrityError as exc:
            await self.user_repo.rollback()
            raise ConflictError(
                f"An account with email '{normalized_email}' already exists.",
                code="EMAIL_ALREADY_EXISTS",
            ) from exc
        await self.user_repo.refresh(user)
        return user

    async def authenticate(self, email: str, password: str) -> User:
        """Verify credentials and return an active user."""
        user = await self.user_repo.get_by_email(email)
        if user is None or not verify_password(password, user.hashed_password):
            raise UnauthorizedError("Invalid email or password.", code="INVALID_CREDENTIALS")
        if not user.is_active:
            raise UnauthorizedError("User account is inactive.", code="ACCOUNT_INACTIVE")
        return user

    def issue_tokens(self, user: User) -> TokenPair:
        """Issue a signed JWT access and refresh token pair containing the user profile."""
        settings = get_settings()
        subject = str(user.id)
        return TokenPair(
            access_token=create_access_token(subject=subject, role=user.role, settings=settings),
            refresh_token=create_refresh_token(subject=subject, role=user.role, settings=settings),
            token_type="bearer",
            expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=UserRead.model_validate(user),
        )

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """Rotate a valid unrevoked refresh JWT into a fresh token pair."""
        payload = decode_token(refresh_token, expected_type="refresh")
        jti = str(payload["jti"])

        if await self.revoked_repo.is_revoked(jti):
            raise UnauthorizedError("Refresh token has been revoked.", code="TOKEN_REVOKED")

        try:
            user_id = uuid.UUID(str(payload["sub"]))
        except ValueError as exc:
            raise UnauthorizedError("Invalid token subject.", code="INVALID_TOKEN") from exc

        user = await self.user_repo.get_by_uuid(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User not found or inactive.", code="USER_INACTIVE")

        exp = payload.get("exp")
        expires_at = (
            datetime.fromtimestamp(exp, tz=UTC)
            if isinstance(exp, int | float)
            else datetime.now(UTC)
        )
        self.revoked_repo.add(RevokedToken(jti=jti, token_type="refresh", expires_at=expires_at))
        try:
            await self.revoked_repo.commit()
        except IntegrityError as exc:
            await self.revoked_repo.rollback()
            raise UnauthorizedError(
                "Refresh token has been revoked.", code="TOKEN_REVOKED"
            ) from exc

        return self.issue_tokens(user)

    async def logout(
        self,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
    ) -> None:
        """Revoke active access token and optional refresh token idempotently."""
        tokens_to_revoke: list[tuple[str, str, int | float | None]] = []

        if access_token:
            try:
                access_payload = decode_token(access_token, expected_type="access")
                tokens_to_revoke.append(
                    (str(access_payload["jti"]), "access", access_payload.get("exp"))
                )
            except UnauthorizedError:
                pass

        if refresh_token:
            try:
                refresh_payload = decode_token(refresh_token, expected_type="refresh")
                tokens_to_revoke.append(
                    (str(refresh_payload["jti"]), "refresh", refresh_payload.get("exp"))
                )
            except UnauthorizedError:
                pass

        for jti, token_type, exp in tokens_to_revoke:
            if not await self.revoked_repo.is_revoked(jti):
                expires_at = (
                    datetime.fromtimestamp(exp, tz=UTC)
                    if isinstance(exp, int | float)
                    else datetime.now(UTC)
                )
                self.revoked_repo.add(
                    RevokedToken(jti=jti, token_type=token_type, expires_at=expires_at)
                )

        if tokens_to_revoke:
            try:
                await self.revoked_repo.commit()
            except IntegrityError:
                await self.revoked_repo.rollback()

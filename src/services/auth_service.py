"""Authentication & identity provisioning business logic."""

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings
from src.core.database import utc_now
from src.core.enums import PUBLIC_SIGNUP_ROLES, MemberRole, UserRole
from src.core.exceptions import ConflictError, ForbiddenError, NotFoundError, UnauthorizedError
from src.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from src.models.identity import OrganizationMember
from src.models.user import RevokedToken, User
from src.repositories.identity_repository import (
    CollectionPointRepository,
    FactoryRepository,
    OrganizationMemberRepository,
    OrganizationRepository,
)
from src.repositories.user_repository import RevokedTokenRepository, UserRepository
from src.schemas.auth import (
    AdminProvisionUserRequest,
    OrganizationMemberSummary,
    OrganizationSummary,
    TokenPair,
    UserCreate,
    UserRead,
)
from src.services.r2_storage_service import R2StorageService


def pick_primary_membership(user: User) -> OrganizationMember | None:
    """Return the active primary membership from eagerly loaded user.memberships."""
    active = [m for m in user.memberships if m.is_active]
    for member in active:
        if member.is_primary:
            return member
    return active[0] if active else None


def to_user_read(user: User) -> UserRead:
    """Build a rich UserRead DTO from a User loaded with primary_org & memberships."""
    primary_org = (
        OrganizationSummary.model_validate(user.primary_org)
        if user.primary_org is not None
        else None
    )
    primary_member = pick_primary_membership(user)
    membership = (
        OrganizationMemberSummary.model_validate(primary_member)
        if primary_member is not None
        else None
    )
    return UserRead(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        avatar_key=user.avatar_key,
        avatar_url=R2StorageService().build_public_url(user.avatar_key),
        role=UserRole(user.role),
        primary_org_id=user.primary_org_id,
        is_active=user.is_active,
        last_login_at=user.last_login_at,
        onboarding_completed=user.onboarding_completed_at is not None,
        onboarding_completed_at=user.onboarding_completed_at,
        primary_org=primary_org,
        membership=membership,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def _default_member_role(role: UserRole) -> MemberRole:
    mapping: dict[UserRole, MemberRole] = {
        UserRole.GROWER: MemberRole.OWNER,
        UserRole.FACTORY_BUYER: MemberRole.BUYER,
        UserRole.FACTORY_KCS: MemberRole.KCS_REMOTE,
        UserRole.ADMIN: MemberRole.ADMIN,
    }
    return mapping[role]


class AuthService:
    """User registration, admin provisioning, login, JWT rotation, and logout."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.user_repo = UserRepository(db)
        self.revoked_repo = RevokedTokenRepository(db)
        self.org_repo = OrganizationRepository(db)
        self.member_repo = OrganizationMemberRepository(db)
        self.factory_repo = FactoryRepository(db)
        self.cp_repo = CollectionPointRepository(db)

    async def get_user_by_email(self, email: str) -> User | None:
        """Look up a user by normalized email."""
        return await self.user_repo.get_by_email(email)

    async def get_user_with_identity(self, user_id: uuid.UUID) -> User | None:
        """Look up a user with primary organization and memberships eagerly loaded."""
        return await self.user_repo.get_by_uuid_with_identity(user_id)

    async def register_public(self, payload: UserCreate) -> User:
        """Self-register a public grower or factory_buyer account (blocks privileged roles)."""
        if payload.role not in PUBLIC_SIGNUP_ROLES:
            raise ForbiddenError(
                "Đăng ký công khai chỉ cho phép vai trò 'grower' hoặc 'factory_buyer'. "
                "Tài khoản kiểm định QC/QA (factory_kcs) và quản trị viên "
                "do quản trị hệ thống cấp.",
                code="SELF_SIGNUP_ROLE_FORBIDDEN",
            )
        return await self.create_user(
            email=str(payload.email),
            password=payload.password,
            full_name=payload.full_name,
            phone=payload.phone,
            role=payload.role,
            mark_onboarded=False,
        )

    async def provision_user(self, payload: AdminProvisionUserRequest) -> User:
        """Create an internal/scoped user account (admin-only endpoint)."""
        if payload.organization_id is not None:
            org = await self.org_repo.get_by_id(payload.organization_id)
            if org is None:
                raise NotFoundError(
                    "Organization not found for user provisioning.",
                    code="ORGANIZATION_NOT_FOUND",
                )

        if payload.scoped_factory_id is not None:
            factory = await self.factory_repo.get_by_id(payload.scoped_factory_id)
            if factory is None:
                raise NotFoundError("Scoped factory not found.", code="FACTORY_NOT_FOUND")
            if payload.organization_id is not None and (
                factory.organization_id != payload.organization_id
            ):
                raise ConflictError(
                    "Scoped factory does not belong to the specified organization.",
                    code="SCOPE_ORGANIZATION_MISMATCH",
                )

        if payload.scoped_collection_point_id is not None:
            cp = await self.cp_repo.get_by_id(payload.scoped_collection_point_id)
            if cp is None:
                raise NotFoundError(
                    "Scoped collection point not found.", code="COLLECTION_POINT_NOT_FOUND"
                )
            if payload.organization_id is not None and (
                cp.organization_id != payload.organization_id
            ):
                raise ConflictError(
                    "Scoped collection point does not belong to the specified organization.",
                    code="SCOPE_ORGANIZATION_MISMATCH",
                )

        return await self.create_user(
            email=str(payload.email),
            password=payload.password,
            full_name=payload.full_name,
            phone=payload.phone,
            role=payload.role,
            organization_id=payload.organization_id,
            member_role=payload.member_role,
            scoped_factory_id=payload.scoped_factory_id,
            scoped_collection_point_id=payload.scoped_collection_point_id,
            mark_onboarded=payload.mark_onboarded,
        )

    async def create_user(
        self,
        *,
        email: str,
        password: str,
        full_name: str,
        role: UserRole,
        phone: str | None = None,
        organization_id: uuid.UUID | None = None,
        member_role: MemberRole | None = None,
        scoped_factory_id: uuid.UUID | None = None,
        scoped_collection_point_id: uuid.UUID | None = None,
        mark_onboarded: bool = False,
    ) -> User:
        """Create a user with Argon2 password hash and optional primary org membership."""
        normalized_email = email.strip().lower()
        existing = await self.user_repo.get_by_email(normalized_email)
        if existing is not None:
            raise ConflictError(
                f"An account with email '{normalized_email}' already exists.",
                code="EMAIL_ALREADY_EXISTS",
            )

        clean_phone = phone.strip() if phone else None
        user = User(
            email=normalized_email,
            full_name=full_name.strip(),
            phone=clean_phone or None,
            hashed_password=hash_password(password),
            role=role.value,
            primary_org_id=organization_id,
            is_active=True,
            onboarding_completed_at=utc_now() if mark_onboarded else None,
        )
        self.user_repo.add(user)
        try:
            await self.user_repo.flush()
            if organization_id is not None:
                membership = OrganizationMember(
                    organization_id=organization_id,
                    user_id=user.id,
                    member_role=(member_role or _default_member_role(role)).value,
                    scoped_factory_id=scoped_factory_id,
                    scoped_collection_point_id=scoped_collection_point_id,
                    is_primary=True,
                    is_active=True,
                )
                self.member_repo.add(membership)
            await self.user_repo.commit()
        except IntegrityError as exc:
            await self.user_repo.rollback()
            raise ConflictError(
                f"An account with email '{normalized_email}' already exists.",
                code="EMAIL_ALREADY_EXISTS",
            ) from exc

        loaded = await self.user_repo.get_by_uuid_with_identity(user.id)
        if loaded is None:  # pragma: no cover - defensive guard
            return user
        return loaded

    async def authenticate(self, email: str, password: str) -> User:
        """Verify credentials, record last_login_at, and return active user with identity."""
        user = await self.user_repo.get_by_email(email)
        if user is None or not verify_password(password, user.hashed_password):
            raise UnauthorizedError("Invalid email or password.", code="INVALID_CREDENTIALS")
        if not user.is_active:
            raise UnauthorizedError("User account is inactive.", code="ACCOUNT_INACTIVE")

        user.last_login_at = utc_now()
        await self.user_repo.commit()

        loaded = await self.user_repo.get_by_uuid_with_identity(user.id)
        return loaded if loaded is not None else user

    def issue_tokens(self, user: User) -> TokenPair:
        """Issue a signed JWT access and refresh token pair containing rich user profile."""
        settings = get_settings()
        subject = str(user.id)
        return TokenPair(
            access_token=create_access_token(subject=subject, role=user.role, settings=settings),
            refresh_token=create_refresh_token(subject=subject, role=user.role, settings=settings),
            token_type="bearer",
            expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            user=to_user_read(user),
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

        user = await self.user_repo.get_by_uuid_with_identity(user_id)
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
        """Revoke active access token and/or refresh token idempotently (supports refresh-only)."""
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

    async def update_avatar(
        self,
        user_id: uuid.UUID,
        object_key: str,
        *,
        storage: R2StorageService | None = None,
    ) -> User:
        """Verify uploaded WebP avatar ownership/existence, save key, and remove old avatar."""
        store = storage or R2StorageService()
        safe_key = store.validate_avatar_key_owner(object_key, user_id)
        await store.verify_uploaded_object(safe_key)

        user = await self.user_repo.get_by_uuid_with_identity(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User not found or inactive.", code="USER_INACTIVE")

        old_key = user.avatar_key
        user.avatar_key = safe_key
        await self.user_repo.commit()

        if old_key and old_key != safe_key:
            await store.delete_object(old_key)

        loaded = await self.user_repo.get_by_uuid_with_identity(user.id)
        return loaded if loaded is not None else user

    async def delete_avatar(
        self,
        user_id: uuid.UUID,
        *,
        storage: R2StorageService | None = None,
    ) -> User:
        """Clear the authenticated user's avatar key and best-effort delete the old object."""
        store = storage or R2StorageService()
        user = await self.user_repo.get_by_uuid_with_identity(user_id)
        if user is None or not user.is_active:
            raise UnauthorizedError("User not found or inactive.", code="USER_INACTIVE")

        old_key = user.avatar_key
        user.avatar_key = None
        await self.user_repo.commit()

        if old_key:
            await store.delete_object(old_key)

        loaded = await self.user_repo.get_by_uuid_with_identity(user.id)
        return loaded if loaded is not None else user

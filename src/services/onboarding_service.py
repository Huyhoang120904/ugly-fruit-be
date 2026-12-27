"""Business logic for role-specific user onboarding (Domain 1 Identity)."""

import secrets
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import utc_now
from src.core.enums import MemberRole, OrgStatus, OrgType, UserRole
from src.models.identity import (
    CollectionPoint,
    Factory,
    Organization,
    OrganizationMember,
)
from src.models.user import User
from src.repositories.identity_repository import (
    CollectionPointRepository,
    FactoryRepository,
    OrganizationMemberRepository,
    OrganizationRepository,
)
from src.repositories.user_repository import UserRepository
from src.schemas.auth import OrganizationMemberSummary, OrganizationSummary
from src.schemas.onboarding import (
    CollectionPointSummary,
    FactoryOnboardingRequest,
    FactorySummary,
    GrowerOnboardingRequest,
    OnboardingFlow,
    OnboardingStatusResponse,
    ProfileOnboardingRequest,
)
from src.services.auth_service import pick_primary_membership, to_user_read
from src.services.location_service import LocationService


def _short_token(length: int = 6) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _province_code(province: str) -> str:
    normalized = province.upper()
    mapping = {
        "ĐỒNG NAI": "DN",
        "DONG NAI": "DN",
        "TIỀN GIANG": "TG",
        "TIEN GIANG": "TG",
        "BÌNH DƯƠNG": "BD",
        "BINH DUONG": "BD",
        "TP.HCM": "HCM",
        "HỒ CHÍ MINH": "HCM",
        "HO CHI MINH": "HCM",
        "LONG AN": "LA",
        "TÂY NINH": "TN",
        "TAY NINH": "TN",
    }
    for key, code in mapping.items():
        if key in normalized:
            return code
    cleaned = normalized
    for prefix in ("THÀNH PHỐ ", "THANH PHO ", "TP. ", "TP ", "TỈNH ", "TINH "):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
            break
    letters = "".join(ch for ch in cleaned if ch.isalpha())
    return (letters[:2] or "VN").ljust(2, "X")


def _flow_for_role(role: str) -> OnboardingFlow:
    if role == UserRole.GROWER.value:
        return "grower_collection_point"
    if role == UserRole.FACTORY_BUYER.value:
        return "factory_profile"
    return "profile_only"


def _clean_opt(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _to_cp_summary(cp: CollectionPoint) -> CollectionPointSummary:
    return CollectionPointSummary.model_validate(cp)


def _to_factory_summary(factory: Factory) -> FactorySummary:
    return FactorySummary.model_validate(factory)


class OnboardingService:
    """Transactional onboarding orchestrator for organizations, sites & scopes."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.user_repo = UserRepository(db)
        self.org_repo = OrganizationRepository(db)
        self.cp_repo = CollectionPointRepository(db)
        self.factory_repo = FactoryRepository(db)
        self.member_repo = OrganizationMemberRepository(db)

    async def _load_user(self, user_id: uuid.UUID) -> User:
        loaded = await self.user_repo.get_by_uuid_with_identity(user_id)
        if loaded is None:  # pragma: no cover - defensive guard
            raise RuntimeError(f"Authenticated user {user_id} missing from session.")
        return loaded

    async def _ensure_primary_membership(
        self,
        *,
        user: User,
        org: Organization,
        member_role: MemberRole,
        scoped_factory_id: uuid.UUID | None = None,
        scoped_collection_point_id: uuid.UUID | None = None,
    ) -> OrganizationMember:
        existing = await self.member_repo.get_by_org_and_user(org.id, user.id)
        if existing is not None:
            existing.is_active = True
            existing.is_primary = True
            existing.member_role = member_role.value
            existing.scoped_factory_id = scoped_factory_id
            existing.scoped_collection_point_id = scoped_collection_point_id
            existing.revoked_at = None
            return existing

        current_primary = await self.member_repo.get_primary_for_user(user.id)
        if current_primary is not None and current_primary.organization_id != org.id:
            current_primary.is_primary = False
            await self.member_repo.flush()

        membership = OrganizationMember(
            organization_id=org.id,
            user_id=user.id,
            member_role=member_role.value,
            scoped_factory_id=scoped_factory_id,
            scoped_collection_point_id=scoped_collection_point_id,
            is_primary=True,
            is_active=True,
        )
        self.member_repo.add(membership)
        return membership

    async def get_status(self, user: User) -> OnboardingStatusResponse:
        """Return the user's current onboarding status and Domain 1 identity records."""
        loaded = await self._load_user(user.id)
        org = loaded.primary_org
        member = pick_primary_membership(loaded)

        cp: CollectionPoint | None = None
        factory: Factory | None = None

        if member is not None and member.scoped_collection_point_id is not None:
            cp = await self.cp_repo.get_by_id(member.scoped_collection_point_id)
        elif org is not None:
            cp = await self.cp_repo.get_first_by_org(org.id)

        if member is not None and member.scoped_factory_id is not None:
            factory = await self.factory_repo.get_by_id(member.scoped_factory_id)
        elif org is not None:
            factory = await self.factory_repo.get_first_by_org(org.id)

        return OnboardingStatusResponse(
            user=to_user_read(loaded),
            onboarding_completed=loaded.onboarding_completed_at is not None,
            required_flow=_flow_for_role(loaded.role),
            organization=OrganizationSummary.model_validate(org) if org is not None else None,
            membership=(
                OrganizationMemberSummary.model_validate(member) if member is not None else None
            ),
            collection_point=_to_cp_summary(cp) if cp is not None else None,
            factory=_to_factory_summary(factory) if factory is not None else None,
        )

    async def complete_grower_onboarding(
        self,
        user: User,
        payload: GrowerOnboardingRequest,
    ) -> tuple[OnboardingStatusResponse, bool]:
        """Create or update grower organization, collection_point, and primary membership."""
        loaded = await self._load_user(user.id)
        is_new = loaded.onboarding_completed_at is None
        resolved_province, resolved_commune = LocationService().resolve_names(
            province=payload.province,
            province_code=payload.province_code,
            ward=payload.commune,
            ward_code=payload.ward_code,
        )
        province_name = (resolved_province or payload.province).strip()
        commune_name = (resolved_commune or payload.commune).strip()
        prov_code = _province_code(province_name)

        org = loaded.primary_org
        if org is None:
            org = Organization(
                org_code=f"ORG-CP-{_short_token()}",
                name=payload.org_name.strip(),
                org_type=payload.org_type,
                tax_code=_clean_opt(payload.tax_code),
                establishment_code=_clean_opt(payload.establishment_code),
                contact_phone=_clean_opt(payload.org_contact_phone)
                or _clean_opt(payload.contact_phone),
                address_detail=_clean_opt(payload.org_address_detail),
                province=province_name,
                commune=_clean_opt(commune_name),
                is_verified=False,
                status=OrgStatus.PENDING_VERIFICATION.value,
            )
            self.org_repo.add(org)
            await self.org_repo.flush()
        else:
            org.name = payload.org_name.strip()
            org.org_type = payload.org_type
            org.tax_code = _clean_opt(payload.tax_code)
            org.establishment_code = _clean_opt(payload.establishment_code)
            org.contact_phone = _clean_opt(payload.org_contact_phone) or org.contact_phone
            org.address_detail = _clean_opt(payload.org_address_detail)
            org.province = province_name
            org.commune = _clean_opt(commune_name)

        cp = await self.cp_repo.get_first_by_org(org.id)
        point_commune = (
            commune_name
            if payload.ward_code
            else (_clean_opt(payload.point_commune) or commune_name).strip()
        )
        if cp is None:
            cp = CollectionPoint(
                organization_id=org.id,
                point_code=f"CP-{prov_code}-{_short_token(4)}",
                name=payload.point_name.strip(),
                point_type=payload.point_type.value,
                province=province_name,
                district=_clean_opt(payload.district),
                commune=point_commune,
                address_detail=_clean_opt(payload.point_address_detail)
                or _clean_opt(payload.org_address_detail),
                geo_lat=payload.geo_lat,
                geo_lng=payload.geo_lng,
                contact_name=_clean_opt(payload.contact_name) or loaded.full_name,
                contact_phone=_clean_opt(payload.contact_phone) or _clean_opt(payload.user_phone),
                truck_2t_accessible=payload.truck_2t_accessible,
                max_truck_tonnage=payload.max_truck_tonnage,
                narrow_alley_flag=payload.narrow_alley_flag,
                feeder_transfer_required=payload.feeder_transfer_required,
                estimated_feeder_cost_vnd=payload.estimated_feeder_cost_vnd,
                loading_notes=_clean_opt(payload.loading_notes),
                establishment_code=_clean_opt(payload.establishment_code),
                holdback_required=True,
                is_active=True,
            )
            self.cp_repo.add(cp)
            await self.cp_repo.flush()
        else:
            cp.name = payload.point_name.strip()
            cp.point_type = payload.point_type.value
            cp.province = province_name
            cp.district = _clean_opt(payload.district)
            cp.commune = point_commune
            cp.address_detail = _clean_opt(payload.point_address_detail)
            cp.geo_lat = payload.geo_lat
            cp.geo_lng = payload.geo_lng
            cp.contact_name = _clean_opt(payload.contact_name) or cp.contact_name
            cp.contact_phone = _clean_opt(payload.contact_phone) or cp.contact_phone
            cp.truck_2t_accessible = payload.truck_2t_accessible
            cp.max_truck_tonnage = payload.max_truck_tonnage
            cp.narrow_alley_flag = payload.narrow_alley_flag
            cp.feeder_transfer_required = payload.feeder_transfer_required
            cp.estimated_feeder_cost_vnd = payload.estimated_feeder_cost_vnd
            cp.loading_notes = _clean_opt(payload.loading_notes)
            cp.establishment_code = _clean_opt(payload.establishment_code)

        await self._ensure_primary_membership(
            user=loaded,
            org=org,
            member_role=MemberRole.OWNER,
            scoped_collection_point_id=cp.id,
        )
        loaded.primary_org_id = org.id
        if payload.user_phone is not None:
            loaded.phone = _clean_opt(payload.user_phone)
        if loaded.onboarding_completed_at is None:
            loaded.onboarding_completed_at = utc_now()

        await self.db.commit()
        return await self.get_status(loaded), is_new

    async def complete_factory_onboarding(
        self,
        user: User,
        payload: FactoryOnboardingRequest,
    ) -> tuple[OnboardingStatusResponse, bool]:
        """Create or update factory organization, factory profile, and buyer membership."""
        loaded = await self._load_user(user.id)
        is_new = loaded.onboarding_completed_at is None
        resolved_province, resolved_commune = LocationService().resolve_names(
            province=payload.province,
            province_code=payload.province_code,
            ward=payload.commune,
            ward_code=payload.ward_code,
        )
        province_name = (resolved_province or payload.province).strip()
        commune_name = _clean_opt(resolved_commune)
        prov_code = _province_code(province_name)

        org = loaded.primary_org
        if org is None:
            org = Organization(
                org_code=f"ORG-FAC-{_short_token()}",
                name=payload.org_name.strip(),
                org_type=OrgType.FACTORY.value,
                tax_code=_clean_opt(payload.tax_code),
                establishment_code=_clean_opt(payload.establishment_code),
                contact_phone=_clean_opt(payload.org_contact_phone)
                or _clean_opt(payload.contact_phone),
                address_detail=_clean_opt(payload.org_address_detail),
                province=province_name,
                commune=commune_name,
                is_verified=False,
                status=OrgStatus.PENDING_VERIFICATION.value,
            )
            self.org_repo.add(org)
            await self.org_repo.flush()
        else:
            org.name = payload.org_name.strip()
            org.org_type = OrgType.FACTORY.value
            org.tax_code = _clean_opt(payload.tax_code)
            org.establishment_code = _clean_opt(payload.establishment_code)
            org.contact_phone = _clean_opt(payload.org_contact_phone) or org.contact_phone
            org.address_detail = _clean_opt(payload.org_address_detail)
            org.province = province_name
            org.commune = commune_name

        windows_json: list[dict[str, Any]] = [
            w.model_dump(exclude_none=True) for w in payload.receiving_windows
        ]
        process_list = [p.value for p in dict.fromkeys(payload.process_types)]
        cultivar_list = [c.value for c in dict.fromkeys(payload.accepted_cultivars)]

        factory = await self.factory_repo.get_first_by_org(org.id)
        if factory is None:
            factory = Factory(
                organization_id=org.id,
                factory_code=f"FAC-{prov_code}-{_short_token(4)}",
                name=payload.factory_name.strip(),
                province=province_name,
                district=_clean_opt(payload.district),
                commune=(
                    commune_name
                    if payload.ward_code
                    else (_clean_opt(payload.factory_commune) or commune_name)
                ),
                address_detail=_clean_opt(payload.factory_address_detail)
                or _clean_opt(payload.org_address_detail),
                geo_lat=payload.geo_lat,
                geo_lng=payload.geo_lng,
                process_types=process_list,
                accepted_cultivars=cultivar_list,
                receiving_windows=windows_json,
                crate_exchange_supported=payload.crate_exchange_supported,
                crate_exchange_terms=_clean_opt(payload.crate_exchange_terms),
                accepts_per_lot_receiving=payload.accepts_per_lot_receiving,
                max_harvest_to_receiving_hours=payload.max_harvest_to_receiving_hours,
                establishment_code=_clean_opt(payload.establishment_code),
                contact_name=_clean_opt(payload.contact_name) or loaded.full_name,
                contact_phone=_clean_opt(payload.contact_phone) or _clean_opt(payload.user_phone),
                is_active=True,
            )
            self.factory_repo.add(factory)
            await self.factory_repo.flush()
        else:
            factory.name = payload.factory_name.strip()
            factory.province = province_name
            factory.district = _clean_opt(payload.district)
            factory.commune = (
                commune_name
                if payload.ward_code
                else (_clean_opt(payload.factory_commune) or commune_name)
            )
            factory.address_detail = _clean_opt(payload.factory_address_detail)
            factory.geo_lat = payload.geo_lat
            factory.geo_lng = payload.geo_lng
            factory.process_types = process_list
            factory.accepted_cultivars = cultivar_list
            factory.receiving_windows = windows_json
            factory.crate_exchange_supported = payload.crate_exchange_supported
            factory.crate_exchange_terms = _clean_opt(payload.crate_exchange_terms)
            factory.accepts_per_lot_receiving = payload.accepts_per_lot_receiving
            factory.max_harvest_to_receiving_hours = payload.max_harvest_to_receiving_hours
            factory.establishment_code = _clean_opt(payload.establishment_code)
            factory.contact_name = _clean_opt(payload.contact_name) or factory.contact_name
            factory.contact_phone = _clean_opt(payload.contact_phone) or factory.contact_phone

        await self._ensure_primary_membership(
            user=loaded,
            org=org,
            member_role=MemberRole.BUYER,
            scoped_factory_id=factory.id,
        )
        loaded.primary_org_id = org.id
        if payload.user_phone is not None:
            loaded.phone = _clean_opt(payload.user_phone)
        if loaded.onboarding_completed_at is None:
            loaded.onboarding_completed_at = utc_now()

        await self.db.commit()
        return await self.get_status(loaded), is_new

    async def complete_profile_onboarding(
        self,
        user: User,
        payload: ProfileOnboardingRequest,
    ) -> OnboardingStatusResponse:
        """Confirm personal profile for internal/scoped roles (QC/QA, admin)."""
        loaded = await self._load_user(user.id)
        loaded.full_name = payload.full_name.strip()
        if payload.phone is not None:
            loaded.phone = _clean_opt(payload.phone)
        if loaded.onboarding_completed_at is None:
            loaded.onboarding_completed_at = utc_now()
        await self.db.commit()
        return await self.get_status(loaded)

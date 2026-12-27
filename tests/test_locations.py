"""Tests for open-source Vietnam 2-tier locations API and reverse geocoding."""

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.enums import UserRole
from src.services.auth_service import AuthService
from src.services.location_service import LocationService, clear_reverse_geocode_cache


async def _login_headers(client: AsyncClient, db_session: AsyncSession) -> dict[str, str]:
    await AuthService(db_session).create_user(
        email="loc-test@uglyfruit.vn",
        password="StrongPassword123!",
        full_name="Location Tester",
        role=UserRole.GROWER,
        mark_onboarded=False,
    )
    res = await client.post(
        "/api/v1/auth/login",
        json={"email": "loc-test@uglyfruit.vn", "password": "StrongPassword123!"},
    )
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def test_provinces_and_wards_endpoints(client: AsyncClient) -> None:
    res = await client.get("/api/v1/locations/provinces")
    assert res.status_code == 200
    assert res.headers["cache-control"] == "public, max-age=86400"
    provinces = res.json()
    assert len(provinces) == 34

    dn = await client.get("/api/v1/locations/provinces", params={"q": "dong nai"})
    assert dn.status_code == 200
    assert len(dn.json()) == 1
    assert dn.json()[0]["code"] == "75"
    assert dn.json()[0]["ward_count"] == 95

    hcm = await client.get("/api/v1/locations/provinces", params={"q": "ho chi minh"})
    assert hcm.status_code == 200
    assert len(hcm.json()) == 1
    assert hcm.json()[0]["code"] == "79"

    wards_res = await client.get("/api/v1/locations/provinces/75/wards")
    assert wards_res.status_code == 200
    assert len(wards_res.json()) == 95

    filtered_wards = await client.get("/api/v1/locations/provinces/75/wards", params={"q": "xuan"})
    assert filtered_wards.status_code == 200
    assert len(filtered_wards.json()) > 0
    assert all(
        "xuan" in w["codename"].lower() or "xuan" in w["name_en"].lower()
        for w in filtered_wards.json()
    )

    by_name = await client.get("/api/v1/locations/wards", params={"province": "Đồng Nai"})
    assert by_name.status_code == 200
    assert len(by_name.json()) == 95

    missing = await client.get("/api/v1/locations/provinces/999/wards")
    assert missing.status_code == 404
    assert missing.json()["code"] == "PROVINCE_NOT_FOUND"


async def test_reverse_geocode_matching_cache_and_fallback(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_reverse_geocode_cache()

    # Requires auth
    unauth = await client.get("/api/v1/locations/reverse", params={"lat": 10.9035, "lng": 106.7662})
    assert unauth.status_code == 401

    headers = await _login_headers(client, db_session)
    calls = {"count": 0}

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(
            200,
            json={
                "display_name": "Khu phố Bình Minh, Phường Dĩ An, Thành phố Hồ Chí Minh, Việt Nam",
                "address": {
                    "neighbourhood": "Khu phố Bình Minh",
                    "suburb": "Phường Dĩ An",
                    "city": "Thành phố Hồ Chí Minh",
                    "country": "Việt Nam",
                },
            },
        )

    service = LocationService()
    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as mock_client:
        r1 = await service.reverse_geocode(10.9035, 106.7662, http_client=mock_client)
        r2 = await service.reverse_geocode(10.9035, 106.7662, http_client=mock_client)

    assert calls["count"] == 1
    assert r1.provider == "nominatim_osm"
    assert r1.in_vietnam_bounds is True
    assert r1.province is not None and r1.province.code == "79"
    assert r1.ward is not None and r1.ward.full_name == "Phường Dĩ An"
    assert r1.address_detail == "Khu phố Bình Minh"
    assert r2.ward is not None and r2.ward.full_name == "Phường Dĩ An"

    # Out of Vietnam bounds
    clear_reverse_geocode_cache()

    def out_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"display_name": "Arctic Ocean", "address": {}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(out_handler)) as mock_client:
        r_out = await service.reverse_geocode(80.0, 123.0, http_client=mock_client)
    assert r_out.in_vietnam_bounds is False
    assert r_out.warning is not None

    # Nominatim failure falls back gracefully without failing
    clear_reverse_geocode_cache()

    def err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as mock_client:
        r_err = await service.reverse_geocode(10.8921, 107.4712, http_client=mock_client)
    assert r_err.provider == "offline_fallback"
    assert r_err.in_vietnam_bounds is True
    assert r_err.warning is not None

    # Verify HTTP route wiring via monkeypatched service method
    async def _fake_reverse(_self: LocationService, lat: float, lng: float) -> object:
        return r1.model_copy(update={"lat": lat, "lng": lng})

    monkeypatch.setattr(LocationService, "reverse_geocode", _fake_reverse)
    http_res = await client.get(
        "/api/v1/locations/reverse",
        params={"lat": 10.9035, "lng": 106.7662},
        headers=headers,
    )
    assert http_res.status_code == 200
    assert http_res.json()["province"]["code"] == "79"


async def test_onboarding_canonicalizes_codes_and_rejects_mismatch(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _login_headers(client, db_session)
    dn_wards = (await client.get("/api/v1/locations/provinces/75/wards")).json()
    hcm_wards = (await client.get("/api/v1/locations/provinces/79/wards")).json()
    dn_ward = dn_wards[0]
    hcm_ward = hcm_wards[0]

    mismatch_res = await client.post(
        "/api/v1/onboarding/grower",
        headers=headers,
        json={
            "org_name": "HTX Test",
            "org_type": "cooperative",
            "province": "Bất kỳ",
            "province_code": "75",
            "commune": "Bất kỳ",
            "ward_code": hcm_ward["code"],
            "point_name": "Vựa Test",
            "point_type": "htx",
            "geo_lat": 10.8921,
            "geo_lng": 107.4712,
        },
    )
    assert mismatch_res.status_code == 400
    assert mismatch_res.json()["code"] == "WARD_PROVINCE_MISMATCH"

    ok_res = await client.post(
        "/api/v1/onboarding/grower",
        headers=headers,
        json={
            "org_name": "HTX Chuẩn Hóa",
            "org_type": "cooperative",
            "province": "tinh dong nai cu",
            "province_code": "75",
            "commune": "phuong cu",
            "ward_code": dn_ward["code"],
            "point_name": "Vựa Chuẩn Hóa",
            "point_type": "htx",
            "geo_lat": 10.8921,
            "geo_lng": 107.4712,
        },
    )
    assert ok_res.status_code == 201
    body = ok_res.json()
    assert body["organization"]["province"] == "Đồng Nai"
    assert body["organization"]["commune"] == dn_ward["full_name"]
    assert body["collection_point"]["province"] == "Đồng Nai"
    assert body["collection_point"]["commune"] == dn_ward["full_name"]

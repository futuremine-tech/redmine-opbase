"""GrafanaClient: grafana既定adminログイン、SA token発行、admin password変更、health確認
(20-DESIGN-INTERNAL.md参照)

対応要件: OPB-REQ-F0201, OPB-REQ-F0202, OPB-REQ-F0203
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass

import httpx

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin"
DEFAULT_ADMIN_USER_ID = 1
SERVICE_ACCOUNT_NAME = "opbase-provision"


@dataclass(frozen=True)
class AdminSession:
    username: str
    password: str


class GrafanaClient:
    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/")

    async def login_as_default_admin(self) -> AdminSession:
        # grafana APIはBASIC認証でも操作可能なため、疎通確認を兼ねて /api/user を呼ぶ。
        async with httpx.AsyncClient(base_url=self._base_url) as client:
            response = await client.get(
                "/api/user", auth=(DEFAULT_ADMIN_USERNAME, DEFAULT_ADMIN_PASSWORD)
            )
            response.raise_for_status()
        return AdminSession(username=DEFAULT_ADMIN_USERNAME, password=DEFAULT_ADMIN_PASSWORD)

    async def create_service_account_token(self, session: AdminSession) -> str:
        async with httpx.AsyncClient(base_url=self._base_url) as client:
            sa_response = await client.post(
                "/api/serviceaccounts",
                json={"name": SERVICE_ACCOUNT_NAME, "role": "Admin"},
                auth=(session.username, session.password),
            )
            sa_response.raise_for_status()
            service_account_id = sa_response.json()["id"]

            token_response = await client.post(
                f"/api/serviceaccounts/{service_account_id}/tokens",
                json={"name": f"{SERVICE_ACCOUNT_NAME}-token"},
                auth=(session.username, session.password),
            )
            token_response.raise_for_status()
        return token_response.json()["key"]

    async def rotate_admin_password(self, session: AdminSession) -> str:
        new_password = secrets.token_urlsafe(24)
        async with httpx.AsyncClient(base_url=self._base_url) as client:
            response = await client.put(
                f"/api/admin/users/{DEFAULT_ADMIN_USER_ID}/password",
                json={"password": new_password},
                auth=(session.username, session.password),
            )
            response.raise_for_status()
        return new_password

    async def check_token_valid(self, token: str) -> bool:
        async with httpx.AsyncClient(base_url=self._base_url) as client:
            try:
                response = await client.get(
                    "/api/user", headers={"Authorization": f"Bearer {token}"}
                )
            except httpx.HTTPError:
                return False
        return response.status_code == 200

    async def health(self) -> bool:
        async with httpx.AsyncClient(base_url=self._base_url) as client:
            try:
                response = await client.get("/api/health")
            except httpx.HTTPError:
                return False
        return response.status_code == 200

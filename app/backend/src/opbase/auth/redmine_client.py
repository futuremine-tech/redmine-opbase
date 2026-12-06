"""RedmineClient: Redmineへの BASIC 認証代行 HTTP 呼び出し (20-DESIGN-INTERNAL.md参照)

対応要件: OPB-REQ-F0301, OPB-REQ-F0302, OPB-REQ-F0306
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import httpx

AuthStatus = Literal["success", "invalid_credentials", "unreachable"]

_TIMEOUT = httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=3.0)


@dataclass(frozen=True)
class AuthOutcome:
    status: AuthStatus
    is_admin: bool | None = None


async def authenticate(base_url: str, username: str, password: str) -> AuthOutcome:
    url = f"{base_url}/users/current.json"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.get(url, auth=(username, password))
    except httpx.HTTPError:
        return AuthOutcome(status="unreachable")

    if response.status_code in (401, 403):
        return AuthOutcome(status="invalid_credentials")
    if response.status_code >= 500:
        return AuthOutcome(status="unreachable")
    if response.status_code != 200:
        return AuthOutcome(status="invalid_credentials")

    payload = response.json()
    is_admin = bool(payload.get("user", {}).get("admin", False))
    if not is_admin:
        return AuthOutcome(status="invalid_credentials", is_admin=False)
    return AuthOutcome(status="success", is_admin=True)

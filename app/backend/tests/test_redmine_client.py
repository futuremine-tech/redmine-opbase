"""RedmineClient の単体テスト

対応要件: OPB-REQ-F0301, OPB-REQ-F0302, OPB-REQ-F0306
"""
from __future__ import annotations

import httpx
import pytest
import respx

from opbase.auth import redmine_client

BASE_URL = "https://redmine.example.com"


@respx.mock
async def test_authenticate_success_when_admin(redmine_admin_response: dict) -> None:
    """OPB-REQ-F0301: 200 OK + is_admin=true で status='success' を返す"""
    respx.get(f"{BASE_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    outcome = await redmine_client.authenticate(BASE_URL, "admin_user", "password")
    assert outcome.status == "success"
    assert outcome.is_admin is True


@respx.mock
async def test_authenticate_invalid_when_not_admin(redmine_non_admin_response: dict) -> None:
    """OPB-REQ-F0302: 200 OK + is_admin=false で status='invalid_credentials' を返す"""
    respx.get(f"{BASE_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_non_admin_response)
    )
    outcome = await redmine_client.authenticate(BASE_URL, "normal_user", "password")
    assert outcome.status == "invalid_credentials"


@respx.mock
async def test_authenticate_invalid_on_401() -> None:
    """OPB-REQ-F0302: 401 で status='invalid_credentials' を返す"""
    respx.get(f"{BASE_URL}/users/current.json").mock(return_value=httpx.Response(401))
    outcome = await redmine_client.authenticate(BASE_URL, "wrong", "wrong")
    assert outcome.status == "invalid_credentials"


@respx.mock
async def test_authenticate_unreachable_on_connection_error() -> None:
    """OPB-REQ-F0301: 接続不可・タイムアウト・5xx で status='unreachable' を返す"""
    respx.get(f"{BASE_URL}/users/current.json").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    outcome = await redmine_client.authenticate(BASE_URL, "admin_user", "password")
    assert outcome.status == "unreachable"


@respx.mock
async def test_authenticate_unreachable_on_5xx() -> None:
    """OPB-REQ-F0301: 5xx で status='unreachable' を返す"""
    respx.get(f"{BASE_URL}/users/current.json").mock(return_value=httpx.Response(503))
    outcome = await redmine_client.authenticate(BASE_URL, "admin_user", "password")
    assert outcome.status == "unreachable"

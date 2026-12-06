"""events/routes.py (`GET /api/events`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/routes.py」参照)

【インターフェース前提（20-DESIGN-INTERNAL.md、STEP4実装者はレビューのこと）】

    def create_router(session_store) -> APIRouter
        # GET /api/events -> host/instance/type/severity/order/limitクエリパラメータを
        # store.query_events（events/store.pyをモジュールとして直接importして使う想定。
        # api_routes.pyのstate_cache DIとは異なり、create_router自体はstoreを引数に
        # 取らない、20-DESIGN-INTERNAL.md「#### events/routes.py」参照）へ渡す。

`store.query_events`が実際にどの呼び出し規約（位置引数/キーワード引数）で呼ばれるかは
20-DESIGN-INTERNAL.mdに明記が無いため、`events/store.py`の公開シグネチャ
（`query_events(host, instance, event_type, severity, order="desc", limit=500)`）に
従い、host/instance/event_type/severityを位置引数、order/limitをキーワード引数として
呼ばれると仮定する（本ファイル作成時点のSTEP3実装者の判断、STEP4実装時に相違があれば
テスト側の修正が必要）。

対応要件: OPB-REQ-F0512, F0513, F0521
"""
from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.events.routes import create_router


def make_client(logged_in: bool) -> TestClient:
    session_store = Mock()
    session_store.verify.return_value = Mock() if logged_in else None

    app = FastAPI()
    app.include_router(create_router(session_store))
    client = TestClient(app)
    if logged_in:
        client.cookies.set(SESSION_COOKIE_NAME, "dummy-signed-cookie")
    return client


def test_get_events_requires_login() -> None:
    """OPB-REQ-F0512: 未ログインで401"""
    client = make_client(logged_in=False)
    response = client.get("/api/events")
    assert response.status_code == 401


def test_get_events_passes_query_params_through_to_query_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0513: クエリパラメータがそのままstore.query_eventsへ渡される"""
    query_events_mock = AsyncMock(return_value=[])
    monkeypatch.setattr("opbase.events.routes.store.query_events", query_events_mock)

    client = make_client(logged_in=True)
    response = client.get(
        "/api/events",
        params={
            "host": "host-a",
            "instance": "primary",
            "type": "container",
            "severity": "critical",
            "order": "asc",
            "limit": "10",
        },
    )

    assert response.status_code == 200
    query_events_mock.assert_awaited_once_with(
        "host-a", "primary", "container", "critical", order="asc", limit=10
    )


def test_get_events_returns_bare_json_array_when_logged_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0512, F0521: ログイン済みでstore.query_eventsの結果をbare arrayとして返す"""
    monkeypatch.setattr(
        "opbase.events.routes.store.query_events", AsyncMock(return_value=[])
    )

    client = make_client(logged_in=True)
    response = client.get("/api/events")

    assert response.status_code == 200
    assert response.json() == []

"""InstanceOperationRoutes (opbase.targets.instance_operation_routes) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    def create_router(
        session_store,
        entries: list[TargetEntry],
        agent_hub: AgentHub,
        state_cache: StateCacheService,
        instance_operation_service: InstanceOperationService,
    ) -> APIRouter
        # POST /api/targets/{id}/start
        # POST /api/targets/{id}/stop
        # POST /api/targets/{id}/publish-retry
        # いずれも: 未ログイン401、target_id未検出404、OperationConflictErrorは409
        # {"error": "operation_in_progress"}、それ以外はinstance_operation_serviceの
        # 結果dict（{"ok", "message", "detail"}）をそのまま200で返す。

対応要件: OPB-REQ-F0805, F0806, F0807, F0808
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.instance_operation_routes import create_router
from opbase.targets.instance_operation_service import OperationConflictError
from opbase.targets.registry import TargetEntry


def make_entry() -> TargetEntry:
    return TargetEntry(
        display_name="本番Redmine",
        host_id="redmine-host-1",
        description="運用系",
        workspace_path="/opt/redmine-workspaces/primary",
        url="https://primary.example.com/primary",
        image="futuremine/redmine:6.0.3",
        target_image_tag="6.0.3",
        product="redmine",
        redmine_version="6.0.3",
        auth_delegation="primary",
        file_path=Path("/opbase-targets.d/primary.yml"),
    )


def make_client(logged_in: bool, instance_operation_service: Mock | None = None):
    entry = make_entry()
    session_store = Mock()
    session_store.verify.return_value = Mock() if logged_in else None
    agent_hub = Mock()
    state_cache = Mock()
    if instance_operation_service is None:
        instance_operation_service = Mock()
        instance_operation_service.start = AsyncMock(
            return_value={"ok": True, "message": "起動しました", "detail": None}
        )
        instance_operation_service.stop = AsyncMock(
            return_value={"ok": True, "message": "停止しました", "detail": None}
        )
        instance_operation_service.publish_retry = AsyncMock(
            return_value={"ok": True, "message": "再試行しました", "detail": None}
        )

    app = FastAPI()
    app.include_router(
        create_router(session_store, [entry], agent_hub, state_cache, instance_operation_service)
    )
    client = TestClient(app)
    if logged_in:
        client.cookies.set(SESSION_COOKIE_NAME, "dummy-signed-cookie")
    return client, instance_operation_service


class TestStartEndpoint:
    def test_requires_login(self) -> None:
        client, _ = make_client(logged_in=False)
        response = client.post("/api/targets/primary/start")
        assert response.status_code == 401

    def test_returns_404_when_target_id_unknown(self) -> None:
        client, _ = make_client(logged_in=True)
        response = client.post("/api/targets/no-such-id/start")
        assert response.status_code == 404

    def test_returns_service_result_on_success(self) -> None:
        client, service = make_client(logged_in=True)
        response = client.post("/api/targets/primary/start")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "message": "起動しました", "detail": None}
        service.start.assert_awaited_once()

    def test_returns_409_when_operation_in_progress(self) -> None:
        service = Mock()
        service.start = AsyncMock(side_effect=OperationConflictError())
        client, _ = make_client(logged_in=True, instance_operation_service=service)
        response = client.post("/api/targets/primary/start")
        assert response.status_code == 409
        assert response.json() == {"error": "operation_in_progress"}


class TestStopEndpoint:
    def test_requires_login(self) -> None:
        client, _ = make_client(logged_in=False)
        response = client.post("/api/targets/primary/stop")
        assert response.status_code == 401

    def test_returns_service_result_on_success(self) -> None:
        client, service = make_client(logged_in=True)
        response = client.post("/api/targets/primary/stop")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "message": "停止しました", "detail": None}
        service.stop.assert_awaited_once()

    def test_returns_409_when_operation_in_progress(self) -> None:
        service = Mock()
        service.stop = AsyncMock(side_effect=OperationConflictError())
        client, _ = make_client(logged_in=True, instance_operation_service=service)
        response = client.post("/api/targets/primary/stop")
        assert response.status_code == 409


class TestPublishRetryEndpoint:
    def test_requires_login(self) -> None:
        client, _ = make_client(logged_in=False)
        response = client.post("/api/targets/primary/publish-retry")
        assert response.status_code == 401

    def test_returns_service_result_on_success(self) -> None:
        client, service = make_client(logged_in=True)
        response = client.post("/api/targets/primary/publish-retry")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "message": "再試行しました", "detail": None}
        service.publish_retry.assert_awaited_once()

    def test_returns_409_when_operation_in_progress(self) -> None:
        service = Mock()
        service.publish_retry = AsyncMock(side_effect=OperationConflictError())
        client, _ = make_client(logged_in=True, instance_operation_service=service)
        response = client.post("/api/targets/primary/publish-retry")
        assert response.status_code == 409

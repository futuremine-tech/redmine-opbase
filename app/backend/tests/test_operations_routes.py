"""OperationsRoutes (opbase.targets.operations_routes) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

20-DESIGN-INTERNAL.md「内部設計（追加6）」#### targets/operations_routes.py
（2026-08-29新設決定）」参照。design_log.md 2026-08-29 17:30エントリ
（frontend→backend常駐ポーリングをprovisioning専用名から汎用エンドポイントへ集約した経緯）
も参照。

    def create_router(session_store, provisioning_service) -> APIRouter
        # GET /api/operations/status -> {"provisioning": provisioning_service.
        #     current_job_status_dict()} を返す。SessionStore.verify(cookie_value)で
        # ログイン確認（api_routes.pyと同じパターン）、未ログインは401。
        #
        # 将来バックアップ・定期ジョブ管理等の機能が追加された場合、コンストラクタへ
        # 該当サービスを追加しレスポンスへキーを増やすだけで対応できる設計とする
        # （frontendの常駐ポーリングループを増やさずに済む）。

対応要件: OPB-REQ-F0704
"""
from __future__ import annotations

from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.operations_routes import create_router


def make_client(logged_in: bool, provisioning_service: Mock) -> TestClient:
    session_store = Mock()
    session_store.verify.return_value = Mock() if logged_in else None

    app = FastAPI()
    app.include_router(create_router(session_store, provisioning_service))
    client = TestClient(app)
    if logged_in:
        client.cookies.set(SESSION_COOKIE_NAME, "valid-session-token")
    return client


def test_status_requires_login() -> None:
    """OPB-REQ-F0704: 未ログインの場合401を返す"""
    provisioning_service = Mock()
    client = make_client(logged_in=False, provisioning_service=provisioning_service)

    response = client.get("/api/operations/status")

    assert response.status_code == 401


def test_status_wraps_provisioning_service_result_under_provisioning_key() -> None:
    """OPB-REQ-F0704: current_job_status_dict()の結果を{"provisioning": ...}で包んで返す
    （将来別機能が追加された場合に同じレスポンスへキーを増やすだけで対応できる設計）"""
    provisioning_service = Mock()
    provisioning_service.current_job_status_dict.return_value = {
        "status": "running",
        "steps": [{"name": "init", "state": "done"}],
        "message": None,
    }
    client = make_client(logged_in=True, provisioning_service=provisioning_service)

    response = client.get("/api/operations/status")

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "provisioning": {
            "status": "running",
            "steps": [{"name": "init", "state": "done"}],
            "message": None,
        }
    }


def test_status_returns_idle_when_no_job() -> None:
    """OPB-REQ-F0704: ジョブが無い場合、current_job_status_dict()の{"status": "idle"}を
    そのまま包んで返す"""
    provisioning_service = Mock()
    provisioning_service.current_job_status_dict.return_value = {"status": "idle"}
    client = make_client(logged_in=True, provisioning_service=provisioning_service)

    response = client.get("/api/operations/status")

    assert response.json() == {"provisioning": {"status": "idle"}}


def test_status_includes_plugin_reflect_key() -> None:
    """[OPB-REQ-F0812] プラグインの反映のジョブの状態を{"plugin_reflect": ...}で返す
    （1G-DESIGN-plugin-management.md 7.4節。frontendの常駐ポーリングを増やさない）"""
    provisioning_service = Mock()
    provisioning_service.current_job_status_dict.return_value = {"status": "idle"}
    plugin_reflect_service = Mock()
    plugin_reflect_service.current_job_status_dict.return_value = {
        "status": "running",
        "target_id": "primary",
        "steps": [{"name": "docker compose build", "state": "in_progress", "rollback": False}],
    }
    session_store = Mock()
    session_store.verify.return_value = Mock()
    app = FastAPI()
    app.include_router(create_router(session_store, provisioning_service, plugin_reflect_service))
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "valid-session-token")

    response = client.get("/api/operations/status")

    assert response.status_code == 200
    assert response.json() == {
        "provisioning": {"status": "idle"},
        "plugin_reflect": {
            "status": "running",
            "target_id": "primary",
            "steps": [{"name": "docker compose build", "state": "in_progress", "rollback": False}],
        },
    }

"""OperationsRoutes: GET /api/operations/status
(20-DESIGN-INTERNAL.md「内部設計（追加6）」#### targets/operations_routes.py」
（2026-08-29新設決定）参照)

frontend→backendの常駐ポーリング（`stores/backgroundOperations.ts`、5秒間隔、セッション
確立からログアウトまで継続）が呼ぶ唯一のエンドポイントとして、あえて
`provisioning_routes.py`から独立させた。将来バックアップ・定期ジョブ管理等の機能が
追加された場合、コンストラクタへ該当サービスを追加しレスポンスへキーを増やすだけで
対応でき、frontend側のポーリングループを追加で増やす必要が無い
（ユーザー指摘に基づく2026-08-29決定、経緯はdesign_log.md参照）。

対応要件: OPB-REQ-F0704
"""
from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.routes import SESSION_COOKIE_NAME


def create_router(session_store, provisioning_service, plugin_reflect_service=None) -> APIRouter:
    # plugin_reflect_service: プラグインの反映（1G-DESIGN-plugin-management.md 7.4節）。
    # 省略時（反映を組み込まない構成）はレスポンスに"plugin_reflect"キーを含めない
    router = APIRouter()

    def _require_login(request: Request):
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        return session_store.verify(cookie_value) if cookie_value else None

    @router.get("/api/operations/status")
    async def get_status(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        body = {"provisioning": provisioning_service.current_job_status_dict()}
        if plugin_reflect_service is not None:
            body["plugin_reflect"] = plugin_reflect_service.current_job_status_dict()
        return JSONResponse(body)

    return router

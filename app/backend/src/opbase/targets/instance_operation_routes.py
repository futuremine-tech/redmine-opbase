"""InstanceOperationRoutes: POST /api/targets/{id}/start, /stop, /publish-retry
(1F-DESIGN-instance-operations.md参照)

`api_routes.py`（読み取り専用GET）には相乗りさせず、`provisioning_routes.py`と同様に
状態変更を伴うPOST専用の独立したルーターとする。

対応要件: OPB-REQ-F0805, F0806, F0807, F0808
"""
from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.agent_hub import AgentHub
from opbase.targets.instance_operation_service import (
    InstanceOperationService,
    OperationConflictError,
)
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import StateCacheService, _target_id


def create_router(
    session_store,
    entries: list[TargetEntry],
    agent_hub: AgentHub,
    state_cache: StateCacheService,
    instance_operation_service: InstanceOperationService,
) -> APIRouter:
    router = APIRouter()

    def _require_login(request: Request):
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        return session_store.verify(cookie_value) if cookie_value else None

    def _find_entry(target_id: str) -> TargetEntry | None:
        return next((e for e in entries if _target_id(e) == target_id), None)

    @router.post("/api/targets/{target_id}/start")
    async def start_instance(target_id: str, request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        entry = _find_entry(target_id)
        if entry is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            result = await instance_operation_service.start(entry, agent_hub, state_cache)
        except OperationConflictError:
            return JSONResponse({"error": "operation_in_progress"}, status_code=409)
        return JSONResponse(result)

    @router.post("/api/targets/{target_id}/stop")
    async def stop_instance(target_id: str, request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        entry = _find_entry(target_id)
        if entry is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            result = await instance_operation_service.stop(entry, agent_hub, state_cache)
        except OperationConflictError:
            return JSONResponse({"error": "operation_in_progress"}, status_code=409)
        return JSONResponse(result)

    @router.post("/api/targets/{target_id}/publish-retry")
    async def publish_retry(target_id: str, request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        entry = _find_entry(target_id)
        if entry is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            result = await instance_operation_service.publish_retry(entry, agent_hub)
        except OperationConflictError:
            return JSONResponse({"error": "operation_in_progress"}, status_code=409)
        return JSONResponse(result)

    return router

"""`GET /api/events` (20-DESIGN-INTERNAL.md「#### events/routes.py」参照)

認証は既存`api_routes.py`と同じパターン（`SESSION_COOKIE_NAME`クッキーを`session_store.verify()`
で検証、未ログインは401）を踏襲する。`store`は`events/store.py`をモジュールとして直接importし、
`create_router`自体はstoreを引数に取らない。

対応要件: OPB-REQ-F0512, F0513, F0521
"""
from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.events import store


def _event_to_json(event) -> dict:
    data = asdict(event)
    data["occurred_at"] = event.occurred_at.isoformat()
    data["event_type"] = event.event_type.value
    data["severity"] = event.severity.value
    return data


def create_router(session_store) -> APIRouter:
    router = APIRouter()

    def _require_login(request: Request):
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        return session_store.verify(cookie_value) if cookie_value else None

    @router.get("/api/events")
    async def list_events(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)

        params = request.query_params
        host = params.get("host")
        instance = params.get("instance")
        event_type = params.get("type")
        severity = params.get("severity")
        order = params.get("order", "desc")
        limit = int(params.get("limit", 500))

        events = await store.query_events(
            host, instance, event_type, severity, order=order, limit=limit
        )
        return JSONResponse([_event_to_json(event) for event in events])

    return router

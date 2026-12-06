"""AuthRoutes: /api/auth/login, /logout, /me, /session-expired (20-DESIGN-INTERNAL.md参照)

/session-expired（新設、19-DESIGN-header-and-auth-events.md参照）はログイン不要
（セッション切断の検知自体が目的のため有効なセッションを前提にできない）。

対応要件: OPB-REQ-F0301〜OPB-REQ-F0305, OPB-REQ-F0307, OPB-REQ-F0401, OPB-REQ-F0409
"""
from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.service import RedmineAuthService
from opbase.auth.session import SessionStore

SESSION_COOKIE_NAME = "opbase_session"


def create_router(auth_service: RedmineAuthService, session_store: SessionStore) -> APIRouter:
    router = APIRouter()

    @router.post("/api/auth/login")
    async def login(request: Request) -> Response:
        body = await request.json()
        username = body.get("username", "")
        password = body.get("password", "")
        result = await auth_service.login(username, password)

        if result.status == "success":
            response = JSONResponse({"username": username, "authed_by": result.authed_by})
            response.set_cookie(
                SESSION_COOKIE_NAME,
                result.cookie_value,
                httponly=True,
                samesite="lax",
            )
            return response
        if result.status == "AUTH_INVALID":
            return JSONResponse({"error": "AUTH_INVALID"}, status_code=401)
        return JSONResponse({"error": "AUTH_UNREACHABLE"}, status_code=503)

    @router.post("/api/auth/logout")
    async def logout(request: Request) -> Response:
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        if cookie_value:
            session = session_store.verify(cookie_value)
            if session is not None:
                await auth_service.logout(session)  # OPB-REQ-F0523
        response = JSONResponse({"status": "ok"})
        response.delete_cookie(SESSION_COOKIE_NAME)
        return response

    @router.get("/api/auth/me")
    async def me(request: Request) -> Response:
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        session = session_store.verify(cookie_value) if cookie_value else None
        if session is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        return JSONResponse(
            {
                "username": session.username,
                "source": session.source,
                "authed_by": session.delegated_display_name,  # OPB-REQ-F0307
            }
        )

    @router.post("/api/auth/session-expired")
    async def session_expired(request: Request) -> Response:
        """OPB-REQ-F0409（新設）。ログイン不要。"""
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        await auth_service.record_session_expired(cookie_value)
        return Response(status_code=204)

    return router

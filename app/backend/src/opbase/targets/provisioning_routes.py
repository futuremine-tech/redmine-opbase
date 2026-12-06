"""ProvisioningRoutes: /api/provisioning/* (20-DESIGN-INTERNAL.md「内部設計（追加6）」
#### targets/provisioning_routes.py」参照)

`image_catalog`はクラスを持たない関数群モジュールのため、既存の`api_routes.py`が
`registry.py`を直接importする慣習に倣い、本モジュールも直接importする（DIパラメータ
としては渡さない、2026-08-29修正）。

対応要件: OPB-REQ-F0013, F0702, F0704〜F0706, F0709, F0711
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.image_catalog import load as load_catalog


def create_router(session_store, provisioning_service, catalog_dir: Path) -> APIRouter:
    router = APIRouter()

    def _require_login(request: Request):
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        return session_store.verify(cookie_value) if cookie_value else None

    @router.get("/api/provisioning/hosts")
    async def list_hosts(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        hosts = provisioning_service.list_eligible_hosts()
        return JSONResponse([{"host_id": host_id} for host_id in hosts])

    @router.get("/api/provisioning/catalog")
    async def get_catalog(request: Request, product: str) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        groups = load_catalog(catalog_dir, product=product)
        return JSONResponse(
            {
                "groups": [
                    {
                        "repo": g.repo,
                        "has_latest": g.has_latest,
                        "semver_tags": g.semver_tags,
                        "nonsemver_tags": g.nonsemver_tags,
                    }
                    for g in groups
                ]
            }
        )

    @router.post("/api/provisioning/start")
    async def start(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        body = await request.json()
        try:
            job = await provisioning_service.start(
                host_id=body.get("host_id"),
                product=body.get("product"),
                base_image=body.get("base_image"),
                relative_url_root=body.get("relative_url_root"),
                include_solidqueue_plugin=bool(body.get("include_solidqueue_plugin")),
                display_name=body.get("display_name"),
                description=body.get("description"),
            )
        except Exception as exc:  # noqa: BLE001 - 事前チェックNG等の理由をそのまま返す
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"status": job.status.value, "job_id": job.job_id})

    @router.post("/api/provisioning/cancel")
    async def cancel(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        await provisioning_service.cancel()
        return JSONResponse({"status": "cancelled"})

    @router.post("/api/provisioning/discard")
    async def discard(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        await provisioning_service.discard()
        job = provisioning_service.current_job()
        return JSONResponse({"status": job.status.value if job else "idle"})

    @router.post("/api/provisioning/keep")
    async def keep(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        await provisioning_service.keep()
        return JSONResponse({"status": "idle"})

    return router

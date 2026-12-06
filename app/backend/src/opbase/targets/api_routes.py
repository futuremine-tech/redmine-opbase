"""TargetsApiRoutes: GET /api/targets, GET /api/targets/{id} (20-DESIGN-INTERNAL.md参照)

認証はGrafanaProxyServiceと同じパターン（`opbase.auth.routes.SESSION_COOKIE_NAME` クッキーを
`session_store.verify()` で検証、未ログインは401）を踏襲する。

GET /api/targets/{id}（インスタンス詳細画面、1E-DESIGN-instance-detail-display.md参照）は、
Rubyバージョン・プラグイン一覧・コンテナ個別状態・DB接続情報をstate_cache（一覧画面の既存
定期ポーリング、最大30秒の鮮度）から読み、agent_hub.request_instance_detail()はコンテナ名・
ディスク使用量・公開設定状態のみをオンデマンドで取得して合成する（実機確認によるレイテンシ
改善、design_log参照）。

対応要件: OPB-REQ-F0503, OPB-REQ-F0504, OPB-REQ-F0506, OPB-REQ-F0801〜OPB-REQ-F0804
"""
from __future__ import annotations

from urllib.parse import urlparse

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.agent_hub import AgentHub
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import StateCacheService, _target_id


def create_router(
    session_store,
    state_cache: StateCacheService,
    entries: list[TargetEntry],
    agent_hub: AgentHub,
) -> APIRouter:
    router = APIRouter()

    def _require_login(request: Request):
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        return session_store.verify(cookie_value) if cookie_value else None

    @router.get("/api/targets")
    async def list_targets(request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)

        states_by_id = {state.target_id: state for state in state_cache.get_all()}
        result = []
        for entry in entries:
            target_id = _target_id(entry)
            state = states_by_id.get(target_id)
            result.append(
                {
                    "id": target_id,
                    "display_name": entry.display_name,
                    "host_id": entry.host_id,
                    "description": entry.description,
                    "workspace_path": entry.workspace_path,
                    "url": entry.url,
                    "image": entry.image,
                    "target_image_tag": entry.target_image_tag,
                    "product": entry.product,
                    "redmine_version": entry.redmine_version,
                    "runtime_state": state.runtime_state if state is not None else "unknown",
                    "started_at": state.started_at if state is not None else None,
                    "service_state": state.service_state if state is not None else "unknown",
                }
            )
        return JSONResponse(result)

    @router.get("/api/targets/{target_id}")
    async def get_target_detail(target_id: str, request: Request) -> Response:
        if _require_login(request) is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)

        entry = next((e for e in entries if _target_id(e) == target_id), None)
        if entry is None:
            return JSONResponse({"error": "not_found"}, status_code=404)

        relative_url_root = urlparse(entry.url).path if entry.url else ""
        # Rubyバージョン・プラグイン一覧・コンテナ個別状態・DB接続情報は、一覧画面の
        # 既存定期ポーリング（state_cache、最大30秒の鮮度）から取得する。agentへは
        # コンテナ名・ディスク使用量・公開設定状態のみを毎回オンデマンドで問い合わせる
        # （実機確認で判明したレイテンシ問題への対応、1E-DESIGN-instance-detail-display.md
        # ・design_log参照）。
        cached_state = state_cache.get(target_id)
        result = await agent_hub.request_instance_detail(
            entry.host_id,
            workspace_path=entry.workspace_path,
            relative_url_root=relative_url_root,
            redmine_bind=cached_state.redmine_bind if cached_state is not None else None,
        )

        base = {
            "id": target_id,
            "display_name": entry.display_name,
            "host_id": entry.host_id,
            "workspace_path": entry.workspace_path,
            "product": entry.product,
            "redmine_version": entry.redmine_version,
        }

        if not result.ok:
            # instance_detail_request自体の失敗時は画面全体の失敗表示（OPB-REQ-F0804）。
            # frontendはdetail_error設定時、以下の詳細フィールドを一切参照しないため、
            # キャッシュに値があっても展開せず全てNoneで統一する。
            base.update(
                {
                    "ruby_version": None,
                    "plugins": None,
                    "db_connection": None,
                    "redmine_container": None,
                    "db_container": None,
                    "disk_usage": None,
                    "publish_status": None,
                    "publish_url": None,
                    "detail_error": result.error,
                }
            )
            return JSONResponse(base)

        data = result.data or {}
        publish_status = data.get("publish_status")
        redmine_runtime_state = cached_state.runtime_state if cached_state is not None else "unknown"
        db_runtime_state = cached_state.db_runtime_state if cached_state is not None else None
        base.update(
            {
                "ruby_version": cached_state.ruby_version if cached_state is not None else None,
                "plugins": cached_state.plugins if cached_state is not None else None,
                "db_connection": cached_state.db_connection if cached_state is not None else None,
                "redmine_container": {
                    "name": data.get("redmine_container_name"),
                    "state": redmine_runtime_state,
                },
                "db_container": (
                    {"name": data.get("db_container_name"), "state": db_runtime_state}
                    if db_runtime_state is not None
                    else None
                ),
                "disk_usage": data.get("disk_usage"),
                "publish_status": publish_status,
                "publish_url": entry.url if publish_status == "normal" else None,
                "detail_error": None,
            }
        )
        return JSONResponse(base)

    return router

"""AgentRoutes: /ws/agent のFastAPI WebSocketルート (20-DESIGN-INTERNAL.md参照)

ハンドシェイク: `Authorization: Bearer <shared_secret>` + `X-Opbase-Hostname: <hostname>`。
共有シークレットの比較はタイミング攻撃対策として `secrets.compare_digest` による
定数時間比較を用いる（20-DESIGN-INTERNAL.md「実装エージェントへの申し送り」）。
不一致の場合は accept() せず接続を拒否する。

対応要件: OPB-REQ-F0601, OPB-REQ-F0603, OPB-REQ-F0628
"""
from __future__ import annotations

import logging
import secrets

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from opbase.targets.agent_hub import AgentHub

logger = logging.getLogger(__name__)


def create_router(agent_hub: AgentHub, shared_secret: str) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/agent")
    async def ws_agent(websocket: WebSocket) -> None:  # noqa: ANN202
        authorization = websocket.headers.get("authorization", "")
        hostname = websocket.headers.get("x-opbase-hostname", "")
        expected = f"Bearer {shared_secret}"

        if not hostname or not secrets.compare_digest(authorization, expected):
            await websocket.close(code=1008)
            return

        await websocket.accept()
        agent_hub.register(hostname, websocket)
        logger.info("opbase: agent connected (hostname=%s)", hostname)
        try:
            while True:
                message = await websocket.receive_json()
                # 13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）: host_metrics_result
                # もinfo_resultと同じrequest_id相関の仕組み（agent_hub.resolve）を共用する。
                # 14-DESIGN-event-monitoring.md（OPB-REQ-F0606, F0609）: log_check_resultも同様
                # （2026-08-26修正: 実機確認でこの分岐に含まれておらず、log_check_requestが
                # 常にタイムアウトしログ・プロセス異常検知が完全に無効化されていたバグ）。
                # インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で
                # 追加した5種別（OPB-REQ-F0703, F0705, F0706, F0709）。
                # 2026-08-26のlog_check_result回帰と同種の追記漏れを防ぐため、このタプルへ
                # 追記する際は必ず対応する単体テストを追加すること。
                if message.get("type") in (
                    "info_result",
                    "host_metrics_result",
                    "log_check_result",
                    "preflight_check_result",
                    "create_instance_result",
                    "provisioning_status_result",
                    "cancel_instance_result",
                    "discard_instance_result",
                    "publish_instance_result",
                    "unpublish_instance_result",
                    "instance_detail_result",
                    "start_instance_result",
                    "stop_instance_result",
                    # 1G-DESIGN-plugin-management.md 7.4節
                    "plugin_reflect_preflight_result",
                    "plugin_reflect_start_result",
                    "plugin_reflect_status_result",
                    "plugin_reflect_cancel_result",
                ):
                    agent_hub.resolve(
                        message.get("request_id"),
                        ok=bool(message.get("ok", False)),
                        data=message.get("data"),
                        error=message.get("error"),
                    )
        except WebSocketDisconnect:
            pass
        finally:
            agent_hub.unregister(hostname)
            logger.info("opbase: agent disconnected (hostname=%s)", hostname)

    return router

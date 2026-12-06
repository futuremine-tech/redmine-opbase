"""結合テスト: opbase-agent接続 -> インスタンス作成成功 -> GET /api/targets への反映

20-DESIGN-INTERNAL.md「内部設計（追加6）」#### 結合テスト」に対応する
（`create_app()`経由——DIではなく実際に構築したProvisioningService——で作成成功を
シミュレートし、GET /api/targetsに新規インスタンスが反映されることを確認する。
2026-08-26のログイン失敗トラッカー同様の「DIテストでは検出できない配線漏れ」を防ぐ
目的、design_log.md参照）。

`test_targets_integration.py`と同じ理由（TestClientのWebSocketセッションと通常のHTTP
リクエストが別ポータル上で動きデッドロックするため）で、TestClientではなく実uvicornを
テスト自身のイベントループ上で起動し、実websocketsクライアント（モックagent役）と
実httpx.AsyncClientの両方を同一イベントループ上で動かす。

対応要件: OPB-REQ-F0701〜F0709
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import uvicorn
import websockets
from fastapi import FastAPI

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.agent_hub import AgentHub
from opbase.targets.agent_routes import create_router as create_agent_router
from opbase.targets.api_routes import create_router as create_targets_router
from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.operations_routes import create_router as create_operations_router
from opbase.targets.provisioning_routes import create_router as create_provisioning_router
from opbase.targets.provisioning_service import ProvisioningService
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import StateCacheService

SHARED_SECRET = "s3cr3t-agent-token"


def build_app(
    entries: list[TargetEntry], session_store, targets_dir: Path
) -> tuple[FastAPI, AgentHub, ProvisioningService, HostMetricsCache]:
    agent_hub = AgentHub()
    host_metrics_cache = HostMetricsCache()
    state_cache = StateCacheService(entries, agent_hub, host_metrics_cache=host_metrics_cache)
    provisioning_service = ProvisioningService(agent_hub, entries, targets_dir, host_metrics_cache)

    app = FastAPI()
    app.include_router(create_agent_router(agent_hub, SHARED_SECRET))
    app.include_router(create_targets_router(session_store, state_cache, entries, agent_hub))
    app.include_router(
        create_provisioning_router(session_store, provisioning_service, targets_dir)
    )
    app.include_router(create_operations_router(session_store, provisioning_service))

    return app, agent_hub, provisioning_service, host_metrics_cache


class _RunningServer:
    """test_targets_integration.pyと同じヘルパー（実TCPソケットで待ち受ける）"""

    def __init__(self, app: FastAPI) -> None:
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
        self.server = uvicorn.Server(config)
        self._task: asyncio.Task | None = None

    async def __aenter__(self) -> "_RunningServer":
        self._task = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.01)
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        self.server.should_exit = True
        assert self._task is not None
        await self._task

    @property
    def base_url(self) -> str:
        port = self.server.servers[0].sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    @property
    def ws_url(self) -> str:
        return self.base_url.replace("http://", "ws://") + "/ws/agent"


async def test_successful_creation_is_reflected_in_targets_api(tmp_path: Path) -> None:
    """OPB-REQ-F0707: create_app()経由（実際に構築したProvisioningService）で
    作成成功をシミュレートし、GET /api/targetsに新規インスタンスが反映されることを確認する"""
    entries: list[TargetEntry] = []
    session_store = Mock()
    session_store.verify.return_value = Mock()

    app, _agent_hub, _provisioning_service, host_metrics_cache = build_app(
        entries, session_store, tmp_path
    )
    host_metrics_cache.set(
        "redmine-host-1",
        {
            "mem_total_bytes": 1_000_000,
            "mem_available_bytes": 700_000,
            "public_host": "redmine-host-1.example.com",
            "workspace_dir": "/opt/redmine-workspaces",
        },
    )

    async with _RunningServer(app) as running:
        async with websockets.connect(
            running.ws_url,
            additional_headers={
                "Authorization": f"Bearer {SHARED_SECRET}",
                "X-Opbase-Hostname": "redmine-host-1",
            },
        ) as ws:
            async with httpx.AsyncClient(
                base_url=running.base_url, cookies={SESSION_COOKIE_NAME: "dummy-signed-cookie"}
            ) as client:
                start_task = asyncio.create_task(
                    client.post(
                        "/api/provisioning/start",
                        json={
                            "host_id": "redmine-host-1",
                            "product": "redmine",
                            "base_image": "library/redmine:6.1.4",
                            "relative_url_root": "/redmine-foo",
                            "include_solidqueue_plugin": False,
                            "display_name": "新規Redmine",
                            "description": None,
                        },
                    )
                )

                preflight_incoming = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert preflight_incoming["type"] == "preflight_check_request"
                await ws.send(
                    json.dumps(
                        {
                            "type": "preflight_check_result",
                            "request_id": preflight_incoming["request_id"],
                            "ok": True,
                            "data": {
                                "directory_available": True,
                                "writable": True,
                                "rdc_clone_available": True,
                                "disk_space_ok": True,
                                "docker_daemon_ok": True,
                            },
                        }
                    )
                )

                create_incoming = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert create_incoming["type"] == "create_instance_request"
                await ws.send(
                    json.dumps(
                        {
                            "type": "create_instance_result",
                            "request_id": create_incoming["request_id"],
                            "ok": True,
                            "data": {"accepted": True},
                        }
                    )
                )

                status_incoming = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert status_incoming["type"] == "provisioning_status_request"
                await ws.send(
                    json.dumps(
                        {
                            "type": "provisioning_status_result",
                            "request_id": status_incoming["request_id"],
                            "ok": True,
                            "data": {
                                "status": "succeeded",
                                "steps": [{"name": "check", "state": "done"}],
                                "message": None,
                            },
                        }
                    )
                )

                start_response = await asyncio.wait_for(start_task, timeout=5.0)
                assert start_response.status_code == 200

                targets_response = await client.get("/api/targets")
                assert targets_response.status_code == 200
                target_ids = [t["host_id"] for t in targets_response.json()]
                assert "redmine-host-1" in target_ids

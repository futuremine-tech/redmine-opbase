"""結合テスト: WS /grafana/{path:path}（Grafana Live用WebSocketプロキシ）

回帰テスト（実機確認、design_log 2026-08-23エントリ参照）: `/grafana/*`プロキシは元々
HTTP（GET/POST/PUT/DELETE）のみを扱っており、Grafana Liveのリアルタイム更新用WebSocket
（`/grafana/api/live/ws`）への接続がブラウザ側で継続的に失敗していた。

`test_targets_integration.py`と同じ理由（TestClientのWebSocketセッションと通常のHTTP
リクエストが別々のポータル上で動きデッドロックし得る）により、TestClientではなく実uvicorn
をテスト自身のイベントループ上で起動し、モックgrafana役のWSサーバ（`websockets.serve()`）
と実websocketsクライアントの両方を同一イベントループ上で動かす。

対応要件: OPB-REQ-F0300
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import uvicorn
import websockets
import yaml
from fastapi import FastAPI

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.auth.session import SessionStore
from opbase.config import Settings
from opbase.provision.state import ProvisionStateStore
from opbase.proxy.grafana_proxy import create_router as create_grafana_proxy_router
from opbase.targets.registry import load_all


class _RunningServer:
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
    def ws_url(self) -> str:
        port = self.server.servers[0].sockets[0].getsockname()[1]
        return f"ws://127.0.0.1:{port}/grafana/api/live/ws"


def _write_state_file(tmp_path: Path) -> Path:
    state_path = tmp_path / "grafana-provision.json"
    state_path.write_text(
        json.dumps(
            {
                "provisioned_at": "2026-08-14T00:00:00Z",
                "service_account_id": 1,
                "service_account_token": "glsa_token",
                "admin_password": "password",
            }
        ),
        encoding="utf-8",
    )
    return state_path


def _write_primary_entry(tmp_path: Path) -> Path:
    with open(tmp_path / "primary.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {
                "display_name": "本番Redmine",
                "host_id": "redmine-host-1",
                "workspace_path": "/opt/redmine-workspaces/primary",
                "url": "https://primary.example.com",
                "auth_delegation": "primary",
            },
            f,
        )
    return tmp_path


def _build_app(tmp_path: Path, grafana_ws_port: int) -> FastAPI:
    session_store = SessionStore()
    state_store = ProvisionStateStore(str(_write_state_file(tmp_path)))
    _write_primary_entry(tmp_path)
    load_all(tmp_path)  # レジストリが読めることの確認（本テストでは直接は使わない）

    app = FastAPI()
    app.include_router(
        create_grafana_proxy_router(
            session_store,
            state_store,
            grafana_base_url=f"http://127.0.0.1:{grafana_ws_port}",
        )
    )
    return app, session_store


async def test_websocket_is_relayed_bidirectionally_to_upstream_grafana(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0300: WS接続がgrafana役の上流サーバへ中継され、双方向にメッセージが届く"""
    received_by_upstream: list[str] = []

    async def grafana_ws_handler(websocket) -> None:  # noqa: ANN001
        message = await websocket.recv()
        received_by_upstream.append(message)
        await websocket.send("hello from grafana")

    upstream_server = await websockets.serve(grafana_ws_handler, "127.0.0.1", 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]

    try:
        app, session_store = _build_app(tmp_path, upstream_port)
        session_id, cookie_value = session_store.issue("admin_user", "primary", "primary instance")

        async with _RunningServer(app) as running:
            async with websockets.connect(
                running.ws_url,
                additional_headers={"Cookie": f"{SESSION_COOKIE_NAME}={cookie_value}"},
            ) as client_ws:
                await client_ws.send("hello from client")
                reply = await asyncio.wait_for(client_ws.recv(), timeout=5.0)

        assert reply == "hello from grafana"
        assert received_by_upstream == ["hello from client"]
    finally:
        upstream_server.close()
        await upstream_server.wait_closed()


async def test_websocket_rejected_when_unauthenticated(tmp_path: Path) -> None:
    """OPB-REQ-F0300: 未ログイン（不正なセッションcookie）の場合、接続が拒否される"""

    async def grafana_ws_handler(websocket) -> None:  # noqa: ANN001
        await websocket.recv()

    upstream_server = await websockets.serve(grafana_ws_handler, "127.0.0.1", 0)
    upstream_port = upstream_server.sockets[0].getsockname()[1]

    try:
        app, _session_store = _build_app(tmp_path, upstream_port)

        async with _RunningServer(app) as running:
            try:
                async with websockets.connect(
                    running.ws_url,
                    additional_headers={"Cookie": f"{SESSION_COOKIE_NAME}=invalid"},
                ):
                    raised = False
            except websockets.exceptions.InvalidStatus:
                raised = True

        assert raised is True
    finally:
        upstream_server.close()
        await upstream_server.wait_closed()

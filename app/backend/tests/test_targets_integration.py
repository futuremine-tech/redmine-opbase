"""結合テスト: opbase-agent接続 -> enrichment -> GET /api/targets

`url`は利用者入力の必須項目へ変更したため（実装時の訂正、design_log 2026-08-20エントリ
参照）、enrichmentの対象はimage/target_image_tagのみである。

20-DESIGN-INTERNAL.md「結合テスト（pytest + FastAPI TestClient, WebSocket）」節に対応する。

1つ目のテストについて: StarletteのTestClientでWebSocket接続を張ったまま、同一プロセス内の
StateCacheService.run_cycle_once()を「別のリクエスト」として並行して駆動しようとすると、
TestClientのWebSocketセッションと通常のHTTPリクエストは別々のポータル（バックグラウンド
スレッド+イベントループ）上で動くため、AgentHubが保持するasyncio.Future/WebSocketの
所有ループが食い違いデッドロックする（実際に検証時、素朴なTestClient+threadingの実装で
ハングすることを確認した）。そのため本テストではTestClientを使わず、実uvicornを
テスト自身のイベントループ上でasyncio.create_task()として起動し、実websocketsクライアント
（モックagent役）と実httpx.AsyncClientの両方を同一イベントループ上で動かすことで、
サーバ側（WS接続のreceiveループとHTTPハンドラの両方）が本当に同一ループ上で協調動作する
状態を再現する。

対応要件: OPB-REQ-F0601, OPB-REQ-F0602
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import uvicorn
import websockets
import yaml
from fastapi import FastAPI

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.agent_hub import AgentHub
from opbase.targets.agent_routes import create_router as create_agent_router
from opbase.targets.api_routes import create_router as create_targets_router
from opbase.targets.registry import TargetEntry, load_all
from opbase.targets.state_cache import StateCacheService

SHARED_SECRET = "s3cr3t-agent-token"


def build_app(entries: list[TargetEntry], session_store) -> tuple[FastAPI, AgentHub, StateCacheService]:
    agent_hub = AgentHub()
    state_cache = StateCacheService(entries, agent_hub)

    app = FastAPI()
    app.include_router(create_agent_router(agent_hub, SHARED_SECRET))
    app.include_router(create_targets_router(session_store, state_cache, entries, agent_hub))

    @app.post("/__test__/run_cycle")
    async def _run_cycle() -> dict:  # noqa: ANN202  (テスト専用route、production対象外)
        await state_cache.run_cycle_once()
        return {"ok": True}

    return app, agent_hub, state_cache


class _RunningServer:
    """テスト用に実uvicornをテスト自身のイベントループ上でバックグラウンドタスクとして
    起動するヘルパー。ASGIアプリの全ハンドラ（WS受信ループ・HTTPハンドラ）を同一ループ上で
    確実に協調動作させるため、TestClientではなく実TCPソケットで待ち受ける。"""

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


async def test_agent_connect_then_enrichment_reflected_in_targets_api(
    tmp_path: Path, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0601, F0602: モックagentが接続->image/target_image_tagのenrichment->
    GET /api/targetsで反映を確認する一連の流れ。urlは利用者入力のまま変化しないことも確認する"""
    yml_path = tmp_path / "extra.yml"
    with open(yml_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {
                "display_name": "検証用Redmine",
                "host_id": "redmine-host-3",
                "workspace_path": "/opt/redmine-workspaces/extra",
                "url": "https://extra.example.com",
            },
            f,
        )
    entries = load_all(tmp_path)

    session_store = Mock()
    session_store.verify.return_value = Mock()

    app, _agent_hub, _state_cache = build_app(entries, session_store)

    async with _RunningServer(app) as running:
        async with websockets.connect(
            running.ws_url,
            additional_headers={
                "Authorization": f"Bearer {SHARED_SECRET}",
                "X-Opbase-Hostname": "redmine-host-3",
            },
        ) as ws:
            async with httpx.AsyncClient(
                base_url=running.base_url, cookies={SESSION_COOKIE_NAME: "dummy-signed-cookie"}
            ) as client:
                run_cycle_task = asyncio.create_task(client.post("/__test__/run_cycle"))

                # 13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）: run_cycle_once は
                # ホスト単位のhost_metrics_requestを、ワークスペース単位のinfoより**先に**送る
                # （2026-08-23実機確認: RDC呼び出し（info、登録インスタンス数に比例して遅くなり
                # うる）の待ち行列にホストメトリクス取得が巻き込まれタイムアウトしやすくなる
                # 回帰への対応、ユーザー提案）。モックagent役はこれにも応答する必要がある
                # （応答しないとrequest_host_metricsがタイムアウトするまでrun_cycleが
                # 完了しない）。
                host_metrics_incoming = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert host_metrics_incoming["type"] == "host_metrics_request"
                await ws.send(
                    json.dumps(
                        {
                            "type": "host_metrics_result",
                            "request_id": host_metrics_incoming["request_id"],
                            "ok": True,
                            "data": {
                                "cpu_seconds": {"idle": 100.0},
                                "mem_total_bytes": 1000,
                                "mem_available_bytes": 500,
                                "filesystems": [],
                            },
                        }
                    )
                )

                incoming = json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))
                assert incoming["type"] == "info"
                assert incoming["workspace_path"] == "/opt/redmine-workspaces/extra"
                await ws.send(
                    json.dumps(
                        {
                            "type": "info_result",
                            "request_id": incoming["request_id"],
                            "ok": True,
                            "data": rdc_info_result,
                        }
                    )
                )

                run_cycle_response = await asyncio.wait_for(run_cycle_task, timeout=5.0)
                assert run_cycle_response.status_code == 200

                targets_response = await client.get("/api/targets")
                assert targets_response.status_code == 200
                body = targets_response.json()
                assert len(body) == 1
                assert body[0]["url"] == "https://extra.example.com"
                assert body[0]["image"] == rdc_info_result["image"]
                assert body[0]["target_image_tag"] == rdc_info_result["base_image_tag"]
                assert body[0]["redmine_version"] == rdc_info_result["redmine_version"]
                assert body[0]["runtime_state"] == rdc_info_result["runtime"]["state"]

    with open(yml_path, encoding="utf-8") as f:
        persisted = yaml.safe_load(f)
    assert persisted["url"] == "https://extra.example.com"
    assert persisted["image"] == rdc_info_result["image"]
    assert persisted["target_image_tag"] == rdc_info_result["base_image_tag"]
    assert persisted["redmine_version"] == rdc_info_result["redmine_version"]

# 2026-09-01: test_login_uses_resolve_auth_url_for_local_primary（locality=local時の
# host.docker.internal書き換えを検証する回帰テスト）は、`locality`廃止に伴い削除した
# （resolve_auth_url()がentry.urlをそのまま返す簡略化後は、書き換えの有無を区別する
# シナリオ自体が成立しないため）。`16-DESIGN-locality-removal.md`参照。

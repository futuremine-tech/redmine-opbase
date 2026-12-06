"""GrafanaProxyService: /grafana/{path:path} 認証必須リバースプロキシ
(20-DESIGN-INTERNAL.md参照)

`/grafana/api/live/ws`（Grafana Liveのリアルタイム更新用WebSocket）は、HTTPのみを
扱うhttpx.AsyncClient()ベースのプロキシでは中継できず、ブラウザ側でWS接続が継続的に
失敗していた（実機確認で判明、design_log 2026-08-23エントリ参照）。同じパスパターンへ
WebSocket専用のルートを追加し、`websockets`ライブラリでgrafanaへの上流WS接続を張って
双方向にリレーする。

対応要件: OPB-REQ-F0300, OPB-REQ-F0402, OPB-REQ-F0403
"""
from __future__ import annotations

import asyncio
import contextlib

import httpx
import websockets
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.websockets import WebSocket

from opbase.auth.routes import SESSION_COOKIE_NAME

_HOP_BY_HOP_HEADERS = {"content-length", "transfer-encoding", "connection"}
# httpx.AsyncClient()は既定でgzip等のレスポンスを自動解凍し、upstream_response.contentは
# 解凍済みの平文になる。この平文をそのまま返すため、grafanaが付けた元のContent-Encoding
# ヘッダーは転送しない（転送するとブラウザが「圧縮されている」と誤認し解凍に失敗する、
# net::ERR_CONTENT_DECODING_FAILED。実機確認で判明、design_log 2026-08-23エントリ参照）。
_EXCLUDED_RESPONSE_HEADERS = _HOP_BY_HOP_HEADERS | {"content-encoding"}
# host/cookie/authorizationはopbase独自の値のため転送しない（cookieはopbaseのセッション、
# authorizationはservice account tokenへ差し替えるため）。Content-Typeを含むそれ以外の
# ヘッダは転送する（欠落するとGrafanaがJSON POSTボディを解釈できず400になる）。
_EXCLUDED_REQUEST_HEADERS = _HOP_BY_HOP_HEADERS | {"host", "cookie", "authorization"}


def create_router(
    session_store,
    state_store,
    grafana_base_url: str,
    relative_url_root: str | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.api_route("/grafana/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def proxy(path: str, request: Request) -> Response:
        cookie_value = request.cookies.get(SESSION_COOKIE_NAME)
        session = session_store.verify(cookie_value)
        if session is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)

        state = state_store.load()
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in _EXCLUDED_REQUEST_HEADERS
        }
        if state is not None:
            headers["Authorization"] = f"Bearer {state.service_account_token}"

        # grafanaはGF_SERVER_SERVE_FROM_SUB_PATH=trueで、root_urlに反映した「外部から見た
        # 完全なパス」（{relative_url_root}/grafana/...）で待ち受けている。inner_appは
        # Mountでrelative_url_rootを既に剥がされた状態のため、ここで明示的に付け直して転送する。
        prefix = relative_url_root or ""
        upstream_url = f"{grafana_base_url.rstrip('/')}{prefix}/grafana/{path}"
        body = await request.body()

        async with httpx.AsyncClient() as client:
            upstream_response = await client.request(
                request.method,
                upstream_url,
                params=dict(request.query_params),
                headers=headers,
                content=body,
            )

        response_headers = {
            key: value
            for key, value in upstream_response.headers.items()
            if key.lower() not in _EXCLUDED_RESPONSE_HEADERS
        }
        return Response(
            content=upstream_response.content,
            status_code=upstream_response.status_code,
            headers=response_headers,
        )

    @router.websocket("/grafana/{path:path}")
    async def proxy_ws(path: str, websocket: WebSocket) -> None:
        cookie_value = websocket.cookies.get(SESSION_COOKIE_NAME)
        session = session_store.verify(cookie_value)
        if session is None:
            await websocket.close(code=1008)
            return

        state = state_store.load()
        prefix = relative_url_root or ""
        ws_base = grafana_base_url.replace("http://", "ws://").replace("https://", "wss://")
        upstream_url = f"{ws_base.rstrip('/')}{prefix}/grafana/{path}"
        if websocket.query_params:
            upstream_url = f"{upstream_url}?{websocket.query_params}"
        headers = {}
        if state is not None:
            headers["Authorization"] = f"Bearer {state.service_account_token}"

        await websocket.accept()
        try:
            async with websockets.connect(upstream_url, additional_headers=headers) as upstream_ws:
                relay_in = asyncio.ensure_future(_relay_client_to_upstream(websocket, upstream_ws))
                relay_out = asyncio.ensure_future(_relay_upstream_to_client(websocket, upstream_ws))
                done, pending = await asyncio.wait(
                    [relay_in, relay_out], return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                for task in done:
                    with contextlib.suppress(Exception):
                        task.result()
        except Exception:  # noqa: BLE001 - 上流接続失敗等はクライアント側の切断として扱う
            pass
        finally:
            with contextlib.suppress(Exception):
                await websocket.close()

    return router


async def _relay_client_to_upstream(websocket: WebSocket, upstream_ws) -> None:
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        if "text" in message and message["text"] is not None:
            await upstream_ws.send(message["text"])
        elif "bytes" in message and message["bytes"] is not None:
            await upstream_ws.send(message["bytes"])


async def _relay_upstream_to_client(websocket: WebSocket, upstream_ws) -> None:
    async for message in upstream_ws:
        if isinstance(message, str):
            await websocket.send_text(message)
        else:
            await websocket.send_bytes(message)

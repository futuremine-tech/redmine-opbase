"""テスト用: 認証コンポーネント（opbase-auth）のスタブサーバ

Unixドメインソケット上で`POST /authenticate`・`GET /health`に応答する最小のHTTPサーバ。
応答（ステータス・本文・遅延）はテストから差し替えられる。backendの
`auth_component_client`と、create_app()経由の結合テストが、実PAMを使わずに実際の
UDS・HTTP往復を検証するために使う。

ソケットパスはUnixの長さ制限（108バイト）を超えないよう、pytestの`tmp_path`ではなく
`/tmp`直下の短い一時ディレクトリに作る。
"""
from __future__ import annotations

import http.server
import json
import shutil
import socketserver
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class StubBehavior:
    authenticate_status: int = 200
    authenticate_body: bytes = b'{"result": "allowed"}'
    health_status: int = 200
    delay_seconds: float = 0.0
    received: list[dict] = field(default_factory=list)


class _Handler(http.server.BaseHTTPRequestHandler):
    server: "_Server"

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - 標準ライブラリの引数名
        return

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandlerの規約
        behavior = self.server.behavior
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            behavior.received.append(json.loads(raw))
        except ValueError:
            behavior.received.append({"_raw": raw.decode("utf-8", "replace")})
        if behavior.delay_seconds:
            time.sleep(behavior.delay_seconds)
        if self.path != "/authenticate":
            self._reply(404, b"{}")
            return
        self._reply(behavior.authenticate_status, behavior.authenticate_body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandlerの規約
        behavior = self.server.behavior
        if behavior.delay_seconds:
            time.sleep(behavior.delay_seconds)
        if self.path != "/health":
            self._reply(404, b"{}")
            return
        self._reply(behavior.health_status, b'{"status": "ok"}')


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, socket_path: str, behavior: StubBehavior) -> None:
        self.behavior = behavior
        super().__init__(socket_path, _Handler)

    def get_request(self):  # BaseHTTPRequestHandlerはclient_addressにタプルを期待する
        request, _ = super().get_request()
        return request, ("local", 0)


class AuthComponentStub:
    """`with AuthComponentStub() as stub:`で起動し、`stub.socket_path`へ接続させる。"""

    def __init__(self) -> None:
        self._dir = Path(tempfile.mkdtemp(prefix="oa-"))
        self.socket_path = str(self._dir / "auth.sock")
        self.behavior = StubBehavior()
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "AuthComponentStub":
        self._server = _Server(self.socket_path, self.behavior)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        shutil.rmtree(self._dir, ignore_errors=True)


def unused_socket_path() -> tuple[str, Path]:
    """待ち受けの無いソケットパス（接続不可の再現用）と、後片付け用のディレクトリを返す。"""
    directory = Path(tempfile.mkdtemp(prefix="oa-"))
    return str(directory / "auth.sock"), directory

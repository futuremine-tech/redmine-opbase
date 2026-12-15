"""認証コンポーネントのHTTPサーバ（Unixドメインソケット）
(1I-DESIGN-pam-authentication.md 3節「認証コンポーネントのHTTP API」・5.3節)

- `POST /authenticate` `{"username": str, "password": str}` → `200 {"result": "allowed"|"denied"}`
- `GET /health` → `200 {"status": "ok"}`（資格情報を受け取らず、PAMも呼ばない）

拒否の内訳は応答に含めず（ユーザー名の列挙を防ぐ）、journal（ログ）にのみ出力する。
パスワードはログに出力しない。PAMの失敗遅延中も`/health`等に応答できるよう、要求ごとに
スレッドで処理する。

対応要件: OPB-REQ-F0630, F0631, F0632, F0633
"""
from __future__ import annotations

import http.server
import json
import logging
import os
import signal
import socketserver
import stat
import threading
from pathlib import Path

from opbase_auth import authorizer
from opbase_auth.config import AuthSettings

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 8192
# 上限超過の要求でも、応答前に本文を読み捨てる量の上限（接続のリセットで413が届かない
# ことを避けるため。これを超える分は読まずに切断する）
_MAX_DRAIN_BYTES = 64 * 1024
_SOCKET_MODE = 0o660
_LOGGED_INVALID_USERNAME_CHARS = 64
_SOCKET_IO_TIMEOUT_SECONDS = 15.0


class AuthRequestHandler(http.server.BaseHTTPRequestHandler):
    server: "AuthServer"
    # 要求を送らないまま接続を保持され、処理スレッドが残り続けることを防ぐ（ソケットの
    # 送受信のタイムアウト。PAMの判定時間は含まない）
    timeout = _SOCKET_IO_TIMEOUT_SECONDS

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - 標準ライブラリの引数名
        logger.debug("request: " + format, *args)

    def _reply(self, status: int, payload: dict | None = None) -> None:
        body = json.dumps(payload or {}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _content_length(self) -> int | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        return length if length >= 0 else None

    def _drain(self, length: int) -> None:
        remaining = min(length, _MAX_DRAIN_BYTES)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 8192))
            if not chunk:
                break
            remaining -= len(chunk)

    def do_GET(self) -> None:  # noqa: N802 - 標準ライブラリの命名規約
        if self.path == "/health":
            self._reply(200, {"status": "ok"})
            return
        self._reply(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802 - 標準ライブラリの命名規約
        length = self._content_length()
        if self.path != "/authenticate":
            if length:
                self._drain(length)
            self._reply(404, {"error": "not_found"})
            return
        if length is None:
            self._reply(400, {"error": "bad_request"})
            return
        if length > MAX_BODY_BYTES:
            self._drain(length)
            self._reply(413, {"error": "payload_too_large"})
            return

        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._reply(400, {"error": "bad_request"})
            return
        if not isinstance(body, dict):
            self._reply(400, {"error": "bad_request"})
            return
        username = body.get("username")
        password = body.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            self._reply(400, {"error": "bad_request"})
            return

        allowed_group = self.server.settings.allowed_group
        try:
            decision = self.server.decide(username, password, allowed_group)
        except Exception:  # noqa: BLE001 - 予期しない例外は500で返し、サーバは動作を継続する
            logger.exception("auth error: user=%s", _loggable_username(username))
            self._reply(500, {"error": "internal_error"})
            return

        _log_decision(username, decision, allowed_group)
        self._reply(200, {"result": "allowed" if decision.allowed else "denied"})


def _loggable_username(username: str) -> str:
    """形式外のユーザー名はrepr()で64文字までに切り詰める（改行等によるログの偽装を防ぐ）"""
    if authorizer._USERNAME_PATTERN.fullmatch(username):
        return username
    return repr(username)[:_LOGGED_INVALID_USERNAME_CHARS]


def _log_decision(username: str, decision: authorizer.Decision, allowed_group: str) -> None:
    user = _loggable_username(username)
    if decision.allowed:
        logger.info("auth allowed: user=%s", user)
        return
    if decision.reason == "group_missing":
        logger.warning('allowed group "%s" does not exist', allowed_group)
    logger.info(
        "auth denied: user=%s reason=%s pam=%s", user, decision.reason, decision.pam_message
    )


class AuthServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, socket_path: Path, settings: AuthSettings, decide=authorizer.decide) -> None:
        self.settings = settings
        self.decide = decide
        super().__init__(str(socket_path), AuthRequestHandler)


def _remove_stale_socket(socket_path: Path) -> None:
    try:
        mode = os.lstat(socket_path).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(mode):
        raise RuntimeError(f"{socket_path} exists and is not a socket")
    socket_path.unlink()


def serve(socket_path: Path, settings: AuthSettings) -> None:
    """既存のソケットファイルを削除してbindし、0660へchmodして待ち受ける。
    SIGTERM・SIGINTで停止し、終了時にソケットファイルを削除する。"""
    _remove_stale_socket(socket_path)
    server = AuthServer(socket_path, settings)
    try:
        os.chmod(socket_path, _SOCKET_MODE)

        def _stop(signum, _frame) -> None:
            logger.info("received signal %s, shutting down", signum)
            # shutdown()はserve_forever()の終了を待つため、同じスレッドから呼ぶと停止する
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        logger.info(
            "opbase-auth listening on %s (allowed group: %s)", socket_path, settings.allowed_group
        )
        server.serve_forever()
    finally:
        server.server_close()
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass

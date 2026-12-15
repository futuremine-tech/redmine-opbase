"""auth_component_client の単体テスト（1I-DESIGN-pam-authentication.md 5.6節）

`tmp`上のUnixドメインソケットに置いたスタブサーバ（auth_component_stub.py）へ実際に
HTTP往復させ、応答の種別（allowed / denied / unreachable）への対応付けを検証する。
実PAMは使わない。

対応要件: OPB-REQ-F0306, F0308, F0309, F0631, F0632, F0633
"""
from __future__ import annotations

import os
import shutil
import socket
import time

import httpx
import pytest

from auth_component_stub import AuthComponentStub, unused_socket_path
from opbase.auth import auth_component_client


@pytest.fixture
def stub():
    with AuthComponentStub() as running:
        yield running


# ---- authenticate ----


async def test_authenticate_returns_allowed(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0309, F0632: 200 {"result":"allowed"} は allowed"""
    outcome = await auth_component_client.authenticate(stub.socket_path, "alice", "s3cret")
    assert outcome.status == "allowed"


async def test_authenticate_returns_denied(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0309: 200 {"result":"denied"} は denied"""
    stub.behavior.authenticate_body = b'{"result": "denied"}'
    outcome = await auth_component_client.authenticate(stub.socket_path, "alice", "wrong")
    assert outcome.status == "denied"


async def test_authenticate_sends_credentials_as_json(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0308: 資格情報をそのままJSON本文で送る"""
    await auth_component_client.authenticate(stub.socket_path, "alice", "pa ss\"word")
    assert stub.behavior.received == [{"username": "alice", "password": "pa ss\"word"}]


async def test_authenticate_unreachable_when_socket_missing() -> None:
    """OPB-REQ-F0306: ソケットが無い（認証コンポーネント未起動）場合は unreachable"""
    socket_path, directory = unused_socket_path()
    try:
        outcome = await auth_component_client.authenticate(socket_path, "alice", "s3cret")
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert outcome.status == "unreachable"


@pytest.mark.parametrize("status", [400, 404, 413, 500, 503])
async def test_authenticate_unreachable_on_non_200(stub: AuthComponentStub, status: int) -> None:
    """OPB-REQ-F0306, F0631: 200以外の応答は unreachable（denied と混同しない）"""
    stub.behavior.authenticate_status = status
    stub.behavior.authenticate_body = b'{"result": "denied"}'
    outcome = await auth_component_client.authenticate(stub.socket_path, "alice", "s3cret")
    assert outcome.status == "unreachable"


@pytest.mark.parametrize(
    "body",
    [b"not json", b"[]", b"{}", b'{"result": "maybe"}', b'{"result": null}'],
)
async def test_authenticate_unreachable_on_malformed_body(
    stub: AuthComponentStub, body: bytes
) -> None:
    """OPB-REQ-F0306: JSON不正・resultが想定外の応答は unreachable"""
    stub.behavior.authenticate_body = body
    outcome = await auth_component_client.authenticate(stub.socket_path, "alice", "s3cret")
    assert outcome.status == "unreachable"


async def test_authenticate_unreachable_on_read_timeout(
    stub: AuthComponentStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPB-REQ-F0306: 読み取りタイムアウトを超えた場合は一定時間内に unreachable で終わる"""
    monkeypatch.setattr(auth_component_client, "AUTHENTICATE_READ_TIMEOUT_SECONDS", 0.3)
    stub.behavior.delay_seconds = 1.5
    started = time.monotonic()
    outcome = await auth_component_client.authenticate(stub.socket_path, "alice", "s3cret")
    elapsed = time.monotonic() - started
    assert outcome.status == "unreachable"
    assert elapsed < 1.2


async def test_authenticate_succeeds_when_reply_arrives_within_timeout(
    stub: AuthComponentStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPB-REQ-F0306（境界値）: 読み取りタイムアウト内に応答が返れば判定結果を採用する"""
    monkeypatch.setattr(auth_component_client, "AUTHENTICATE_READ_TIMEOUT_SECONDS", 1.5)
    stub.behavior.delay_seconds = 0.3
    outcome = await auth_component_client.authenticate(stub.socket_path, "alice", "s3cret")
    assert outcome.status == "allowed"


def test_default_timeouts() -> None:
    """OPB-REQ-F0306: 既定のタイムアウトは接続2秒・読み取り10秒、/healthは合計3秒"""
    assert auth_component_client.AUTHENTICATE_CONNECT_TIMEOUT_SECONDS == 2.0
    assert auth_component_client.AUTHENTICATE_READ_TIMEOUT_SECONDS == 10.0
    assert auth_component_client.HEALTH_TIMEOUT_SECONDS == 3.0


# ---- check_health ----

REASON_MISSING = "認証コンポーネントの待ち受けが見つかりません。opbase-authが起動しているか確認してください"
REASON_REFUSED = "認証コンポーネントが接続を受け付けていません。opbase-authの状態を確認してください"
REASON_DENIED = "認証コンポーネントへの接続が許可されていません。ソケットの権限を確認してください"
REASON_TIMEOUT = "認証コンポーネントから一定時間内に応答がありません"
REASON_OTHER = "認証コンポーネントへの接続中にエラーが発生しました"


async def test_check_health_ok(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0633: /health が200なら正常（理由・詳細なし）"""
    status = await auth_component_client.check_health(stub.socket_path)
    assert status == auth_component_client.HealthStatus(ok=True)


async def test_check_health_does_not_send_credentials(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0633: 疎通確認では/authenticateを呼ばない（ダミー認証を行わない）"""
    await auth_component_client.check_health(stub.socket_path)
    assert stub.behavior.received == []


async def test_check_health_reason_when_socket_missing() -> None:
    """OPB-REQ-F0633: ソケットが無い場合は、起動の確認を促す理由と、例外の内容（詳細）を返す"""
    socket_path, directory = unused_socket_path()
    try:
        status = await auth_component_client.check_health(socket_path)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert status.ok is False
    assert status.reason == REASON_MISSING
    assert status.detail is not None and "No such file or directory" in status.detail


async def test_check_health_reason_when_connection_refused() -> None:
    """OPB-REQ-F0633: ソケットファイルはあるが待ち受けていない場合は、接続拒否の理由を返す"""
    socket_path, directory = unused_socket_path()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(socket_path)  # bindのみでlistenしない（ECONNREFUSEDになる）
    try:
        status = await auth_component_client.check_health(socket_path)
    finally:
        listener.close()
        shutil.rmtree(directory, ignore_errors=True)
    assert status.ok is False
    assert status.reason == REASON_REFUSED
    assert status.detail is not None and "refused" in status.detail.lower()


@pytest.mark.skipif(os.geteuid() == 0, reason="rootはソケットの権限に関係なく接続できる")
async def test_check_health_reason_when_permission_denied(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0633: ソケットへ接続する権限が無い場合は、権限の確認を促す理由を返す"""
    os.chmod(stub.socket_path, 0)
    status = await auth_component_client.check_health(stub.socket_path)
    assert status.ok is False
    assert status.reason == REASON_DENIED
    assert status.detail is not None and "Permission denied" in status.detail


async def test_check_health_reason_on_timeout(
    stub: AuthComponentStub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OPB-REQ-F0633: 応答が一定時間内に無い場合は、タイムアウトの理由を返す"""
    monkeypatch.setattr(auth_component_client, "HEALTH_TIMEOUT_SECONDS", 0.3)
    stub.behavior.delay_seconds = 1.5
    status = await auth_component_client.check_health(stub.socket_path)
    assert status.ok is False
    assert status.reason == REASON_TIMEOUT
    assert status.detail is not None and "Timeout" in status.detail


async def test_check_health_reason_on_non_200(stub: AuthComponentStub) -> None:
    """OPB-REQ-F0633: /health が200以外なら、ステータスコードを含む理由を返す"""
    stub.behavior.health_status = 500
    status = await auth_component_client.check_health(stub.socket_path)
    assert status.ok is False
    assert status.reason == "認証コンポーネントから想定外の応答がありました（HTTP 500）"
    assert status.detail == "HTTP 500"


async def test_check_health_reason_on_other_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0633: 分類できないエラーは、汎用の理由と例外の内容（詳細）を返す"""

    def broken_client(*_args, **_kwargs):
        raise httpx.RemoteProtocolError("malformed response")

    monkeypatch.setattr(auth_component_client, "_client", broken_client)
    status = await auth_component_client.check_health("/tmp/unused.sock")
    assert status.ok is False
    assert status.reason == REASON_OTHER
    assert status.detail == "RemoteProtocolError: malformed response"

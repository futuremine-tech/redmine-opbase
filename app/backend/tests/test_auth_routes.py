"""結合テスト: POST /api/auth/login 〜 GET /api/auth/me 〜 POST /api/auth/logout

アプリ全体（create_app）をFastAPI TestClientで駆動する。認証コンポーネントは
Unixドメインソケット上のスタブサーバ（auth_component_stub.py）で代替し、
`create_app(auth_socket_path=...)`でその接続先を渡す（1I-DESIGN-pam-authentication.md
5.11節）。Redmineインスタンスは登録しない（認証に関与しないため）。

対応要件: OPB-REQ-F0303, F0305, F0306, F0308, F0309, F0409, F0519, F0523
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from auth_component_stub import AuthComponentStub, unused_socket_path
from opbase.config import Settings
from opbase.events import store as events_store
from opbase.events.thresholds import Thresholds
from opbase.main import create_app


@pytest.fixture
def stub():
    with AuthComponentStub() as running:
        yield running


def make_client(tmp_path: Path, auth_socket_path: str) -> TestClient:
    settings = Settings(relative_url_root=None, agent_shared_secret="s3cr3t")
    targets_dir = tmp_path / "opbase-targets.d"
    targets_dir.mkdir()
    client = TestClient(
        create_app(settings, targets_dir=str(targets_dir), auth_socket_path=auth_socket_path)
    )
    # create_app()はevents.dbを本番既定パスで初期化しようとするため、テスト用の一時DBへ
    # 向け直す（ログイン成功・失敗のイベント記録先）。
    events_store.init_db(str(tmp_path / "events.db"))
    return client


def test_login_allowed_then_me_succeeds(tmp_path: Path, stub: AuthComponentStub) -> None:
    """OPB-REQ-F0308, F0309, F0303: 許可された場合は200とセッションcookieを返し、
    /api/auth/meが成功する。Redmineインスタンスが1件も無くてもログインできる"""
    client = make_client(tmp_path, stub.socket_path)
    login_response = client.post("/api/auth/login", json={"username": "alice", "password": "pw"})
    assert login_response.status_code == 200
    assert login_response.json() == {"username": "alice"}
    me_response = client.get("/api/auth/me")
    assert me_response.status_code == 200
    assert me_response.json() == {"username": "alice"}


def test_login_passes_credentials_to_auth_component(
    tmp_path: Path, stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0308: 入力された資格情報がそのまま認証コンポーネントへ渡る"""
    client = make_client(tmp_path, stub.socket_path)
    client.post("/api/auth/login", json={"username": "alice", "password": "pw"})
    assert stub.behavior.received == [{"username": "alice", "password": "pw"}]


def test_login_denied_returns_auth_invalid(tmp_path: Path, stub: AuthComponentStub) -> None:
    """OPB-REQ-F0309: 拒否された場合は401 AUTH_INVALIDを返し、セッションを発行しない"""
    stub.behavior.authenticate_body = b'{"result": "denied"}'
    client = make_client(tmp_path, stub.socket_path)
    response = client.post("/api/auth/login", json={"username": "bob", "password": "pw"})
    assert response.status_code == 401
    assert response.json().get("error") == "AUTH_INVALID"
    assert client.get("/api/auth/me").status_code == 401


def test_login_unreachable_returns_auth_unreachable(tmp_path: Path) -> None:
    """OPB-REQ-F0306: 認証コンポーネントに疎通できない場合は503 AUTH_UNREACHABLEを返す"""
    socket_path, directory = unused_socket_path()
    try:
        client = make_client(tmp_path, socket_path)
        response = client.post("/api/auth/login", json={"username": "alice", "password": "pw"})
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert response.status_code == 503
    assert response.json().get("error") == "AUTH_UNREACHABLE"


def test_logout_revokes_session(tmp_path: Path, stub: AuthComponentStub) -> None:
    """OPB-REQ-F0305: ログアウト後、同一セッションcookieでの/api/auth/meが401を返す"""
    client = make_client(tmp_path, stub.socket_path)
    client.post("/api/auth/login", json={"username": "alice", "password": "pw"})
    logout_response = client.post("/api/auth/logout")
    assert logout_response.status_code == 200
    assert client.get("/api/auth/me").status_code == 401


async def test_repeated_denied_logins_record_auth_event(
    tmp_path: Path, stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0519: create_app()経由で配線されたLoginFailureTrackerにより、拒否が規定回数に
    達するとauthイベントが記録される"""
    stub.behavior.authenticate_body = b'{"result": "denied"}'
    client = make_client(tmp_path, stub.socket_path)

    for _ in range(Thresholds().login_failure_threshold):
        response = client.post("/api/auth/login", json={"username": "bob", "password": "x"})
        assert response.status_code == 401

    events = await events_store.query_events(None, None, "auth", None)
    assert any(e.severity == "warning" for e in events)


async def test_repeated_unreachable_logins_do_not_record_auth_warning(tmp_path: Path) -> None:
    """OPB-REQ-F0519: 接続障害による失敗は、規定回数を超えても認証警告として記録しない"""
    socket_path, directory = unused_socket_path()
    try:
        client = make_client(tmp_path, socket_path)
        for _ in range(Thresholds().login_failure_threshold + 1):
            response = client.post("/api/auth/login", json={"username": "a", "password": "x"})
            assert response.status_code == 503
    finally:
        shutil.rmtree(directory, ignore_errors=True)

    events = await events_store.query_events(None, None, "auth", None)
    assert not any(e.severity == "warning" for e in events)


async def test_login_success_records_info_auth_event(
    tmp_path: Path, stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0523: ログイン成功時、認証警告種別・info重要度のイベントが記録される"""
    client = make_client(tmp_path, stub.socket_path)
    response = client.post("/api/auth/login", json={"username": "alice", "password": "pw"})
    assert response.status_code == 200
    events = await events_store.query_events(None, None, "auth", None)
    assert any(e.severity == "info" for e in events)


async def test_logout_records_info_auth_event(tmp_path: Path, stub: AuthComponentStub) -> None:
    """OPB-REQ-F0523: ログアウト時、認証警告種別・info重要度のイベントが記録される"""
    client = make_client(tmp_path, stub.socket_path)
    client.post("/api/auth/login", json={"username": "alice", "password": "pw"})

    logout_response = client.post("/api/auth/logout")

    assert logout_response.status_code == 200
    events = await events_store.query_events(None, None, "auth", None)
    info_events = [e for e in events if e.severity == "info"]
    assert len(info_events) >= 2


async def test_session_expired_endpoint_records_warning_without_login(
    tmp_path: Path, stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0409: POST /api/auth/session-expiredはログイン不要で204を返し、
    warning重要度のイベントを記録する"""
    client = make_client(tmp_path, stub.socket_path)
    client.cookies.set("opbase_session", "stale-cookie-value-not-a-real-session")

    response = client.post("/api/auth/session-expired")

    assert response.status_code == 204
    events = await events_store.query_events(None, None, "auth", None)
    assert any(e.severity == "warning" for e in events)


def test_session_expired_endpoint_accepts_request_without_any_cookie(
    tmp_path: Path, stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0409: Cookieを一切持たない呼び出しでもエラーにならず204を返す"""
    client = make_client(tmp_path, stub.socket_path)
    response = client.post("/api/auth/session-expired")
    assert response.status_code == 204

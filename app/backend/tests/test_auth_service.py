"""AuthService の単体テスト（1I-DESIGN-pam-authentication.md 5.7節）

認証コンポーネントの呼び出し（`auth_component_client.authenticate`、UDS経由のHTTP）は
AsyncMockに差し替え、SessionStore / AuditLogger / LoginFailureTracker / イベントストアは
Mockに差し替えて、AuthService自身の分岐（allowed / denied / unreachable）のみを検証する。

対応要件: OPB-REQ-F0303, F0304, F0306, F0308, F0309, F0409, F0519, F0523
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.auth import auth_component_client
from opbase.auth.auth_component_client import AuthOutcome
from opbase.auth.service import AuthService
from opbase.auth.session import Session
from opbase.events.models import EventType, Severity

SOCKET_PATH = "/run/opbase-auth/auth.sock"


@pytest.fixture
def authenticate_mock(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock(return_value=AuthOutcome(status="allowed"))
    monkeypatch.setattr(auth_component_client, "authenticate", mock)
    return mock


def make_service(**kwargs) -> tuple[AuthService, Mock, Mock]:
    session_store = Mock()
    session_store.issue.return_value = ("session-id-1", "signed-cookie-value")
    audit_logger = Mock()
    service = AuthService(SOCKET_PATH, session_store, audit_logger, **kwargs)
    return service, session_store, audit_logger


def make_events_store() -> Mock:
    events_store = Mock()
    events_store.insert_event = AsyncMock(return_value=1)
    return events_store


# ---- 認証コンポーネントへの委譲（F0308・F0309） ----


async def test_login_delegates_credentials_to_auth_component(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0308: 資格情報をそのまま認証コンポーネントへ渡す"""
    service, _, _ = make_service()
    await service.login("alice", "s3cret")
    authenticate_mock.assert_awaited_once_with(SOCKET_PATH, "alice", "s3cret")


async def test_login_delegates_even_empty_credentials(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0308: 空の資格情報もopbase側で判定せず委譲する"""
    authenticate_mock.return_value = AuthOutcome(status="denied")
    service, _, _ = make_service()
    result = await service.login("", "")
    authenticate_mock.assert_awaited_once_with(SOCKET_PATH, "", "")
    assert result.status == "AUTH_INVALID"


async def test_allowed_issues_session(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0309, F0303: allowedの場合のみセッションを発行する（以降の再検証は行わない）"""
    service, session_store, _ = make_service()
    result = await service.login("alice", "s3cret")
    assert result.status == "success"
    assert result.cookie_value == "signed-cookie-value"
    session_store.issue.assert_called_once_with("alice")
    authenticate_mock.assert_awaited_once()


async def test_denied_does_not_issue_session(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0309: deniedの場合はセッションを発行せずAUTH_INVALIDを返す"""
    authenticate_mock.return_value = AuthOutcome(status="denied")
    service, session_store, audit_logger = make_service()
    result = await service.login("bob", "wrong")
    assert result.status == "AUTH_INVALID"
    assert result.cookie_value is None
    session_store.issue.assert_not_called()
    audit_logger.log_login_success.assert_not_called()


async def test_unreachable_returns_auth_unreachable(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0306: 認証コンポーネントに疎通できない場合はAUTH_UNREACHABLEを返す"""
    authenticate_mock.return_value = AuthOutcome(status="unreachable")
    service, session_store, _ = make_service()
    result = await service.login("alice", "s3cret")
    assert result.status == "AUTH_UNREACHABLE"
    session_store.issue.assert_not_called()


async def test_login_result_has_no_authed_by(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0407: 認証元インスタンスの表示名を持たない"""
    service, _, _ = make_service()
    result = await service.login("alice", "s3cret")
    assert not hasattr(result, "authed_by")


# ---- 操作ログ（F0304） ----


async def test_success_records_audit_log_with_username_only(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0304: ログイン成功時にLinuxアカウント名のみを操作ログへ記録する"""
    service, _, audit_logger = make_service()
    await service.login("alice", "s3cret")
    audit_logger.log_login_success.assert_called_once_with("alice")


# ---- ログイン失敗の繰り返し検知（F0519） ----


async def test_denied_calls_record_failure_and_records_event(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0519: denied のたびにrecord_failureが呼ばれ、閾値到達時にイベントが記録される"""
    authenticate_mock.return_value = AuthOutcome(status="denied")
    tracker = Mock()
    tracker.record_failure = Mock(return_value=True)
    events_store = make_events_store()
    service, _, _ = make_service(login_failure_tracker=tracker, events_store=events_store)

    result = await service.login("bob", "wrong")

    assert result.status == "AUTH_INVALID"
    tracker.record_failure.assert_called_once()
    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.WARNING


async def test_unreachable_is_not_counted_as_login_failure(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0519: 接続障害は失敗回数に数えない（認証警告を記録しない）"""
    authenticate_mock.return_value = AuthOutcome(status="unreachable")
    tracker = Mock()
    tracker.record_failure = Mock(return_value=True)
    events_store = make_events_store()
    service, _, _ = make_service(login_failure_tracker=tracker, events_store=events_store)

    result = await service.login("alice", "s3cret")

    assert result.status == "AUTH_UNREACHABLE"
    tracker.record_failure.assert_not_called()
    tracker.record_success.assert_not_called()
    events_store.insert_event.assert_not_awaited()


async def test_success_calls_record_success(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0519: ログイン成功時にrecord_successが呼ばれる（失敗回数のリセット）"""
    tracker = Mock()
    service, _, _ = make_service(login_failure_tracker=tracker)
    result = await service.login("alice", "s3cret")
    assert result.status == "success"
    tracker.record_success.assert_called_once()
    tracker.record_failure.assert_not_called()


# ---- 認証警告イベント（F0523・F0409） ----


async def test_login_success_records_info_auth_event(authenticate_mock: AsyncMock) -> None:
    """OPB-REQ-F0523: ログイン成功時、認証警告種別・info重要度のイベントが記録される"""
    events_store = make_events_store()
    service, _, _ = make_service(events_store=events_store)

    result = await service.login("alice", "s3cret")

    assert result.status == "success"
    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.INFO
    assert "alice" in recorded_event.message


async def test_login_success_does_not_record_event_when_events_store_unset(
    authenticate_mock: AsyncMock,
) -> None:
    """OPB-REQ-F0523: events_store未指定時はイベント記録を行わず、例外も送出しない"""
    service, _, _ = make_service()
    result = await service.login("alice", "s3cret")
    assert result.status == "success"


async def test_logout_revokes_session_and_records_info_auth_event() -> None:
    """OPB-REQ-F0523: logout()がsession_store.revoke()を呼び、info重要度のイベントを記録する"""
    events_store = make_events_store()
    service, session_store, _ = make_service(events_store=events_store)
    session = Session(
        session_id="session-id-1",
        username="alice",
        issued_at=datetime.now(timezone.utc),
    )

    await service.logout(session)

    session_store.revoke.assert_called_once_with("session-id-1")
    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.INFO


async def test_record_session_expired_records_warning_auth_event() -> None:
    """OPB-REQ-F0409, F0523: record_session_expired()がwarning重要度のイベントを記録する"""
    events_store = make_events_store()
    service, _, _ = make_service(events_store=events_store)

    await service.record_session_expired("stale-cookie-value-1")

    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.WARNING


async def test_record_session_expired_does_not_duplicate_for_same_cookie() -> None:
    """OPB-REQ-F0409: 同一cookie値からの2回目以降の呼び出しはイベントを重複記録しない"""
    events_store = make_events_store()
    service, _, _ = make_service(events_store=events_store)

    await service.record_session_expired("stale-cookie-value-1")
    await service.record_session_expired("stale-cookie-value-1")
    await service.record_session_expired("stale-cookie-value-1")

    events_store.insert_event.assert_awaited_once()


async def test_record_session_expired_ignores_empty_cookie_value() -> None:
    """OPB-REQ-F0409: cookie値が空/Noneの場合は何も記録しない"""
    events_store = make_events_store()
    service, _, _ = make_service(events_store=events_store)

    await service.record_session_expired(None)
    await service.record_session_expired("")

    events_store.insert_event.assert_not_awaited()

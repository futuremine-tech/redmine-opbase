"""AuthService: 認証コンポーネントへのログイン判定の委譲とセッション発行の統括
(1I-DESIGN-pam-authentication.md 5.7節、19-DESIGN-header-and-auth-events.md参照)

ユーザー名・パスワードをそのまま認証コンポーネント（opbase-auth、UDS経由）へ渡し、
その判定でログインの可否を決める。opbase側では資格情報を保存・判定しない。

- `allowed`: セッションを発行し、操作ログ・ログインイベントを記録する
- `denied`: `AUTH_INVALID`。ログイン失敗として数える（[OPB-REQ-F0519]）
- `unreachable`: `AUTH_UNREACHABLE`。接続障害のため失敗回数には数えない

ログイン成功・ログアウト・セッション切断検知の認証警告イベント記録も本サービスに集約する
（ログイン失敗の記録と同じ`events_store`/`notifier_settings`を使う）。

対応要件: OPB-REQ-F0303, F0304, F0306, F0308, F0309, F0409, F0519, F0523
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from opbase import audit as default_audit_logger
from opbase.auth import auth_component_client
from opbase.auth.session import Session, SessionStore
from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity

LoginStatus = Literal["success", "AUTH_INVALID", "AUTH_UNREACHABLE"]


@dataclass(frozen=True)
class LoginResult:
    status: LoginStatus
    cookie_value: str | None = None


class AuthService:
    def __init__(
        self,
        socket_path: str,
        session_store: SessionStore,
        audit_logger=default_audit_logger,
        login_failure_tracker=None,
        events_store=None,
        notifier_settings=None,
    ) -> None:
        self._socket_path = socket_path
        self._session_store = session_store
        self._audit_logger = audit_logger
        # OPB-REQ-F0519: sliding windowで失敗回数を追跡し、閾値到達でauthイベントを記録する
        # （14-DESIGN-event-monitoring.md「認証異常検知」節）。events_store未指定時は
        # イベント記録自体を行わない。
        self._login_failure_tracker = login_failure_tracker
        self._events_store = events_store
        self._notifier_settings = notifier_settings
        # OPB-REQ-F0409: 失効Cookieはブラウザから削除できず以後のポーリングでも送信され
        # 続けるため、同一Cookie値からの重複記録を防止する。
        self._notified_stale_cookies: set[str] = set()

    async def login(self, username: str, password: str) -> LoginResult:
        outcome = await auth_component_client.authenticate(self._socket_path, username, password)

        if outcome.status == "allowed":
            _, cookie_value = self._session_store.issue(username)
            self._audit_logger.log_login_success(username)
            if self._login_failure_tracker is not None:
                self._login_failure_tracker.record_success()
            await self._record_auth_event(
                Severity.INFO, f"{username} がopbaseへログインしました"
            )  # OPB-REQ-F0523
            return LoginResult(status="success", cookie_value=cookie_value)
        if outcome.status == "denied":
            await self._record_login_failure()
            return LoginResult(status="AUTH_INVALID")
        return LoginResult(status="AUTH_UNREACHABLE")

    async def _record_login_failure(self) -> None:
        """OPB-REQ-F0519: LoginFailureTracker.record_failureを呼び、閾値到達時のみ
        authイベントを記録する。"""
        if self._login_failure_tracker is None:
            return
        threshold_reached = self._login_failure_tracker.record_failure()
        if threshold_reached:
            await self._record_auth_event(
                Severity.WARNING, "opbaseへのログイン失敗が短時間に規定回数を超えました"
            )

    async def logout(self, session: Session) -> None:
        """OPB-REQ-F0523: セッション失効とログアウトイベント記録。"""
        self._session_store.revoke(session.session_id)
        await self._record_auth_event(
            Severity.INFO, f"{session.username} がopbaseからログアウトしました"
        )

    async def record_session_expired(self, raw_cookie_value: str | None) -> None:
        """OPB-REQ-F0409, F0523: POST /api/auth/session-expiredから呼ばれる。"""
        if not raw_cookie_value or raw_cookie_value in self._notified_stale_cookies:
            return
        self._notified_stale_cookies.add(raw_cookie_value)
        await self._record_auth_event(Severity.WARNING, "セッション切断を検知しました")

    async def _record_auth_event(self, severity: Severity, message: str) -> None:
        if self._events_store is None:
            return
        event = Event(
            id=None,
            occurred_at=datetime.now(timezone.utc),
            host_id=None,
            instance_key=None,
            instance_display_name=None,
            event_type=EventType.AUTH,
            severity=severity,
            message=message,
            detail=None,
        )
        await recorder.record(event, self._events_store, self._notifier_settings)

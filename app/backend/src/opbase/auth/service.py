"""RedmineAuthService: primary/fallbackフォールバック、is_admin判定、セッション発行の統括
(20-DESIGN-INTERNAL.md参照)

レジストリ再構成に伴い、config.Settings.master_redmine_url/sub_redmine_url を直接読む実装
から、レジストリ（opbase-targets.d/）由来の TargetEntry 一覧を受け取る実装へ変更した。
`targets` の中から `auth_delegation == "primary"` の1件を探し、`unreachable`（疎通失敗）の
場合のみ `auth_delegation == "fallback"` の1件（存在すれば）へフォールバックする。この
探索・フォールバック方針は、旧実装のmaster/subと完全に同じロジックを踏襲する。

認証代行に使うURLは `registry.resolve_auth_url()` で解決する。`entry.url` は利用者が
自身のブラウザから見たURLをそのまま入力する必須項目で、`resolve_auth_url()` はそれを
そのまま返す（2026-09-01、`locality`廃止に伴い`host.docker.internal`書き換えを削除、
16-DESIGN-locality-removal.md参照）。`entry.url` が None
（レジストリ検証を経ていないなど想定外のケース）の場合は、HTTP疎通を試みる前に
`unreachable` 相当として扱う。

ヘッダ領域の認証情報表示・アプリケーションタイトル設定・認証警告イベント拡張
（19-DESIGN-header-and-auth-events.md参照）で拡張: ログイン成功・ログアウト・
セッション切断検知の認証警告イベント記録（いずれも既存の[OPB-REQ-F0519]ログイン失敗記録と
同じ`events_store`/`notifier_settings`を使い、本サービス内へ集約する）。`LoginResult`へ
`authed_by`（委譲先インスタンスの表示名）を追加した。

対応要件: OPB-REQ-F0301〜OPB-REQ-F0306, OPB-REQ-F0307, OPB-REQ-F0409, OPB-REQ-F0523
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from datetime import datetime, timezone

from opbase import audit as default_audit_logger
from opbase.auth import redmine_client
from opbase.auth.redmine_client import AuthOutcome
from opbase.auth.session import Session, SessionStore
from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity
from opbase.targets import registry
from opbase.targets.registry import TargetEntry

LoginStatus = Literal["success", "AUTH_INVALID", "AUTH_UNREACHABLE"]
DelegationRole = Literal["primary", "fallback"]


@dataclass(frozen=True)
class LoginResult:
    status: LoginStatus
    cookie_value: str | None = None
    authed_by: str | None = None  # OPB-REQ-F0307


class RedmineAuthService:
    def __init__(
        self,
        targets: Sequence[TargetEntry],
        session_store: SessionStore,
        audit_logger=default_audit_logger,
        login_failure_tracker=None,
        events_store=None,
        notifier_settings=None,
    ) -> None:
        self._targets = targets
        self._session_store = session_store
        self._audit_logger = audit_logger
        # 運用イベント監視機能（14-DESIGN-event-monitoring.md「認証異常検知（opbase自身の
        # ログイン失敗）」節、OPB-REQ-F0519）: sliding windowで失敗回数を追跡し、閾値到達で
        # authイベントを記録する。events_store未指定（テスト・DI省略時）の場合はイベント記録
        # 自体を行わない（tracker呼び出し自体は常に行う）。本コンストラクタの引数名・DI方式は
        # 20-DESIGN-INTERNAL.mdに明記が無いため、STEP3テストファイルの仮定
        # （login_failure_tracker=Noneのオプショナル引数）を踏襲したSTEP4実装時の判断。
        self._login_failure_tracker = login_failure_tracker
        self._events_store = events_store
        self._notifier_settings = notifier_settings
        # OPB-REQ-F0409: 同一の失効Cookie値からの重複記録を防止する
        # （19-DESIGN-header-and-auth-events.md 2節参照。失効Cookieはブラウザから
        # 削除できず以後のポーリングでも送信され続けるため）。
        self._notified_stale_cookies: set[str] = set()

    def _find(self, role: DelegationRole) -> TargetEntry | None:
        for target in self._targets:
            if target.auth_delegation == role:
                return target
        return None

    async def _try_login(
        self, target: TargetEntry, username: str, password: str
    ) -> tuple[AuthOutcome, LoginResult | None]:
        role: DelegationRole = target.auth_delegation  # type: ignore[assignment]

        auth_url = registry.resolve_auth_url(target)
        if auth_url is None:
            # 想定外（レジストリ検証未実施等）でURLが無い場合、HTTP疎通を試みず
            # 疎通不可相当として扱う。
            return AuthOutcome(status="unreachable"), None

        outcome = await redmine_client.authenticate(auth_url, username, password)
        if outcome.status == "success":
            _, cookie_value = self._session_store.issue(username, role, target.display_name)
            self._audit_logger.log_login_success(username, role)
            if self._login_failure_tracker is not None:
                self._login_failure_tracker.record_success()
            await self._record_auth_event(
                Severity.INFO, f"{username} がopbaseへログインしました"
            )  # OPB-REQ-F0523
            return outcome, LoginResult(
                status="success", cookie_value=cookie_value, authed_by=target.display_name
            )
        if outcome.status == "invalid_credentials":
            await self._record_login_failure()
            return outcome, LoginResult(status="AUTH_INVALID")
        return outcome, None

    async def _record_login_failure(self) -> None:
        """OPB-REQ-F0519: LoginFailureTracker.record_failureを呼び、閾値到達時のみ
        authイベントを記録する（events_store未指定時はイベント記録自体を行わない、
        コンストラクタのdocstring参照）。"""
        if self._login_failure_tracker is None:
            return
        threshold_reached = self._login_failure_tracker.record_failure()
        if threshold_reached:
            await self._record_auth_event(
                Severity.WARNING, "opbaseへのログイン失敗が短時間に規定回数を超えました"
            )

    async def logout(self, session: Session) -> None:
        """OPB-REQ-F0523（新設）: セッション失効とログアウトイベント記録を1箇所にまとめる。
        auth/routes.pyのlogoutハンドラから呼ばれる。"""
        self._session_store.revoke(session.session_id)
        await self._record_auth_event(
            Severity.INFO, f"{session.username} がopbaseからログアウトしました"
        )

    async def record_session_expired(self, raw_cookie_value: str | None) -> None:
        """OPB-REQ-F0409, F0523（新設）: POST /api/auth/session-expiredから呼ばれる。
        同一Cookie値からの重複記録を防止する（コンストラクタのコメント参照）。"""
        if not raw_cookie_value or raw_cookie_value in self._notified_stale_cookies:
            return
        self._notified_stale_cookies.add(raw_cookie_value)
        await self._record_auth_event(Severity.WARNING, "セッション切断を検知しました")

    async def _record_auth_event(self, severity: Severity, message: str) -> None:
        """OPB-REQ-F0523: events_store未指定時は何もしない（既存の
        _record_login_failureと同じ方針）。"""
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

    async def login(self, username: str, password: str) -> LoginResult:
        primary = self._find("primary")
        if primary is not None:
            _, primary_result = await self._try_login(primary, username, password)
            if primary_result is not None:
                return primary_result

        # primaryがunreachable（またはそもそも未登録）のときのみfallbackを試す
        fallback = self._find("fallback")
        if fallback is not None:
            _, fallback_result = await self._try_login(fallback, username, password)
            if fallback_result is not None:
                return fallback_result

        return LoginResult(status="AUTH_UNREACHABLE")

"""RedmineAuthService の単体テスト

外部依存（Redmine HTTP呼び出し）は respx でモックし、SessionStore / AuditLogger は
Mock に差し替えて RedmineAuthService 自身のロジックのみを検証する。

【インターフェース変更の前提（STEP4実装者はレビューのこと）】
RedmineAuthService は、これまでの config.Settings.master_redmine_url / sub_redmine_url を
直接読む実装から、レジストリ（opbase-targets.d/）由来の TargetEntry 一覧を受け取る実装へ
変更する。人間レビュー用に、採用したコンストラクタ形状を明記する:

    RedmineAuthService(
        targets: Sequence[opbase.targets.registry.TargetEntry],
        session_store: SessionStore,
        audit_logger=default_audit_logger,
    )

- 依存先として TargetRegistry オブジェクトそのもの（load_all/validate/write_backを持つ）
  ではなく、既に読み込み・検証済みの `list[TargetEntry]` を渡す最も単純なDIを採用した。
  RedmineAuthServiceはファイル読み込みや書き戻しを一切必要としないため。
- `targets` の中から `auth_delegation == "primary"` の1件（起動時検証により必ず1件存在する
  前提、TargetRegistry#validate参照）を探し、`unreachable`（疎通失敗）の場合のみ
  `auth_delegation == "fallback"` の1件（存在すれば）へフォールバックする。
  この探索・フォールバック方針は、旧実装の master/sub と完全に同じロジックを踏襲する。
- `url`は利用者入力の必須項目へ変更した（実装時の訂正、design_log 2026-08-20エントリ参照）。
  実際の接続先解決は`registry.resolve_auth_url(entry)`（2026-09-01、`locality`廃止に伴い
  `entry.url`をそのまま返す、`16-DESIGN-locality-removal.md`参照）を経由する。
  `target.url`がNone（想定外、レジストリ検証未実施等）の場合は、HTTP疎通を試みる前に
  `unreachable`相当として扱う防御的な分岐も残す。
- `Session.source` / `AuditLogger.log_login_success` へ渡す文字列は "master"/"sub" から
  "primary"/"fallback" へ置き換える。

対応要件: OPB-REQ-F0301〜OPB-REQ-F0306
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import httpx
import respx
import pytest

from opbase.auth.service import RedmineAuthService
from opbase.auth.session import Session
from opbase.events.models import EventType, Severity
from opbase.targets.registry import TargetEntry

PRIMARY_URL = "https://primary.example.com"
FALLBACK_URL = "https://fallback.example.com"


def make_target_entry(
    *,
    role: str,
    url: str | None,
    host_id: str = "redmine-host",
) -> TargetEntry:
    return TargetEntry(
        display_name=f"{role} instance",
        host_id=host_id,
        description=None,
        workspace_path="/opt/redmine-workspaces/" + role,
        url=url,
        image=None,
        target_image_tag=None,
        auth_delegation=role,
        file_path=None,
    )


def make_service(
    fallback_url: str | None = FALLBACK_URL,
    *,
    primary_url: str | None = PRIMARY_URL,
) -> tuple[RedmineAuthService, Mock, Mock]:
    targets = [make_target_entry(role="primary", url=primary_url, host_id="host-primary")]
    if fallback_url is not None:
        targets.append(make_target_entry(role="fallback", url=fallback_url, host_id="host-fallback"))
    session_store = Mock()
    session_store.issue.return_value = ("session-id-1", "signed-cookie-value")
    audit_logger = Mock()
    service = RedmineAuthService(targets, session_store, audit_logger)
    return service, session_store, audit_logger


@respx.mock
async def test_primary_success_does_not_call_fallback(redmine_admin_response: dict) -> None:
    """OPB-REQ-F0301: primary成功時はfallback側RedmineClientが呼ばれない"""
    fallback_route = respx.get(f"{FALLBACK_URL}/users/current.json")
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    service, _, _ = make_service(fallback_url=FALLBACK_URL)
    result = await service.login("admin_user", "password")
    assert result.status == "success"
    assert fallback_route.call_count == 0


@respx.mock
async def test_primary_unreachable_without_fallback_fails_immediately() -> None:
    """OPB-REQ-F0301: primary unreachableかつfallback未登録で即座に失敗する"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        side_effect=httpx.ConnectError("refused")
    )
    service, _, _ = make_service(fallback_url=None)
    result = await service.login("admin_user", "password")
    assert result.status == "AUTH_UNREACHABLE"


@respx.mock
async def test_primary_unreachable_fallback_success_logs_in(redmine_admin_response: dict) -> None:
    """OPB-REQ-F0301: primary unreachableかつfallback成功でログインが成立する"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        side_effect=httpx.ConnectError("refused")
    )
    respx.get(f"{FALLBACK_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    service, _, _ = make_service(fallback_url=FALLBACK_URL)
    result = await service.login("admin_user", "password")
    assert result.status == "success"


@respx.mock
async def test_primary_invalid_credentials_does_not_fallback(
    redmine_non_admin_response: dict,
) -> None:
    """OPB-REQ-F0302: primary invalid_credentials時はfallbackへフォールバックしない"""
    fallback_route = respx.get(f"{FALLBACK_URL}/users/current.json")
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_non_admin_response)
    )
    service, _, _ = make_service(fallback_url=FALLBACK_URL)
    result = await service.login("normal_user", "password")
    assert result.status == "AUTH_INVALID"
    assert fallback_route.call_count == 0


@respx.mock
async def test_success_issues_session_without_reverification(
    redmine_admin_response: dict,
) -> None:
    """OPB-REQ-F0303: ログイン成功時にセッションを発行し、以降のRedmine再検証を行わない"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    service, session_store, _ = make_service(fallback_url=None)
    result = await service.login("admin_user", "password")
    assert result.status == "success"
    # OPB-REQ-F0307（2026-09-04追加、19-DESIGN-header-and-auth-events.md参照）:
    # issue()へ委譲先インスタンスのdisplay_nameも渡す
    session_store.issue.assert_called_once_with("admin_user", "primary", "primary instance")


@respx.mock
async def test_success_result_carries_delegated_display_name(
    redmine_admin_response: dict,
) -> None:
    """OPB-REQ-F0307（2026-09-04追加、19-DESIGN-header-and-auth-events.md参照）:
    ログイン成功時、LoginResult.authed_byへ委譲先インスタンスのdisplay_nameが入る"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    service, _, _ = make_service(fallback_url=None)
    result = await service.login("admin_user", "password")
    assert result.status == "success"
    assert result.authed_by == "primary instance"


@respx.mock
async def test_success_records_audit_log(redmine_admin_response: dict) -> None:
    """OPB-REQ-F0304: ログイン成功時に認証ユーザー名・認証元（primary/fallback）を操作ログへ記録する"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    service, _, audit_logger = make_service(fallback_url=None)
    await service.login("admin_user", "password")
    audit_logger.log_login_success.assert_called_once_with("admin_user", "primary")


@respx.mock
async def test_both_unreachable_returns_auth_unreachable_within_timeout() -> None:
    """OPB-REQ-F0306: primary・fallback双方unreachableの場合、既定タイムアウト内にAUTH_UNREACHABLEを返す"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        side_effect=httpx.ConnectError("refused")
    )
    respx.get(f"{FALLBACK_URL}/users/current.json").mock(side_effect=httpx.ConnectError("refused"))
    service, _, _ = make_service(fallback_url=FALLBACK_URL)
    result = await service.login("admin_user", "password")
    assert result.status == "AUTH_UNREACHABLE"


async def test_primary_url_none_is_treated_as_unreachable() -> None:
    """防御的分岐: primary対象のurlがNone（想定外、レジストリ検証未実施等）の間は
    HTTP疎通を試みず、unreachable相当として扱う（fallback未登録なのでAUTH_UNREACHABLEになる）"""
    service, _, _ = make_service(primary_url=None, fallback_url=None)
    result = await service.login("admin_user", "password")
    assert result.status == "AUTH_UNREACHABLE"


@respx.mock
async def test_primary_url_none_falls_back_when_fallback_url_is_set(
    redmine_admin_response: dict,
) -> None:
    """OPB-REQ-F0301連携: primaryのurlがNoneでもfallbackのurlが設定されていればログインが成立する"""
    respx.get(f"{FALLBACK_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    service, _, _ = make_service(primary_url=None, fallback_url=FALLBACK_URL)
    result = await service.login("admin_user", "password")
    assert result.status == "success"


# ---- 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分 ----
#
# 14-DESIGN-event-monitoring.md「認証異常検知（opbase自身のログイン失敗）」節により、
# RedmineAuthServiceはLoginFailureTracker（events/auth_anomaly.py、OPB-REQ-F0519）を
# 保持し、ログイン失敗のたびにrecord_failure、成功のたびにrecord_successを呼ぶよう
# 拡張される。20-DESIGN-INTERNAL.mdはコンストラクタでの受け取り方法を明記していないため、
# 本ファイルでは既存の`audit_logger=default_audit_logger`と同様のオプショナル引数
# `login_failure_tracker=None`として渡せると仮定する（STEP4実装時に別のDI方式を採る場合は
# テスト側の修正が必要、本STEP3のRED状態は主にTypeErrorとして現れる想定）。
#
# 対応要件: OPB-REQ-F0519


@respx.mock
async def test_login_failure_calls_login_failure_tracker_record_failure_and_records_event(
    redmine_non_admin_response: dict,
) -> None:
    """OPB-REQ-F0519: ログイン失敗のたびにLoginFailureTracker.record_failureが呼ばれ、
    閾値到達時にイベントが記録される"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_non_admin_response)
    )
    tracker = Mock()
    tracker.record_failure = Mock(return_value=True)
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    service = RedmineAuthService(targets, session_store, login_failure_tracker=tracker)

    result = await service.login("normal_user", "password")

    assert result.status == "AUTH_INVALID"
    tracker.record_failure.assert_called_once()


@respx.mock
async def test_login_success_calls_login_failure_tracker_record_success(
    redmine_admin_response: dict,
) -> None:
    """OPB-REQ-F0519: ログイン成功時にLoginFailureTracker.record_successが呼ばれる"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    tracker = Mock()
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    session_store.issue.return_value = ("session-id-1", "signed-cookie-value")
    service = RedmineAuthService(targets, session_store, login_failure_tracker=tracker)

    result = await service.login("admin_user", "password")

    assert result.status == "success"
    tracker.record_success.assert_called_once()


# ---- ヘッダ領域の認証情報表示・アプリケーションタイトル設定・認証警告イベント拡張
# （19-DESIGN-header-and-auth-events.md参照）拡張分 ----
#
# ログイン成功・ログアウト・セッション切断検知の認証警告イベント記録（OPB-REQ-F0523）は
# いずれもRedmineAuthService内に集約する（設計判断、19-DESIGN 2節参照）。events_store（
# insert_event(event) -> intを持つダブル）はAsyncMockで代替する。
#
# 対応要件: OPB-REQ-F0307, F0409, F0523


@respx.mock
async def test_login_success_records_info_auth_event(redmine_admin_response: dict) -> None:
    """OPB-REQ-F0523: ログイン成功時、認証警告種別・info重要度のイベントが記録される"""
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    session_store.issue.return_value = ("session-id-1", "signed-cookie-value")
    events_store = Mock()
    events_store.insert_event = AsyncMock(return_value=1)
    service = RedmineAuthService(targets, session_store, events_store=events_store)

    result = await service.login("admin_user", "password")

    assert result.status == "success"
    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.INFO


async def test_login_success_does_not_record_event_when_events_store_unset(
    redmine_admin_response: dict,
) -> None:
    """OPB-REQ-F0523: events_store未指定時はイベント記録自体を行わない
    （既存のログイン失敗記録と同じ方針、例外も送出しないこと）"""
    with respx.mock:
        respx.get(f"{PRIMARY_URL}/users/current.json").mock(
            return_value=httpx.Response(200, json=redmine_admin_response)
        )
        service, _, _ = make_service(fallback_url=None)
        result = await service.login("admin_user", "password")
    assert result.status == "success"


async def test_logout_revokes_session_and_records_info_auth_event() -> None:
    """OPB-REQ-F0523: logout()がsession_store.revoke()を呼び、認証警告種別・info重要度の
    イベントを記録する"""
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    events_store = Mock()
    events_store.insert_event = AsyncMock(return_value=1)
    service = RedmineAuthService(targets, session_store, events_store=events_store)
    session = Session(
        session_id="session-id-1",
        username="admin_user",
        source="primary",
        issued_at=datetime.now(timezone.utc),
        delegated_display_name="primary instance",
    )

    await service.logout(session)

    session_store.revoke.assert_called_once_with("session-id-1")
    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.INFO


async def test_record_session_expired_records_warning_auth_event() -> None:
    """OPB-REQ-F0409, F0523: record_session_expired()が認証警告種別・warning重要度の
    イベントを記録する"""
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    events_store = Mock()
    events_store.insert_event = AsyncMock(return_value=1)
    service = RedmineAuthService(targets, session_store, events_store=events_store)

    await service.record_session_expired("stale-cookie-value-1")

    events_store.insert_event.assert_awaited_once()
    recorded_event = events_store.insert_event.await_args.args[0]
    assert recorded_event.event_type == EventType.AUTH
    assert recorded_event.severity == Severity.WARNING


async def test_record_session_expired_does_not_duplicate_for_same_cookie() -> None:
    """OPB-REQ-F0409: 同一cookie値からの2回目以降の呼び出しはイベントを重複記録しない
    （失効Cookieはブラウザから繰り返し送信され続けるため、19-DESIGN 2節参照）"""
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    events_store = Mock()
    events_store.insert_event = AsyncMock(return_value=1)
    service = RedmineAuthService(targets, session_store, events_store=events_store)

    await service.record_session_expired("stale-cookie-value-1")
    await service.record_session_expired("stale-cookie-value-1")
    await service.record_session_expired("stale-cookie-value-1")

    events_store.insert_event.assert_awaited_once()


async def test_record_session_expired_ignores_empty_cookie_value() -> None:
    """OPB-REQ-F0409: cookie値が空/Noneの場合は何も記録しない
    （直接叩かれた場合の無意味な記録を避ける、19-DESIGN 2節参照）"""
    targets = [make_target_entry(role="primary", url=PRIMARY_URL, host_id="host-primary")]
    session_store = Mock()
    events_store = Mock()
    events_store.insert_event = AsyncMock(return_value=1)
    service = RedmineAuthService(targets, session_store, events_store=events_store)

    await service.record_session_expired(None)
    await service.record_session_expired("")

    events_store.insert_event.assert_not_awaited()

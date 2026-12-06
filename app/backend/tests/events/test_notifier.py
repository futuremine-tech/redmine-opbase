"""events/notifier.py (`send_notification`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/notifier.py」参照)

「実装エージェントへの申し送り」により、実際のメール送信は行わず`smtplib.SMTP`をモックする
（実機確認は手動確認シナリオ7で行う）。`send_notification`自体は`recorder.record`から
`asyncio.create_task`+`asyncio.to_thread`で呼ばれる想定の**同期関数**である
（20-DESIGN-INTERNAL.md「#### events/notifier.py」備考参照）。

【インターフェース前提（STEP4実装者はレビューのこと）】

    def send_notification(event: Event, settings: SmtpSettings) -> None: ...

対応要件: OPB-REQ-F0011, F0522
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, Mock

import pytest

from opbase.events import notifier
from opbase.events.models import Event, EventType, Severity


class FakeSmtpSettings:
    def __init__(
        self,
        *,
        host: str = "smtp.example.com",
        port: int = 587,
        use_tls: bool = True,
        username: str | None = "smtp-user",
        password: str | None = "smtp-pass",
        from_address: str = "opbase@example.com",
        to_addresses: list[str] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self.username = username
        self.password = password
        self.from_address = from_address
        self.to_addresses = to_addresses or ["admin@example.com"]


def make_event() -> Event:
    return Event(
        id=1,
        occurred_at=datetime(2026, 8, 24, 10, 0, 0, tzinfo=timezone.utc),
        host_id="host-a",
        instance_key="primary",
        instance_display_name="本番Redmine",
        event_type=EventType.CONTAINER,
        severity=Severity.CRITICAL,
        message="コンテナが停止しました",
        detail="exit code 137",
    )


def make_mocked_smtp_class() -> tuple[MagicMock, MagicMock]:
    smtp_instance = MagicMock()
    smtp_class = MagicMock()
    smtp_class.return_value.__enter__ = Mock(return_value=smtp_instance)
    smtp_class.return_value.__exit__ = Mock(return_value=False)
    return smtp_class, smtp_instance


def test_normal_flow_connects_starttls_logs_in_and_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: 正常系でSMTP接続・STARTTLS・認証・送信が期待通りの引数で呼ばれる
    （smtplib.SMTPをモック）"""
    smtp_class, smtp_instance = make_mocked_smtp_class()
    monkeypatch.setattr("opbase.events.notifier.smtplib.SMTP", smtp_class)

    settings = FakeSmtpSettings()
    notifier.send_notification(make_event(), settings)

    smtp_class.assert_called_once_with(settings.host, settings.port)
    smtp_instance.starttls.assert_called_once()
    smtp_instance.login.assert_called_once_with(settings.username, settings.password)
    smtp_instance.send_message.assert_called_once()


def test_use_tls_false_skips_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: use_tls=Falseの場合、starttls()が呼ばれない"""
    smtp_class, smtp_instance = make_mocked_smtp_class()
    monkeypatch.setattr("opbase.events.notifier.smtplib.SMTP", smtp_class)

    settings = FakeSmtpSettings(use_tls=False)
    notifier.send_notification(make_event(), settings)

    smtp_instance.starttls.assert_not_called()


def test_username_unset_skips_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: username未設定の場合、login()が呼ばれない"""
    smtp_class, smtp_instance = make_mocked_smtp_class()
    monkeypatch.setattr("opbase.events.notifier.smtplib.SMTP", smtp_class)

    settings = FakeSmtpSettings(username=None, password=None)
    notifier.send_notification(make_event(), settings)

    smtp_instance.login.assert_not_called()


def test_smtp_connection_exception_is_not_propagated(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: SMTP接続が例外を送出しても、send_notification自体は
    例外を伝播させない（ログ出力のみ）"""
    smtp_class = MagicMock(side_effect=OSError("connection refused"))
    monkeypatch.setattr("opbase.events.notifier.smtplib.SMTP", smtp_class)

    # 例外が送出されないことそのものが検証内容
    notifier.send_notification(make_event(), FakeSmtpSettings())


def test_message_contains_event_details(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: 件名・本文にイベントの発生日時・発生インスタンス・イベント種別・
    重要度・イベント内容が含まれる"""
    smtp_class, smtp_instance = make_mocked_smtp_class()
    monkeypatch.setattr("opbase.events.notifier.smtplib.SMTP", smtp_class)

    event = make_event()
    notifier.send_notification(event, FakeSmtpSettings())

    sent_message = smtp_instance.send_message.call_args.args[0]
    full_text = str(sent_message)
    assert "2026-08-24" in full_text
    assert event.instance_display_name in full_text
    assert event.event_type.value in full_text
    assert event.severity.value in full_text
    assert event.message in full_text

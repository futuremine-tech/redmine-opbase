"""events/recorder.py (`record`) の単体テスト (20-DESIGN-INTERNAL.md「#### events/recorder.py」参照)

【インターフェース前提（STEP4実装者はレビューのこと）】

    async def record(event: Event, store, notifier_settings) -> int: ...

`store.insert_event(event)`を呼びidを返す。`event.severity == Severity.CRITICAL`かつ
`notifier_settings`がNoneでない場合、`notifier.send_notification`を
`asyncio.create_task()`で起動する（fire-and-forget）。

対応要件: OPB-REQ-F0011, F0522
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity


def make_event(severity: Severity) -> Event:
    return Event(
        id=None,
        occurred_at=datetime.now(timezone.utc),
        host_id="host-a",
        instance_key="primary",
        instance_display_name="本番Redmine",
        event_type=EventType.CONTAINER,
        severity=severity,
        message="container stopped",
        detail=None,
    )


async def test_critical_with_smtp_settings_starts_notifier_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0522: severity=criticalかつSMTP設定ありの場合、
    notifier.send_notificationが非同期起動される（asyncio.create_taskの呼び出しを
    モックで検証）"""
    store = Mock()
    store.insert_event = AsyncMock(return_value=42)
    create_task_mock = Mock()
    monkeypatch.setattr("opbase.events.recorder.asyncio.create_task", create_task_mock)
    notifier_settings = Mock()

    result = await recorder.record(make_event(Severity.CRITICAL), store, notifier_settings)

    assert result == 42
    create_task_mock.assert_called_once()


async def test_warning_severity_does_not_start_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0522: severity=warningの場合はnotifierが呼ばれない"""
    store = Mock()
    store.insert_event = AsyncMock(return_value=1)
    create_task_mock = Mock()
    monkeypatch.setattr("opbase.events.recorder.asyncio.create_task", create_task_mock)

    await recorder.record(make_event(Severity.WARNING), store, Mock())

    create_task_mock.assert_not_called()


async def test_info_severity_does_not_start_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0522: severity=infoの場合はnotifierが呼ばれない"""
    store = Mock()
    store.insert_event = AsyncMock(return_value=1)
    create_task_mock = Mock()
    monkeypatch.setattr("opbase.events.recorder.asyncio.create_task", create_task_mock)

    await recorder.record(make_event(Severity.INFO), store, Mock())

    create_task_mock.assert_not_called()


async def test_critical_without_smtp_settings_does_not_start_notifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0522: SMTP未設定（notifier_settings=None）の場合、severity=criticalでも
    notifierが呼ばれない"""
    store = Mock()
    store.insert_event = AsyncMock(return_value=1)
    create_task_mock = Mock()
    monkeypatch.setattr("opbase.events.recorder.asyncio.create_task", create_task_mock)

    await recorder.record(make_event(Severity.CRITICAL), store, None)

    create_task_mock.assert_not_called()


async def test_record_always_calls_insert_event_and_returns_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """recordは常にstore.insert_eventを呼びidを返す（通知の成否に関わらず）"""
    store = Mock()
    store.insert_event = AsyncMock(return_value=7)
    monkeypatch.setattr("opbase.events.recorder.asyncio.create_task", Mock())

    result = await recorder.record(make_event(Severity.CRITICAL), store, Mock())

    store.insert_event.assert_awaited_once()
    assert result == 7

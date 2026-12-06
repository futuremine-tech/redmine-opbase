"""events/monitoring_error.py の単体テスト
(20-DESIGN-INTERNAL.md「#### events/monitoring_error.py」参照)

【インターフェース前提（STEP4実装者はレビューのこと）】

    async def record_agent_request_outcome(
        host_id: str, ok: bool, reason: str | None, store,
    ) -> None: ...

対応要件: OPB-REQ-F0607
"""
from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from opbase.events import monitoring_error
from opbase.events.models import EventType, Severity


def make_store(states: dict | None = None) -> Mock:
    states = dict(states or {})
    store = Mock()
    store.get_event_state = AsyncMock(side_effect=lambda key: states.get(key))

    async def _set(key, value):
        states[key] = value

    store.set_event_state = AsyncMock(side_effect=_set)
    return store


async def test_normal_to_abnormal_transition_records_warning_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0607: 正常→異常の遷移でのみmonitoring_error（warning）イベントが記録される"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_agent_request_outcome("host-a", False, "timeout", store)

    record_mock.assert_awaited_once()
    event = record_mock.await_args.args[0]
    assert event.event_type == EventType.MONITORING_ERROR
    assert event.severity == Severity.WARNING


async def test_continued_abnormal_state_does_not_duplicate_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0607: 異常が継続している間は重複記録されない"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_agent_request_outcome("host-a", False, "timeout", store)
    await monitoring_error.record_agent_request_outcome("host-a", False, "timeout", store)
    await monitoring_error.record_agent_request_outcome("host-a", False, "timeout", store)

    assert record_mock.await_count == 1


async def test_abnormal_to_normal_transition_records_recovery_info_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0607: 異常→正常の遷移で復旧infoイベントが記録される"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_agent_request_outcome("host-a", False, "timeout", store)
    record_mock.reset_mock()

    await monitoring_error.record_agent_request_outcome("host-a", True, None, store)

    record_mock.assert_awaited_once()
    event = record_mock.await_args.args[0]
    assert event.event_type == EventType.MONITORING_ERROR
    assert event.severity == Severity.INFO


async def test_continued_normal_state_does_not_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """正常が継続している間（正常→正常の遷移）は記録されない"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_agent_request_outcome("host-a", True, None, store)

    record_mock.assert_not_awaited()

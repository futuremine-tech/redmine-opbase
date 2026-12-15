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


# ---- 認証コンポーネントの疎通（1I-DESIGN-pam-authentication.md 5.10節、OPB-REQ-F0633） ----


async def test_auth_component_unreachable_records_warning_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0633: 正常→異常でwarningを1回だけ記録し、異常の継続中は重複記録しない"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_auth_component_outcome(False, "connection refused", store)
    await monitoring_error.record_auth_component_outcome(False, "connection refused", store)

    record_mock.assert_awaited_once()
    event = record_mock.await_args.args[0]
    assert event.event_type == EventType.MONITORING_ERROR
    assert event.severity == Severity.WARNING
    assert event.host_id is None
    assert "認証コンポーネント" in event.message
    assert "connection refused" in event.message
    store.set_event_state.assert_awaited_with("monitoring:auth-component", {"abnormal": True})


async def test_auth_component_recovery_records_info(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0633: 異常→正常で復旧（info）を記録する"""
    store = make_store({"monitoring:auth-component": {"abnormal": True}})
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_auth_component_outcome(True, None, store)

    record_mock.assert_awaited_once()
    event = record_mock.await_args.args[0]
    assert event.event_type == EventType.MONITORING_ERROR
    assert event.severity == Severity.INFO
    assert "復旧" in event.message


async def test_auth_component_continued_normal_does_not_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0633: 正常の継続中は記録しない"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_auth_component_outcome(True, None, store)

    record_mock.assert_not_awaited()


async def test_auth_component_abnormal_persisted_before_restart_is_not_duplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0633（境界値）: app再起動前から異常が続いている（状態が保持済み）場合は記録しない"""
    store = make_store({"monitoring:auth-component": {"abnormal": True}})
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_auth_component_outcome(False, "connection refused", store)

    record_mock.assert_not_awaited()


async def test_auth_component_state_is_independent_from_agent_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0633: agentホストの監視状態とは別の状態キーで管理する"""
    store = make_store({"monitoring:host-a": {"abnormal": True}})
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_auth_component_outcome(False, "timeout", store)

    record_mock.assert_awaited_once()


async def test_auth_component_detail_is_recorded_separately_from_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0633: メッセージには日本語の理由を、詳細欄には例外の内容を記録する"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.monitoring_error.recorder.record", record_mock)

    await monitoring_error.record_auth_component_outcome(
        False, "待ち受けが見つかりません", store, detail="ConnectError: [Errno 2] No such file"
    )

    event = record_mock.await_args.args[0]
    assert event.message == "認証コンポーネントに接続できません（待ち受けが見つかりません）"
    assert event.detail == "ConnectError: [Errno 2] No such file"

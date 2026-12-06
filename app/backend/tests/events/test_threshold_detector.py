"""events/threshold_detector.py (`evaluate_host`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/threshold_detector.py」参照)

【インターフェース前提（20-DESIGN-INTERNAL.md、STEP4実装者はレビューのこと）】

    async def evaluate_host(host_id: str, metrics, thresholds: Thresholds, store) -> None: ...

`metrics`はデータモデル表（20-DESIGN-INTERNAL.md「データモデル」節、`HostMetrics`行）に
従い`cpu_pct`/`mem_pct`/`disk_pct`のfloat属性を持つオブジェクトとして扱う（本ファイルでは
`types.SimpleNamespace`で代替する）。`store`は`event_states`
（"threshold:{host_id}:cpu"等）へアクセスするダックタイピングオブジェクトとして
AsyncMockで代替する（test_store.pyでの「store.py関数は非同期」という判断を踏襲）。

対応要件: OPB-REQ-F0010, F0517
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.events import threshold_detector
from opbase.events.models import EventType, Severity
from opbase.events.thresholds import Thresholds


def make_metrics(*, cpu_pct: float = 10.0, mem_pct: float = 10.0, disk_pct: float = 10.0):
    return SimpleNamespace(cpu_pct=cpu_pct, mem_pct=mem_pct, disk_pct=disk_pct)


def make_store(states: dict | None = None) -> Mock:
    states = dict(states or {})
    store = Mock()
    store.get_event_state = AsyncMock(side_effect=lambda key: states.get(key))

    async def _set(key, value):
        states[key] = value

    store.set_event_state = AsyncMock(side_effect=_set)
    return store


def resource_threshold_events(record_mock: AsyncMock) -> list:
    return [
        call.args[0]
        for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.RESOURCE_THRESHOLD
    ]


async def test_cpu_first_overage_records_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0517: CPU95%超過1回目でwarningイベントが1件記録される"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)

    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=96.0), Thresholds(), store)

    events = resource_threshold_events(record_mock)
    assert len(events) == 1
    assert events[0].severity == Severity.WARNING


async def test_cpu_third_consecutive_overage_records_critical_not_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0517: CPU95%超過が3回連続するとcriticalイベントが記録される
    （1・2回目では記録されない）"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)
    thresholds = Thresholds()

    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=96.0), thresholds, store)
    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=96.0), thresholds, store)
    severities_so_far = [event.severity for event in resource_threshold_events(record_mock)]
    assert Severity.CRITICAL not in severities_so_far

    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=96.0), thresholds, store)

    severities = [event.severity for event in resource_threshold_events(record_mock)]
    assert Severity.CRITICAL in severities


async def test_cpu_overage_streak_does_not_duplicate_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0517: CPU95%超過streak継続中はwarning/criticalいずれも重複記録されない"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)
    thresholds = Thresholds()

    for _ in range(5):
        await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=96.0), thresholds, store)

    events = resource_threshold_events(record_mock)
    # streak==1で1件(warning)、streak==3で1件(critical)の合計2件のみ
    assert len(events) == 2


async def test_cpu_recovery_records_info_event_only_when_previously_abnormal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0517: CPUが95%以下に戻ると復旧infoイベントが記録される
    （直前がwarning/criticalの場合のみ）"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)
    thresholds = Thresholds()

    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=96.0), thresholds, store)
    record_mock.reset_mock()

    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=10.0), thresholds, store)

    events = resource_threshold_events(record_mock)
    assert len(events) == 1
    assert events[0].severity == Severity.INFO


async def test_cpu_recovery_from_normal_does_not_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """正常のまま（levelが一度もwarning/criticalになっていない）場合は復旧イベントも
    記録されない"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)

    await threshold_detector.evaluate_host("host-a", make_metrics(cpu_pct=10.0), Thresholds(), store)

    record_mock.assert_not_awaited()


@pytest.mark.parametrize(
    ("pct", "expected_severity"),
    [(86.0, Severity.WARNING), (96.0, Severity.CRITICAL)],
)
async def test_memory_single_sample_threshold_judgement(
    monkeypatch: pytest.MonkeyPatch, pct: float, expected_severity: Severity
) -> None:
    """OPB-REQ-F0517: メモリ85%/95%の単一サンプル判定が正しく機能する"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)

    await threshold_detector.evaluate_host("host-a", make_metrics(mem_pct=pct), Thresholds(), store)

    events = resource_threshold_events(record_mock)
    assert len(events) == 1
    assert events[0].severity == expected_severity


@pytest.mark.parametrize(
    ("pct", "expected_severity"),
    [(81.0, Severity.WARNING), (91.0, Severity.CRITICAL)],
)
async def test_disk_single_sample_threshold_judgement(
    monkeypatch: pytest.MonkeyPatch, pct: float, expected_severity: Severity
) -> None:
    """OPB-REQ-F0517: ディスク80%/90%の単一サンプル判定が正しく機能する"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)

    await threshold_detector.evaluate_host("host-a", make_metrics(disk_pct=pct), Thresholds(), store)

    events = resource_threshold_events(record_mock)
    assert len(events) == 1
    assert events[0].severity == expected_severity


async def test_memory_and_disk_recovery_records_info_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0517: メモリ・ディスクも正常範囲へ戻ると復旧infoイベントが記録される"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)
    thresholds = Thresholds()

    await threshold_detector.evaluate_host(
        "host-a", make_metrics(mem_pct=90.0, disk_pct=85.0), thresholds, store
    )
    record_mock.reset_mock()

    await threshold_detector.evaluate_host(
        "host-a", make_metrics(mem_pct=10.0, disk_pct=10.0), thresholds, store
    )

    events = [call.args[0] for call in record_mock.await_args_list]
    assert any(event.severity == Severity.INFO for event in events)


async def test_custom_thresholds_argument_is_actually_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0010: 引数で渡したThresholds（デフォルト以外の値）が実際の判定に使われる"""
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.threshold_detector.recorder.record", record_mock)
    custom_thresholds = Thresholds(cpu_warning_pct=50, cpu_critical_streak=1)

    # 既定値(95%)未満だが、カスタムしきい値(50%)は超過している値
    await threshold_detector.evaluate_host(
        "host-a", make_metrics(cpu_pct=60.0), custom_thresholds, store
    )

    events = resource_threshold_events(record_mock)
    assert len(events) == 1
    # cpu_critical_streak=1のため初回超過で即critical
    assert events[0].severity == Severity.CRITICAL

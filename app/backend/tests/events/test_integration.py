"""結合テスト: 運用イベント監視機能のend-to-endフロー
(20-DESIGN-INTERNAL.md「結合テスト（pytest + FastAPI TestClient/WebSocket）」節参照)

いずれも`opbase.events.store`の実体（一時DBファイル、`init_db`で初期化）を使い、
モジュール間の実際の結合を確認する。agent_hub・smtplib等の外部境界のみモックする
（`opbase.targets.state_cache.py`の`test_targets_integration.py`と異なり、実websocket
接続やuvicornは使わず、`log_detector.run_cycle_once`/`threshold_detector.evaluate_host`/
`recorder.record`を直接呼び出す形で結合を確認する。20-DESIGN-INTERNAL.mdのチェックリストは
「モックagentが応答→検知処理→GET /api/eventsで確認」という粒度のみを要求しており、
実WebSocket接続までは要求していないと判断した）。

対応要件: OPB-REQ-F0517, F0522, F0606
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.events import log_detector, recorder, store, threshold_detector
from opbase.events.models import Event, EventType, Severity
from opbase.events.routes import create_router
from opbase.events.thresholds import Thresholds
from opbase.targets.registry import TargetEntry


@pytest.fixture(autouse=True)
def _init_events_db(tmp_path: Path) -> None:
    store.init_db(str(tmp_path / "events.db"))


def make_events_client() -> TestClient:
    session_store = Mock()
    session_store.verify.return_value = Mock()
    app = FastAPI()
    app.include_router(create_router(session_store))
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "dummy-signed-cookie")
    return client


def make_entry(host_id: str = "host-a", instance_key: str = "primary") -> TargetEntry:
    return TargetEntry(
        display_name=f"{instance_key} instance",
        host_id=host_id,
        description=None,
        workspace_path=f"/opt/redmine-workspaces/{instance_key}",
        url="https://already.example.com",
        image="futuremine/redmine:6.0.3",
        auth_delegation=None,
        file_path=Path(f"/opbase-targets.d/{instance_key}.yml"),
    )


async def test_mock_agent_log_check_flows_through_to_events_api(
    log_check_result_anomaly: dict,
) -> None:
    """OPB-REQ-F0606: モックagentがlog_check_requestに応答 -> log_detector.run_cycle_once
    -> GET /api/eventsで新規イベントが確認できる一連の流れ"""
    entry = make_entry()
    agent_hub = Mock()
    agent_hub.request_log_check = AsyncMock(
        return_value=Mock(ok=True, data=log_check_result_anomaly)
    )
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)

    await log_detector.run_cycle_once(agent_hub, {"host-a": [entry]}, ignore_store, store, [], None)

    client = make_events_client()
    response = client.get("/api/events")
    assert response.status_code == 200
    body = response.json()
    assert len(body) >= 1


async def test_host_metrics_update_flows_through_threshold_detector_to_events_api(
    host_metrics_over_threshold: dict,
) -> None:
    """OPB-REQ-F0517: host_metrics_cache更新 -> threshold_detector.evaluate_host
    -> GET /api/eventsで反映される一連の流れ"""
    metrics = SimpleNamespace(
        cpu_pct=host_metrics_over_threshold["cpu_pct"],
        mem_pct=host_metrics_over_threshold["mem_pct"],
        disk_pct=host_metrics_over_threshold["disk_pct"],
    )

    await threshold_detector.evaluate_host("host-a", metrics, Thresholds(), store)

    client = make_events_client()
    response = client.get("/api/events", params={"host": "host-a"})
    assert response.status_code == 200
    body = response.json()
    assert len(body) >= 1


async def test_critical_event_recording_triggers_notifier_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0522: critical重要度のイベントが記録される一連の流れで、
    notifier.send_notificationが呼ばれることを確認する（recorder.record経由、
    smtplibはモック）"""
    send_notification_mock = Mock()
    monkeypatch.setattr("opbase.events.notifier.smtplib.SMTP", Mock())
    monkeypatch.setattr(
        "opbase.events.recorder.notifier.send_notification", send_notification_mock
    )

    event = Event(
        id=None,
        occurred_at=datetime.now(timezone.utc),
        host_id="host-a",
        instance_key="primary",
        instance_display_name="本番Redmine",
        event_type=EventType.PROCESS,
        severity=Severity.CRITICAL,
        message="dockerdが停止しました",
        detail=None,
    )
    notifier_settings = Mock()

    await recorder.record(event, store, notifier_settings)
    await asyncio.sleep(0)  # asyncio.create_taskで起動されたfire-and-forgetタスクを進める

    send_notification_mock.assert_called_once()

"""AuthHealthMonitor の単体テスト（1I-DESIGN-pam-authentication.md 5.9節）

疎通確認（`auth_component_client.check_health`）とイベント記録
（`monitoring_error.record_auth_component_outcome`）はそれぞれ別のテストで実物を検証して
いるため、ここではAsyncMockに差し替え、AuthHealthMonitorの受け渡しとループの継続のみを検証する。

対応要件: OPB-REQ-F0633
"""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.auth import auth_component_client, health_monitor
from opbase.auth.auth_component_client import HealthStatus
from opbase.auth.health_monitor import AuthHealthMonitor
from opbase.events import monitoring_error

SOCKET_PATH = "/run/opbase-auth/auth.sock"


@pytest.fixture
def check_health_mock(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock(return_value=HealthStatus(ok=True))
    monkeypatch.setattr(auth_component_client, "check_health", mock)
    return mock


@pytest.fixture
def record_mock(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(monitoring_error, "record_auth_component_outcome", mock)
    return mock


def test_default_interval_is_30_seconds() -> None:
    """OPB-REQ-F0633: 既定の確認間隔は30秒"""
    assert health_monitor.DEFAULT_INTERVAL_SECONDS == 30.0


async def test_check_once_passes_healthy_result(
    check_health_mock: AsyncMock, record_mock: AsyncMock
) -> None:
    """OPB-REQ-F0633: 正常の結果をそのまま記録判定へ渡す"""
    store = Mock()
    monitor = AuthHealthMonitor(SOCKET_PATH, store)

    await monitor.check_once()

    check_health_mock.assert_awaited_once_with(SOCKET_PATH)
    record_mock.assert_awaited_once_with(True, None, store, detail=None)


async def test_check_once_passes_unhealthy_result_with_reason(
    check_health_mock: AsyncMock, record_mock: AsyncMock
) -> None:
    """OPB-REQ-F0633: 異常の結果と理由を記録判定へ渡す"""
    check_health_mock.return_value = HealthStatus(
        ok=False, reason="接続を受け付けていません", detail="ConnectError: [Errno 111]"
    )
    store = Mock()
    monitor = AuthHealthMonitor(SOCKET_PATH, store)

    await monitor.check_once()

    record_mock.assert_awaited_once_with(
        False, "接続を受け付けていません", store, detail="ConnectError: [Errno 111]"
    )


async def test_run_forever_continues_after_unexpected_exception(
    check_health_mock: AsyncMock, record_mock: AsyncMock
) -> None:
    """OPB-REQ-F0633: 確認中の予期しない例外でループを止めない"""
    check_health_mock.side_effect = [RuntimeError("boom"), HealthStatus(ok=True), HealthStatus(ok=True)]
    monitor = AuthHealthMonitor(SOCKET_PATH, Mock(), interval_seconds=0.01)

    task = asyncio.create_task(monitor.run_forever())
    for _ in range(100):
        await asyncio.sleep(0.01)
        if check_health_mock.await_count >= 3:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert check_health_mock.await_count >= 3
    assert record_mock.await_count >= 2


async def test_check_once_logs_only_when_state_changes(
    check_health_mock: AsyncMock, record_mock: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """OPB-REQ-F0633: 正常・異常が変わったときだけappのログへ出す（異常はWARNINGで理由と詳細）"""
    caplog.set_level(logging.INFO, logger="opbase.auth.health_monitor")
    unhealthy = HealthStatus(ok=False, reason="待ち受けが見つかりません", detail="ConnectError: [Errno 2]")
    monitor = AuthHealthMonitor(SOCKET_PATH, Mock())

    check_health_mock.return_value = unhealthy
    await monitor.check_once()
    await monitor.check_once()
    check_health_mock.return_value = HealthStatus(ok=True)
    await monitor.check_once()
    await monitor.check_once()

    records = [r for r in caplog.records if r.name == "opbase.auth.health_monitor"]
    assert [r.levelno for r in records] == [logging.WARNING, logging.INFO]
    assert "待ち受けが見つかりません" in records[0].getMessage()
    assert "ConnectError: [Errno 2]" in records[0].getMessage()

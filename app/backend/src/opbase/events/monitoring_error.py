"""agent疎通・情報収集失敗のエッジトリガー検知・復旧イベント
(20-DESIGN-INTERNAL.md「#### events/monitoring_error.py」参照)

対応要件: OPB-REQ-F0607
"""
from __future__ import annotations

from datetime import datetime, timezone

from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity

_STATE_KEY_PREFIX = "monitoring"


async def record_agent_request_outcome(
    host_id: str, ok: bool, reason: str | None, store
) -> None:
    """`event_states`の`monitoring:{host_id}`と前回状態を比較し、正常→異常／異常→正常の
    エッジでのみ`recorder.record()`する。"""
    state_key = f"{_STATE_KEY_PREFIX}:{host_id}"
    previous = await store.get_event_state(state_key)
    was_abnormal = bool(previous and previous.get("abnormal"))

    if was_abnormal == (not ok):
        # 状態に変化なし（正常→正常 or 異常継続）は記録しない
        return

    await store.set_event_state(state_key, {"abnormal": not ok})

    if not ok:
        message = f"host {host_id}: 監視通信に失敗しました"
        if reason:
            message += f"（{reason}）"
        event = Event(
            id=None,
            occurred_at=datetime.now(timezone.utc),
            host_id=host_id,
            instance_key=None,
            instance_display_name=None,
            event_type=EventType.MONITORING_ERROR,
            severity=Severity.WARNING,
            message=message,
            detail=reason,
        )
    else:
        event = Event(
            id=None,
            occurred_at=datetime.now(timezone.utc),
            host_id=host_id,
            instance_key=None,
            instance_display_name=None,
            event_type=EventType.MONITORING_ERROR,
            severity=Severity.INFO,
            message=f"host {host_id}: 監視通信が復旧しました",
            detail=None,
        )

    await recorder.record(event, store, None)

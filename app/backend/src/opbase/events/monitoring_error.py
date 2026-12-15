"""監視通信・認証コンポーネントへの疎通失敗のエッジトリガー検知・復旧イベント
(20-DESIGN-INTERNAL.md「#### events/monitoring_error.py」、
1I-DESIGN-pam-authentication.md 5.10節参照)

`event_states`に保持した前回状態と比較し、正常→異常／異常→正常のエッジでのみ記録する。
状態はevents.dbに保持するため、app再起動前から異常が続いている場合は重複して記録しない。

対応要件: OPB-REQ-F0607, OPB-REQ-F0633
"""
from __future__ import annotations

from datetime import datetime, timezone

from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity

_STATE_KEY_PREFIX = "monitoring"
_AUTH_COMPONENT_STATE_KEY = f"{_STATE_KEY_PREFIX}:auth-component"


async def record_agent_request_outcome(
    host_id: str, ok: bool, reason: str | None, store
) -> None:
    """agentとの監視通信の結果を記録する（状態キー`monitoring:{host_id}`）。"""
    failure_message = f"host {host_id}: 監視通信に失敗しました"
    if reason:
        failure_message += f"（{reason}）"
    await _record_edge(
        state_key=f"{_STATE_KEY_PREFIX}:{host_id}",
        host_id=host_id,
        ok=ok,
        reason=reason,
        failure_message=failure_message,
        recovery_message=f"host {host_id}: 監視通信が復旧しました",
        store=store,
    )


async def record_auth_component_outcome(
    ok: bool, reason: str | None, store, detail: str | None = None
) -> None:
    """認証コンポーネントへの疎通確認の結果を記録する（状態キー`monitoring:auth-component`）。
    メッセージには運用者向けの理由を、イベントの詳細欄には`detail`（例外の内容。未指定時は
    `reason`）を記録する。"""
    failure_message = "認証コンポーネントに接続できません"
    if reason:
        failure_message += f"（{reason}）"
    await _record_edge(
        state_key=_AUTH_COMPONENT_STATE_KEY,
        host_id=None,
        ok=ok,
        reason=reason,
        failure_message=failure_message,
        recovery_message="認証コンポーネントへの接続が復旧しました",
        store=store,
        detail=detail,
    )


async def _record_edge(
    *,
    state_key: str,
    host_id: str | None,
    ok: bool,
    reason: str | None,
    failure_message: str,
    recovery_message: str,
    store,
    detail: str | None = None,
) -> None:
    previous = await store.get_event_state(state_key)
    was_abnormal = bool(previous and previous.get("abnormal"))

    if was_abnormal == (not ok):
        # 状態に変化なし（正常→正常 or 異常継続）は記録しない
        return

    await store.set_event_state(state_key, {"abnormal": not ok})

    event = Event(
        id=None,
        occurred_at=datetime.now(timezone.utc),
        host_id=host_id,
        instance_key=None,
        instance_display_name=None,
        event_type=EventType.MONITORING_ERROR,
        severity=Severity.WARNING if not ok else Severity.INFO,
        message=failure_message if not ok else recovery_message,
        detail=(detail or reason) if not ok else None,
    )
    await recorder.record(event, store, None)

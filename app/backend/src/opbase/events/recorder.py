"""全検知の共通記録経路: `record(event)` (20-DESIGN-INTERNAL.md「#### events/recorder.py」参照)

`store.insert_event(event)`を呼びidを返す。`event.severity == Severity.CRITICAL`かつ
`notifier_settings`がNoneでない場合、`notifier.send_notification`を`asyncio.create_task()`で
起動する（fire-and-forget、戻り値を待たない）。「記録」と「通知するかどうかの判断」を
検知ロジックから分離するための共通経路（2026-08-24追加）。

対応要件: OPB-REQ-F0011, F0522
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from opbase.events import notifier
from opbase.events.models import Severity

if TYPE_CHECKING:
    from opbase.events.models import Event

logger = logging.getLogger(__name__)


async def _notify_task(event: Event, settings) -> None:
    try:
        await asyncio.to_thread(notifier.send_notification, event, settings)
    except Exception:  # noqa: BLE001 - fire-and-forgetタスクの例外でループを乱さない
        logger.exception("events.recorder: notifier task failed (event_id=%s)", event.id)


async def record(event: Event, store, notifier_settings) -> int:
    event_id = await store.insert_event(event)
    if event.severity == Severity.CRITICAL and notifier_settings is not None:
        asyncio.create_task(_notify_task(event, notifier_settings))
    return event_id

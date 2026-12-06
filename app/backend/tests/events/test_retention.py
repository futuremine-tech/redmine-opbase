"""events/retention.py の単体テスト (20-DESIGN-INTERNAL.md「#### events/retention.py」参照)

既存StateCacheService.run_foreverと同じ方針（tests/test_state_cache.pyの
test_run_forever_continues_after_unexpected_exception_in_cycle参照）で、実時間30秒を
待たず、極小intervalでタスクを起動し短時間待ってからキャンセルする形でテストする。

【インターフェース前提（STEP4実装者はレビューのこと）】

    async def run_forever(retention_days: int, store, interval_seconds: float = 86400.0) -> None: ...

対応要件: OPB-REQ-F0007
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

from opbase.events import retention


async def test_run_forever_calls_delete_older_than_immediately_on_start() -> None:
    """OPB-REQ-F0007: run_forever起動直後にdelete_older_thanが1回呼ばれる
    （ループ本体は独立関数へ切り出しテストする、既存StateCacheServiceと同じ方針）"""
    store = Mock()
    store.delete_older_than = AsyncMock(return_value=0)

    task = asyncio.ensure_future(retention.run_forever(90, store, interval_seconds=999.0))
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert store.delete_older_than.await_count >= 1


async def test_run_forever_computes_cutoff_from_retention_days() -> None:
    """delete_older_thanへ渡されるcutoffが、現在時刻からretention_days日前であること"""
    store = Mock()
    store.delete_older_than = AsyncMock(return_value=0)

    task = asyncio.ensure_future(retention.run_forever(90, store, interval_seconds=999.0))
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    assert store.delete_older_than.await_count >= 1
    cutoff = store.delete_older_than.await_args.args[0]
    expected = datetime.now(timezone.utc) - timedelta(days=90)
    assert abs((expected - cutoff).total_seconds()) < 10

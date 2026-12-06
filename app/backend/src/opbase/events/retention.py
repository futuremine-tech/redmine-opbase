"""イベント保持期間クリーンアップの日次バックグラウンドタスク
(20-DESIGN-INTERNAL.md「#### events/retention.py」参照)

対応要件: OPB-REQ-F0007
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)


async def run_forever(retention_days: int, store, interval_seconds: float = 86400.0) -> None:
    """起動直後に1回、以後`interval_seconds`ごとに`store.delete_older_than`を呼ぶ
    無期限ループ。"""
    while True:
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
            deleted = await store.delete_older_than(cutoff)
            logger.info("events.retention: deleted %d event(s) older than %s", deleted, cutoff)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - サイクル中の例外でループを止めない
            logger.exception("events.retention: cleanup cycle failed, will retry")
        await asyncio.sleep(interval_seconds)

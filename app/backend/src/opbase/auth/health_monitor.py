"""AuthHealthMonitor: 認証コンポーネントの定期的な疎通確認
(1I-DESIGN-pam-authentication.md 5.9節参照)

opbase（appコンテナ）が実際に使う経路（バインドマウントしたUDS）で`GET /health`を確認し、
疎通の変化を監視エラー・復旧イベントとして記録する。ダミーの認証は行わない。

対応要件: OPB-REQ-F0633
"""
from __future__ import annotations

import asyncio
import logging

from opbase.auth import auth_component_client
from opbase.events import monitoring_error

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 30.0


class AuthHealthMonitor:
    def __init__(
        self, socket_path: str, events_store, interval_seconds: float = DEFAULT_INTERVAL_SECONDS
    ) -> None:
        self._socket_path = socket_path
        self._events_store = events_store
        self._interval_seconds = interval_seconds
        # appのログへの出力を状態の変化時だけにするための、前回の確認結果（起動直後はNone）
        self._last_ok: bool | None = None

    async def check_once(self) -> None:
        status = await auth_component_client.check_health(self._socket_path)
        if status.ok != self._last_ok:
            if status.ok:
                if self._last_ok is not None:
                    logger.info("auth component is reachable again")
            else:
                logger.warning(
                    "auth component is unreachable: %s (%s)", status.reason, status.detail
                )
            self._last_ok = status.ok
        await monitoring_error.record_auth_component_outcome(
            status.ok, status.reason, self._events_store, detail=status.detail
        )

    async def run_forever(self) -> None:
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 監視ループはappプロセスが動作する限り継続する
                logger.exception("auth.health_monitor: unexpected error while checking")
            await asyncio.sleep(self._interval_seconds)

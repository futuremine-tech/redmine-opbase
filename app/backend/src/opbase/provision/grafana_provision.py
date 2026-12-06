"""GrafanaProvisionService: provisionフロー全体の統括（冪等性判定含む）
(20-DESIGN-INTERNAL.md参照)

対応要件: OPB-REQ-F0200〜OPB-REQ-F0203
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from opbase.provision.state import ProvisionState

HEALTH_CHECK_MAX_ATTEMPTS = 3
HEALTH_CHECK_RETRY_DELAY_SECONDS = 0.1


class GrafanaProvisionUnavailableError(RuntimeError):
    """grafanaへの疎通確認が既定回数失敗した場合。OPB-REQ-F0203"""


class GrafanaProvisionUnrecoverableError(RuntimeError):
    """状態ファイルは存在するがtokenが無効で復旧不能な場合。"""


class GrafanaProvisionService:
    def __init__(self, grafana_client, state_store) -> None:
        self._grafana_client = grafana_client
        self._state_store = state_store

    async def _wait_until_healthy(self) -> None:
        for attempt in range(1, HEALTH_CHECK_MAX_ATTEMPTS + 1):
            if await self._grafana_client.health():
                return
            if attempt < HEALTH_CHECK_MAX_ATTEMPTS:
                await asyncio.sleep(HEALTH_CHECK_RETRY_DELAY_SECONDS)
        raise GrafanaProvisionUnavailableError(
            f"grafana health check failed after {HEALTH_CHECK_MAX_ATTEMPTS} attempts"
        )

    async def run(self) -> None:
        await self._wait_until_healthy()

        existing = self._state_store.load()
        if existing is None:
            admin_session = await self._grafana_client.login_as_default_admin()
            token = await self._grafana_client.create_service_account_token(admin_session)
            new_password = await self._grafana_client.rotate_admin_password(admin_session)
            state = ProvisionState(
                provisioned_at=datetime.now(timezone.utc).isoformat(),
                service_account_id=1,
                service_account_token=token,
                admin_password=new_password,
            )
            self._state_store.save(state)
            return

        valid = await self._grafana_client.check_token_valid(existing.service_account_token)
        if not valid:
            raise GrafanaProvisionUnrecoverableError(
                "existing grafana service account token is invalid; "
                "state volume and grafana-data volume may be out of sync"
            )

"""`python -m opbase.provision.run_once` として entrypoint.sh から呼ばれるprovision実行スクリプト。
uvicorn起動前に一度だけ実行し、失敗時は非ゼロで終了してコンテナ起動を失敗させる。

対応要件: OPB-REQ-F0200〜OPB-REQ-F0203
"""
from __future__ import annotations

import asyncio
import sys

from opbase.main import DEFAULT_GRAFANA_BASE_URL, DEFAULT_STATE_PATH
from opbase.provision.grafana_client import GrafanaClient
from opbase.provision.grafana_provision import GrafanaProvisionService
from opbase.provision.state import ProvisionStateStore


async def _run() -> None:
    grafana_client = GrafanaClient(DEFAULT_GRAFANA_BASE_URL)
    state_store = ProvisionStateStore(DEFAULT_STATE_PATH)
    service = GrafanaProvisionService(grafana_client, state_store)
    await service.run()


def main() -> None:
    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        print(f"grafana provision failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

"""InstanceOperationService: インスタンス単位の起動・停止・公開設定再試行操作
(1F-DESIGN-instance-operations.md参照)

`provisioning_service.py`の排他制御は「システム全体で単一ジョブ」（OPB-REQ-F0701）だが、
本サービスはインスタンス単位（`target_id`ごと）の排他制御（OPB-REQ-F0807）を行う。
起動・停止・公開設定の再試行は操作種別を問わず同じロック集合を共有する（OPB-REQ-F0807は
「操作要求」全般を対象としており、操作種別ごとに独立させる要件ではないため）。

実行モデルは同期request/response（`provisioning_service.py`の非同期ジョブ＋5秒ポーリング
方式は流用しない。起動・停止・公開設定の再試行はいずれも単一ステップの短時間操作のため、
1F-DESIGN-instance-operations.md 2節参照）。

対応要件: OPB-REQ-F0805, F0806, F0807, F0808
"""
from __future__ import annotations

from typing import Awaitable, Callable
from urllib.parse import urlparse

from opbase.targets.agent_hub import AgentHub
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import StateCacheService, _target_id


class OperationConflictError(RuntimeError):
    """target_idが既にロック中（他の操作要求が進行中）の場合に送出する例外（OPB-REQ-F0807）"""


class InstanceOperationService:
    def __init__(self) -> None:
        self._locked: set[str] = set()

    def acquire(self, target_id: str) -> None:
        """プラグインの反映（1G-DESIGN-plugin-management.md 5.2節）が、ジョブの実行中に
        外部から排他を保持するために使う。_lockedに無ければ追加し、あれば
        OperationConflictErrorを送出する（awaitを挟まない）"""
        if target_id in self._locked:
            raise OperationConflictError(target_id)
        self._locked.add(target_id)

    def release(self, target_id: str) -> None:
        """_lockedから取り除く（無ければ何もしない）"""
        self._locked.discard(target_id)

    async def start(
        self, entry: TargetEntry, agent_hub: AgentHub, state_cache: StateCacheService
    ) -> dict:
        """OPB-REQ-F0805: 対象インスタンスのRedmine・DBコンテナをまとめて起動する"""
        return await self._run_locked(
            entry,
            lambda: agent_hub.request_start_instance(
                entry.host_id, workspace_path=entry.workspace_path
            ),
            success_message="起動しました",
            failure_message="起動に失敗しました",
            state_cache=state_cache,
        )

    async def stop(
        self, entry: TargetEntry, agent_hub: AgentHub, state_cache: StateCacheService
    ) -> dict:
        """OPB-REQ-F0805: 対象インスタンスのRedmine・DBコンテナをまとめて停止する
        （`docker compose stop`相当、データ・ボリュームは維持）"""
        return await self._run_locked(
            entry,
            lambda: agent_hub.request_stop_instance(
                entry.host_id, workspace_path=entry.workspace_path
            ),
            success_message="停止しました",
            failure_message="停止に失敗しました",
            state_cache=state_cache,
        )

    async def publish_retry(self, entry: TargetEntry, agent_hub: AgentHub) -> dict:
        """OPB-REQ-F0806: 公開設定が異常状態の場合、現在の設定のまま生成・reloadを
        もう一度試みる。既存のpublish_instance_request RPCをそのまま再利用する
        （新規agent処理は不要）。対象ファイルが手作業管理（管理マーカー無し）の場合は
        意図的に失敗する（1F-DESIGN-instance-operations.md 5節、バグではない）"""
        return await self._run_locked(
            entry,
            lambda: agent_hub.request_publish_instance(
                entry.host_id,
                workspace_path=entry.workspace_path,
                relative_url_root=urlparse(entry.url).path,
            ),
            success_message="公開設定の再試行を行いました",
            failure_message="公開設定の再試行に失敗しました",
        )

    async def _run_locked(
        self,
        entry: TargetEntry,
        call_agent: Callable[[], Awaitable],
        *,
        success_message: str,
        failure_message: str,
        state_cache: StateCacheService | None = None,
    ) -> dict:
        target_id = _target_id(entry)
        if target_id in self._locked:
            raise OperationConflictError(target_id)
        self._locked.add(target_id)
        try:
            result = await call_agent()
            if state_cache is not None:
                await state_cache.refresh(entry)
            message = success_message if result.ok else failure_message
            return {"ok": result.ok, "message": message, "detail": result.error}
        finally:
            self._locked.discard(target_id)

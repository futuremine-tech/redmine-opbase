"""InstanceOperationService (opbase.targets.instance_operation_service) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    class OperationConflictError(RuntimeError): ...

    class InstanceOperationService:
        def __init__(self) -> None:
            self._locked: set[str] = set()  # target_idごとの排他ロック（OPB-REQ-F0807）

        async def start(self, entry: TargetEntry, agent_hub: AgentHub,
                         state_cache: StateCacheService) -> dict: ...
        async def stop(self, entry: TargetEntry, agent_hub: AgentHub,
                        state_cache: StateCacheService) -> dict: ...
            # _target_id(entry)が self._locked にあればOperationConflictErrorを送出（即座に、
            # agentへは問い合わせない）。無ければロック追加→agent_hub.request_start_instance/
            # request_stop_instance(entry.host_id, workspace_path=entry.workspace_path)を呼ぶ
            # →成否にかかわらずstate_cache.refresh(entry)を呼ぶ→finally でロック解放。
            # {"ok": result.ok, "message": <固定文言>, "detail": result.error}を返す
            # （ok=Trueの場合はdetail=None）。

        async def publish_retry(self, entry: TargetEntry, agent_hub: AgentHub) -> dict: ...
            # start/stopと同じ self._locked を共有。
            # agent_hub.request_publish_instance(entry.host_id,
            #   workspace_path=entry.workspace_path,
            #   relative_url_root=urlparse(entry.url).path)を呼ぶ。state_cacheは使わない。
            # {"ok": result.ok, "message": <固定文言>, "detail": result.error}を返す。

対応要件: OPB-REQ-F0805, F0806, F0807, F0808
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.targets.agent_hub import AgentInfoResult
from opbase.targets.instance_operation_service import (
    InstanceOperationService,
    OperationConflictError,
)
from opbase.targets.registry import TargetEntry


def make_entry(**overrides) -> TargetEntry:
    defaults = dict(
        display_name="本番Redmine",
        host_id="redmine-host-1",
        description="運用系",
        workspace_path="/opt/redmine-workspaces/primary",
        url="https://primary.example.com/primary",
        image="futuremine/redmine:6.0.3",
        target_image_tag="6.0.3",
        product="redmine",
        redmine_version="6.0.3",
        auth_delegation="primary",
        file_path=Path("/opbase-targets.d/primary.yml"),
    )
    defaults.update(overrides)
    return TargetEntry(**defaults)


class TestStart:
    async def test_calls_agent_hub_and_refreshes_state_cache_on_success(self) -> None:
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={}, error=None)
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        result = await service.start(entry, agent_hub, state_cache)

        agent_hub.request_start_instance.assert_awaited_once_with(
            "redmine-host-1", workspace_path="/opt/redmine-workspaces/primary"
        )
        state_cache.refresh.assert_awaited_once_with(entry)
        assert result["ok"] is True
        assert result["detail"] is None

    async def test_returns_ok_false_with_detail_when_agent_hub_fails(self) -> None:
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(
            return_value=AgentInfoResult(ok=False, data=None, error="docker compose up -d failed")
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        result = await service.start(entry, agent_hub, state_cache)

        assert result["ok"] is False
        assert result["detail"] == "docker compose up -d failed"

    async def test_refreshes_state_cache_even_when_agent_hub_fails(self) -> None:
        """失敗時も現在のコンテナ状態をキャッシュへ反映する（操作前後どちらの状態かを
        利用者が確認できるようにするため）"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(
            return_value=AgentInfoResult(ok=False, data=None, error="failed")
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        await service.start(entry, agent_hub, state_cache)

        state_cache.refresh.assert_awaited_once_with(entry)

    async def test_raises_conflict_error_when_target_already_locked(self) -> None:
        """OPB-REQ-F0807: 同一インスタンスへの後続の操作要求は拒否される
        （agentへは問い合わせない）"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock()
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()
        service._locked.add("primary")

        with pytest.raises(OperationConflictError):
            await service.start(entry, agent_hub, state_cache)

        agent_hub.request_start_instance.assert_not_awaited()

    async def test_releases_lock_after_completion(self) -> None:
        """完了後は後続の操作要求を受け付けられる（ロックが解放されている）"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={}, error=None)
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        await service.start(entry, agent_hub, state_cache)

        assert "primary" not in service._locked

    async def test_releases_lock_even_when_agent_hub_fails(self) -> None:
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(
            return_value=AgentInfoResult(ok=False, data=None, error="failed")
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        await service.start(entry, agent_hub, state_cache)

        assert "primary" not in service._locked

    async def test_different_target_ids_are_not_blocked_by_each_other(self) -> None:
        entry_a = make_entry(file_path=Path("/opbase-targets.d/primary.yml"))
        entry_b = make_entry(
            host_id="redmine-host-2",
            workspace_path="/opt/redmine-workspaces/secondary",
            file_path=Path("/opbase-targets.d/secondary.yml"),
        )
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={}, error=None)
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()
        service._locked.add("primary")

        result = await service.start(entry_b, agent_hub, state_cache)

        assert result["ok"] is True


class TestStop:
    async def test_calls_agent_hub_and_refreshes_state_cache_on_success(self) -> None:
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_stop_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={}, error=None)
        )
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        result = await service.stop(entry, agent_hub, state_cache)

        agent_hub.request_stop_instance.assert_awaited_once_with(
            "redmine-host-1", workspace_path="/opt/redmine-workspaces/primary"
        )
        state_cache.refresh.assert_awaited_once_with(entry)
        assert result["ok"] is True

    async def test_raises_conflict_error_when_target_already_locked_by_start(self) -> None:
        """OPB-REQ-F0807: 操作種別が異なっても（起動中に停止を要求）同一インスタンスへの
        後続要求は拒否される（start/stop/publish_retryで同じロック集合を共有するため）"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_stop_instance = AsyncMock()
        state_cache = Mock()
        service = InstanceOperationService()
        service._locked.add("primary")

        with pytest.raises(OperationConflictError):
            await service.stop(entry, agent_hub, state_cache)

        agent_hub.request_stop_instance.assert_not_awaited()


class TestPublishRetry:
    async def test_calls_agent_hub_with_relative_url_root_from_entry_url(self) -> None:
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={}, error=None)
        )
        service = InstanceOperationService()

        result = await service.publish_retry(entry, agent_hub)

        agent_hub.request_publish_instance.assert_awaited_once_with(
            "redmine-host-1",
            workspace_path="/opt/redmine-workspaces/primary",
            relative_url_root="/primary",
        )
        assert result["ok"] is True

    async def test_returns_ok_false_with_detail_when_agent_hub_fails(self) -> None:
        """OPB-REQ-F0806: 手作業管理ファイルへの再試行等、publish()がPublishErrorを
        送出する場合も含め、失敗として報告される（1F-DESIGN-instance-operations.md 5節、
        バグではない）"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(
                ok=False, data=None, error="existing file is not managed by opbase"
            )
        )
        service = InstanceOperationService()

        result = await service.publish_retry(entry, agent_hub)

        assert result["ok"] is False
        assert result["detail"] == "existing file is not managed by opbase"

    async def test_raises_conflict_error_when_target_already_locked_by_start(self) -> None:
        """OPB-REQ-F0807: start/stop/publish_retryで同じロック集合を共有する"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_publish_instance = AsyncMock()
        service = InstanceOperationService()
        service._locked.add("primary")

        with pytest.raises(OperationConflictError):
            await service.publish_retry(entry, agent_hub)

        agent_hub.request_publish_instance.assert_not_awaited()


class TestAcquireRelease:
    """プラグインの反映（1G-DESIGN-plugin-management.md 5.2節）が、ジョブの実行中に外部から
    インスタンス単位の排他を保持するためのacquire/release"""

    def test_acquire_then_conflict(self) -> None:
        """[OPB-REQ-F0813] 異常系: 保持中に同じtarget_idを取得するとOperationConflictError"""
        service = InstanceOperationService()
        service.acquire("primary")
        with pytest.raises(OperationConflictError):
            service.acquire("primary")

    def test_acquire_is_per_target(self) -> None:
        """[OPB-REQ-F0813] 別のインスタンスは取得できる"""
        service = InstanceOperationService()
        service.acquire("primary")
        service.acquire("secondary")

    def test_release_allows_reacquire(self) -> None:
        """[OPB-REQ-F0813] 解放後は再び取得できる。保持していないtarget_idの解放は何もしない"""
        service = InstanceOperationService()
        service.release("primary")
        service.acquire("primary")
        service.release("primary")
        service.acquire("primary")

    async def test_start_and_stop_rejected_while_acquired(self) -> None:
        """[OPB-REQ-F0813] 反映が保持している間は、同じインスタンスの起動・停止・公開設定の
        再試行を拒否し、agentへは問い合わせない"""
        entry = make_entry()
        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock()
        agent_hub.request_stop_instance = AsyncMock()
        agent_hub.request_publish_instance = AsyncMock()
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()
        service.acquire("primary")

        with pytest.raises(OperationConflictError):
            await service.start(entry, agent_hub, state_cache)
        with pytest.raises(OperationConflictError):
            await service.stop(entry, agent_hub, state_cache)
        with pytest.raises(OperationConflictError):
            await service.publish_retry(entry, agent_hub)
        agent_hub.request_start_instance.assert_not_awaited()
        agent_hub.request_stop_instance.assert_not_awaited()
        agent_hub.request_publish_instance.assert_not_awaited()

    async def test_acquire_rejected_while_start_in_progress(self) -> None:
        """[OPB-REQ-F0813] 起動の実行中は、反映が同じインスタンスの排他を取得できない"""
        import asyncio

        entry = make_entry()
        gate = asyncio.Event()

        async def _slow_start(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            await gate.wait()
            return AgentInfoResult(ok=True, data={}, error=None)

        agent_hub = Mock()
        agent_hub.request_start_instance = AsyncMock(side_effect=_slow_start)
        state_cache = Mock()
        state_cache.refresh = AsyncMock()
        service = InstanceOperationService()

        task = asyncio.ensure_future(service.start(entry, agent_hub, state_cache))
        await asyncio.sleep(0)
        try:
            with pytest.raises(OperationConflictError):
                service.acquire("primary")
        finally:
            gate.set()
            await task
        service.acquire("primary")

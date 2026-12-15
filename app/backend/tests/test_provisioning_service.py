"""ProvisioningService (opbase.targets.provisioning_service) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

20-DESIGN-INTERNAL.md「内部設計（追加6）」#### targets/provisioning_service.py」参照。
STEP3着手時の横断チェックで`list_eligible_hosts()`の記載漏れを解消した経緯は
design_log.md 2026-08-29 18:25エントリ参照。

新規作成・破棄失敗時のUI再設計（18-DESIGN-provisioning-failure-recovery.md参照）:
`clear()`は`discard()`へ改称し、`agent_hub.request_clean_instance()`ではなく
`agent_hub.request_discard_instance()`を呼ぶ。新設`keep()`はagent呼び出し・
レジストリ操作を一切行わずジョブをIDLEへ戻すのみ。`ProvisioningJob`へ`detail`
（技術的な出力、OPB-REQ-F0708「詳細を見る」用）を追加する。

    class ProvisioningStatus(str, Enum):
        IDLE = "idle"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        CANCELLED = "cancelled"

    class StepState(str, Enum):
        DONE = "done"
        IN_PROGRESS = "in_progress"
        PENDING = "pending"
        FAILED = "failed"

    @dataclass
    class Step:
        name: str
        state: StepState

    @dataclass
    class ProvisioningJob:
        job_id: str
        host_id: str
        workspace_path: str
        status: ProvisioningStatus
        steps: list[Step]
        message: str | None
        detail: str | None  # 新設（OPB-REQ-F0708「詳細を見る」用の技術的出力）
        result: dict | None
        started_at: datetime

    @dataclass(frozen=True)
    class PreflightResult:
        ok: bool
        reasons: list[str]

    class ProvisioningService:
        def __init__(self, agent_hub, entries: list[TargetEntry], targets_dir: Path,
                     host_metrics_cache) -> None: ...
        def current_job(self) -> ProvisioningJob | None: ...
        def current_job_status_dict(self) -> dict: ...  # "detail"キーを新設
        def list_eligible_hosts(self) -> list[str]: ...
            # agent_hub.connected_hostnames()のうち、host_metrics_cache.get(host_id)が
            # Noneでなく、かつpublic_host・workspace_dirの両方が設定されているホストのみ返す
            # （2026-08-29追加、STEP3着手時の記載漏れ解消）。
        async def run_preflight(self, host_id: str, workspace_path: str) -> PreflightResult: ...
            # agent_hub.request_preflight_check()（a,d,e,f,h）＋host_metrics_cacheの
            # メモリ使用率60%未満（b）＋agent_hub.is_connected()（c）＋current_job()が
            # Noneであること（g）をあわせて判定する。
        async def start(self, *, host_id: str, product: str, base_image: str,
                         relative_url_root: str, include_solidqueue_plugin: bool,
                         display_name: str, description: str | None) -> ProvisioningJob: ...
            # 内部でrun_preflight()を呼び、ok=Falseならcreate_instance_requestを送らず
            # 例外を送出する。ok=Trueならagent_hub.request_create_instance()を送る。
            # このcreate_instance_request自体がok=Falseを返した場合（agent側のrun_auto
            # 起動失敗等）は、ジョブをRUNNINGのままにせずFAILEDへ遷移し、messageへ
            # agent側のerrorをそのまま格納する。_poll_until_terminal()は起動しない
            # （2026-09-01修正、design_log参照。従来はこの戻り値を確認しておらず、
            # agent側の即時失敗が無視されジョブがRUNNINGのまま残り続けていた）。
            # create_instance_requestがok=Trueの場合のみasyncio.create_task()で
            # _poll_until_terminal()を起動する。
        async def cancel(self) -> None: ...
            # agent_hub.request_cancel_instance()を送り、current_job().statusをCANCELLEDにする。
        async def discard(self) -> None: ...
            # OPB-REQ-F0706（旧clear()）。agent_hub.request_discard_instance()を送る。
            # ok=Trueの場合のみ、レジストリエントリが書き出し済みならregistry.remove_entry()
            # ＋entriesからの除去を行い、ジョブをNone（IDLE相当）へリセットする。
            # ok=Falseの場合は例外を送出せず、current_job()を維持したままmessage/detailの
            # みをagentの応答で更新する（利用者が失敗/中止済み状態のまま再度選択できるように
            # するため。18-DESIGN-provisioning-failure-recovery.md参照）。
        async def keep(self) -> None: ...
            # OPB-REQ-F0711（新設）。agent呼び出し・レジストリ操作を一切行わず、
            # ジョブをNone（IDLE相当）へリセットするのみ。
        async def _poll_until_terminal(self) -> None: ...  # private

`_poll_until_terminal()`のテスト容易性のため、実装は「1回問い合わせ→終端状態なら即終了、
非終端ならsleepしてから再問い合わせ」という順序（既存`StateCacheService.run_cycle_once()`と
同じ、ループ本体を先に実行してから判定する構造）を前提とする。これにより、モックが
1回目の応答で既に終端状態を返す場合、`asyncio.sleep`を一切呼ばずに1回のポーリングだけで
関数が終了することを利用してテストする（STEP4実装者はレビューのこと）。

対応要件: OPB-REQ-F0701, F0702, F0703, F0705, F0706, F0707, F0708, F0709, F0711
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.targets.agent_hub import AgentInfoResult
from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.provisioning_service import (
    ProvisioningError,
    ProvisioningService,
    ProvisioningStatus,
)
from opbase.targets.registry import TargetEntry


def _raw_mem(pct: float) -> dict:
    """OPB #196修正: host_metrics_cacheは`metrics.collect()`と同じ生データ
    （mem_total_bytes/mem_available_bytes）のみを保持し、`mem_pct`キーは存在しない。
    指定したmem_pct(%)になるような生データを組み立てる（実際の本番データ形状に
    合わせたテストダブル。旧`{"mem_pct": X}`は実際には起こりえない形だった）。"""
    mem_total = 1_000_000
    mem_available = int(mem_total * (1 - pct / 100))
    return {"mem_total_bytes": mem_total, "mem_available_bytes": mem_available}


def make_service(
    *,
    agent_hub=None,
    entries: list[TargetEntry] | None = None,
    targets_dir: Path | None = None,
    host_metrics_cache: HostMetricsCache | None = None,
) -> ProvisioningService:
    return ProvisioningService(
        agent_hub if agent_hub is not None else Mock(),
        entries if entries is not None else [],
        targets_dir if targets_dir is not None else Path("/opt/opbase-targets.d"),
        host_metrics_cache if host_metrics_cache is not None else HostMetricsCache(),
    )


def capture_created_tasks(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.Task]:
    """start()がasyncio.create_task()で起動する_poll_until_terminal()のTaskを捕捉する。

    実際のTaskとして起動させたまま参照だけを記録することで、テスト側で
    `await asyncio.wait_for(tasks[0], timeout=...)`し、ポーリングループの完了を
    明示的に待ってからアサートできるようにする（start()がタスクを起動した直後に
    まだ1回もポーリングが実行されていない、という実行順序に依存したタイミング不安定な
    テストを避けるため）。"""
    created_tasks: list[asyncio.Task] = []
    original_create_task = asyncio.create_task

    def _capturing_create_task(coro, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        task = original_create_task(coro, *args, **kwargs)
        created_tasks.append(task)
        return task

    monkeypatch.setattr(asyncio, "create_task", _capturing_create_task)
    return created_tasks


class TestListEligibleHosts:
    def test_excludes_host_missing_public_host_or_workspace_dir(self) -> None:
        """OPB-REQ-F0702: agent_hub.connected_hostnames()に含まれるが、
        host_metrics_cacheにpublic_host/workspace_dirが設定されていないホストは除外する"""
        agent_hub = Mock()
        agent_hub.connected_hostnames = Mock(return_value=["host-a", "host-b"])
        cache = HostMetricsCache()
        cache.set("host-a", {"cpu_pct": 10.0, "public_host": "a.example.com",
                              "workspace_dir": "/opt/redmine-workspaces"})
        cache.set("host-b", {"cpu_pct": 10.0})  # public_host/workspace_dir未設定

        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        assert service.list_eligible_hosts() == ["host-a"]

    def test_excludes_host_with_no_cache_data_at_all(self) -> None:
        """OPB-REQ-F0702: host_metrics_cacheに該当ホストのデータが一切無い場合
        （get()がNone）もそのホストを除外する"""
        agent_hub = Mock()
        agent_hub.connected_hostnames = Mock(return_value=["host-a"])
        cache = HostMetricsCache()  # host-aのデータは一切登録しない

        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        assert service.list_eligible_hosts() == []


class TestRunPreflight:
    async def test_returns_ok_true_when_all_checks_pass(self) -> None:
        """OPB-REQ-F0709: 全項目OKの場合、ok=Trueかつreasons空リストを返す"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is True
        assert result.reasons == []

    async def test_returns_ok_false_when_agent_side_check_fails(self) -> None:
        """OPB-REQ-F0709: agent側チェック（例: disk_space_ok=False）がNGの場合、
        ok=Falseかつ理由を含む"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": False,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is False
        assert len(result.reasons) >= 1

    async def test_carries_disk_free_bytes_from_agent_response(self) -> None:
        """OPB-REQ-F0709(f), 2026-09-01追加: agent側`disk_free_bytes`をそのまま
        `PreflightResult.disk_free_bytes`へ伝播する（エラーメッセージへ実測値を
        埋め込むために使う）。"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": False,
                    "docker_daemon_ok": True,
                    "disk_free_bytes": 3 * 1024**3,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.disk_free_bytes == 3 * 1024**3

    async def test_returns_ok_false_when_memory_usage_too_high(self) -> None:
        """OPB-REQ-F0709(b): host_metrics_cacheのメモリ使用率が60%以上の場合NG"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(95.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is False

    async def test_returns_ok_true_when_memory_usage_just_below_threshold(self) -> None:
        """OPB-REQ-F0709(b境界値), 2026-10-01追加: メモリ使用率59.9%（60%未満）はOK
        （TEST-MATRIX.md未カバー観点、OPB #8。既存テストは95%でのNGのみ検証していた）"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(59.9))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is True

    async def test_returns_ok_false_when_memory_usage_exactly_at_threshold(self) -> None:
        """OPB-REQ-F0709(b境界値), 2026-10-01追加: メモリ使用率ちょうど60%はNG
        （しきい値判定が`>=`であることの確認。TEST-MATRIX.md未カバー観点、OPB #8）"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(60.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is False

    async def test_returns_ok_false_when_agent_not_connected(self) -> None:
        """OPB-REQ-F0709(c): agent_hub.is_connected()がFalseの場合NG"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=False)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(ok=False, error="not_connected")
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is False

    async def test_returns_ok_false_when_job_already_running(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0709(g), F0701: 既に他ジョブが実行中の場合NG（同時1件までの排他制御）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True, data={"status": "running", "steps": [], "message": None}
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            result = await service.run_preflight("host-a", "/opt/redmine-workspaces/other")
            assert result.ok is False
        finally:
            for task in tasks:
                task.cancel()

    async def test_returns_ok_true_when_apache_publish_checks_all_pass(self) -> None:
        """OPB-REQ-F0709(i)（#20）: 公開設定の自動化を設定したホストで、(i)の各項目
        （書き込み可否・重複なし）もすべて満たす場合、ok=Trueを返す（(a)〜(h)の既存
        正常系テストと同じ「全項目OK」パターンを(i)込みで確認する）"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                    "apache_publish_dir_writable": True,
                    "apache_publish_check_ok": True,
                    "apache_publish_no_conflict": True,
                    "apache_publish_conflict_file": None,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight(
            "host-a", "/opt/redmine-workspaces/new", relative_url_root="/redmine-foo"
        )

        assert result.ok is True
        assert result.reasons == []

    async def test_run_preflight_passes_relative_url_root_to_agent_hub(self) -> None:
        """OPB-REQ-F0709(i)（#20）: relative_url_rootをagent_hub.request_preflight_check
        へそのまま渡す（agent側のApache公開パス重複検出に使う）"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        await service.run_preflight(
            "host-a", "/opt/redmine-workspaces/new", relative_url_root="/redmine-foo"
        )

        agent_hub.request_preflight_check.assert_awaited_once_with(
            "host-a", "/opt/redmine-workspaces/new", relative_url_root="/redmine-foo"
        )

    async def test_returns_ok_false_when_apache_publish_dir_not_writable(self) -> None:
        """OPB-REQ-F0709(i)（#20）: agent側のapache_publish_dir_writable=FalseはNG理由になる"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                    "apache_publish_dir_writable": False,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight(
            "host-a", "/opt/redmine-workspaces/new", relative_url_root="/redmine-foo"
        )

        assert result.ok is False
        assert "apache_publish_dir_writable" in result.reasons

    async def test_returns_ok_false_when_apache_publish_check_not_ok(self) -> None:
        """OPB-REQ-F0709(i)（#20）: agent側のapache_publish_check_ok=False（Apacheの
        読み込み中設定ファイル一覧を取得・解析できない）はNG理由になる"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                    "apache_publish_check_ok": False,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight(
            "host-a", "/opt/redmine-workspaces/new", relative_url_root="/redmine-foo"
        )

        assert result.ok is False
        assert "apache_publish_check_ok" in result.reasons

    async def test_does_not_apply_check_i_reasons_when_apache_publish_dir_not_configured(
        self,
    ) -> None:
        """OPB-REQ-F0709(i)（#20）: 公開設定の自動化を行わないホストでは、agentの応答に
        apache_publish_*キー自体が含まれないため(i)の理由は一切追加されない"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        result = await service.run_preflight(
            "host-a", "/opt/redmine-workspaces/new", relative_url_root="/redmine-foo"
        )

        assert result.ok is True


class TestStart:
    def _make_passing_agent_hub(self) -> Mock:
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "succeeded",
                    "steps": [{"name": "init", "state": "done"}],
                    "message": None,
                },
            )
        )
        return agent_hub

    async def test_start_does_not_send_create_instance_request_when_preflight_fails(
        self,
    ) -> None:
        """OPB-REQ-F0709: 事前チェックのいずれか1項目でもNGならstart()は例外/エラーを
        返しcreate_instance_requestを送らない"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": False,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock()
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        with pytest.raises(ProvisioningError):
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

        agent_hub.request_create_instance.assert_not_awaited()

    async def test_start_raises_japanese_message_for_known_preflight_reasons(self) -> None:
        """OPB-REQ-F0709末尾, 2026-09-01追加: preflight失敗理由(a)〜(h)は、それぞれ
        具体的な日本語メッセージへ変換される。ディレクトリパス・実測の空き容量は
        メッセージへ埋め込まれる（15-DESIGN-instance-provisioning.md参照）。"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": False,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": False,
                    "docker_daemon_ok": True,
                    "disk_free_bytes": int(2.5 * 1024**3),
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        with pytest.raises(ProvisioningError) as exc_info:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

        message = str(exc_info.value)
        assert "作成先ディレクトリ" in message
        assert "/unknown/redmine-foo" in message  # workspace_dir未設定時の実際のパス
        assert "既に使用されています" in message
        assert "ディスク空き容量が不足しています" in message
        assert "空き: 2.5GB" in message
        # 生のPythonリスト表記（["directory_available", ...]）が残っていないこと
        assert "[" not in message

    async def test_start_message_for_directory_unavailable_guides_to_change_public_path(
        self,
    ) -> None:
        """OPB-REQ-F0709(a): 作成先ディレクトリが既に使用されている場合のメッセージは、
        別の公開パスの指定を案内する。存在しない操作（旧「クリア」）を案内しない
        （15-DESIGN-instance-provisioning.md 事前チェックのメッセージ表参照）。"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": False,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        with pytest.raises(ProvisioningError) as exc_info:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

        message = str(exc_info.value)
        assert "作成先ディレクトリ「/unknown/redmine-foo」は既に使用されています" in message
        assert "別の公開パスを指定してください" in message
        assert "クリア" not in message
        agent_hub.request_create_instance.assert_not_called()

    async def test_start_raises_japanese_message_for_not_connected(self) -> None:
        """OPB-REQ-F0709末尾: not_connectedも個別の日本語メッセージになる"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=False)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(ok=False, error="timeout")
        )
        cache = HostMetricsCache()
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        with pytest.raises(ProvisioningError) as exc_info:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

        assert "対象ホストのopbase-agentと通信できません" in str(exc_info.value)

    async def test_start_sets_current_job_to_running(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0703: 事前チェックOKの場合、current_job()がRUNNING状態のジョブになる。

        2026-08-29修正（セルフチェックで判明した弱いアサーションの解消）: 従来は
        `request_provisioning_status`が即座に"succeeded"を返すダブルを使っていたため、
        バックグラウンドタスクの実行タイミング次第でRUNNING/SUCCEEDEDのどちらになるか
        不定であり、`job.status in (RUNNING, SUCCEEDED)`という2値を許容する弱い
        アサーションになっていた。本テストでは`request_provisioning_status`が常に
        "running"を返すダブルに変更し、`current_job()`が確実にRUNNINGであることを
        一意に検証する（バックグラウンドタスクは`capture_created_tasks()`で捕捉し
        テスト終了時にキャンセルする）。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True, data={"status": "running", "steps": [], "message": None}
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        try:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

            job = service.current_job()
            assert job is not None
            assert job.status == ProvisioningStatus.RUNNING
            # 2026-09-01修正の回帰テスト: workspace_pathがrequest_create_instanceへ
            # 正しく渡されること（従来は呼び出し自体に引数が渡っておらず、agent側で
            # rdc_runner.run_auto()へNoneが渡りTypeErrorになっていた）。
            agent_hub.request_create_instance.assert_awaited_once_with(
                "host-a",
                job.workspace_path,
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
            )
        finally:
            for task in tasks:
                task.cancel()

    async def test_start_populates_steps_synchronously_before_returning(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0704, 2026-09-01追加: start()は、agentへの作成指示が成功した後、
        バックグラウンドのポーリングタスクを起動する前に状態問い合わせを1回同期的に
        実行し、job.stepsを埋めてから返す。従来はjob.stepsが既定の空リストのまま
        バックグラウンドタスクへ委ねていたため、start()成功直後にUI側が即座に状態を
        取得すると（実機確認で判明、design_log参照）ステップ一覧が一瞬空に見える
        問題があった。ステータスが非終端（running）の場合、継続ポーリング用の
        バックグラウンドタスクは引き続き1件作られること。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "running",
                    "steps": [
                        {"name": "init", "state": "done"},
                        {"name": "generate", "state": "in_progress"},
                    ],
                    "message": None,
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        try:
            job = await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

            assert job.steps == [
                {"name": "init", "state": "done"},
                {"name": "generate", "state": "in_progress"},
            ]
            assert len(tasks) == 1
        finally:
            for task in tasks:
                task.cancel()

    async def test_start_stores_creation_conditions_on_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0704, 2026-09-01追加: 確認ダイアログで示した作成条件（表示名・製品・
        イメージ・公開パス）を`ProvisioningJob`自身が保持し、進捗画面へ表示できること。
        対象ホストは既存の`job.host_id`で表現される。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        try:
            job = await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

            assert job.display_name == "新規Redmine"
            assert job.product == "redmine"
            assert job.base_image == "library/redmine:6.1.4"
            assert job.relative_url_root == "/redmine-foo"
        finally:
            for task in tasks:
                task.cancel()

    async def test_current_job_status_dict_includes_conditions_and_started_at(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0704, 2026-09-01追加: `GET /api/operations/status`のレスポンスへ
        作成条件・開始時刻（ISO8601文字列）を含めること。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        try:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

            status_dict = service.current_job_status_dict()
            assert status_dict["display_name"] == "新規Redmine"
            assert status_dict["host_id"] == "host-a"
            assert status_dict["product"] == "redmine"
            assert status_dict["base_image"] == "library/redmine:6.1.4"
            assert status_dict["relative_url_root"] == "/redmine-foo"
            # ISO8601としてパース可能であること
            datetime.fromisoformat(status_dict["started_at"])
        finally:
            for task in tasks:
                task.cancel()

    async def test_start_sets_job_to_failed_when_create_instance_request_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0708: preflightはOKでも、agent側のcreate_instance_requestが
        ok=Falseを返した場合（例: run_autoの起動失敗）、start()はそれを無視して
        RUNNINGのままにしてはならない。job.statusをFAILEDにし、job.messageへ
        agent側のerrorをそのまま反映すること。ポーリングタスク
        （_poll_until_terminal）も起動しないこと（存在しないジョブに対して
        request_provisioning_statusを送り続けるのを防ぐため）。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=False, error="rdc_clone_path not found")
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        assert job.status == ProvisioningStatus.FAILED
        assert job.message == "rdc_clone_path not found"
        assert service.current_job() is job
        agent_hub.request_provisioning_status.assert_not_awaited()
        assert tasks == []

    async def test_start_called_again_while_job_running_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0709(g), F0701: 既にジョブが実行中の状態でstart()を呼ぶとエラーになる
        （同時1件までの排他制御）。2026-08-29追加、セルフチェックで判明した記載漏れの解消
        ——従来はrun_preflight()経由の間接的な検証のみで、start()自体を2回呼ぶ直接的な
        テストが欠けていた。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True, data={"status": "running", "steps": [], "message": None}
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        try:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )
            create_instance_call_count_after_first_start = (
                agent_hub.request_create_instance.await_count
            )

            with pytest.raises(Exception):  # noqa: B017 - 具体的な例外型はSTEP4実装で確定
                await service.start(
                    host_id="host-b",
                    product="redmine",
                    base_image="library/redmine:6.1.4",
                    relative_url_root="/redmine-bar",
                    include_solidqueue_plugin=False,
                    display_name="別の新規Redmine",
                    description=None,
                )

            # 2回目のstart()はcreate_instance_requestを送らないこと
            assert (
                agent_hub.request_create_instance.await_count
                == create_instance_call_count_after_first_start
            )
        finally:
            for task in tasks:
                task.cancel()

    async def test_computes_workspace_path_and_url_from_host_metrics(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0702(境界値), 2026-10-01追加: `workspace_path`はhost_metrics_cacheの
        `workspace_dir`と`relative_url_root`の末尾ディレクトリ名から、`url`は
        `http://<public_host><relative_url_root>`として算出されること（算出値そのものを
        検証するテストが無かった。TEST-MATRIX.md未カバー観点、OPB #8）。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert job.workspace_path == "/opt/redmine-workspaces/redmine-foo"
            assert job.result is not None
            assert job.result["url"] == "http://example.com/redmine-foo"
        finally:
            for task in tasks:
                task.cancel()

    async def test_computes_url_using_public_scheme_from_host_metrics(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0702改訂（#20）: host_metrics_cacheのpublic_schemeを使ってurlの
        スキームを算出する（従来はhttp固定）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
                "public_scheme": "https",
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert job.result is not None
            assert job.result["url"] == "https://example.com/redmine-foo"
        finally:
            for task in tasks:
                task.cancel()

    async def test_computes_url_with_http_default_when_public_scheme_absent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0702改訂（#20）: public_schemeが未設定の場合はhttpのまま
        （回帰確認。既存挙動を壊していないことの確認）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert job.result is not None
            assert job.result["url"] == "http://example.com/redmine-foo"
        finally:
            for task in tasks:
                task.cancel()

    async def test_start_raises_message_with_conflict_file_when_duplicate_found(
        self,
    ) -> None:
        """OPB-REQ-F0709(i)（#20）: 公開パスの重複が検出された場合、重複している
        設定ファイル名をメッセージに含める"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                    "apache_publish_no_conflict": False,
                    "apache_publish_conflict_file": "/etc/httpd/conf.d/opbase.d/redmine.conf",
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        with pytest.raises(ProvisioningError) as exc_info:
            await service.start(
                host_id="host-a",
                product="redmine",
                base_image="library/redmine:6.1.4",
                relative_url_root="/redmine-foo",
                include_solidqueue_plugin=False,
                display_name="新規Redmine",
                description=None,
            )

        assert "/etc/httpd/conf.d/opbase.d/redmine.conf" in str(exc_info.value)

    async def test_calls_request_publish_instance_when_apache_publish_configured_and_create_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（#20）: 公開設定の自動化を設定したホストで作成が成功した場合、
        続けてrequest_publish_instanceを呼ぶ"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
                "apache_publish_configured": True,
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            agent_hub.request_publish_instance.assert_awaited_once_with(
                "host-a",
                workspace_path=job.workspace_path,
                relative_url_root="/redmine-foo",
            )
        finally:
            for task in tasks:
                task.cancel()

    async def test_does_not_call_request_publish_instance_when_apache_publish_not_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（#20）: 公開設定の自動化を設定していないホストではpublishを
        呼ばない（回帰確認）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            agent_hub.request_publish_instance.assert_not_awaited()
        finally:
            for task in tasks:
                task.cancel()

    async def test_registers_entry_and_sets_publish_warning_when_publish_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0713（#20）: 公開設定の追加だけが失敗した場合、新規作成全体は失敗と
        せず（レジストリ登録は通常どおり行う）、publish_warningを立てて技術的詳細を保持する"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=False, error="apache reload failed: ...")
        )
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
                "apache_publish_configured": True,
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert job.result is not None  # インスタンス自体の登録は通常どおり行われる
            assert job.publish_warning is True
            assert job.detail == "apache reload failed: ..."
        finally:
            for task in tasks:
                task.cancel()

    async def test_sets_publish_warning_and_manual_message_when_host_not_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（#20）: 公開設定の自動化を設定していないホストでは、成功状態の
        進捗確認画面に手作業が必要な旨を表示する（publish_warningを立てる）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert job.publish_warning is True
            assert "手作業" in (job.message or "")
        finally:
            for task in tasks:
                task.cancel()

    async def test_adds_publish_step_to_steps_when_publish_attempted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（#20）: 公開設定の追加を、作成処理の進捗確認画面に1ステップ
        として表示する"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
                "apache_publish_configured": True,
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert any(
                step.get("name") == "公開設定" and step.get("state") == "done"
                for step in job.steps
            )
        finally:
            for task in tasks:
                task.cancel()

    async def test_current_job_status_dict_includes_publish_warning_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0704改訂（#20）: current_job_status_dict()の戻り値に
        publish_warningキーを含める"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "workspace_dir": "/opt/redmine-workspaces",
                "public_host": "example.com",
            },
        )
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            assert "publish_warning" in service.current_job_status_dict()
        finally:
            for task in tasks:
                task.cancel()

    async def test_accepts_next_start_after_previous_succeeded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0705(境界値), 2026-10-01追加: 作成が成功した時点でシステム全体の
        作成中状態が解消され、続けて次の作成を受け付けられること（TEST-MATRIX.md未カバー
        観点、OPB #8）。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_passing_agent_hub()
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        first_job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="1件目",
            description=None,
        )
        assert first_job.status == ProvisioningStatus.SUCCEEDED

        second_job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-bar",
            include_solidqueue_plugin=False,
            display_name="2件目",
            description=None,
        )

        try:
            assert second_job.status == ProvisioningStatus.SUCCEEDED
            assert second_job.job_id != first_job.job_id
        finally:
            for task in tasks:
                task.cancel()


class TestPublishStepProgress:
    """OPB-REQ-F0712・F0713（#20、1D-DESIGN-proxyhub.md 5.5）: 公開設定の追加を作成処理の
    1ステップとして作成開始から表示し、auto成功後は状態をRUNNINGのまま公開設定を
    実行中として表示してから成功へ遷移する。"""

    _CONFIGURED_METRICS = {
        "mem_total_bytes": 1_000_000,
        "mem_available_bytes": 700_000,
        "workspace_dir": "/opt/redmine-workspaces",
        "public_host": "example.com",
        "apache_publish_configured": True,
    }
    _NOT_CONFIGURED_METRICS = {
        "mem_total_bytes": 1_000_000,
        "mem_available_bytes": 700_000,
        "workspace_dir": "/opt/redmine-workspaces",
        "public_host": "example.com",
    }

    def _make_agent_hub(self, *status_payloads: dict) -> Mock:
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                    "apache_publish_dir_writable": True,
                    "apache_publish_check_ok": True,
                    "apache_publish_no_conflict": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        results = [AgentInfoResult(ok=True, data=payload) for payload in status_payloads]
        last = results[-1]
        agent_hub.request_provisioning_status = AsyncMock(
            side_effect=lambda *args, **kwargs: results.pop(0) if len(results) > 1 else last
        )
        agent_hub.request_publish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        agent_hub.request_cancel_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"status": "cancelled"})
        )
        return agent_hub

    async def _start(self, service: ProvisioningService):
        return await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

    async def test_appends_pending_publish_step_while_running_when_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（正常系）: 公開設定の自動化を設定したホストでは、作成中から
        ステップ一覧の末尾に「公開設定」をpendingとして表示する"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub(
            {"status": "running", "steps": [{"name": "init", "state": "in_progress"}], "message": None}
        )
        cache = HostMetricsCache()
        cache.set("host-a", dict(self._CONFIGURED_METRICS))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        try:
            job = await self._start(service)

            assert job.status == ProvisioningStatus.RUNNING
            assert job.steps == [
                {"name": "init", "state": "in_progress"},
                {"name": "公開設定", "state": "pending"},
            ]
        finally:
            for task in tasks:
                task.cancel()

    async def test_does_not_append_publish_step_while_running_when_not_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（境界値）: 公開設定の自動化を設定していないホストでは、作成中も
        「公開設定」ステップを表示しない"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub(
            {"status": "running", "steps": [{"name": "init", "state": "in_progress"}], "message": None}
        )
        cache = HostMetricsCache()
        cache.set("host-a", dict(self._NOT_CONFIGURED_METRICS))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        try:
            job = await self._start(service)

            assert job.steps == [{"name": "init", "state": "in_progress"}]
        finally:
            for task in tasks:
                task.cancel()

    async def test_keeps_publish_step_pending_when_auto_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0708（異常系）: auto相当の処理が失敗した場合、「公開設定」ステップは
        pendingのまま残り、公開設定の追加は行わない"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub(
            {
                "status": "failed",
                "steps": [{"name": "init", "state": "done"}, {"name": "migrate", "state": "failed"}],
                "message": "migrate に失敗しました",
            }
        )
        cache = HostMetricsCache()
        cache.set("host-a", dict(self._CONFIGURED_METRICS))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        try:
            job = await self._start(service)

            assert job.status == ProvisioningStatus.FAILED
            assert job.steps[-1] == {"name": "公開設定", "state": "pending"}
            agent_hub.request_publish_instance.assert_not_awaited()
        finally:
            for task in tasks:
                task.cancel()

    async def test_status_stays_running_with_publish_step_in_progress_during_publish(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（正常系）: auto成功後、公開設定の追加中は状態がrunningのまま
        「公開設定」がin_progressとして表示され、追加の完了後にsucceededへ遷移する"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub(
            {"status": "succeeded", "steps": [{"name": "check", "state": "done"}], "message": None}
        )
        cache = HostMetricsCache()
        cache.set("host-a", dict(self._CONFIGURED_METRICS))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)
        observed: dict = {}

        async def _publish(*args, **kwargs):  # noqa: ANN002, ANN003
            observed.update(service.current_job_status_dict())
            return AgentInfoResult(ok=True, data={})

        agent_hub.request_publish_instance = AsyncMock(side_effect=_publish)

        try:
            job = await self._start(service)

            assert observed["status"] == "running"
            assert observed["steps"][-1] == {"name": "公開設定", "state": "in_progress"}
            assert job.status == ProvisioningStatus.SUCCEEDED
            assert job.steps[-1] == {"name": "公開設定", "state": "done"}
        finally:
            for task in tasks:
                task.cancel()

    async def test_uses_publish_configured_snapshot_taken_at_start(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0712（境界値）: 作成中にホストの公開設定の自動化の設定が外れても、
        作成開始時点の判断に従って公開設定の追加を行う（表示と処理を食い違わせない）"""
        monkeypatch.setattr(
            "opbase.targets.provisioning_service._POLL_INTERVAL_SECONDS", 0
        )
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub(
            {"status": "running", "steps": [{"name": "init", "state": "in_progress"}], "message": None},
            {"status": "succeeded", "steps": [{"name": "check", "state": "done"}], "message": None},
        )
        cache = HostMetricsCache()
        cache.set("host-a", dict(self._CONFIGURED_METRICS))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        try:
            await self._start(service)
            cache.set("host-a", dict(self._NOT_CONFIGURED_METRICS))
            await asyncio.wait_for(tasks[0], timeout=2)

            job = service.current_job()
            assert job.status == ProvisioningStatus.SUCCEEDED
            agent_hub.request_publish_instance.assert_awaited_once()
            assert job.steps[-1] == {"name": "公開設定", "state": "done"}
        finally:
            for task in tasks:
                task.cancel()

    async def test_cancel_is_noop_while_publishing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0705（境界値）: 公開設定の追加中に「作成中止」が要求されても、agentへの
        中止指示は送らず、公開設定の追加を完了させて成功へ遷移する"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub(
            {"status": "succeeded", "steps": [{"name": "check", "state": "done"}], "message": None}
        )
        cache = HostMetricsCache()
        cache.set("host-a", dict(self._CONFIGURED_METRICS))
        service = make_service(agent_hub=agent_hub, targets_dir=tmp_path, host_metrics_cache=cache)

        async def _publish(*args, **kwargs):  # noqa: ANN002, ANN003
            await service.cancel()
            return AgentInfoResult(ok=True, data={})

        agent_hub.request_publish_instance = AsyncMock(side_effect=_publish)

        try:
            job = await self._start(service)

            agent_hub.request_cancel_instance.assert_not_awaited()
            assert job.status == ProvisioningStatus.SUCCEEDED
        finally:
            for task in tasks:
                task.cancel()


class TestCancel:
    async def test_cancel_sets_status_to_cancelled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0705: cancel()実行後、current_job().statusがCANCELLEDになる"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True, data={"status": "running", "steps": [], "message": None}
            )
        )
        agent_hub.request_cancel_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"status": "cancelled"})
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        try:
            await service.cancel()

            assert service.current_job().status == ProvisioningStatus.CANCELLED
            agent_hub.request_cancel_instance.assert_awaited_once()
        finally:
            for task in tasks:
                task.cancel()


class TestDiscard:
    async def test_discard_without_job_does_nothing(self) -> None:
        """OPB-REQ-F0706（境界値）: ジョブが存在しない状態でdiscard()を呼んでも例外に
        ならず、agentへの要求（unpublish・破棄とも）を一切送らない"""
        agent_hub = Mock()
        agent_hub.request_unpublish_instance = AsyncMock()
        agent_hub.request_discard_instance = AsyncMock()
        service = make_service(agent_hub=agent_hub)

        await service.discard()

        assert service.current_job() is None
        assert agent_hub.mock_calls == []

    async def test_discard_removes_registry_entry_when_already_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0706: レジストリエントリが書き出し済みの場合は削除される。

        実際にstart()を成功させてregistry.create_entry()＋entries.append()を発生させた
        （TestPollUntilTerminalRegistersOnSuccessOnlyと同じ手順）うえで、その後
        discard()を呼び、ファイル削除とentriesからの除去の両方を確認する。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "succeeded",
                    "steps": [{"name": "check", "state": "done"}],
                    "message": None,
                },
            )
        )
        agent_hub.request_discard_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        entries: list[TargetEntry] = []
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "public_host": "host-a.example.com",
                "workspace_dir": "/opt/redmine-workspaces",
            },
        )
        service = make_service(
            agent_hub=agent_hub, entries=entries, targets_dir=tmp_path, host_metrics_cache=cache
        )

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        # 2026-09-01修正: start()がagentへの作成指示成功後、状態問い合わせを1回
        # 同期的に実行するようになったため（ステップ一覧が空のまま返る問題の解消、
        # design_log参照)、request_provisioning_statusが即座にsucceededを返す本テストでは
        # start()が返った時点で既に終端状態に達しており、バックグラウンドタスクは
        # 作られない。
        assert job.status == ProvisioningStatus.SUCCEEDED
        assert tasks == []
        assert len(entries) == 1
        written_file_path = entries[0].file_path
        assert written_file_path.exists()

        await service.discard()

        assert not written_file_path.exists()
        assert len(entries) == 0

    @staticmethod
    def _make_agent_hub_for_sequential_jobs(second_job_statuses: list[str]) -> Mock:
        """OPB #155: 1件目のジョブ（/redmine-a）は即座にsucceeded、2件目のジョブ
        （/redmine-b）はsecond_job_statusesを順に返す（末尾の値を以後返し続ける）agent_hub。"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        remaining = list(second_job_statuses)

        async def _status(host_id: str, workspace_path: str) -> AgentInfoResult:
            if workspace_path.endswith("/redmine-a"):
                status = "succeeded"
            else:
                status = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            return AgentInfoResult(
                ok=True,
                data={"status": status, "steps": [{"name": "check", "state": "done"}]},
            )

        agent_hub.request_provisioning_status = AsyncMock(side_effect=_status)
        agent_hub.request_cancel_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        agent_hub.request_discard_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        return agent_hub

    @staticmethod
    async def _start(service: ProvisioningService, relative_url_root: str):  # noqa: ANN205
        return await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root=relative_url_root,
            include_solidqueue_plugin=False,
            display_name=relative_url_root,
            description=None,
        )

    @staticmethod
    def _make_cache() -> HostMetricsCache:
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            {
                "mem_total_bytes": 1_000_000,
                "mem_available_bytes": 700_000,
                "public_host": "host-a.example.com",
                "workspace_dir": "/opt/redmine-workspaces",
            },
        )
        return cache

    async def test_discard_does_not_remove_previous_successful_jobs_entry_after_cancel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0706（OPB #155）: 「作成成功 → 次の作成を中止 → 破棄して終了」で、
        前のジョブ（作成成功済みの別インスタンス）のレジストリエントリは削除されない。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub_for_sequential_jobs(["running", "cancelled"])
        entries: list[TargetEntry] = []
        service = make_service(
            agent_hub=agent_hub,
            entries=entries,
            targets_dir=tmp_path,
            host_metrics_cache=self._make_cache(),
        )

        try:
            job_a = await self._start(service, "/redmine-a")
            assert job_a.status == ProvisioningStatus.SUCCEEDED
            assert len(entries) == 1
            entry_a_path = entries[0].file_path
            assert entry_a_path.exists()

            job_b = await self._start(service, "/redmine-b")
            assert job_b.status == ProvisioningStatus.RUNNING
            await service.cancel()
            await asyncio.wait_for(tasks[0], timeout=1)
            assert service.current_job().status == ProvisioningStatus.CANCELLED

            await service.discard()

            agent_hub.request_discard_instance.assert_awaited_once_with(
                "host-a", "/opt/redmine-workspaces/redmine-b"
            )
            assert service.current_job() is None
            assert entry_a_path.exists()
            assert [e.file_path for e in entries] == [entry_a_path]
        finally:
            for task in tasks:
                task.cancel()

    async def test_discard_does_not_remove_previous_successful_jobs_entry_after_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0706（OPB #155）: 「作成成功 → 次の作成が失敗 → 破棄して終了」で、
        前のジョブ（作成成功済みの別インスタンス）のレジストリエントリは削除されない。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = self._make_agent_hub_for_sequential_jobs(["failed"])
        entries: list[TargetEntry] = []
        service = make_service(
            agent_hub=agent_hub,
            entries=entries,
            targets_dir=tmp_path,
            host_metrics_cache=self._make_cache(),
        )

        job_a = await self._start(service, "/redmine-a")
        assert job_a.status == ProvisioningStatus.SUCCEEDED
        entry_a_path = entries[0].file_path

        job_b = await self._start(service, "/redmine-b")
        assert job_b.status == ProvisioningStatus.FAILED
        assert tasks == []

        await service.discard()

        assert service.current_job() is None
        assert entry_a_path.exists()
        assert [e.file_path for e in entries] == [entry_a_path]

    async def test_discard_keeps_job_and_updates_message_detail_when_agent_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0706, 18-DESIGN-provisioning-failure-recovery.md: 「破棄して終了」
        自体が失敗した場合（agentがok=Falseを返した場合）、current_job()はNoneに
        ならず維持される。message/detailはagentの応答（error/data.detail）で更新され、
        利用者が失敗/中止済み状態のまま再度「維持して終了」「破棄して終了」を選べる
        ようにする。旧clear()の引き継ぎバグ（agentの成否を確認しない）の修正確認を兼ねる。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "docker compose build", "state": "failed"}],
                    "message": "docker compose build に失敗しました",
                    "detail": "bundle install failed",
                },
            )
        )
        agent_hub.request_discard_instance = AsyncMock(
            return_value=AgentInfoResult(
                ok=False,
                error="破棄処理に失敗しました",
                data={"detail": "docker: Cannot connect to the Docker daemon"},
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        assert tasks == []

        await service.discard()

        job = service.current_job()
        assert job is not None
        assert job.status == ProvisioningStatus.FAILED
        assert job.message == "破棄処理に失敗しました"
        assert job.detail == "docker: Cannot connect to the Docker daemon"

    async def test_calls_request_unpublish_instance_before_request_discard_instance_when_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0714（#20）: 公開設定の自動化を設定したホストでは、ワークスペース
        削除（request_discard_instance）より先にunpublishを試みる"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "docker compose build", "state": "failed"}],
                    "message": "docker compose build に失敗しました",
                },
            )
        )
        call_order: list[str] = []

        def _record_unpublish(*args, **kwargs):
            call_order.append("unpublish")
            return AgentInfoResult(ok=True, data={})

        def _record_discard(*args, **kwargs):
            call_order.append("discard")
            return AgentInfoResult(ok=True, data={})

        agent_hub.request_unpublish_instance = AsyncMock(side_effect=_record_unpublish)
        agent_hub.request_discard_instance = AsyncMock(side_effect=_record_discard)
        cache = HostMetricsCache()
        cache.set("host-a", {"mem_total_bytes": 1_000_000, "mem_available_bytes": 700_000, "apache_publish_configured": True})
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        assert tasks == []

        await service.discard()

        assert call_order == ["unpublish", "discard"]
        agent_hub.request_unpublish_instance.assert_awaited_once_with(
            "host-a", relative_url_root="/redmine-foo"
        )

    async def test_does_not_call_request_discard_instance_when_unpublish_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0714（#20）: 公開設定の削除・反映に失敗した場合、「破棄して終了」
        自体の失敗として扱い、ワークスペース削除は実行しない（再試行可能な状態を保つ）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "docker compose build", "state": "failed"}],
                    "message": "docker compose build に失敗しました",
                },
            )
        )
        agent_hub.request_unpublish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=False, error="apache reload failed: ...")
        )
        agent_hub.request_discard_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        cache = HostMetricsCache()
        cache.set("host-a", {"mem_total_bytes": 1_000_000, "mem_available_bytes": 700_000, "apache_publish_configured": True})
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        assert tasks == []

        await service.discard()

        agent_hub.request_discard_instance.assert_not_awaited()
        job = service.current_job()
        assert job is not None
        assert job.detail == "apache reload failed: ..."

    async def test_does_not_call_request_unpublish_instance_when_apache_publish_not_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0714（#20）: 公開設定の自動化を設定していないホストではunpublishを
        呼ばない（回帰確認）"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "docker compose build", "state": "failed"}],
                    "message": "docker compose build に失敗しました",
                },
            )
        )
        agent_hub.request_unpublish_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        agent_hub.request_discard_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={})
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        assert tasks == []

        await service.discard()

        agent_hub.request_unpublish_instance.assert_not_awaited()


class TestKeep:
    async def test_keep_resets_job_to_idle_without_agent_call(self) -> None:
        """OPB-REQ-F0711: keep()はagent呼び出しを一切行わず、current_job()を
        None（IDLE相当）に戻す。"""
        agent_hub = Mock()
        agent_hub.request_unpublish_instance = AsyncMock()
        agent_hub.request_discard_instance = AsyncMock()
        service = make_service(agent_hub=agent_hub)

        await service.keep()

        assert service.current_job() is None
        assert agent_hub.mock_calls == []

    async def test_keep_does_not_touch_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """OPB-REQ-F0711: 失敗/中止済みのジョブに対してkeep()を呼んでも
        registry.remove_entry()等のレジストリ操作を一切行わない
        （失敗パスではjob.registered_entryが常にNoneであることの確認を兼ねる）。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "migrate", "state": "failed"}],
                    "message": "migrate に失敗しました",
                },
            )
        )
        entries: list[TargetEntry] = []
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, entries=entries, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        assert tasks == []

        await service.keep()

        assert service.current_job() is None
        assert entries == []
        assert service.current_job() is None


class TestPollUntilTerminalRegistersOnSuccessOnly:
    async def test_registers_entry_only_when_succeeded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0707: ジョブがsucceededで終端した場合のみregistry.create_entry()が
        呼ばれる"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "succeeded",
                    "steps": [{"name": "check", "state": "done"}],
                    "message": None,
                },
            )
        )
        entries: list[TargetEntry] = []
        cache = HostMetricsCache()
        cache.set("host-a", {"mem_total_bytes": 1_000_000, "mem_available_bytes": 700_000,
                              "public_host": "host-a.example.com",
                              "workspace_dir": "/opt/redmine-workspaces"})
        service = make_service(
            agent_hub=agent_hub, entries=entries, targets_dir=tmp_path, host_metrics_cache=cache
        )

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        # 2026-09-01修正: start()内で状態問い合わせを1回同期的に実行するようになったため、
        # 即座にsucceededを返す本テストではバックグラウンドタスクは作られない
        # （上記test_clear_removes_registry_entry_when_already_writtenと同じ理由）。
        assert tasks == []
        assert job.status == ProvisioningStatus.SUCCEEDED
        assert service.current_job().status == ProvisioningStatus.SUCCEEDED
        assert len(entries) == 1
        assert entries[0].host_id == "host-a"

    async def test_result_includes_version_derived_from_base_image_tag(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0704, 2026-09-01追加: 作成完了概要（job.result）にバージョンを含める
        （要件には既に明記されていたが実装漏れだった）。registry.create_entry()は
        target_image_tag/redmine_versionを作成時点では設定せず既存のenrichment機構が
        後から補完する設計のため、それを待たず、ジョブが保持しているbase_imageの
        タグ部分（":"以降）をそのままversionとして使う。"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={"status": "succeeded", "steps": [{"name": "check", "state": "done"}], "message": None},
            )
        )
        entries: list[TargetEntry] = []
        cache = HostMetricsCache()
        cache.set("host-a", {"mem_total_bytes": 1_000_000, "mem_available_bytes": 700_000,
                              "public_host": "host-a.example.com",
                              "workspace_dir": "/opt/redmine-workspaces"})
        service = make_service(
            agent_hub=agent_hub, entries=entries, targets_dir=tmp_path, host_metrics_cache=cache
        )

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="futuremine/redmine:7.0.1",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )

        assert job.result is not None
        assert job.result["version"] == "7.0.1"

    async def test_failed_job_status_persists_without_resume(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OPB-REQ-F0708: ジョブがfailedで終端した場合、resumeせずcurrent_job().statusが
        FAILEDのまま維持される。2026-08-29修正（セルフチェックで判明した検証漏れの解消）:
        「succeededの場合のみcreate_entry()が呼ばれる」という要件（OPB-REQ-F0707）の
        否定側（failed時は呼ばれない）もあわせて確認する。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "migrate", "state": "failed"}],
                    "message": "migrate に失敗しました",
                },
            )
        )
        entries: list[TargetEntry] = []
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, entries=entries, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        # 2026-09-01修正: start()内で状態問い合わせを1回同期的に実行するようになったため、
        # 即座にfailedを返す本テストではバックグラウンドタスクは作られない。
        assert tasks == []
        assert job.status == ProvisioningStatus.FAILED
        assert service.current_job().status == ProvisioningStatus.FAILED
        assert entries == []  # OPB-REQ-F0707: succeeded以外ではcreate_entry()は呼ばれない

    async def test_failed_job_carries_technical_detail(self) -> None:
        """OPB-REQ-F0708, 18-DESIGN-provisioning-failure-recovery.md: agentの
        provisioning_status_resultに含まれるdetail（技術的な出力）がjob.detail・
        current_job_status_dict()の両方へ伝播すること（「詳細を見る」用）。"""
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "status": "failed",
                    "steps": [{"name": "docker compose build", "state": "failed"}],
                    "message": "docker compose build に失敗しました",
                    "detail": "ERROR: bundle install failed\nsolid_queue requires rails >= 7.0.3.1",
                },
            )
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)

        job = await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:5.0.5-bookworm",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=True,
            display_name="新規Redmine",
            description=None,
        )

        assert job.detail == "ERROR: bundle install failed\nsolid_queue requires rails >= 7.0.3.1"
        assert (
            service.current_job_status_dict()["detail"]
            == "ERROR: bundle install failed\nsolid_queue requires rails >= 7.0.3.1"
        )

    async def test_cancelled_status_from_agent_is_not_overwritten_by_failed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """既存バグの修正確認（18-DESIGN-provisioning-failure-recovery.md 7節参照）:
        cancel()実行後、バックグラウンドポーリングが継続してagentへ問い合わせても、
        agentが正しくstatus="cancelled"を返す限り、current_job().statusはCANCELLEDの
        まま維持されFAILEDへ上書きされない。`_poll_once()`の`status == "cancelled"`
        分岐（既存実装）が実際に機能することを、`_poll_until_terminal()`のバック
        グラウンドタスクを明示的に待って確認する。"""
        tasks = capture_created_tasks(monkeypatch)
        agent_hub = Mock()
        agent_hub.is_connected = Mock(return_value=True)
        agent_hub.request_preflight_check = AsyncMock(
            return_value=AgentInfoResult(
                ok=True,
                data={
                    "directory_available": True,
                    "writable": True,
                    "rdc_clone_available": True,
                    "disk_space_ok": True,
                    "docker_daemon_ok": True,
                },
            )
        )
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"accepted": True})
        )
        # start()直後の同期ポーリングではrunningを返し、以後cancel()後の
        # バックグラウンドポーリングではcancelledを返す（agent側の修正後の想定挙動）。
        agent_hub.request_provisioning_status = AsyncMock(
            side_effect=[
                AgentInfoResult(
                    ok=True, data={"status": "running", "steps": [], "message": None}
                ),
                AgentInfoResult(
                    ok=True, data={"status": "cancelled", "steps": [], "message": None}
                ),
            ]
        )
        agent_hub.request_cancel_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"status": "cancelled"})
        )
        cache = HostMetricsCache()
        cache.set("host-a", _raw_mem(30.0))
        service = make_service(agent_hub=agent_hub, host_metrics_cache=cache)
        await service.start(
            host_id="host-a",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=False,
            display_name="新規Redmine",
            description=None,
        )
        assert len(tasks) == 1

        await service.cancel()
        assert service.current_job().status == ProvisioningStatus.CANCELLED

        # バックグラウンドの_poll_until_terminal()が終端状態に達するまで待つ
        await asyncio.wait_for(tasks[0], timeout=1.0)

        assert service.current_job().status == ProvisioningStatus.CANCELLED


class TestJobSlotSharing:
    """新規作成とプラグインの反映が共有するJobSlot（1G-DESIGN-plugin-management.md 5.1節・
    7.4節）。ProvisioningServiceは、run_preflight(g)とstartでこのスロットを使う"""

    _START_KWARGS = dict(
        host_id="host-a",
        product="redmine",
        base_image="library/redmine:6.1.4",
        relative_url_root="/redmine-foo",
        include_solidqueue_plugin=False,
        display_name="新規Redmine",
        description=None,
    )

    def _make(self, *, status: str = "running", create_ok: bool = True, targets_dir: Path | None = None):
        from opbase.targets.job_slot import JobSlot

        agent_hub = TestStart()._make_passing_agent_hub()
        agent_hub.request_create_instance = AsyncMock(
            return_value=AgentInfoResult(ok=create_ok, data={"accepted": True}, error=None if create_ok else "boom")
        )
        agent_hub.request_provisioning_status = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"status": status, "steps": [], "message": None})
        )
        agent_hub.request_cancel_instance = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={"status": "cancelled"})
        )
        cache = HostMetricsCache()
        cache.set(
            "host-a",
            dict(_raw_mem(30.0), public_host="a.example.com", workspace_dir="/opt/redmine-workspaces"),
        )
        slot = JobSlot()
        service = ProvisioningService(
            agent_hub, [], targets_dir or Path("/opt/opbase-targets.d"), cache, job_slot=slot
        )
        return service, agent_hub, slot

    def test_mem_pct_threshold_is_public(self) -> None:
        """[OPB-REQ-F0815] メモリ使用率のしきい値を、反映と共有する公開の定数にする"""
        from opbase.targets import provisioning_service

        assert provisioning_service.MEM_PCT_THRESHOLD == 60.0

    async def test_preflight_rejected_while_plugin_reflect_holds_slot(self) -> None:
        """[OPB-REQ-F0813] (g) プラグインの反映の実行中は新規作成の事前チェックをNGにする"""
        service, agent_hub, slot = self._make()
        slot.try_acquire("plugin_reflect")

        result = await service.run_preflight("host-a", "/opt/redmine-workspaces/new")

        assert result.ok is False
        assert result.reasons == ["already_running"]

    async def test_start_rejected_with_shared_message_while_plugin_reflect_runs(self) -> None:
        """[OPB-REQ-F0813] 反映の実行中に新規作成を開始しようとした場合のメッセージ"""
        service, agent_hub, slot = self._make()
        slot.try_acquire("plugin_reflect")

        with pytest.raises(ProvisioningError) as excinfo:
            await service.start(**self._START_KWARGS)

        assert "他の処理（新規作成またはプラグインの反映）が実行中です" in str(excinfo.value)
        agent_hub.request_create_instance.assert_not_awaited()
        assert slot.holder == "plugin_reflect"

    async def test_start_holds_slot_while_running(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """[OPB-REQ-F0701, F0813] 実行中は新規作成がスロットを保持する"""
        tasks = capture_created_tasks(monkeypatch)
        service, agent_hub, slot = self._make(status="running")
        try:
            await service.start(**self._START_KWARGS)
            assert slot.holder == "provisioning"
        finally:
            for task in tasks:
                task.cancel()

    async def test_concurrent_start_rejected_while_preflight_is_awaited(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[OPB-REQ-F0701] 事前チェックのagentへの問い合わせ中に届いた2件目の開始要求を拒否する
        （awaitを挟んだ二重開始の防止）"""
        tasks = capture_created_tasks(monkeypatch)
        service, agent_hub, slot = self._make(status="running")
        gate = asyncio.Event()
        passing = agent_hub.request_preflight_check.return_value

        async def _slow_preflight(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            await gate.wait()
            return passing

        agent_hub.request_preflight_check = AsyncMock(side_effect=_slow_preflight)
        try:
            first = asyncio.ensure_future(service.start(**self._START_KWARGS))
            await asyncio.sleep(0)
            second = asyncio.ensure_future(service.start(**self._START_KWARGS))
            await asyncio.sleep(0)
            gate.set()
            results = await asyncio.gather(first, second, return_exceptions=True)
            assert sum(isinstance(r, ProvisioningError) for r in results) == 1
            agent_hub.request_create_instance.assert_awaited_once()
        finally:
            for task in tasks:
                task.cancel()

    @pytest.mark.parametrize("final", ["succeeded", "failed", "cancelled"])
    async def test_slot_released_when_job_terminates(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, final: str
    ) -> None:
        """[OPB-REQ-F0813] ジョブが終了状態へ移った時点で解放する（結果の確認を待たない）"""
        tasks = capture_created_tasks(monkeypatch)
        service, agent_hub, slot = self._make(status=final, targets_dir=tmp_path)
        try:
            await service.start(**self._START_KWARGS)
            for task in tasks:
                await asyncio.wait_for(task, timeout=2.0)
            assert slot.holder is None
        finally:
            for task in tasks:
                task.cancel()

    async def test_slot_released_when_create_request_fails(self) -> None:
        """[OPB-REQ-F0813] agentが作成の開始を拒否した場合は解放する"""
        service, agent_hub, slot = self._make(create_ok=False)
        job = await service.start(**self._START_KWARGS)
        assert job.status == ProvisioningStatus.FAILED
        assert slot.holder is None

    async def test_slot_released_when_preflight_fails(self) -> None:
        """[OPB-REQ-F0813] 事前チェックで開始できなかった場合は保持しない"""
        service, agent_hub, slot = self._make()
        agent_hub.is_connected = Mock(return_value=False)
        with pytest.raises(ProvisioningError):
            await service.start(**self._START_KWARGS)
        assert slot.holder is None

    async def test_slot_released_on_cancel(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """[OPB-REQ-F0813] 中止で解放する"""
        tasks = capture_created_tasks(monkeypatch)
        service, agent_hub, slot = self._make(status="running")
        try:
            await service.start(**self._START_KWARGS)
            await service.cancel()
            assert slot.holder is None
        finally:
            for task in tasks:
                task.cancel()

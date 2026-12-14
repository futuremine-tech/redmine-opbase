"""PluginReflectService (opbase.targets.plugin_reflect_service) の単体テスト

事前チェックの順序と応答、排他（JobSlot・InstanceOperationService）の取得と解放、ポーリングで
終了状態へ移ったときの後処理（state_cacheの更新、成功時の予約の取消）、中止・結果の確認を
検証する（1G-DESIGN-plugin-management.md 4.5節・5節・7.3節）。

agentとの通信（agent_hub）とstate_cacheだけをモックし、JobSlot・InstanceOperationService・
PluginReservationStoreは実物を使う（排他・予約の扱い自体が検証対象のため）。

対応要件: OPB-REQ-F0811, F0812, F0813, F0814, F0815, F0817, F0819, F0820
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.targets import plugin_reflect_service as service_module
from opbase.targets.agent_hub import AgentInfoResult
from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.instance_operation_service import (
    InstanceOperationService,
    OperationConflictError,
)
from opbase.targets.job_slot import JobSlot, JobSlotBusyError
from opbase.targets.plugin_reflect_service import (
    BackupExistsError,
    NoReservationsError,
    NotRunningError,
    PluginReflectService,
    PreflightFailedError,
)
from opbase.targets.plugin_reservation_store import PluginReservationStore, Reservation
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import TargetState

TARGET_ID = "primary"
ADD_FOO = Reservation(kind="add", name="foo", url="https://example.com/foo.git", ref=None)
DELETE_BAR = Reservation(kind="delete", name="bar", url=None, ref=None)

PREFLIGHT_OK = {
    "docker_available": True,
    "disk_space_ok": True,
    "backup_space_ok": True,
    "rdc_version_ok": True,
    "residual_backup": None,
}
RESIDUAL = {"display_name": "old-instance", "host_id": "redmine-host-1", "created_at": "2026-12-08T03:21:00Z"}


def make_entry() -> TargetEntry:
    return TargetEntry(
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


def _raw_mem(pct: float) -> dict:
    mem_total = 1_000_000
    return {"mem_total_bytes": mem_total, "mem_available_bytes": int(mem_total * (1 - pct / 100))}


def _state(runtime: str = "running", db: str | None = "running") -> TargetState:
    return TargetState(
        target_id=TARGET_ID,
        runtime_state=runtime,
        last_updated=datetime.now(timezone.utc),
        plugins=[{"name": "bar", "source": "https://example.com/bar.git", "ref": None}],
        db_runtime_state=db,
    )


def _status(status: str, **extra) -> AgentInfoResult:  # noqa: ANN003
    data = {"status": status, "steps": [], "message": None, "detail": None, "restored": False}
    data.update(extra)
    return AgentInfoResult(ok=True, data=data)


@pytest.fixture
def env():
    entry = make_entry()
    agent_hub = Mock()
    agent_hub.is_connected = Mock(return_value=True)
    agent_hub.request_plugin_reflect_preflight = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=dict(PREFLIGHT_OK))
    )
    agent_hub.request_plugin_reflect_start = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"accepted": True})
    )
    agent_hub.request_plugin_reflect_status = AsyncMock(return_value=_status("running"))
    agent_hub.request_plugin_reflect_cancel = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"accepted": True})
    )
    state_cache = Mock()
    state_cache.get = Mock(return_value=_state())
    state_cache.refresh = AsyncMock()
    host_metrics_cache = HostMetricsCache()
    host_metrics_cache.set("redmine-host-1", _raw_mem(30.0))
    job_slot = JobSlot()
    instance_operations = InstanceOperationService()
    reservations = PluginReservationStore()
    service = PluginReflectService(
        agent_hub,
        [entry],
        state_cache,
        host_metrics_cache,
        job_slot,
        instance_operations,
        reservations,
    )
    return SimpleNamespace(
        entry=entry,
        agent_hub=agent_hub,
        state_cache=state_cache,
        host_metrics_cache=host_metrics_cache,
        job_slot=job_slot,
        instance_operations=instance_operations,
        reservations=reservations,
        service=service,
    )


@pytest.fixture
def created_tasks(monkeypatch):
    """start()がasyncio.create_task()で起動するポーリングのTaskを捕捉する（provisioningの
    テストと同じ方式）。ポーリング間隔は0にする"""
    monkeypatch.setattr(service_module, "_POLL_INTERVAL_SECONDS", 0.0)
    tasks: list[asyncio.Task] = []
    original = asyncio.create_task

    def _capturing(coro, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        task = original(coro, *args, **kwargs)
        tasks.append(task)
        return task

    monkeypatch.setattr(asyncio, "create_task", _capturing)
    yield tasks
    for task in tasks:
        task.cancel()


def _reserve(env, *items: Reservation) -> None:  # noqa: ANN001
    for item in items or (ADD_FOO, DELETE_BAR):
        env.reservations.upsert(TARGET_ID, item)


def assert_released(env) -> None:  # noqa: ANN001
    """排他（JobSlot・インスタンス単位）がどちらも解放されている"""
    assert env.job_slot.holder is None
    env.instance_operations.acquire(TARGET_ID)
    env.instance_operations.release(TARGET_ID)


# ---- 開始: 4.5節の確認の順序と応答 ----


async def test_start_rejected_when_other_job_holds_slot(env) -> None:
    """[OPB-REQ-F0813] 1. 他の処理（新規作成）が実行中ならJobSlotBusyError。agentへは問い合わせない"""
    _reserve(env)
    env.job_slot.try_acquire("provisioning")
    with pytest.raises(JobSlotBusyError):
        await env.service.start(TARGET_ID, force_discard_backup=False)
    env.agent_hub.request_plugin_reflect_preflight.assert_not_awaited()
    assert env.job_slot.holder == "provisioning"
    env.instance_operations.acquire(TARGET_ID)  # インスタンス単位の排他は取っていない


async def test_start_rejected_when_instance_operation_in_progress(env) -> None:
    """[OPB-REQ-F0813] 2. 同じインスタンスで操作が実行中ならOperationConflictError。
    取得したジョブスロットは解放する"""
    _reserve(env)
    env.instance_operations.acquire(TARGET_ID)
    with pytest.raises(OperationConflictError):
        await env.service.start(TARGET_ID, force_discard_backup=False)
    assert env.job_slot.holder is None
    env.agent_hub.request_plugin_reflect_preflight.assert_not_awaited()


async def test_start_rejected_when_no_reservations(env) -> None:
    """[OPB-REQ-F0811] 3. 予約が0件ならNoReservationsError"""
    with pytest.raises(NoReservationsError):
        await env.service.start(TARGET_ID, force_discard_backup=False)
    env.agent_hub.request_plugin_reflect_preflight.assert_not_awaited()
    assert_released(env)


async def test_start_rejected_when_agent_not_connected(env) -> None:
    """[OPB-REQ-F0815] 4. (c) agentと通信できなければPreflightFailedError"""
    _reserve(env)
    env.agent_hub.is_connected = Mock(return_value=False)
    with pytest.raises(PreflightFailedError) as excinfo:
        await env.service.start(TARGET_ID, force_discard_backup=False)
    assert "通信できません" in excinfo.value.message
    env.agent_hub.request_plugin_reflect_preflight.assert_not_awaited()
    assert_released(env)


@pytest.mark.parametrize(("pct", "ok"), [(59.9, True), (60.0, False)])
async def test_start_checks_memory_threshold(env, created_tasks, pct: float, ok: bool) -> None:
    """[OPB-REQ-F0815] 5. (b) メモリ使用率は新規作成と同じしきい値（60%以上でNG）"""
    _reserve(env)
    env.host_metrics_cache.set("redmine-host-1", _raw_mem(pct))
    if ok:
        await env.service.start(TARGET_ID, force_discard_backup=False)
        env.agent_hub.request_plugin_reflect_start.assert_awaited_once()
    else:
        with pytest.raises(PreflightFailedError) as excinfo:
            await env.service.start(TARGET_ID, force_discard_backup=False)
        assert "メモリ" in excinfo.value.message
        env.agent_hub.request_plugin_reflect_preflight.assert_not_awaited()
        assert_released(env)


async def test_start_rejected_when_agent_preflight_fails(env) -> None:
    """[OPB-REQ-F0815] 6. agentへの事前チェック要求自体が失敗した場合"""
    _reserve(env)
    env.agent_hub.request_plugin_reflect_preflight = AsyncMock(
        return_value=AgentInfoResult(ok=False, error="timeout")
    )
    with pytest.raises(PreflightFailedError):
        await env.service.start(TARGET_ID, force_discard_backup=False)
    env.agent_hub.request_plugin_reflect_start.assert_not_awaited()
    assert_released(env)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("docker_available", "Docker"),
        ("disk_space_ok", "ディスク"),
        ("backup_space_ok", "バックアップ"),
        ("rdc_version_ok", "RDC"),
    ],
)
async def test_start_rejected_for_each_preflight_item(env, key: str, expected: str) -> None:
    """[OPB-REQ-F0815] 6. (h)(f)・バックアップ先の空き容量・RDCのバージョンのいずれかがNGなら、
    理由を示してPreflightFailedError"""
    _reserve(env)
    data = dict(PREFLIGHT_OK, **{key: False})
    env.agent_hub.request_plugin_reflect_preflight = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=data)
    )
    with pytest.raises(PreflightFailedError) as excinfo:
        await env.service.start(TARGET_ID, force_discard_backup=False)
    assert expected in excinfo.value.message
    env.agent_hub.request_plugin_reflect_start.assert_not_awaited()
    assert_released(env)


async def test_start_rejected_when_residual_backup_exists(env) -> None:
    """[OPB-REQ-F0819] 残存バックアップがあれば、その対象・作成日時を付けてBackupExistsError"""
    _reserve(env)
    env.agent_hub.request_plugin_reflect_preflight = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=dict(PREFLIGHT_OK, residual_backup=RESIDUAL))
    )
    with pytest.raises(BackupExistsError) as excinfo:
        await env.service.start(TARGET_ID, force_discard_backup=False)
    assert excinfo.value.info == RESIDUAL
    env.agent_hub.request_plugin_reflect_start.assert_not_awaited()
    assert env.reservations.list(TARGET_ID) == [ADD_FOO, DELETE_BAR]
    assert_released(env)


async def test_start_with_force_discard_proceeds_despite_residual_backup(env, created_tasks) -> None:
    """[OPB-REQ-F0819] 「バックアップを削除して続行」では、残存バックアップがあっても開始し、
    agentへ破棄を指示する"""
    _reserve(env)
    env.agent_hub.request_plugin_reflect_preflight = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=dict(PREFLIGHT_OK, residual_backup=RESIDUAL))
    )
    await env.service.start(TARGET_ID, force_discard_backup=True)
    kwargs = env.agent_hub.request_plugin_reflect_start.await_args.kwargs
    assert kwargs["force_discard_backup"] is True


async def test_start_sends_snapshot_of_reservations_and_holds_locks(env, created_tasks) -> None:
    """[OPB-REQ-F0811, F0812, F0813] 正常系: agentへ予約の写しを渡して開始し、実行中は
    ジョブスロットとインスタンス単位の排他を保持する"""
    _reserve(env)
    job = await env.service.start(TARGET_ID, force_discard_backup=False)

    env.agent_hub.request_plugin_reflect_start.assert_awaited_once_with(
        "redmine-host-1",
        workspace_path="/opt/redmine-workspaces/primary",
        display_name="本番Redmine",
        host_id="redmine-host-1",
        reservations=[
            {"kind": "add", "name": "foo", "url": "https://example.com/foo.git", "ref": None},
            {"kind": "delete", "name": "bar", "url": None, "ref": None},
        ],
        was_running=True,
        force_discard_backup=False,
    )
    assert job.status == "running"
    assert env.job_slot.holder == "plugin_reflect"
    with pytest.raises(OperationConflictError):
        env.instance_operations.acquire(TARGET_ID)

    # 実行中の予約の変更はジョブに影響しない
    env.reservations.upsert(TARGET_ID, Reservation(kind="delete", name="baz", url=None, ref=None))
    assert job.reservations == [ADD_FOO, DELETE_BAR]


@pytest.mark.parametrize(
    ("runtime", "db", "expected"),
    [
        ("running", "running", True),
        ("running", "stopped", True),
        ("stopped", "running", False),
        ("stopped", "stopped", False),
        ("stopped", None, False),
    ],
)
async def test_start_decides_was_running_from_state_cache(
    env, created_tasks, runtime: str, db: str | None, expected: bool
) -> None:
    """[OPB-REQ-F0811] Redmineのコンテナが稼働中なら、反映前に稼働していたとして渡す。DBだけが
    動いている場合は停止中として扱う（境界値）"""
    _reserve(env)
    env.state_cache.get = Mock(return_value=_state(runtime, db))
    job = await env.service.start(TARGET_ID, force_discard_backup=False)
    assert env.agent_hub.request_plugin_reflect_start.await_args.kwargs["was_running"] is expected
    assert job.was_running is expected


async def test_start_releases_locks_when_agent_rejects_start(env) -> None:
    """[OPB-REQ-F0811] 異常系: agentが開始を拒否した場合（入力の再検証の失敗等）は、理由を示して
    PreflightFailedErrorとし、排他を解放する"""
    _reserve(env)
    env.agent_hub.request_plugin_reflect_start = AsyncMock(
        return_value=AgentInfoResult(ok=False, error="url: httpsのgit URLを指定してください")
    )
    with pytest.raises(PreflightFailedError) as excinfo:
        await env.service.start(TARGET_ID, force_discard_backup=False)
    assert "httpsのgit URL" in excinfo.value.message
    assert env.service.current_job() is None
    assert_released(env)


async def test_concurrent_start_is_rejected_while_preflight_is_awaited(env, created_tasks) -> None:
    """[OPB-REQ-F0813] 事前チェックのagentへの問い合わせ中に届いた2件目の開始要求も拒否する"""
    _reserve(env)
    gate = asyncio.Event()

    async def _slow_preflight(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        await gate.wait()
        return AgentInfoResult(ok=True, data=dict(PREFLIGHT_OK))

    env.agent_hub.request_plugin_reflect_preflight = AsyncMock(side_effect=_slow_preflight)
    first = asyncio.ensure_future(env.service.start(TARGET_ID, force_discard_backup=False))
    await asyncio.sleep(0)
    with pytest.raises(JobSlotBusyError):
        await env.service.start(TARGET_ID, force_discard_backup=False)
    gate.set()
    await first
    env.agent_hub.request_plugin_reflect_start.assert_awaited_once()


# ---- ポーリングと終了時の後処理 ----


async def _start_and_finish(env, created_tasks, *statuses: AgentInfoResult) -> None:  # noqa: ANN001
    _reserve(env)
    env.agent_hub.request_plugin_reflect_status = AsyncMock(side_effect=list(statuses))
    await env.service.start(TARGET_ID, force_discard_backup=False)
    assert created_tasks, "polling task was not started"
    await asyncio.wait_for(created_tasks[-1], timeout=2.0)


async def test_succeeded_releases_locks_refreshes_and_clears_reservations(env, created_tasks) -> None:
    """[OPB-REQ-F0811, F0812] 成功で終了したら、排他を解放し、導入済みプラグイン・コンテナ状態を
    更新し、予約を空にする"""
    steps = [{"name": "check", "state": "done", "rollback": False}]
    await _start_and_finish(env, created_tasks, _status("running"), _status("succeeded", steps=steps))

    status = env.service.current_job_status_dict()
    assert status["status"] == "succeeded"
    assert status["steps"] == steps
    assert_released(env)
    env.state_cache.refresh.assert_awaited_once_with(env.entry)
    assert env.reservations.list(TARGET_ID) == []


@pytest.mark.parametrize("final", ["failed", "cancelled"])
async def test_failed_or_cancelled_keeps_reservations(env, created_tasks, final: str) -> None:
    """[OPB-REQ-F0817, F0820] 失敗・中止で終了したら、排他を解放し状態を更新するが、予約は残す。
    理由・詳細・復元の有無をそのまま保持する"""
    await _start_and_finish(
        env,
        created_tasks,
        _status(final, message="docker compose build に失敗しました", detail="ERROR: x", restored=True),
    )
    status = env.service.current_job_status_dict()
    assert status["status"] == final
    assert status["message"] == "docker compose build に失敗しました"
    assert status["detail"] == "ERROR: x"
    assert status["restored"] is True
    assert_released(env)
    env.state_cache.refresh.assert_awaited_once_with(env.entry)
    assert env.reservations.list(TARGET_ID) == [ADD_FOO, DELETE_BAR]


async def test_was_running_is_updated_from_agent_status(env, created_tasks) -> None:
    """[OPB-REQ-F0811] 異常系: 開始時の状態のキャッシュ（停止中）が実際（稼働中）と食い違う場合、
    agentの状態の応答の`was_running`でジョブを更新し、終了時の状態の表示に使う"""
    env.state_cache.get = Mock(return_value=_state("exited", "exited"))
    await _start_and_finish(
        env, created_tasks, _status("running", was_running=True), _status("cancelled", was_running=True)
    )
    assert env.service.current_job_status_dict()["was_running"] is True


async def test_was_running_is_kept_when_agent_status_omits_it(env, created_tasks) -> None:
    """[OPB-REQ-F0811] 境界値: agentの状態の応答に`was_running`が無い場合は、開始時の値を保つ"""
    env.state_cache.get = Mock(return_value=_state("running", "running"))
    await _start_and_finish(env, created_tasks, _status("running"), _status("succeeded"))
    assert env.service.current_job_status_dict()["was_running"] is True


async def test_polling_continues_when_status_request_fails(env, created_tasks) -> None:
    """[OPB-REQ-F0812] 状態の問い合わせが一時的に失敗しても実行中のまま問い合わせを続ける"""
    await _start_and_finish(
        env,
        created_tasks,
        AgentInfoResult(ok=False, error="timeout"),
        _status("running"),
        _status("succeeded"),
    )
    assert env.service.current_job_status_dict()["status"] == "succeeded"
    assert env.agent_hub.request_plugin_reflect_status.await_count == 3


class _FakeClock:
    """service_module.time の置き換え。asyncioのイベントループの時計には触れない"""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now


def _advancing(clock: _FakeClock, step: float, *results: AgentInfoResult):  # noqa: ANN202
    """問い合わせのたびに時計をstep秒進めてから、resultsを順に返す"""
    remaining = list(results)

    async def _status_request(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        clock.now += step
        return remaining.pop(0)

    return _status_request


@pytest.fixture
def fake_clock(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(service_module, "time", clock)
    return clock


async def test_agent_lost_for_timeout_marks_failed_and_releases(env, created_tasks, fake_clock) -> None:
    """[OPB-REQ-F0821] 正常系: 状態の問い合わせの失敗が最後の成功から10分続いたら、ジョブを失敗とし、
    排他を解放する。ステップは最後に取得した状態のまま、予約は残す（4.7節）"""
    steps = [{"name": "docker compose build", "state": "in_progress", "rollback": False}]
    _reserve(env)
    env.agent_hub.request_plugin_reflect_status = AsyncMock(
        side_effect=_advancing(
            fake_clock,
            300.0,
            _status("running", steps=steps),          # t=1300 成功（最後の成功）
            AgentInfoResult(ok=False, error="agent not connected"),  # t=1600 300秒
            AgentInfoResult(ok=False, error="timeout"),              # t=1900 600秒 → 失敗
            _status("succeeded"),                     # ここまで問い合わせないこと
        )
    )
    await env.service.start(TARGET_ID, force_discard_backup=False)
    await asyncio.wait_for(created_tasks[-1], timeout=2.0)

    status = env.service.current_job_status_dict()
    assert status["status"] == "failed"
    assert status["message"] == (
        "opbase-agentと通信できない状態が10分間続いたため、反映の追跡を終了しました。"
        "opbase-agentは反映を中止して反映前の状態に戻します（戻せなかった場合は、次の反映の開始時に"
        "残ったバックアップとして表示されます）。インスタンスの状態を確認してください。"
    )
    assert status["steps"] == steps
    assert env.agent_hub.request_plugin_reflect_status.await_count == 3
    assert_released(env)
    env.state_cache.refresh.assert_awaited_once_with(env.entry)
    assert env.reservations.list(TARGET_ID) == [ADD_FOO, DELETE_BAR]


async def test_agent_lost_timeout_counts_from_job_creation_without_any_contact(
    env, created_tasks, fake_clock
) -> None:
    """[OPB-REQ-F0821] 正常系: 開始後一度も問い合わせに成功しなくても、ジョブの作成から10分で失敗とする"""
    _reserve(env)
    env.agent_hub.request_plugin_reflect_status = AsyncMock(
        side_effect=_advancing(
            fake_clock,
            600.0,
            AgentInfoResult(ok=False, error="agent not connected"),
            _status("succeeded"),
        )
    )
    await env.service.start(TARGET_ID, force_discard_backup=False)
    await asyncio.wait_for(created_tasks[-1], timeout=2.0)

    assert env.service.current_job_status_dict()["status"] == "failed"
    assert env.agent_hub.request_plugin_reflect_status.await_count == 1
    assert_released(env)


async def test_agent_lost_shorter_than_timeout_keeps_polling(env, created_tasks, fake_clock) -> None:
    """[OPB-REQ-F0821] 境界値: 失敗が最後の成功から10分未満なら継続し、成功で起点が更新される"""
    await _start_and_finish_with(
        env,
        created_tasks,
        _advancing(
            fake_clock,
            299.0,
            AgentInfoResult(ok=False, error="timeout"),  # 299秒
            AgentInfoResult(ok=False, error="timeout"),  # 598秒
            _status("running"),                          # 成功（起点を更新）
            AgentInfoResult(ok=False, error="timeout"),  # 299秒
            AgentInfoResult(ok=False, error="timeout"),  # 598秒
            _status("succeeded"),
        ),
    )
    assert env.service.current_job_status_dict()["status"] == "succeeded"
    assert env.agent_hub.request_plugin_reflect_status.await_count == 6


async def test_agent_without_job_marks_failed_and_releases(env, created_tasks) -> None:
    """[OPB-REQ-F0821] 正常系: agentが反映ジョブを持っていない（idle。agentの再起動等）場合も、
    失敗として排他を解放し、予約は残す（4.7節）"""
    await _start_and_finish(env, created_tasks, AgentInfoResult(ok=True, data={"status": "idle"}))

    status = env.service.current_job_status_dict()
    assert status["status"] == "failed"
    assert status["message"] == (
        "opbase-agentで反映ジョブが見つかりません（opbase-agentの再起動等）。"
        "インスタンスの状態を確認してください。"
    )
    assert_released(env)
    assert env.reservations.list(TARGET_ID) == [ADD_FOO, DELETE_BAR]


async def _start_and_finish_with(env, created_tasks, status_request) -> None:  # noqa: ANN001
    _reserve(env)
    env.agent_hub.request_plugin_reflect_status = AsyncMock(side_effect=status_request)
    await env.service.start(TARGET_ID, force_discard_backup=False)
    await asyncio.wait_for(created_tasks[-1], timeout=2.0)


async def test_status_dict_while_running(env, created_tasks) -> None:
    """[OPB-REQ-F0812] 実行中の状態: 対象・変更内容・ステップ・稼働状態・開始時刻を返す"""
    _reserve(env)
    steps = [{"name": "docker compose build", "state": "in_progress", "rollback": False}]
    env.agent_hub.request_plugin_reflect_status = AsyncMock(return_value=_status("running", steps=steps))
    await env.service.start(TARGET_ID, force_discard_backup=False)
    await asyncio.sleep(0.05)

    status = env.service.current_job_status_dict()
    assert status["status"] == "running"
    assert status["target_id"] == TARGET_ID
    assert status["display_name"] == "本番Redmine"
    assert status["host_id"] == "redmine-host-1"
    assert status["reservations"] == [r.to_dict() for r in (ADD_FOO, DELETE_BAR)]
    assert status["steps"] == steps
    assert status["was_running"] is True
    assert status["restored"] is False
    datetime.fromisoformat(status["started_at"])


def test_status_dict_idle_without_job(env) -> None:
    """[OPB-REQ-F0812] ジョブが無ければidle"""
    assert env.service.current_job_status_dict() == {"status": "idle"}


# ---- 中止・結果の確認 ----


async def test_cancel_requests_agent_and_stays_running_until_restored(env, created_tasks) -> None:
    """[OPB-REQ-F0814] 中止はagentへ伝え、agentが復元を終えて中止を返すまでrunningのまま"""
    _reserve(env)
    await env.service.start(TARGET_ID, force_discard_backup=False)
    await env.service.cancel()

    env.agent_hub.request_plugin_reflect_cancel.assert_awaited_once_with("redmine-host-1")
    assert env.service.current_job_status_dict()["status"] == "running"
    assert env.job_slot.holder == "plugin_reflect"


async def test_cancel_without_running_job_raises(env, created_tasks) -> None:
    """[OPB-REQ-F0814] 異常系: 実行中のジョブが無ければNotRunningError"""
    with pytest.raises(NotRunningError):
        await env.service.cancel()
    await _start_and_finish(env, created_tasks, _status("failed"))
    with pytest.raises(NotRunningError):
        await env.service.cancel()
    env.agent_hub.request_plugin_reflect_cancel.assert_not_awaited()


async def test_acknowledge_clears_finished_job(env, created_tasks) -> None:
    """[OPB-REQ-F0812] 結果の確認で、終了したジョブを片付ける"""
    await _start_and_finish(env, created_tasks, _status("succeeded"))
    env.service.acknowledge()
    assert env.service.current_job_status_dict() == {"status": "idle"}


async def test_acknowledge_ignored_while_running(env, created_tasks) -> None:
    """[OPB-REQ-F0812] 実行中の結果の確認は何もしない"""
    _reserve(env)
    await env.service.start(TARGET_ID, force_discard_backup=False)
    env.service.acknowledge()
    assert env.service.current_job_status_dict()["status"] == "running"


async def test_next_start_allowed_before_acknowledge(env, created_tasks) -> None:
    """[OPB-REQ-F0813] 終了後は結果の確認を待たずに次の反映を開始できる（スロットは終了時点で解放）"""
    await _start_and_finish(env, created_tasks, _status("failed"))
    env.agent_hub.request_plugin_reflect_status = AsyncMock(return_value=_status("running"))
    job = await env.service.start(TARGET_ID, force_discard_backup=False)
    assert job.status == "running"



# ---- 処理ログ（1G-DESIGN-plugin-management.md 4.8節） ----

_LOGGER = "opbase.targets.plugin_reflect_service"


def _messages(caplog, level: int) -> list[str]:  # noqa: ANN001
    return [r.getMessage() for r in caplog.records if r.name == _LOGGER and r.levelno == level]


async def test_processing_log_on_accept_and_finish(env, created_tasks, caplog) -> None:
    """[OPB-REQ-F0821] 正常系: 開始の受付（対象・予約の件数）と終了状態への遷移をINFOで出す"""
    import logging

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _start_and_finish(env, created_tasks, _status("running"), _status("succeeded"))

    infos = _messages(caplog, logging.INFO)
    assert "plugin reflect accepted: target=primary host=redmine-host-1 reservations=2" in infos
    assert "plugin reflect finished: target=primary status=succeeded" in infos


async def test_processing_log_on_agent_lost(env, created_tasks, fake_clock, caplog) -> None:
    """[OPB-REQ-F0821] 正常系: 通信の途絶による追跡の終了をWARNINGで出す"""
    import logging

    _reserve(env)
    env.agent_hub.request_plugin_reflect_status = AsyncMock(
        side_effect=_advancing(fake_clock, 600.0, AgentInfoResult(ok=False, error="timeout"))
    )
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await env.service.start(TARGET_ID, force_discard_backup=False)
        await asyncio.wait_for(created_tasks[-1], timeout=2.0)

    assert "plugin reflect tracking ended: target=primary reason=agent_lost" in _messages(caplog, logging.WARNING)


async def test_processing_log_on_agent_idle(env, created_tasks, caplog) -> None:
    """[OPB-REQ-F0821] 正常系: agentに反映ジョブが無いことによる追跡の終了をWARNINGで出す"""
    import logging

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await _start_and_finish(env, created_tasks, AgentInfoResult(ok=True, data={"status": "idle"}))

    assert "plugin reflect tracking ended: target=primary reason=agent_idle" in _messages(caplog, logging.WARNING)

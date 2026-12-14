"""opbase_agent.plugin_reflect.PluginReflectJob の単体テスト

ステップの組み立て・実行順・失敗時の復元の有無・中止の分岐（検証対象のロジック）は実際に
実行し、外部I/O（`run_command`によるRDC・dockerの実行、`BackupSlot`によるファイル・
dockerボリュームの操作、`docker compose`の設定・状態の取得）だけを置き換える
（1G-DESIGN-plugin-management.md 4.1節〜4.4節、9節）。

対応要件: OPB-REQ-F0811, F0812, F0814, F0816, F0817, F0820
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from opbase_agent import plugin_reflect
from opbase_agent.plugin_reflect import (
    STEP_BACKUP,
    STEP_BUILD,
    STEP_CHECK,
    STEP_DISCARD,
    STEP_MIGRATE,
    STEP_RESTART,
    STEP_ROLLBACK,
    STEP_STOP,
    STEP_STOP_AFTER_CHECK,
    STEP_UP,
    STEP_UP_TEMPORARY,
    BackupError,
    ComposeInfo,
    ContainerCleanupError,
    PluginReflectJob,
    step_add,
    step_remove,
    step_update,
)

WORKSPACE = Path("/home/rdc/ws/redmine-dev")
RDC_BIN = Path("/opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace")
URL_FOO = "https://github.com/example/foo.git"
URL_BAZ = "https://github.com/example/baz.git"
COMPOSE = ComposeInfo(
    project="redmine-dev",
    db_volume="redmine-dev_db_data",
    db_image="postgres:16",
    redmine_image="redmine-dev-redmine",
)

#: 追加・削除・更新を1件ずつ含む予約（追加を先頭に置き、削除が先に実行されることを確かめる）
RESERVATIONS = [
    {"kind": "add", "name": "foo", "url": URL_FOO, "ref": None},
    {"kind": "delete", "name": "bar", "url": None, "ref": None},
    {"kind": "update", "name": "baz", "url": URL_BAZ, "ref": "v2.0.0"},
]

# 実行されるコマンド・保管領域の操作を表すラベル（FakeRunner・FakeSlotが記録する）
L_STOP = "docker compose stop"
L_BUILD = "docker compose build"
L_UP = "docker compose up -d"
L_REMOVE_BAR = "rdc remove-plugin bar --force"
L_ADD_FOO = f"rdc add-plugin {URL_FOO} --name foo"
L_UPDATE_BAZ = f"rdc add-plugin {URL_BAZ} --name baz --ref v2.0.0 --force"
L_MIGRATE = "rdc migrate"
L_CHECK = "rdc check"
S_CREATE = "slot.create"
S_RESTORE = "slot.restore"
S_DISCARD = "slot.discard"
C_REMOVE = "containers.remove"

#: 稼働中だったインスタンスへ RESERVATIONS を反映した場合の、成功時の実行順
SUCCESS_SEQUENCE_RUNNING = [
    L_STOP,
    S_CREATE,
    L_REMOVE_BAR,
    L_ADD_FOO,
    L_UPDATE_BAZ,
    L_BUILD,
    L_MIGRATE,
    L_UP,
    L_CHECK,
    S_DISCARD,
]

#: 成功時のステップ一覧（稼働中だった場合）
SUCCESS_STEPS_RUNNING = [
    STEP_STOP,
    STEP_BACKUP,
    step_remove("bar"),
    step_add("foo"),
    step_update("baz"),
    STEP_BUILD,
    STEP_MIGRATE,
    STEP_UP,
    STEP_CHECK,
    STEP_DISCARD,
]

#: 成功時のステップ一覧（停止中だった場合）。一時的な起動とcheck後の停止を独立したステップにする
SUCCESS_STEPS_STOPPED = [
    STEP_BACKUP,
    step_remove("bar"),
    step_add("foo"),
    step_update("baz"),
    STEP_BUILD,
    STEP_MIGRATE,
    STEP_UP_TEMPORARY,
    STEP_CHECK,
    STEP_STOP_AFTER_CHECK,
    STEP_DISCARD,
]


class _FakeProcess:
    pid = 4242
    returncode = None


class FakeRunner:
    """run_commandの置き換え。実行したコマンドをラベルで`events`へ記録する"""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.calls: list[dict] = []
        self.fail_on: str | None = None
        self.fail_output: list[str] = ["error: something went wrong"]
        self.failed = False
        self.block_on: str | None = None
        self.block_returncode = -15
        self.block_event = asyncio.Event()
        self.blocked = asyncio.Event()
        self.spawned = _FakeProcess()

    def label(self, argv: list[str]) -> str:
        if argv[0] == str(RDC_BIN):
            return "rdc " + " ".join(argv[1:])
        return " ".join(argv)

    async def __call__(self, argv, *, cwd, env, output_tail, on_spawn=None):  # noqa: ANN001
        label = self.label(list(argv))
        self.events.append(label)
        self.calls.append({"argv": list(argv), "cwd": cwd, "env": env, "label": label})
        if on_spawn is not None:
            on_spawn(self.spawned)
        if self.block_on is not None and label == self.block_on:
            self.block_on = None
            self.blocked.set()
            await self.block_event.wait()
            output_tail.append("Terminated")
            return self.block_returncode
        # 同じラベルのコマンド（例: 復元後の再起動のdocker compose up -d）は失敗させない
        if self.fail_on is not None and label == self.fail_on and not self.failed:
            self.failed = True
            for line in self.fail_output:
                output_tail.append(line)
            return 1
        output_tail.append(f"ok: {label}")
        return 0


class FakeSlot:
    """BackupSlotの置き換え。操作を`events`へ記録する"""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.create_meta: dict | None = None
        self.create_error: Exception | None = None
        self.restore_error: Exception | None = None
        self.restore_block = asyncio.Event()
        self.restore_block.set()
        self.restoring = asyncio.Event()

    def __call__(self, backup_dir: Path) -> "FakeSlot":
        return self

    def residual(self) -> dict | None:
        return None

    async def create(self, *, compose, workspace_path, meta) -> None:  # noqa: ANN001
        self.events.append(S_CREATE)
        self.create_meta = dict(meta)
        if self.create_error is not None:
            raise self.create_error

    async def restore(self, *, compose, workspace_path) -> None:  # noqa: ANN001
        self.events.append(S_RESTORE)
        self.restoring.set()
        await self.restore_block.wait()
        if self.restore_error is not None:
            raise self.restore_error

    async def discard(self) -> None:
        self.events.append(S_DISCARD)


@pytest.fixture
def harness(monkeypatch):
    events: list[str] = []
    runner = FakeRunner(events)
    slot = FakeSlot(events)
    terminate = AsyncMock()
    # running: Redmineのコンテナが動いているか。any_running: いずれかのコンテナが動いているか
    # （Noneならrunningと同じ）
    state = {"running": True, "any_running": None}

    async def _detect_running(workspace_path):  # noqa: ANN001, ANN202
        return state["running"]

    async def _detect_any_running(workspace_path):  # noqa: ANN001, ANN202
        return state["running"] if state["any_running"] is None else state["any_running"]

    monkeypatch.setattr(plugin_reflect, "run_command", runner)
    monkeypatch.setattr(plugin_reflect, "BackupSlot", slot)
    monkeypatch.setattr(plugin_reflect, "load_compose_info", AsyncMock(return_value=COMPOSE))
    monkeypatch.setattr(plugin_reflect, "detect_running", _detect_running)
    monkeypatch.setattr(plugin_reflect, "detect_any_running", _detect_any_running)
    monkeypatch.setattr(plugin_reflect, "terminate_process_group", terminate)
    cleanup = {"error": None, "composes": []}

    async def _remove_job_containers(compose):  # noqa: ANN001, ANN202
        events.append(C_REMOVE)
        cleanup["composes"].append(compose)
        if cleanup["error"] is not None:
            raise cleanup["error"]
        return 1

    monkeypatch.setattr(plugin_reflect, "remove_job_containers", _remove_job_containers)

    class H:
        pass

    h = H()
    h.events = events
    h.runner = runner
    h.slot = slot
    h.terminate = terminate
    h.state = state
    h.cleanup = cleanup
    return h


def _job(*, was_running: bool = True, reservations: list[dict] | None = None) -> PluginReflectJob:
    return PluginReflectJob(
        workspace_path=str(WORKSPACE),
        display_name="redmine-dev",
        host_id="host-a",
        reservations=RESERVATIONS if reservations is None else reservations,
        was_running=was_running,
        backup_dir=Path("/var/lib/opbase-agent/backup"),
        rdc_bin=RDC_BIN,
    )


def _names(status: dict) -> list[str]:
    return [s["name"] for s in status["steps"]]


def _step(status: dict, name: str, *, rollback: bool = False) -> dict:
    matches = [s for s in status["steps"] if s["name"] == name and s["rollback"] is rollback]
    assert len(matches) == 1, f"step {name!r} (rollback={rollback}) not found: {status['steps']}"
    return matches[0]


async def _wait_for(predicate, timeout: float = 2.0) -> None:  # noqa: ANN001
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def _wait_until(event: asyncio.Event, task: asyncio.Task, timeout: float = 2.0) -> None:
    """eventがセットされるまで待つ。先にジョブが終了した場合は、その例外・結果を表に出す
    （ジョブが待ち合わせ地点に達せずに終わったことを、タイムアウトではなく原因で示す）"""
    waiter = asyncio.create_task(event.wait())
    done, _ = await asyncio.wait({waiter, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    if waiter not in done:
        waiter.cancel()
        if task in done:
            task.result()
            raise AssertionError("job finished before reaching the expected point")
        raise AssertionError("condition not met in time")


# ---- 成功 ----


async def test_success_when_running_executes_steps_in_order(harness) -> None:
    """[OPB-REQ-F0811] 正常系: 稼働中だった場合、停止→バックアップ→削除→追加・更新→build→
    migrate→起動→check→バックアップ破棄の順に実行する（削除を追加・更新より先に行う）"""
    job = _job(was_running=True)
    await job.run()

    assert harness.events == SUCCESS_SEQUENCE_RUNNING
    status = job.status_dict()
    assert status["status"] == "succeeded"
    assert _names(status) == SUCCESS_STEPS_RUNNING
    assert all(s["state"] == "done" and s["rollback"] is False for s in status["steps"])
    assert status["restored"] is False
    assert status["message"] is None
    assert status["detail"] is None


async def test_success_when_stopped_starts_temporarily_and_stops_after_check(harness) -> None:
    """[OPB-REQ-F0811] 正常系: 停止中だった場合、最初の停止を行わず、checkのために一時的に
    起動し、check成功後に停止してからバックアップを破棄する。一時的な起動とcheck後の停止は、
    それぞれ独立したステップとして表示する"""
    harness.state["running"] = False
    job = _job(was_running=False)
    await job.run()

    assert harness.events == [
        S_CREATE,
        L_REMOVE_BAR,
        L_ADD_FOO,
        L_UPDATE_BAZ,
        L_BUILD,
        L_MIGRATE,
        L_UP,
        L_CHECK,
        L_STOP,
        S_DISCARD,
    ]
    status = job.status_dict()
    assert status["status"] == "succeeded"
    assert _names(status) == SUCCESS_STEPS_STOPPED
    assert all(step["state"] == "done" for step in status["steps"])


async def test_actual_container_state_overrides_was_running(harness) -> None:
    """[OPB-REQ-F0811] backendから渡された稼働状態と実際の状態が食い違う場合は、実際の状態を
    優先し、バックアップのメタデータへ記録する"""
    harness.state["running"] = True
    job = _job(was_running=False)
    await job.run()

    assert harness.events[0] == L_STOP
    assert harness.slot.create_meta["was_running"] is True


async def test_db_only_running_is_treated_as_stopped(harness) -> None:
    """[OPB-REQ-F0811] 境界値: Redmineが停止しDBだけが動いている場合は停止中として扱う。最初に
    停止してからバックアップへ進み、checkのための一時的な起動の後は停止したままで終える"""
    harness.state["running"] = False
    harness.state["any_running"] = True
    job = _job(was_running=False)
    await job.run()

    assert harness.events[:2] == [L_STOP, S_CREATE]
    assert harness.events[-3:] == [L_CHECK, L_STOP, S_DISCARD]
    status = job.status_dict()
    assert status["status"] == "succeeded"
    assert status["was_running"] is False
    assert _names(status) == [STEP_STOP] + SUCCESS_STEPS_STOPPED
    assert harness.slot.create_meta["was_running"] is False


async def test_db_only_running_failure_after_backup_does_not_restart(harness) -> None:
    """[OPB-REQ-F0811, F0817] 境界値: DBだけが動いていた場合の失敗では、復元後に再起動しない"""
    harness.state["running"] = False
    harness.state["any_running"] = True
    harness.runner.fail_on = L_BUILD
    job = _job(was_running=False)
    await job.run()

    assert [s["name"] for s in job.status_dict()["steps"] if s["rollback"]] == [STEP_ROLLBACK, STEP_DISCARD]


async def test_status_dict_reports_actual_was_running(harness) -> None:
    """[OPB-REQ-F0811] 状態の応答の`was_running`は、実際の状態に合わせた値を返す（opbaseが終了時の
    インスタンスの状態の表示に使う）"""
    harness.state["running"] = True
    job = _job(was_running=False)
    await job.run()

    assert job.status_dict()["was_running"] is True


async def test_commands_run_in_workspace_with_https_only_git(harness) -> None:
    """[OPB-REQ-F0811] RDCはワークスペースをcwdとして実行し、`GIT_ALLOW_PROTOCOL=https`を付ける"""
    await _job().run()

    assert harness.runner.calls
    for call in harness.runner.calls:
        assert call["cwd"] == WORKSPACE
        if call["label"].startswith("rdc "):
            assert call["env"]["GIT_ALLOW_PROTOCOL"] == "https"


async def test_ref_is_passed_only_when_specified(harness) -> None:
    """[OPB-REQ-F0811] refを省略した予約には`--ref`を付けない"""
    await _job().run()

    add_foo = next(c for c in harness.runner.calls if c["label"] == L_ADD_FOO)
    assert "--ref" not in add_foo["argv"]


async def test_backup_metadata_records_target(harness) -> None:
    """[OPB-REQ-F0816] バックアップのメタデータに対象（ワークスペース・ホスト・表示名）と
    作成日時・稼働状態を記録する"""
    await _job().run()

    meta = harness.slot.create_meta
    assert meta["workspace_path"] == str(WORKSPACE)
    assert meta["host_id"] == "host-a"
    assert meta["display_name"] == "redmine-dev"
    assert meta["was_running"] is True
    assert meta["created_at"]


# ---- バックアップ完了後の失敗（復元あり） ----


@pytest.mark.parametrize(
    ("fail_label", "failed_step", "not_run_steps"),
    [
        (L_REMOVE_BAR, step_remove("bar"), [step_add("foo"), STEP_BUILD, STEP_CHECK]),
        (L_ADD_FOO, step_add("foo"), [step_update("baz"), STEP_BUILD]),
        (L_UPDATE_BAZ, step_update("baz"), [STEP_BUILD, STEP_MIGRATE]),
        (L_BUILD, STEP_BUILD, [STEP_MIGRATE, STEP_UP, STEP_CHECK]),
        (L_MIGRATE, STEP_MIGRATE, [STEP_UP, STEP_CHECK]),
        (L_UP, STEP_UP, [STEP_CHECK]),
        (L_CHECK, STEP_CHECK, []),
    ],
)
async def test_failure_after_backup_restores_and_restarts(
    harness, fail_label: str, failed_step: str, not_run_steps: list[str]
) -> None:
    """[OPB-REQ-F0817] 異常系: バックアップ完了後のいずれのステップで失敗しても、以降のステップを
    実行せず、停止→復元→（稼働中だったので）再起動→バックアップ破棄を行う"""
    harness.runner.fail_on = fail_label
    job = _job(was_running=True)
    await job.run()

    fail_index = harness.events.index(fail_label)
    assert harness.events[fail_index + 1 :] == [C_REMOVE, L_STOP, S_RESTORE, L_UP, S_DISCARD]
    assert harness.cleanup["composes"] == [COMPOSE]

    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is True
    assert failed_step in status["message"]
    assert _step(status, failed_step)["state"] == "failed"
    for name in not_run_steps:
        assert _step(status, name)["state"] == "pending"
    assert _step(status, STEP_DISCARD)["state"] == "pending"
    rollback_steps = [s for s in status["steps"] if s["rollback"]]
    assert [s["name"] for s in rollback_steps] == [STEP_ROLLBACK, STEP_RESTART, STEP_DISCARD]
    assert all(s["state"] == "done" for s in rollback_steps)


@pytest.mark.parametrize("fail_label", [L_BUILD, L_CHECK])
async def test_failure_after_backup_does_not_restart_when_was_stopped(
    harness, fail_label: str
) -> None:
    """[OPB-REQ-F0817] 異常系: 停止中だった場合は、復元後に再起動しない"""
    harness.state["running"] = False
    harness.runner.fail_on = fail_label
    job = _job(was_running=False)
    await job.run()

    fail_index = harness.events.index(fail_label)
    assert harness.events[fail_index + 1 :] == [C_REMOVE, L_STOP, S_RESTORE, S_DISCARD]
    status = job.status_dict()
    assert status["status"] == "failed"
    assert [s["name"] for s in status["steps"] if s["rollback"]] == [STEP_ROLLBACK, STEP_DISCARD]


async def test_failure_at_stop_after_check_restores_without_restart(harness) -> None:
    """[OPB-REQ-F0817] 異常系: 停止中だった場合のcheck後の停止で失敗したら、他のバックアップ完了後の
    失敗と同じく復元し（再起動はしない）、失敗したステップとして停止のステップを示す"""
    harness.state["running"] = False
    harness.runner.fail_on = L_STOP
    job = _job(was_running=False)
    await job.run()

    fail_index = harness.events.index(L_STOP)
    assert harness.events[:fail_index] == [
        S_CREATE, L_REMOVE_BAR, L_ADD_FOO, L_UPDATE_BAZ, L_BUILD, L_MIGRATE, L_UP, L_CHECK,
    ]
    assert harness.events[fail_index + 1 :] == [C_REMOVE, L_STOP, S_RESTORE, S_DISCARD]
    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is True
    assert STEP_STOP_AFTER_CHECK in status["message"]
    assert _step(status, STEP_CHECK)["state"] == "done"
    assert _step(status, STEP_STOP_AFTER_CHECK)["state"] == "failed"
    assert [s["name"] for s in status["steps"] if s["rollback"]] == [STEP_ROLLBACK, STEP_DISCARD]


async def test_failure_detail_is_tail_of_failed_command_output(harness) -> None:
    """[OPB-REQ-F0820] 異常系: detailは失敗したコマンドの出力の末尾200行"""
    harness.runner.fail_on = L_BUILD
    harness.runner.fail_output = [f"line {i}" for i in range(250)]
    job = _job()
    await job.run()

    detail = job.status_dict()["detail"]
    lines = detail.split("\n")
    assert len(lines) == 200
    assert lines[0] == "line 50"
    assert lines[-1] == "line 249"
    assert "ok: " not in detail


# ---- バックアップ完了前の失敗（復元なし） ----


async def test_failure_at_stop_does_not_back_up_or_restore(harness) -> None:
    """[OPB-REQ-F0817] 異常系: 停止で失敗した場合は、バックアップ・復元を行わず、
    反映前の状態（稼働中）へ戻すために起動する"""
    harness.runner.fail_on = L_STOP
    job = _job(was_running=True)
    await job.run()

    assert harness.events == [L_STOP, L_UP]
    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is False
    assert _step(status, STEP_STOP)["state"] == "failed"
    assert _step(status, STEP_BACKUP)["state"] == "pending"
    assert _step(status, STEP_RESTART, rollback=True)["state"] == "done"


async def test_failure_at_backup_discards_partial_backup_and_restarts(harness) -> None:
    """[OPB-REQ-F0817] 異常系: バックアップの作成で失敗した場合は、作りかけのバックアップを
    破棄し、復元は行わずに反映前の状態（稼働中）へ戻す"""
    harness.slot.create_error = BackupError("docker run failed: no space left on device")
    job = _job(was_running=True)
    await job.run()

    assert harness.events == [L_STOP, S_CREATE, C_REMOVE, S_DISCARD, L_UP]
    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is False
    assert _step(status, STEP_BACKUP)["state"] == "failed"
    assert "no space left on device" in status["detail"]
    assert S_RESTORE not in harness.events


async def test_failure_at_backup_when_stopped_does_not_start(harness) -> None:
    """[OPB-REQ-F0817] 異常系: 停止中だった場合は、バックアップ失敗後も起動しない"""
    harness.state["running"] = False
    harness.slot.create_error = BackupError("tar failed")
    job = _job(was_running=False)
    await job.run()

    assert harness.events == [S_CREATE, C_REMOVE, S_DISCARD]
    assert [s for s in job.status_dict()["steps"] if s["rollback"]] == []


# ---- 復元自体の失敗 ----


async def test_restore_failure_keeps_backup_and_asks_manual_check(harness) -> None:
    """[OPB-REQ-F0817, F0819] 異常系: 復元自体に失敗した場合は、バックアップを破棄せずに残し、
    再起動もせず、手作業での確認が必要であることを示して失敗で終える"""
    harness.runner.fail_on = L_MIGRATE
    harness.slot.restore_error = BackupError("tar: Unexpected EOF in archive")
    job = _job(was_running=True)
    await job.run()

    restore_index = harness.events.index(S_RESTORE)
    assert harness.events[restore_index + 1 :] == []
    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is False
    assert "手作業" in status["message"]
    assert _step(status, STEP_ROLLBACK, rollback=True)["state"] == "failed"
    assert "Unexpected EOF" in status["detail"]


async def test_cleanup_failure_during_rollback_keeps_backup_and_asks_manual_check(harness) -> None:
    """[OPB-REQ-F0814, F0817] 異常系: 復元の最初の反映のコンテナの削除に失敗した場合は、復元の
    失敗として扱い、DBを戻さず、バックアップを残して手作業での確認を求める"""
    harness.runner.fail_on = L_MIGRATE
    harness.cleanup["error"] = ContainerCleanupError("docker rm failed")
    job = _job(was_running=True)
    await job.run()

    fail_index = harness.events.index(L_MIGRATE)
    assert harness.events[fail_index + 1 :] == [C_REMOVE]
    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is False
    assert "手作業" in status["message"]
    assert _step(status, STEP_ROLLBACK, rollback=True)["state"] == "failed"
    assert "docker rm failed" in status["detail"]


async def test_cleanup_failure_before_backup_complete_keeps_partial_backup(harness) -> None:
    """[OPB-REQ-F0814, F0817] 異常系: バックアップの完了前に、反映のコンテナの削除に失敗した場合は、
    作りかけのバックアップを破棄せず、起動もせず、手作業での確認を求めて失敗で終える"""
    harness.slot.create_error = BackupError("tar failed")
    harness.cleanup["error"] = ContainerCleanupError("docker ps failed")
    job = _job(was_running=True)
    await job.run()

    assert harness.events == [L_STOP, S_CREATE, C_REMOVE]
    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is False
    assert "手作業" in status["message"]
    assert "docker ps failed" in status["detail"]


async def test_failure_at_stop_does_not_remove_containers(harness) -> None:
    """[OPB-REQ-F0814] 境界値: バックアップの作成を始める前（停止）の失敗では、反映のコンテナを
    使っていないため削除しない"""
    harness.runner.fail_on = L_STOP
    await _job(was_running=True).run()
    assert C_REMOVE not in harness.events


# ---- 中止 ----


async def test_cancel_after_backup_terminates_command_and_restores(harness) -> None:
    """[OPB-REQ-F0814, F0817] 中止: バックアップ完了後に中止した場合、実行中のコマンドの
    プロセスグループを止め、復元してから中止で終える"""
    harness.runner.block_on = L_BUILD
    job = _job(was_running=True)
    task = asyncio.create_task(job.run())
    await _wait_until(harness.runner.blocked, task)

    assert job.status_dict()["status"] == "running"
    assert _step(job.status_dict(), STEP_BUILD)["state"] == "in_progress"
    assert job.request_cancel() is True
    await _wait_for(lambda: harness.terminate.await_count == 1)
    assert harness.terminate.await_args.args[0] is harness.runner.spawned
    harness.runner.block_event.set()
    await asyncio.wait_for(task, timeout=2.0)

    build_index = harness.events.index(L_BUILD)
    assert harness.events[build_index + 1 :] == [C_REMOVE, L_STOP, S_RESTORE, L_UP, S_DISCARD]
    status = job.status_dict()
    assert status["status"] == "cancelled"
    assert status["restored"] is True
    assert _step(status, STEP_MIGRATE)["state"] == "pending"


async def test_cancel_before_backup_does_not_restore(harness) -> None:
    """[OPB-REQ-F0814, F0817] 中止: バックアップ完了前（停止中）に中止した場合は、復元せずに
    反映前の状態（稼働中）へ戻して中止で終える"""
    harness.runner.block_on = L_STOP
    job = _job(was_running=True)
    task = asyncio.create_task(job.run())
    await _wait_until(harness.runner.blocked, task)

    assert job.request_cancel() is True
    harness.runner.block_event.set()
    await asyncio.wait_for(task, timeout=2.0)

    assert harness.events == [L_STOP, L_UP]
    status = job.status_dict()
    assert status["status"] == "cancelled"
    assert status["restored"] is False


async def test_cancel_is_refused_while_restoring(harness) -> None:
    """[OPB-REQ-F0814] 中止: 復元中の中止の要求は受け付けず、復元を最後まで行う。
    復元中もstatusはrunningのまま"""
    harness.runner.fail_on = L_BUILD
    harness.slot.restore_block.clear()
    job = _job(was_running=True)
    task = asyncio.create_task(job.run())
    await _wait_until(harness.slot.restoring, task)

    assert job.status_dict()["status"] == "running"
    assert _step(job.status_dict(), STEP_ROLLBACK, rollback=True)["state"] == "in_progress"
    assert job.request_cancel() is False
    harness.slot.restore_block.set()
    await asyncio.wait_for(task, timeout=2.0)

    status = job.status_dict()
    assert status["status"] == "failed"
    assert status["restored"] is True
    harness.terminate.assert_not_awaited()


async def test_cancel_after_finish_is_refused(harness) -> None:
    """[OPB-REQ-F0814] 中止: 終了後の中止の要求は受け付けない"""
    job = _job()
    await job.run()
    assert job.request_cancel() is False


# ---- 実行中の状態 ----


async def test_status_while_running_shows_current_and_pending_steps(harness) -> None:
    """[OPB-REQ-F0812] 実行中は、完了したステップ・実行中のステップ・未実行のステップを区別する"""
    harness.runner.block_on = L_MIGRATE
    job = _job(was_running=True)
    task = asyncio.create_task(job.run())
    await _wait_until(harness.runner.blocked, task)

    status = job.status_dict()
    assert status["status"] == "running"
    assert _step(status, STEP_BUILD)["state"] == "done"
    assert _step(status, STEP_MIGRATE)["state"] == "in_progress"
    assert _step(status, STEP_UP)["state"] == "pending"

    harness.runner.block_returncode = 0
    harness.runner.block_event.set()
    await asyncio.wait_for(task, timeout=2.0)



# ---- 4.7節の打ち切りの理由 ----


async def test_request_cancel_with_reason_uses_reason_as_message_head(harness) -> None:
    """[OPB-REQ-F0821] 異常系: 理由付きで中止した場合、終了時のmessageの先頭を理由にし、
    バックアップ完了後なら反映前の状態に戻す"""
    reason = "opbaseからの状態の確認が10分間途絶えたため、反映を中止しました。"
    harness.runner.block_on = L_BUILD
    job = _job(was_running=True)
    task = asyncio.create_task(job.run())
    await _wait_until(harness.runner.blocked, task)

    assert job.request_cancel(reason=reason) is True
    harness.runner.block_event.set()
    await asyncio.wait_for(task, timeout=2.0)

    status = job.status_dict()
    assert status["status"] == "cancelled"
    assert status["restored"] is True
    assert status["message"] == reason + "反映前の状態に戻しました。"


# ---- 4.8節の処理ログ ----


def _reflect_logs(caplog) -> list[str]:  # noqa: ANN001
    return [r.getMessage() for r in caplog.records if r.name == "opbase_agent.plugin_reflect"]


async def test_processing_log_on_success(harness, caplog) -> None:
    """[OPB-REQ-F0821] 正常系: 反映の開始（ワークスペース・稼働状態・予約）、各ステップの開始と
    終了、反映の終了をINFOで出す"""
    import logging

    with caplog.at_level(logging.INFO, logger="opbase_agent.plugin_reflect"):
        await _job(was_running=True).run()

    logs = _reflect_logs(caplog)
    started = [m for m in logs if m.startswith("plugin reflect started:")]
    assert len(started) == 1
    for part in (f"workspace={WORKSPACE}", "was_running=True", "delete bar", "add foo", "update baz (ref=v2.0.0)"):
        assert part in started[0]
    for name in SUCCESS_STEPS_RUNNING:
        assert any(m == f"plugin reflect step started: {name}" for m in logs), name
        assert any(m.startswith(f"plugin reflect step finished: {name} result=done") for m in logs), name
    assert any(m.startswith("plugin reflect finished: status=succeeded restored=False") for m in logs)


async def test_processing_log_on_failure_includes_exit_code_and_rollback_steps(harness, caplog) -> None:
    """[OPB-REQ-F0821] 正常系: 失敗したステップの終了コードと、復元のステップの経過、終了の状態を出す"""
    import logging

    harness.runner.fail_on = L_BUILD
    with caplog.at_level(logging.INFO, logger="opbase_agent.plugin_reflect"):
        await _job(was_running=True).run()

    logs = _reflect_logs(caplog)
    assert any(
        m.startswith(f"plugin reflect step finished: {STEP_BUILD} result=failed exit_code=1") for m in logs
    )
    for name in (STEP_ROLLBACK, STEP_RESTART):
        assert any(m == f"plugin reflect step started: {name}" for m in logs), name
        assert any(m.startswith(f"plugin reflect step finished: {name} result=done") for m in logs), name
    assert any(m.startswith("plugin reflect finished: status=failed restored=True") for m in logs)

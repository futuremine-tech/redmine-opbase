"""PluginReflectService: プラグインの予約の反映ジョブの状態管理
(1G-DESIGN-plugin-management.md 3節・4.5節・5節・7.3節参照)

新規作成（provisioning_service.py）と同じ「受付→agentでバックグラウンド実行→5秒間隔の
ポーリング」の非同期ジョブ。システム全体で1件まで（JobSlotを新規作成と共有）、かつ同じ
インスタンスへの起動・停止等とは排他（InstanceOperationService.acquire/release）。

対応要件: OPB-REQ-F0811, F0812, F0813, F0814, F0815, F0817, F0819, F0820
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from opbase.targets import provisioning_service
from opbase.targets.job_slot import JobSlot
from opbase.targets.plugin_reservation_store import PluginReservationStore, Reservation
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import _target_id

logger = logging.getLogger(__name__)

_POLL_INTERVAL_SECONDS = 5.0

#: 状態の問い合わせの失敗がこの秒数続いたら、ジョブを失敗として排他を解放する（4.7節）
_AGENT_LOST_TIMEOUT_SECONDS = 600.0

_AGENT_LOST_MESSAGE = (
    "opbase-agentと通信できない状態が10分間続いたため、反映の追跡を終了しました。"
    "opbase-agentは反映を中止して反映前の状態に戻します（戻せなかった場合は、次の反映の開始時に"
    "残ったバックアップとして表示されます）。インスタンスの状態を確認してください。"
)

#: JobSlot（1G-DESIGN-plugin-management.md 5.1節）での反映の種別
_JOB_KIND = "plugin_reflect"

_TERMINAL = ("succeeded", "failed", "cancelled")

#: agentの事前チェックの各項目がNGの場合の理由（4.5節の6）
_PREFLIGHT_MESSAGES = {
    "docker_available": "対象ホストのDockerデーモンに接続できません",
    "disk_space_ok": "対象ホストのディスク空き容量が不足しています",
    "backup_space_ok": "バックアップの保管先の空き容量が不足しています",
    "rdc_version_ok": (
        "対象ホストのRDC（redmine-docker-workspace-tool）が古いため反映できません。"
        "opbase-agentを更新してください"
    ),
}


class NoReservationsError(RuntimeError):
    """予約が0件"""


class PreflightFailedError(RuntimeError):
    """事前チェックで開始できない。messageは利用者向けの理由"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class BackupExistsError(RuntimeError):
    """残存バックアップがある。infoは{"display_name", "host_id", "created_at"}"""

    def __init__(self, info: dict) -> None:
        super().__init__(str(info))
        self.info = info


class NotRunningError(RuntimeError):
    """中止の対象となる実行中のジョブが無い"""


@dataclass
class PluginReflectJob:
    target_id: str
    host_id: str
    workspace_path: str
    display_name: str
    reservations: list[Reservation]  # 開始時点の写し
    status: Literal["running", "succeeded", "failed", "cancelled"]
    was_running: bool
    steps: list[dict] = field(default_factory=list)  # {"name", "state", "rollback": bool}
    message: str | None = None
    detail: str | None = None
    restored: bool = False
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    #: 最後に状態の問い合わせに成功した時刻（time.monotonic()）
    last_contact_at: float = field(default_factory=lambda: time.monotonic())


class PluginReflectService:
    def __init__(
        self,
        agent_hub,
        entries: list[TargetEntry],
        state_cache,
        host_metrics_cache,
        job_slot: JobSlot,
        instance_operations,
        reservations: PluginReservationStore,
    ) -> None:
        self._agent_hub = agent_hub
        self._entries = entries
        self._state_cache = state_cache
        self._host_metrics_cache = host_metrics_cache
        self._job_slot = job_slot
        self._instance_operations = instance_operations
        self._reservations = reservations
        self._job: PluginReflectJob | None = None
        self._poll_task: asyncio.Task | None = None

    def current_job(self) -> PluginReflectJob | None:
        return self._job

    def _find_entry(self, target_id: str) -> TargetEntry:
        entry = next((e for e in self._entries if _target_id(e) == target_id), None)
        if entry is None:
            raise LookupError(target_id)
        return entry

    def _release(self, target_id: str) -> None:
        self._job_slot.release(_JOB_KIND)
        self._instance_operations.release(target_id)

    def _was_running(self, target_id: str) -> bool:
        state = self._state_cache.get(target_id)
        if state is None:
            return False
        # 稼働中かどうかはRedmineのコンテナで判断する（DBだけが動いている場合は停止中。1G-DESIGN 4.1節）
        return state.runtime_state == "running"

    async def start(self, target_id: str, *, force_discard_backup: bool) -> PluginReflectJob:
        """4.5節の順に確認し、ジョブを作ってagentへ開始を要求する。
        JobSlotBusyError / OperationConflictError / NoReservationsError /
        PreflightFailedError(message) / BackupExistsError(info) を送出しうる"""
        entry = self._find_entry(target_id)
        # 1・2: 最初のawaitより前に、判定と取得をまとめて行う（5.1節・5.2節）
        self._job_slot.try_acquire(_JOB_KIND)
        try:
            self._instance_operations.acquire(target_id)
        except BaseException:
            self._job_slot.release(_JOB_KIND)
            raise
        try:
            return await self._start_holding_locks(entry, target_id, force_discard_backup)
        except BaseException:
            self._release(target_id)
            raise

    async def _start_holding_locks(
        self, entry: TargetEntry, target_id: str, force_discard_backup: bool
    ) -> PluginReflectJob:
        # 3: 予約（開始時点の写し）
        reservations = self._reservations.list(target_id)
        if not reservations:
            raise NoReservationsError()
        host_id = entry.host_id

        # 4: (c) agentとの疎通
        if not self._agent_hub.is_connected(host_id):
            raise PreflightFailedError("対象ホストのopbase-agentと通信できません")

        # 5: (b) メモリ使用率（新規作成と同じしきい値）
        mem_pct = self._host_metrics_cache.mem_pct(host_id)
        threshold = provisioning_service.MEM_PCT_THRESHOLD
        if mem_pct is not None and mem_pct >= threshold:
            raise PreflightFailedError(
                f"対象ホストのメモリ使用率が高いため反映を開始できません（{threshold:g}%以上）"
            )

        # 6: agentの事前チェック
        preflight = await self._agent_hub.request_plugin_reflect_preflight(
            host_id, workspace_path=entry.workspace_path
        )
        if not preflight.ok or not isinstance(preflight.data, dict):
            raise PreflightFailedError(
                f"対象ホストの事前チェックに失敗しました（{preflight.error or '応答が不正です'}）"
            )
        reasons = [
            message for key, message in _PREFLIGHT_MESSAGES.items() if preflight.data.get(key) is not True
        ]
        if reasons:
            raise PreflightFailedError("\n".join(reasons))
        residual = preflight.data.get("residual_backup")
        if residual and not force_discard_backup:
            raise BackupExistsError(dict(residual))

        was_running = self._was_running(target_id)
        job = PluginReflectJob(
            target_id=target_id,
            host_id=host_id,
            workspace_path=entry.workspace_path,
            display_name=entry.display_name,
            reservations=reservations,
            status="running",
            was_running=was_running,
        )
        result = await self._agent_hub.request_plugin_reflect_start(
            host_id,
            workspace_path=entry.workspace_path,
            display_name=entry.display_name,
            host_id=host_id,
            reservations=[r.to_dict() for r in reservations],
            was_running=was_running,
            force_discard_backup=force_discard_backup,
        )
        if not result.ok:
            raise PreflightFailedError(result.error or "対象ホストで反映を開始できませんでした")

        logger.info(
            "plugin reflect accepted: target=%s host=%s reservations=%d",
            target_id,
            host_id,
            len(reservations),
        )
        self._job = job
        self._poll_task = asyncio.create_task(self._poll_until_terminal(job, entry))
        return job

    async def _poll_until_terminal(self, job: PluginReflectJob, entry: TargetEntry) -> None:
        """5秒間隔でagentへ状態を問い合わせ、終了状態へ移ったら後処理を行う"""
        try:
            while True:
                if await self._poll_once(job):
                    break
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        finally:
            if job.status == "running":
                # 想定外の例外・キャンセルでポーリングが止まった場合も、排他を残さない
                job.status = "failed"
                job.message = job.message or "反映の状態を確認できなくなりました。インスタンスの状態を確認してください。"
            self._release(job.target_id)
            logger.info("plugin reflect finished: target=%s status=%s", job.target_id, job.status)
        try:
            await self._state_cache.refresh(entry)
        except Exception:  # noqa: BLE001 - 状態の更新の失敗で後処理を止めない
            logger.exception("state_cache.refresh failed after plugin reflect")
        if job.status == "succeeded":
            self._reservations.clear(job.target_id)

    async def _poll_once(self, job: PluginReflectJob) -> bool:
        """1回問い合わせて反映する。終了状態に達したらTrue"""
        result = await self._agent_hub.request_plugin_reflect_status(job.host_id)
        if not result.ok or not isinstance(result.data, dict):
            if time.monotonic() - job.last_contact_at >= _AGENT_LOST_TIMEOUT_SECONDS:
                # agentとの通信断が続いた。排他を持ち続けないよう失敗とする（4.7節）
                logger.warning("plugin reflect tracking ended: target=%s reason=agent_lost", job.target_id)
                job.status = "failed"
                job.message = _AGENT_LOST_MESSAGE
                return True
            return False
        job.last_contact_at = time.monotonic()
        data = result.data
        status = data.get("status")
        if status == "idle":
            # agentがジョブを持っていない（agentの再起動等）
            logger.warning("plugin reflect tracking ended: target=%s reason=agent_idle", job.target_id)
            job.status = "failed"
            job.message = (
                "opbase-agentで反映ジョブが見つかりません（opbase-agentの再起動等）。"
                "インスタンスの状態を確認してください。"
            )
            return True
        job.steps = list(data.get("steps") or [])
        job.message = data.get("message")
        job.detail = data.get("detail")
        job.restored = bool(data.get("restored"))
        if isinstance(data.get("was_running"), bool):
            job.was_running = data["was_running"]
        if status in _TERMINAL:
            job.status = status
            return True
        return False

    async def cancel(self) -> None:
        """実行中のジョブの中止をagentへ要求する。実行中のジョブが無ければNotRunningError。
        状態は、agentが復元を終えて中止を返すまでrunningのまま（7.3節）"""
        job = self._job
        if job is None or job.status != "running":
            raise NotRunningError()
        await self._agent_hub.request_plugin_reflect_cancel(job.host_id)

    def acknowledge(self) -> None:
        """終了したジョブの結果の確認。実行中は何もしない"""
        if self._job is not None and self._job.status != "running":
            self._job = None

    def current_job_status_dict(self) -> dict:
        """{"status": "idle"} または {status, target_id, display_name, host_id, reservations,
        steps, message, detail, was_running, restored, started_at}"""
        job = self._job
        if job is None:
            return {"status": "idle"}
        return {
            "status": job.status,
            "target_id": job.target_id,
            "display_name": job.display_name,
            "host_id": job.host_id,
            "reservations": [r.to_dict() for r in job.reservations],
            "steps": job.steps,
            "message": job.message,
            "detail": job.detail,
            "was_running": job.was_running,
            "restored": job.restored,
            "started_at": job.started_at.isoformat(),
        }

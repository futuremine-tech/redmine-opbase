"""ProvisioningService: インスタンス作成ジョブの状態管理
(20-DESIGN-INTERNAL.md「内部設計（追加6）」#### targets/provisioning_service.py」参照)

システム全体で単一ジョブの状態（`job_id`・`host_id`・状態・ステップ・失敗理由・結果概要）を
保持する。複数ホストへの同時作成やジョブキューは設けない（[OPB-REQ-F0701]）。

`_poll_until_terminal()`は「1回問い合わせ→終端状態なら即終了、非終端ならsleepしてから
再問い合わせ」という順序で実装する（STEP3のテストがこの順序を前提にしている、
STEP3着手時の横断チェック・design_log.md参照）。

対応要件: OPB-REQ-F0701, F0702, F0703, F0705, F0706, F0707, F0708, F0709, F0711
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from opbase.targets import registry
from opbase.targets.job_slot import JobSlot, JobSlotBusyError
from opbase.targets.registry import TargetEntry

#: メモリ使用率のしきい値（%）。00-REQUIREMENTS.md 7節「事前チェックのメモリ使用率
#: しきい値を固定値とするか設定可能にするかは設計フェーズで検討する」が未解決のまま
#: 実装に至ったため、既存のOPBASE_THRESHOLD_CPU_WARNING_PCT等とは独立の暫定固定値とする
#: （要再検討）。
MEM_PCT_THRESHOLD = 60.0
#: 既存の参照のための別名
_MEM_PCT_THRESHOLD = MEM_PCT_THRESHOLD

#: JobSlot（1G-DESIGN-plugin-management.md 5.1節）での新規作成の種別
_JOB_KIND = "provisioning"

_POLL_INTERVAL_SECONDS = 5.0
_PUBLISH_STEP_NAME = "公開設定"  # OPB-REQ-F0712: 公開設定の追加を表すステップ名


class ProvisioningStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ProvisioningError(RuntimeError):
    """事前チェックNG、または多重実行時に送出する例外"""


@dataclass
class ProvisioningJob:
    job_id: str
    host_id: str
    workspace_path: str
    status: ProvisioningStatus
    display_name: str = ""
    product: str = ""
    base_image: str = ""
    relative_url_root: str = ""
    steps: list[dict] = field(default_factory=list)
    message: str | None = None
    detail: str | None = None  # OPB-REQ-F0708「詳細を見る」用の技術的出力
    publish_warning: bool = False  # OPB-REQ-F0704改訂: 公開設定の警告（F0712/F0713）
    # OPB-REQ-F0712（1D-DESIGN-proxyhub.md 5.5）: 公開設定を行うかを作成開始時に確定した値。
    # 作成中にホストの設定が変わっても、ステップ表示と実際の処理をこの値で揃える。
    publish_configured: bool = False
    # 公開設定の追加中（auto相当の処理は完了済み）であることを表す。cancel()の判定に使う。
    publishing: bool = False
    # _poll_once()のsucceeded分岐で書き出したレジストリエントリ。discard()はこのジョブ自身の
    # エントリのみを削除対象とする（18-DESIGN-provisioning-failure-recovery.md参照）。
    registered_entry: TargetEntry | None = None
    result: dict | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    reasons: list[str]
    disk_free_bytes: int | None = None
    conflict_file: str | None = None  # OPB-REQ-F0709(i)（#20）: 重複している設定ファイル


#: preflight失敗理由コード→具体的な日本語メッセージ（OPB-REQ-F0709末尾、2026-09-01追加）。
#: {path}・{free_gb}はメッセージ生成時に実際の値で埋め込む。
_PREFLIGHT_REASON_MESSAGES: dict[str, str] = {
    "directory_available": (
        "作成先ディレクトリ「{path}」は既に使用されています。別の公開パスを指定してください"
    ),
    "writable": "作成先ディレクトリに書き込みできません（ディレクトリ: {path}）。ホストの権限を確認してください",
    "rdc_clone_available": (
        "対象ホストに redmine-docker-workspace-tool が見つかりません。"
        "opbase-agentの導入を確認してください"
    ),
    "disk_space_ok": "対象ホストのディスク空き容量が不足しています（空き: {free_gb}GB）",
    "docker_daemon_ok": "対象ホストのDockerデーモンに接続できません",
    "not_connected": "対象ホストのopbase-agentと通信できません",
    "preflight_check_failed": "対象ホストの事前チェックに失敗しました",
    "mem_pct_too_high": "対象ホストのメモリ使用率が高いため作成を開始できません（60%以上）",
    "already_running": "他の処理（新規作成またはプラグインの反映）が実行中です",
    # OPB-REQ-F0709(i)（#20）
    "apache_publish_dir_writable": (
        "公開設定の書き込み先ディレクトリに書き込みできません。ホストの権限を確認してください"
    ),
    "apache_publish_check_ok": (
        "対象ホストのApache設定（読み込み中の設定ファイル一覧）を確認できなかったため、"
        "公開パスの重複を確認できません"
    ),
    "apache_publish_no_conflict": (
        "公開パス「{relative_url_root}」への転送設定が既に存在します"
        "（設定ファイル: {conflict_file}）"
    ),
}


def _build_preflight_message(
    reasons: list[str],
    workspace_path: str,
    disk_free_bytes: int | None,
    *,
    relative_url_root: str | None = None,
    conflict_file: str | None = None,
) -> str:
    free_gb = round(disk_free_bytes / 1024**3, 1) if disk_free_bytes is not None else "?"
    return "\n".join(
        _PREFLIGHT_REASON_MESSAGES.get(reason, reason).format(
            path=workspace_path,
            free_gb=free_gb,
            relative_url_root=relative_url_root,
            conflict_file=conflict_file,
        )
        for reason in reasons
    )


class ProvisioningService:
    def __init__(
        self,
        agent_hub,
        entries: list[TargetEntry],
        targets_dir: Path,
        host_metrics_cache,
        job_slot=None,
    ) -> None:
        # job_slot: 新規作成とプラグインの反映が共有するJobSlot（1G-DESIGN-plugin-management.md
        # 5.1節）。渡されない場合（単体での利用）は新規作成専用のスロットを持つ
        self._job_slot = job_slot if job_slot is not None else JobSlot()
        self._agent_hub = agent_hub
        self._entries = entries
        self._targets_dir = targets_dir
        self._host_metrics_cache = host_metrics_cache
        self._job: ProvisioningJob | None = None

    def current_job(self) -> ProvisioningJob | None:
        return self._job

    def current_job_status_dict(self) -> dict:
        """`GET /api/operations/status`（`operations_routes.py`）がそのまま
        `{"provisioning": ...}`として包んで返す。作成条件（表示名・対象ホスト・製品・
        イメージ・公開パス）・開始時刻を含める（OPB-REQ-F0704、2026-09-01追加。進捗画面で
        確認ダイアログと同じ作成条件・経過時間を表示するため）。"""
        if self._job is None:
            return {"status": "idle"}
        result: dict = {
            "status": self._job.status.value,
            "steps": self._job.steps,
            "message": self._job.message,
            "detail": self._job.detail,
            "display_name": self._job.display_name,
            "host_id": self._job.host_id,
            "product": self._job.product,
            "base_image": self._job.base_image,
            "relative_url_root": self._job.relative_url_root,
            "started_at": self._job.started_at.isoformat(),
            "publish_warning": self._job.publish_warning,  # OPB-REQ-F0704改訂（#20）
        }
        if self._job.result is not None:
            result["result"] = self._job.result
        return result

    def list_eligible_hosts(self) -> list[str]:
        """`agent_hub.connected_hostnames()`のうち、`public_host`・`workspace_dir`の
        両方が設定されているホストのみ返す（OPB-REQ-F0702, F0710）。"""
        eligible = []
        for host_id in self._agent_hub.connected_hostnames():
            data = self._host_metrics_cache.get(host_id)
            if data is None:
                continue
            if data.get("public_host") is None or data.get("workspace_dir") is None:
                continue
            eligible.append(host_id)
        return eligible

    async def run_preflight(
        self, host_id: str, workspace_path: str, *, relative_url_root: str | None = None
    ) -> PreflightResult:
        """事前チェック(a)〜(h)をまとめて判定する（OPB-REQ-F0709）。
        (g) 既にジョブが実行中の場合は同時1件までの排他制御としてNGにする（OPB-REQ-F0701）。
        relative_url_rootはOPB-REQ-F0709(i)（#20）で追加。agent側のApache公開パス
        重複検出に使う。
        """
        if self._job_slot.holder is not None or (
            self._job is not None and self._job.status == ProvisioningStatus.RUNNING
        ):
            return PreflightResult(ok=False, reasons=["already_running"])
        return await self._run_host_checks(host_id, workspace_path, relative_url_root=relative_url_root)

    async def _run_host_checks(
        self, host_id: str, workspace_path: str, *, relative_url_root: str | None
    ) -> PreflightResult:
        """事前チェックのうち(g)以外（ホスト側の確認）。startはJobSlotを取得してから呼ぶ"""
        reasons: list[str] = []

        if not self._agent_hub.is_connected(host_id):
            reasons.append("not_connected")

        agent_result = await self._agent_hub.request_preflight_check(
            host_id, workspace_path, relative_url_root=relative_url_root
        )
        disk_free_bytes: int | None = None
        conflict_file: str | None = None
        if not agent_result.ok:
            reasons.append("preflight_check_failed")
        else:
            disk_free_bytes = (agent_result.data or {}).get("disk_free_bytes")
            conflict_file = (agent_result.data or {}).get("apache_publish_conflict_file")
            for key, value in (agent_result.data or {}).items():
                if value is False:
                    reasons.append(key)

        mem_pct = self._host_metrics_cache.mem_pct(host_id)
        if mem_pct is not None and mem_pct >= _MEM_PCT_THRESHOLD:
            reasons.append("mem_pct_too_high")

        return PreflightResult(
            ok=len(reasons) == 0,
            reasons=reasons,
            disk_free_bytes=disk_free_bytes,
            conflict_file=conflict_file,
        )

    async def start(
        self,
        *,
        host_id: str,
        product: str,
        base_image: str,
        relative_url_root: str,
        include_solidqueue_plugin: bool,
        display_name: str,
        description: str | None,
    ) -> ProvisioningJob:
        """事前チェックOK後、`create_instance_request`を送りポーリングを開始する
        （OPB-REQ-F0703）。事前チェックNGの場合`create_instance_request`は送らない
        （OPB-REQ-F0709）。"""
        metrics = self._host_metrics_cache.get(host_id) or {}
        workspace_dir = metrics.get("workspace_dir")
        public_host = metrics.get("public_host")
        public_scheme = metrics.get("public_scheme") or "http"
        workspace_path = (
            f"{workspace_dir}/{Path(relative_url_root).name}"
            if workspace_dir
            else f"/unknown/{Path(relative_url_root).name}"
        )

        # (g) 最初のawaitより前にスロットを取得し、事前チェック中の二重開始を防ぐ（5.1節）
        if self._job is not None and self._job.status == ProvisioningStatus.RUNNING:
            raise ProvisioningError(_PREFLIGHT_REASON_MESSAGES["already_running"])
        try:
            self._job_slot.try_acquire(_JOB_KIND)
        except JobSlotBusyError as e:
            raise ProvisioningError(_PREFLIGHT_REASON_MESSAGES["already_running"]) from e
        try:
            return await self._start_holding_slot(
                host_id=host_id,
                product=product,
                base_image=base_image,
                relative_url_root=relative_url_root,
                include_solidqueue_plugin=include_solidqueue_plugin,
                display_name=display_name,
                description=description,
                metrics=metrics,
                workspace_path=workspace_path,
                public_host=public_host,
                public_scheme=public_scheme,
            )
        except BaseException:
            self._release_slot()
            raise

    def _release_slot(self) -> None:
        self._job_slot.release(_JOB_KIND)

    async def _start_holding_slot(
        self,
        *,
        host_id: str,
        product: str,
        base_image: str,
        relative_url_root: str,
        include_solidqueue_plugin: bool,
        display_name: str,
        description: str | None,
        metrics: dict,
        workspace_path: str,
        public_host: str | None,
        public_scheme: str,
    ) -> ProvisioningJob:
        preflight = await self._run_host_checks(
            host_id, workspace_path, relative_url_root=relative_url_root
        )
        if not preflight.ok:
            raise ProvisioningError(
                _build_preflight_message(
                    preflight.reasons,
                    workspace_path,
                    preflight.disk_free_bytes,
                    relative_url_root=relative_url_root,
                    conflict_file=preflight.conflict_file,
                )
            )

        job = ProvisioningJob(
            job_id=str(uuid.uuid4()),
            host_id=host_id,
            workspace_path=workspace_path,
            status=ProvisioningStatus.RUNNING,
            display_name=display_name,
            product=product,
            base_image=base_image,
            relative_url_root=relative_url_root,
            publish_configured=bool(metrics.get("apache_publish_configured")),
        )
        self._job = job
        self._pending_url = (
            f"{public_scheme}://{public_host}{relative_url_root}" if public_host else None
        )
        self._pending_description = description

        create_result = await self._agent_hub.request_create_instance(
            host_id,
            workspace_path,
            product=product,
            base_image=base_image,
            relative_url_root=relative_url_root,
            include_solidqueue_plugin=include_solidqueue_plugin,
        )
        if not create_result.ok:
            job.status = ProvisioningStatus.FAILED
            job.message = create_result.error
            self._release_slot()
            return job

        # ジョブが返る時点でsteps等を埋めておくため、バックグラウンドタスクを起動する前に
        # 状態問い合わせを1回だけ同期的に実行する（2026-09-01追加、design_log参照。
        # 従来はjob.stepsが既定の空リストのままバックグラウンドタスクへ委ねていたため、
        # start()成功直後にUI側が即座に状態を取得するとステップ一覧が一瞬空に見えていた）。
        terminal = await self._poll_once()
        if not terminal:
            asyncio.create_task(self._poll_until_terminal())
        return job

    async def cancel(self) -> None:
        """OPB-REQ-F0705"""
        if self._job is None:
            return
        if self._job.publishing:
            # 1D-DESIGN-proxyhub.md 5.5: 公開設定の追加中はauto相当の処理が完了済みで中止の
            # 対象が無いため何もしない（公開設定の追加を完了させ、成功へ遷移させる）。
            return
        await self._agent_hub.request_cancel_instance(self._job.host_id, self._job.workspace_path)
        self._job.status = ProvisioningStatus.CANCELLED
        self._release_slot()

    async def discard(self) -> None:
        """OPB-REQ-F0706: 稼働中コンテナを停止したうえでワークスペースディレクトリを削除する
        （agent側の`run_discard()`）。agentがok=Falseを返した場合（破棄処理自体の失敗）は
        例外を送出せず、current_job()を維持したままmessage/detailのみをagentの応答で更新する
        （利用者が失敗/中止済み状態のまま再度「維持して終了」「破棄して終了」を
        選べるようにするため。18-DESIGN-provisioning-failure-recovery.md参照）。
        ok=Trueの場合のみ、当該ジョブ自身が書き出したレジストリエントリ
        （job.registered_entry）があれば削除し、ジョブをIDLEへリセットする。

        OPB-REQ-F0714（#20）: 公開設定の自動化を設定したホストでは、ワークスペース削除
        （request_discard_instance）より先にunpublishを試みる。unpublishが失敗した場合は
        「破棄して終了」自体の失敗として扱い、ワークスペース削除は行わない（失敗したまま
        残った公開設定を、ワークスペースが残っている状態で再試行できるようにするため）。"""
        if self._job is None:
            return
        metrics = self._host_metrics_cache.get(self._job.host_id) or {}
        if metrics.get("apache_publish_configured"):
            unpublish_result = await self._agent_hub.request_unpublish_instance(
                self._job.host_id, relative_url_root=self._job.relative_url_root
            )
            if not unpublish_result.ok:
                self._job.message = "公開設定の削除に失敗したため、破棄を中止しました"
                self._job.detail = unpublish_result.error
                return
        result = await self._agent_hub.request_discard_instance(
            self._job.host_id, self._job.workspace_path
        )
        if not result.ok:
            self._job.message = result.error
            self._job.detail = (result.data or {}).get("detail")
            return
        entry = self._job.registered_entry
        if entry is not None:
            registry.remove_entry(entry)
            if entry in self._entries:
                self._entries.remove(entry)
        self._job = None

    async def keep(self) -> None:
        """OPB-REQ-F0711: RDC側のコマンドを一切実行せず、ジョブをIDLEへ戻すだけ
        （失敗/中止済みの状態でレジストリエントリが既に書き出されていることはない
        ——レジストリ登録は_poll_once()のsucceeded分岐でのみ行われるため）。"""
        self._job = None

    async def _poll_once(self) -> bool:
        """1回分の状態問い合わせ・反映を行う。終端状態（succeeded/failed/cancelled）に
        達した場合Trueを返す。`start()`から同期的に1回だけ呼ぶ場合と、
        `_poll_until_terminal()`のループから呼ぶ場合とで共用する（2026-09-01追加、
        design_log参照）。"""
        assert self._job is not None
        result = await self._agent_hub.request_provisioning_status(
            self._job.host_id, self._job.workspace_path
        )
        if not result.ok or result.data is None:
            return False

        agent_steps = result.data.get("steps", [])
        # OPB-REQ-F0712（1D-DESIGN-proxyhub.md 5.5）: 公開設定を行うホストでは、作成中から
        # 「公開設定」を末尾のステップ（未着手）として表示する。
        self._job.steps = (
            [*agent_steps, {"name": _PUBLISH_STEP_NAME, "state": "pending"}]
            if self._job.publish_configured
            else agent_steps
        )
        self._job.message = result.data.get("message")
        self._job.detail = result.data.get("detail")
        status = result.data.get("status")

        if status == "succeeded":
            entry = registry.create_entry(
                self._targets_dir,
                display_name=self._job.display_name,
                host_id=self._job.host_id,
                workspace_path=self._job.workspace_path,
                url=self._pending_url or "",
                description=self._pending_description,
            )
            self._job.registered_entry = entry
            self._entries.append(entry)
            self._job.result = {
                "display_name": entry.display_name,
                "host_id": entry.host_id,
                "product": self._job.product,
                # target_image_tag/redmine_versionはenrichment機構が後から補完するため
                # ここでは待たず、ジョブが保持しているbase_imageのタグ部分をそのまま使う
                # （OPB-REQ-F0704、2026-09-01追加。従来versionキー自体が欠落していた）。
                "version": self._job.base_image.split(":")[-1],
                "url": entry.url,
            }
            if self._job.publish_configured:
                # 状態はRUNNINGのまま「公開設定」を実行中として表示し、完了後にSUCCEEDEDへ遷移する。
                self._job.publishing = True
                self._job.steps = [
                    *agent_steps,
                    {"name": _PUBLISH_STEP_NAME, "state": "in_progress"},
                ]
                try:
                    publish_result = await self._agent_hub.request_publish_instance(
                        self._job.host_id,
                        workspace_path=self._job.workspace_path,
                        relative_url_root=self._job.relative_url_root,
                    )
                finally:
                    self._job.publishing = False
                self._job.steps = [
                    *agent_steps,
                    {
                        "name": _PUBLISH_STEP_NAME,
                        "state": "done" if publish_result.ok else "failed",
                    },
                ]
                if not publish_result.ok:
                    # OPB-REQ-F0713: 公開設定の追加だけが失敗 → 作成全体は失敗とせず、成功+警告とする
                    self._job.message = (
                        "公開設定の追加に失敗したため、手作業で公開設定を行う必要があります"
                    )
                    self._job.detail = publish_result.error
                    self._job.publish_warning = True
            else:
                # OPB-REQ-F0712: 未設定ホストでは公開設定を行わず、その旨を表示する
                self._job.message = "公開設定は手作業で行う必要があります"
                self._job.publish_warning = True
            self._job.status = ProvisioningStatus.SUCCEEDED
            self._release_slot()
            return True
        if status == "failed":
            self._job.status = ProvisioningStatus.FAILED
            self._release_slot()
            return True
        if status == "cancelled":
            self._job.status = ProvisioningStatus.CANCELLED
            self._release_slot()
            return True

        self._job.status = ProvisioningStatus.RUNNING
        return False

    async def _poll_until_terminal(self) -> None:
        while True:
            terminal = await self._poll_once()
            if terminal:
                return
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)

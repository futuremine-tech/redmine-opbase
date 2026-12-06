"""StateCacheService: 既定30秒間隔の無期限バックグラウンドループ。
enrichmentリトライと稼働状態キャッシュ更新を兼ねる (20-DESIGN-INTERNAL.md参照)

「実装エージェントへの申し送り」(20-DESIGN-INTERNAL.md) により、`run_forever` の無限ループ
本体はそのままテストせず、1サイクル分の処理を独立関数 `run_cycle_once()` として切り出す。

各サイクルで、対象ホストへの `request_info` 呼び出しをエントリ1件につき1回にまとめる
（image未確定エントリについては、取得済みの `AgentInfoResult` を `enrichment.enrich_one` へ
渡すことで、enrichmentリトライと稼働状態取得の二重問い合わせを避ける。design_log
2026-08-19 03:15の修正を反映）。`url`は利用者入力の必須項目のためenrichment対象外
（design_log 2026-08-20エントリ参照）。

サービス状態（`service_state`、blackbox_exporter経由のPrometheusプローブ結果）は
agent_hubへの`request_info`とは独立した別経路のため、二重問い合わせ回避の対象外
（`service_state.query_probe_success`を毎サイクル呼ぶ、20-DESIGN-INTERNAL.md
「内部設計（追加2）」節参照）。

`run_forever`は、`run_cycle_once`が想定外の例外を送出してもループを継続する（ログ出力の
うえ無視して次サイクルへ進む）。appプロセスが動作している限り無期限に自動回復し続けるという
既存の設計方針（20-DESIGN-INTERNAL.md 373行目）に対し、この例外耐性が実装で漏れていたため
（実機での障害事象を踏まえた修正、design_log参照）。

対応要件: OPB-REQ-F0503, OPB-REQ-F0506, OPB-REQ-F0601, OPB-REQ-F0602
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Literal

from opbase.events import log_detector, recorder, threshold_detector
from opbase.events.models import Event, EventType, Severity
from opbase.targets import enrichment, registry, service_state
from opbase.targets.agent_hub import AgentHub
from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.registry import TargetEntry

logger = logging.getLogger(__name__)

RuntimeState = Literal["running", "stopped", "unknown"]
ServiceState = Literal["normal", "abnormal", "unknown"]

DEFAULT_PROMETHEUS_BASE_URL = "http://prometheus:9090"


@dataclass(frozen=True)
class TargetState:
    target_id: str
    runtime_state: RuntimeState
    last_updated: datetime
    last_error: str | None = None
    started_at: str | None = None
    service_state: ServiceState = "unknown"
    # インスタンス詳細画面（1E-DESIGN-instance-detail-display.md）向け。既存の
    # request_info（毎サイクルのinfo --json呼び出し）が返す辞書から、runtime_state等と
    # 同じタイミングで素通しするだけで追加のagent問い合わせは発生しない。RDCが当該キーを
    # 返さない場合（旧クローン等）はNoneのまま（ユーザー確認済み方針、design_log参照：
    # 詳細画面はこのキャッシュ値をそのまま使う。鮮度は本クラスの定期ポーリング間隔に従う）。
    ruby_version: str | None = None
    plugins: list | None = None
    db_runtime_state: RuntimeState | None = None
    db_connection: dict | None = None
    redmine_bind: str | None = None


def _target_id(entry: TargetEntry) -> str:
    if entry.file_path is not None:
        return entry.file_path.stem
    return entry.host_id or ""


class StateCacheService:
    def __init__(
        self,
        entries: list[TargetEntry],
        agent_hub: AgentHub,
        prometheus_base_url: str = DEFAULT_PROMETHEUS_BASE_URL,
        host_metrics_cache: HostMetricsCache | None = None,
        events_store=None,
        ignore_pattern_store=None,
        monitored_processes: list[str] | None = None,
        thresholds=None,
        notifier_settings=None,
    ) -> None:
        self._entries = entries
        self._agent_hub = agent_hub
        self._prometheus_base_url = prometheus_base_url
        self._cache: dict[str, TargetState] = {}
        self._host_metrics_cache = host_metrics_cache if host_metrics_cache is not None else HostMetricsCache()
        # 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分。
        # events_store未指定（DI省略時、既存テストとの後方互換のため既定None）の場合は
        # ログ検知・コンテナ異常検知ともに無効化する（本コンストラクタの新規引数名は
        # 20-DESIGN-INTERNAL.mdに明記が無いため、tests/test_state_cache.pyのSTEP3実装者の
        # 仮定を踏襲したSTEP4実装時の判断）。
        self._events_store = events_store
        self._ignore_pattern_store = ignore_pattern_store
        self._monitored_processes = monitored_processes or []
        self._thresholds = thresholds
        self._notifier_settings = notifier_settings
        # CPU使用率のpct換算（rate計算）に前回サイクルの生カウンタ値が必要なため保持する
        self._prev_raw_host_metrics: dict[str, dict] = {}

    async def _refresh_host_metrics(self) -> None:
        """OPB-REQ-F0509: ワークスペース単位のrequest_infoとは別に、host_idのユニーク値
        ごとに1回だけrequest_host_metricsを呼ぶ。成功時のみhost_metrics_cacheへ反映し、
        失敗時は既存値を保持する（ユーザー確認済み方針2026-08-23）。

        run_cycle_once内で、ワークスペース単位のrequest_infoループより**先に**呼ぶこと
        （2026-08-23実機確認で判明した回帰対応、design_log参照）。agentは受信した
        メッセージを1件ずつ順番に処理する単純なループのため、backendがどの順でリクエストを
        送るかがagent側の処理順に直結する。request_infoはRDCのsubprocess呼び出し
        （登録インスタンス数に比例して遅くなりうる）を伴うため、host_metrics_requestを
        後回しにすると、そのサイクルのホストメトリクス取得がRDC呼び出しの待ち行列に
        巻き込まれて遅延・タイムアウトしやすくなる。ホストメトリクス取得はインスタンス数に
        依存せず軽量なため、常に先頭で処理する。

        ホスト同士は互いに独立したWebSocket接続のため、異なるホストへの問い合わせは
        `asyncio.gather`で並行実行する（2026-08-24、複数ホスト対応の先取り、ユーザー提案）。
        """
        # インスタンス作成機能（OPB-REQ-F0710）: opbase-targets.d/にエントリが無い
        # ホストでも、opbase-agentが現在WebSocket接続中であれば対象に含める
        # （新規作成の事前チェック（メモリ使用率）のために必要）。
        seen_hosts: list[str] = []
        seen_set: set[str] = set()
        for entry in self._entries:
            if entry.host_id not in seen_set:
                seen_set.add(entry.host_id)
                seen_hosts.append(entry.host_id)
        for host_id in self._agent_hub.connected_hostnames():
            if host_id not in seen_set:
                seen_set.add(host_id)
                seen_hosts.append(host_id)

        async def _fetch_one(host_id: str) -> None:
            result = await self._agent_hub.request_host_metrics(host_id)
            if result.ok and result.data is not None:
                self._host_metrics_cache.set(host_id, result.data)

        await asyncio.gather(*(_fetch_one(host_id) for host_id in seen_hosts))

    def _pct_metrics_from_raw(self, host_id: str, current: dict):
        """`host_metrics_cache`の生データ（agent自己計測、metrics.collect()と同じ形）から
        CPU/メモリ/ディスク使用率(%)を算出する。CPU使用率は前回サイクルとの差分（rate）が
        必要なため、初回サイクル（前回値が無い場合）は評価をスキップする（14-DESIGN
        「異常系: 当該ホストのメトリクスがhost_metrics_cacheに存在しない場合は評価を
        スキップする」と同じ、データ不足時は安全側でスキップする方針を踏襲）。
        必要なフィールドが揃わない場合（テストダブル等でmem_total_bytesのみ、等）もNoneを
        返しスキップする。"""
        mem_total = current.get("mem_total_bytes")
        mem_available = current.get("mem_available_bytes")
        filesystems = current.get("filesystems")
        cpu_seconds = current.get("cpu_seconds")
        if mem_total in (None, 0) or mem_available is None or filesystems is None or cpu_seconds is None:
            return None

        previous = self._prev_raw_host_metrics.get(host_id)
        self._prev_raw_host_metrics[host_id] = current
        if previous is None or previous.get("cpu_seconds") is None:
            return None

        prev_cpu_seconds = previous["cpu_seconds"]
        delta_total = sum(cpu_seconds.values()) - sum(prev_cpu_seconds.values())
        delta_idle = cpu_seconds.get("idle", 0.0) - prev_cpu_seconds.get("idle", 0.0)
        if delta_total <= 0:
            return None
        cpu_pct = max(0.0, min(100.0, (1 - delta_idle / delta_total) * 100))

        mem_pct = (mem_total - mem_available) / mem_total * 100

        root_fs = next((fs for fs in filesystems if fs.get("mountpoint") == "/"), None)
        chosen_fs = root_fs or (filesystems[0] if filesystems else None)
        disk_pct = 0.0
        if chosen_fs and chosen_fs.get("size_bytes"):
            disk_pct = (chosen_fs["size_bytes"] - chosen_fs["avail_bytes"]) / chosen_fs["size_bytes"] * 100

        return SimpleNamespace(cpu_pct=cpu_pct, mem_pct=mem_pct, disk_pct=disk_pct)

    async def _evaluate_thresholds(self) -> None:
        """14-DESIGN-event-monitoring.md「リソースしきい値超過検知」節（OPB-REQ-F0010,
        F0517）: `_refresh_host_metrics()`直後、host_metrics_cacheの最新値をCPU/メモリ/
        ディスク使用率(%)へ換算し`threshold_detector.evaluate_host`で評価する。
        events_store/thresholds未指定時（DI省略時）は評価自体を行わない。"""
        if self._events_store is None or self._thresholds is None:
            return
        for host_id, data in self._host_metrics_cache.all().items():
            try:
                metrics = self._pct_metrics_from_raw(host_id, data)
                if metrics is None:
                    continue
                await threshold_detector.evaluate_host(host_id, metrics, self._thresholds, self._events_store)
            except Exception:  # noqa: BLE001 - 1ホスト分の評価失敗で他ホストの処理を止めない
                logger.exception("events.threshold_detector: evaluate_host failed for host %s", host_id)

    async def _process_entry(self, entry: TargetEntry) -> TargetState:
        result = await self._agent_hub.request_info(entry.host_id, entry.workspace_path)

        # 同一サイクルで取得済みのresultをそのまま渡し、二重問い合わせを避ける。
        # 完了判定はenrich_one内のenrichment._is_fully_enrichedへ一本化しており
        # （2026-08-23、design_log参照）、本メソッド側では独自のゲートを持たず常に呼ぶ
        # （4フィールドすべて取得済みなら enrich_one が即座にTrueを返すだけで済む）。
        await enrichment.enrich_one(entry, self._agent_hub, info_result=result)

        started_at: str | None = None
        if result.ok and result.data is not None:
            runtime_info = result.data.get("runtime", {})
            runtime_state: RuntimeState = runtime_info.get("state", "unknown")
            last_error = None
            if runtime_state == "running":
                started_at = runtime_info.get("started_at")
            ruby_version = result.data.get("ruby_version")
            plugins = result.data.get("plugins")
            db_runtime_state = runtime_info.get("db", {}).get("state")
            db_connection = result.data.get("db_connection")
            redmine_bind = result.data.get("redmine_bind")
        else:
            # 未接続・タイムアウト・agent側エラーはHome画面上「異常」表示となる
            # runtime_state="unknown"として扱う（OPB-REQ-F0601）。
            runtime_state = "unknown"
            last_error = result.error
            ruby_version = None
            plugins = None
            db_runtime_state = None
            db_connection = None
            redmine_bind = None

        # サービス状態（blackbox_exporter経由のPrometheusプローブ結果）はagent_hubとは
        # 独立した別経路のため、二重問い合わせ回避の対象外（毎サイクル問い合わせる）。
        probed_service_state = await service_state.query_probe_success(
            self._prometheus_base_url, registry.resolve_auth_url(entry)
        )

        new_state = TargetState(
            target_id=_target_id(entry),
            runtime_state=runtime_state,
            last_updated=datetime.now(timezone.utc),
            last_error=last_error,
            started_at=started_at,
            service_state=probed_service_state,
            ruby_version=ruby_version,
            plugins=plugins,
            db_runtime_state=db_runtime_state,
            db_connection=db_connection,
            redmine_bind=redmine_bind,
        )

        if self._events_store is not None:
            await self._record_container_transition(entry, new_state)

        return new_state

    async def _record_container_transition(self, entry: TargetEntry, new_state: TargetState) -> None:
        """14-DESIGN-event-monitoring.md「コンテナ異常検知」節（OPB-REQ-F0518）:
        直前サイクルのTargetState（self._cache）と今回値を比較し、状態遷移時のみ
        containerイベントを記録する（エッジトリガー、復旧含む）。"""
        previous = self._cache.get(new_state.target_id)
        if previous is None:
            return

        prev_stopped = previous.runtime_state == "stopped"
        new_stopped = new_state.runtime_state == "stopped"
        instance_key = new_state.target_id
        display_name = entry.display_name

        if not prev_stopped and new_stopped:
            event = Event(
                id=None,
                occurred_at=datetime.now(timezone.utc),
                host_id=entry.host_id,
                instance_key=instance_key,
                instance_display_name=display_name,
                event_type=EventType.CONTAINER,
                severity=Severity.CRITICAL,
                message=f"{display_name}: コンテナが停止しました",
                detail=None,
            )
            await recorder.record(event, self._events_store, self._notifier_settings)
        elif (
            not prev_stopped
            and not new_stopped
            and previous.service_state != new_state.service_state
            and new_state.service_state == "abnormal"
        ):
            event = Event(
                id=None,
                occurred_at=datetime.now(timezone.utc),
                host_id=entry.host_id,
                instance_key=instance_key,
                instance_display_name=display_name,
                event_type=EventType.CONTAINER,
                severity=Severity.WARNING,
                message=f"{display_name}: サービス状態が異常になりました",
                detail=None,
            )
            await recorder.record(event, self._events_store, self._notifier_settings)

        prev_abnormal = prev_stopped or previous.service_state == "abnormal"
        new_abnormal = new_stopped or new_state.service_state == "abnormal"
        if prev_abnormal and not new_abnormal:
            recovery = Event(
                id=None,
                occurred_at=datetime.now(timezone.utc),
                host_id=entry.host_id,
                instance_key=instance_key,
                instance_display_name=display_name,
                event_type=EventType.CONTAINER,
                severity=Severity.INFO,
                message=f"{display_name}: 正常に復旧しました",
                detail=None,
            )
            await recorder.record(recovery, self._events_store, self._notifier_settings)

    async def _process_host_entries(self, entries: list[TargetEntry]) -> list[TargetState]:
        # 同一ホスト（＝同一agent接続）内は、agentが受信メッセージを1件ずつしか処理できない
        # ため、既存通り順次処理する（2026-08-24、ユーザー提案）。
        results = []
        for entry in entries:
            results.append(await self._process_entry(entry))
        return results

    async def run_cycle_once(self) -> list[TargetState]:
        await self._refresh_host_metrics()
        await self._evaluate_thresholds()

        # host_idでグループ化する（Pythonのdictは挿入順を保持するため、self._entriesの
        # 登録順どおりにグループが並ぶ）。異なるホストのグループ同士は、互いに独立した
        # WebSocket接続のためasyncio.gatherで並行実行する（2026-08-24、複数ホスト対応の
        # 先取り、ユーザー提案）。
        entries_by_host: dict[str, list[TargetEntry]] = {}
        for entry in self._entries:
            entries_by_host.setdefault(entry.host_id, []).append(entry)

        if self._events_store is not None:
            # 運用イベント監視機能（14-DESIGN-event-monitoring.md「システムログ異常・
            # Redmineログ異常検知」節、OPB-REQ-F0009, F0606）: ホスト単位で1回
            # log_check_requestを送る。events_store未指定時（DI省略時）はログ検知自体を
            # 無効化する。
            await log_detector.run_cycle_once(
                self._agent_hub,
                entries_by_host,
                self._ignore_pattern_store,
                self._events_store,
                self._monitored_processes,
                self._notifier_settings,
                self._thresholds,
            )

        host_results = await asyncio.gather(
            *(self._process_host_entries(group) for group in entries_by_host.values())
        )
        states = [state for group in host_results for state in group]

        # ホストの完了順に依存せず、self._entriesの元の登録順を維持する（呼び出し元の
        # 既存の期待を壊さないため）。
        order = {_target_id(entry): index for index, entry in enumerate(self._entries)}
        states.sort(key=lambda state: order[state.target_id])

        for state in states:
            self._cache[state.target_id] = state

        return states

    async def run_forever(self, interval: float = 30.0) -> None:
        """1サイクル分は独立関数化した`run_cycle_once`が担う。本メソッドは、サイクル中に
        想定外の例外が発生してもログ出力のうえ無視し、無限ループを継続する（appプロセスが
        動作している限り自動回復し続けるという設計方針を実装として満たすため。実機での
        障害事象を踏まえた修正、design_log参照）。"""
        while True:
            try:
                await self.run_cycle_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - サイクル中の例外全般を捕捉しループを継続する
                logger.exception("StateCacheService: run_cycle_once failed, will retry")
            await asyncio.sleep(interval)

    def get_all(self) -> list[TargetState]:
        return list(self._cache.values())

    def get(self, target_id: str) -> TargetState | None:
        return self._cache.get(target_id)

    async def refresh(self, entry: TargetEntry) -> TargetState:
        """OPB-REQ-F0805: 起動・停止操作直後に、対象インスタンスのみを即時更新する
        （1F-DESIGN-instance-operations.md参照。既存の_process_entry()をそのまま再利用し、
        抽出ロジックを重複させない）"""
        state = await self._process_entry(entry)
        self._cache[_target_id(entry)] = state
        return state

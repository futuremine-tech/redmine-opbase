"""AgentHub: opbase-agent接続の受付・{hostname: connection}マップ管理・
request_idによるリクエスト/レスポンス相関 (20-DESIGN-INTERNAL.md参照)

`websocket` 引数はStarlette WebSocketを想定するが、AgentHub自身は
`await websocket.send_json(...)` しか呼ばないダックタイピングとする。

「実装エージェントへの申し送り」(20-DESIGN-INTERNAL.md) により、`unregister` はその
hostnameに紐づく未解決Futureを必ず解決すること。放置するとrequest_infoの呼び出し元が
永久にハングするため。

対応要件: OPB-REQ-F0601, OPB-REQ-F0602
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AgentInfoResult:
    ok: bool
    data: dict | None = None
    error: str | None = None


class AgentHub:
    def __init__(self) -> None:
        self._connections: dict[str, Any] = {}
        self._pending: dict[str, asyncio.Future] = {}
        self._pending_by_host: dict[str, set[str]] = {}

    def register(self, hostname: str, websocket: Any) -> None:
        self._connections[hostname] = websocket

    def unregister(self, hostname: str) -> None:
        self._connections.pop(hostname, None)
        # 応答前に切断された未解決Futureを解決し、request_infoの呼び出し元を
        # ハングさせない（実装エージェントへの申し送り事項の回帰対策）。
        pending_ids = self._pending_by_host.pop(hostname, set())
        for request_id in pending_ids:
            future = self._pending.pop(request_id, None)
            if future is not None and not future.done():
                future.set_result(AgentInfoResult(ok=False, error="disconnected"))

    def is_connected(self, hostname: str) -> bool:
        return hostname in self._connections

    def connected_hostnames(self) -> list[str]:
        """インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
        現在WebSocket接続中の全ホスト名を返す。OPB-REQ-F0702, F0710"""
        return list(self._connections.keys())

    async def request_info(
        self, hostname: str, workspace_path: str, timeout: float = 10.0
    ) -> AgentInfoResult:
        return await self._request(
            hostname,
            {"type": "info", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_host_metrics(self, hostname: str, timeout: float = 10.0) -> AgentInfoResult:
        """13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）で新設。request_infoと
        同じ_pending/resolveの仕組みを再利用する（workspace_path指定が無い点のみ異なる）。"""
        return await self._request(
            hostname, {"type": "host_metrics_request"}, timeout=timeout
        )

    async def request_log_check(
        self,
        hostname: str,
        system_log_cursor: str | None,
        instances: list[dict],
        monitored_processes: list[str],
        timeout: float = 10.0,
    ) -> AgentInfoResult:
        """運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）で新設。
        既存request_info/request_host_metricsと同じ_pending/resolveの仕組みで
        log_check_request/log_check_resultを送受信する。

        対応要件: OPB-REQ-F0009, F0606, F0607, F0609
        """
        return await self._request(
            hostname,
            {
                "type": "log_check_request",
                "system_log_cursor": system_log_cursor,
                "instances": instances,
                "monitored_processes": monitored_processes,
            },
            timeout=timeout,
        )

    async def request_preflight_check(
        self,
        hostname: str,
        workspace_path: str,
        *,
        relative_url_root: str | None = None,
        timeout: float = 10.0,
    ) -> AgentInfoResult:
        """インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
        OPB-REQ-F0709。relative_url_rootはOPB-REQ-F0709(i)（#20）で追加。agent側の
        Apache公開パス重複検出に使う。"""
        return await self._request(
            hostname,
            {
                "type": "preflight_check_request",
                "workspace_path": workspace_path,
                "relative_url_root": relative_url_root,
            },
            timeout=timeout,
        )

    async def request_create_instance(
        self,
        hostname: str,
        workspace_path: str,
        *,
        product: str,
        base_image: str,
        relative_url_root: str,
        include_solidqueue_plugin: bool,
        timeout: float = 10.0,
    ) -> AgentInfoResult:
        """OPB-REQ-F0703

        workspace_pathを送信メッセージに含める（2026-09-01修正、design_log参照。従来は
        このメソッドにworkspace_pathパラメータ自体が無く、agent側の_reply_create_instanceが
        期待する"workspace_path"フィールドが常に欠落し、rdc_runner.run_auto()へNoneが渡って
        TypeErrorになっていた）。
        """
        return await self._request(
            hostname,
            {
                "type": "create_instance_request",
                "workspace_path": workspace_path,
                "product": product,
                "base_image": base_image,
                "relative_url_root": relative_url_root,
                "include_solidqueue_plugin": include_solidqueue_plugin,
            },
            timeout=timeout,
        )

    async def request_provisioning_status(
        self, hostname: str, workspace_path: str, timeout: float = 10.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0704"""
        return await self._request(
            hostname,
            {"type": "provisioning_status_request", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_cancel_instance(
        self, hostname: str, workspace_path: str, timeout: float = 10.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0705"""
        return await self._request(
            hostname,
            {"type": "cancel_instance_request", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_discard_instance(
        self, hostname: str, workspace_path: str, timeout: float = 10.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0706（旧request_clean_instance、
        18-DESIGN-provisioning-failure-recovery.md参照）"""
        return await self._request(
            hostname,
            {"type": "discard_instance_request", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_publish_instance(
        self,
        hostname: str,
        *,
        workspace_path: str,
        relative_url_root: str,
        timeout: float = 10.0,
    ) -> AgentInfoResult:
        """OPB-REQ-F0712, F0624（1D-DESIGN-proxyhub.md「4. 方式設計（#18の範囲）」参照）"""
        return await self._request(
            hostname,
            {
                "type": "publish_instance_request",
                "workspace_path": workspace_path,
                "relative_url_root": relative_url_root,
            },
            timeout=timeout,
        )

    async def request_unpublish_instance(
        self, hostname: str, *, relative_url_root: str, timeout: float = 10.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0714, F0624（1D-DESIGN-proxyhub.md「4. 方式設計（#18の範囲）」参照）"""
        return await self._request(
            hostname,
            {"type": "unpublish_instance_request", "relative_url_root": relative_url_root},
            timeout=timeout,
        )

    async def request_instance_detail(
        self,
        hostname: str,
        *,
        workspace_path: str,
        relative_url_root: str,
        redmine_bind: str | None,
        timeout: float = 10.0,
    ) -> AgentInfoResult:
        """OPB-REQ-F0801〜F0804（1E-DESIGN-instance-detail-display.md参照）

        Ruby バージョン・プラグイン一覧・コンテナ個別状態・DB接続情報は、一覧画面の
        既存定期ポーリング（state_cache.pyのTargetState）から渡されるため、本メソッドは
        もうRDCの`info --json`を呼ばない。ここで agent へ依頼するのは、コンテナ名・
        ディスク使用量・公開設定状態の取得のみ（実機確認で判明したレイテンシ問題への対応、
        design_log参照）。`redmine_bind`は公開設定チェックに必要な値で、state_cacheの
        キャッシュがまだ無い（起動直後等）場合はNoneを渡してよく、その場合agent側は
        公開設定チェックをスキップしてpublish_status=Noneを返す。"""
        return await self._request(
            hostname,
            {
                "type": "instance_detail_request",
                "workspace_path": workspace_path,
                "relative_url_root": relative_url_root,
                "redmine_bind": redmine_bind,
            },
            timeout=timeout,
        )

    async def request_start_instance(
        self, hostname: str, *, workspace_path: str, timeout: float = 30.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0805（1F-DESIGN-instance-operations.md参照）。`docker compose up -d`は
        数秒かかりうるため、既存のrequest_info等（既定10秒）より長いタイムアウト(30秒)とする。"""
        return await self._request(
            hostname,
            {"type": "start_instance_request", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_stop_instance(
        self, hostname: str, *, workspace_path: str, timeout: float = 30.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0805（1F-DESIGN-instance-operations.md参照）。同上。"""
        return await self._request(
            hostname,
            {"type": "stop_instance_request", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_plugin_reflect_preflight(
        self, hostname: str, *, workspace_path: str, timeout: float = 30.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0815（1G-DESIGN-plugin-management.md 7.4節・7.5節）"""
        return await self._request(
            hostname,
            {"type": "plugin_reflect_preflight_request", "workspace_path": workspace_path},
            timeout=timeout,
        )

    async def request_plugin_reflect_start(
        self,
        hostname: str,
        *,
        workspace_path: str,
        display_name: str,
        host_id: str,
        reservations: list[dict],
        was_running: bool,
        force_discard_backup: bool,
        timeout: float = 30.0,
    ) -> AgentInfoResult:
        """OPB-REQ-F0811, F0812, F0819"""
        return await self._request(
            hostname,
            {
                "type": "plugin_reflect_start_request",
                "workspace_path": workspace_path,
                "display_name": display_name,
                "host_id": host_id,
                "reservations": reservations,
                "was_running": was_running,
                "force_discard_backup": force_discard_backup,
            },
            timeout=timeout,
        )

    async def request_plugin_reflect_status(
        self, hostname: str, *, timeout: float = 10.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0812"""
        return await self._request(
            hostname, {"type": "plugin_reflect_status_request"}, timeout=timeout
        )

    async def request_plugin_reflect_cancel(
        self, hostname: str, *, timeout: float = 10.0
    ) -> AgentInfoResult:
        """OPB-REQ-F0814"""
        return await self._request(
            hostname, {"type": "plugin_reflect_cancel_request"}, timeout=timeout
        )

    async def _request(
        self, hostname: str, message_without_request_id: dict, *, timeout: float
    ) -> AgentInfoResult:
        websocket = self._connections.get(hostname)
        if websocket is None:
            return AgentInfoResult(ok=False, error="not_connected")

        request_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[request_id] = future
        self._pending_by_host.setdefault(hostname, set()).add(request_id)

        try:
            await websocket.send_json({**message_without_request_id, "request_id": request_id})
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            return AgentInfoResult(ok=False, error="timeout")
        except Exception as exc:  # noqa: BLE001 - send_json失敗等はok=Falseへ変換して返す。
            # 未接続・タイムアウトと同じ失敗パターンとして扱うことで、呼び出し元
            # （StateCacheService.run_forever）を巻き込んで停止させない（実機での障害事象を
            # 踏まえた修正、design_log参照。asyncio.CancelledErrorはBaseException派生の
            # ためここでは捕捉されず素通しされる）。
            return AgentInfoResult(ok=False, error=str(exc))
        finally:
            self._pending.pop(request_id, None)
            self._pending_by_host.get(hostname, set()).discard(request_id)

    def resolve(
        self,
        request_id: str,
        *,
        ok: bool,
        data: dict | None = None,
        error: str | None = None,
    ) -> None:
        """AgentRoutesがinfo_result受信時に呼び出す。対応するFutureを解決する。"""
        future = self._pending.get(request_id)
        if future is not None and not future.done():
            future.set_result(AgentInfoResult(ok=ok, data=data, error=error))

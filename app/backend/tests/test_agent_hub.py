"""AgentHub (opbase.targets.agent_hub) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    @dataclass(frozen=True)
    class AgentInfoResult:
        ok: bool
        data: dict | None = None
        error: str | None = None

    class AgentHub:
        def register(self, hostname: str, websocket) -> None: ...
        def unregister(self, hostname: str) -> None: ...
        def is_connected(self, hostname: str) -> bool: ...
        async def request_info(self, hostname: str, workspace_path: str,
                                timeout: float = 10.0) -> AgentInfoResult: ...
        # 13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）で新設。request_infoと
        # 同じ_pending/resolveの仕組みを再利用する（workspace_path指定が無い点のみ異なる）。
        # 送信メッセージ: {"type": "host_metrics_request", "request_id": "<uuid>"}
        async def request_host_metrics(self, hostname: str,
                                        timeout: float = 10.0) -> AgentInfoResult: ...
        # AgentRoutes が info_result / host_metrics_result 受信時に呼び出す。両方とも
        # request_info() / request_host_metrics() が発行した同一のrequest_idキー空間を
        # 共有するため、resolve自体はメッセージ種別を区別しない。
        def resolve(self, request_id: str, *, ok: bool,
                     data: dict | None = None, error: str | None = None) -> None: ...

        # インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
        # request_info等と同じ_request()共通処理・_pending/resolveの仕組みを再利用する。
        def connected_hostnames(self) -> list[str]: ...
        async def request_preflight_check(self, hostname: str, workspace_path: str,
                                           timeout: float = 10.0) -> AgentInfoResult: ...
        async def request_create_instance(self, hostname: str, workspace_path: str, *,
                                           product: str, base_image: str,
                                           relative_url_root: str,
                                           include_solidqueue_plugin: bool,
                                           timeout: float = 10.0) -> AgentInfoResult: ...
        # workspace_pathは送信メッセージに含める（2026-09-01修正、design_log参照。従来は
        # このメソッドにworkspace_pathパラメータ自体が無く、agent側の_reply_create_instance
        # が期待する"workspace_path"フィールドが常に欠落し、rdc_runner.run_auto()へNoneが
        # 渡ってTypeErrorになっていた）。
        async def request_provisioning_status(self, hostname: str, workspace_path: str,
                                               timeout: float = 10.0) -> AgentInfoResult: ...
        async def request_cancel_instance(self, hostname: str, workspace_path: str,
                                           timeout: float = 10.0) -> AgentInfoResult: ...
        async def request_discard_instance(self, hostname: str, workspace_path: str,
                                            timeout: float = 10.0) -> AgentInfoResult: ...
        # 旧request_clean_instance（新規作成・破棄失敗時のUI再設計で改称、
        # 18-DESIGN-provisioning-failure-recovery.md参照）。送信メッセージのtypeも
        # "discard_instance_request"へ改称する。

        # Proxyハブ機能（1D-DESIGN-proxyhub.md「4. 方式設計（#18の範囲）」参照）で新設。
        # 既存のrequest_*群と同じ_request()共通処理を再利用する薄いラッパー。
        async def request_publish_instance(self, hostname: str, *, workspace_path: str,
                                            relative_url_root: str,
                                            timeout: float = 10.0) -> AgentInfoResult: ...
        async def request_unpublish_instance(self, hostname: str, *, relative_url_root: str,
                                              timeout: float = 10.0) -> AgentInfoResult: ...

        # インスタンス詳細画面（情報表示）機能（1E-DESIGN-instance-detail-display.md参照）で
        # 新設。既存のrequest_*群と同じ_request()共通処理を再利用する薄いラッパー。
        # redmine_bind（state_cacheのキャッシュ値、文字列。未キャッシュ時はNone）は
        # 実機確認でのレイテンシ改善（info --jsonの重複呼び出し排除）に伴い追加した
        # 必須キーワード引数（design_log参照）。
        async def request_instance_detail(self, hostname: str, *, workspace_path: str,
                                           relative_url_root: str,
                                           redmine_bind: str | None,
                                           timeout: float = 10.0) -> AgentInfoResult: ...

        # インスタンス詳細画面（起動・停止操作）機能（1F-DESIGN-instance-operations.md参照）で
        # 新設。docker compose up -d/stopは数秒かかりうるため、既定タイムアウトを30秒とする。
        async def request_start_instance(self, hostname: str, *, workspace_path: str,
                                          timeout: float = 30.0) -> AgentInfoResult: ...
        async def request_stop_instance(self, hostname: str, *, workspace_path: str,
                                         timeout: float = 30.0) -> AgentInfoResult: ...

- `websocket` 引数は Starlette WebSocket を想定するが、AgentHub 自身は
  `await websocket.send_json(...)` しか呼ばないダックタイピングとする（単体テストでは
  `send_json = AsyncMock()` を持つダブルで代替できる）。
- 「実装エージェントへの申し送り」(20-DESIGN-INTERNAL.md) により、`unregister` はその
  hostnameに紐づく未解決Futureを必ず解決（またはキャンセル）すること。放置すると
  request_info の呼び出し元が永久にハングするため。本ファイルの
  `test_unregister_resolves_pending_futures_instead_of_hanging` がこの回帰を検証する。

対応要件: OPB-REQ-F0601, OPB-REQ-F0602, OPB-REQ-F0509
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.targets.agent_hub import AgentHub


def make_fake_websocket() -> Mock:
    ws = Mock()
    ws.send_json = AsyncMock()
    return ws


def test_register_then_is_connected_true() -> None:
    """register後 is_connected が True を返す"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())
    assert hub.is_connected("host-a") is True


def test_unregister_then_is_connected_false() -> None:
    """unregister後 is_connected が False を返す"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())
    hub.unregister("host-a")
    assert hub.is_connected("host-a") is False


async def test_request_info_returns_ok_false_when_not_connected() -> None:
    """対象hostnameが未接続の場合、request_infoが即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_info("host-unknown", "/opt/ws", timeout=1.0)
    assert result.ok is False


async def test_request_info_resolves_via_matching_request_id() -> None:
    """対応するinfo_resultメッセージ受信（request_id一致）でFutureを解決し結果を返す"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(hub.request_info("host-a", "/opt/ws", timeout=5.0))
    await asyncio.sleep(0)  # request_info内のsend_json呼び出しを進める

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "info"
    assert sent_message["workspace_path"] == "/opt/ws"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={"image": "futuremine/redmine:6.0.3"})

    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data == {"image": "futuremine/redmine:6.0.3"}


async def test_request_info_times_out_when_no_response() -> None:
    """タイムアウト内に応答が来ない場合、request_infoがok=Falseを返す"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())

    result = await hub.request_info("host-a", "/opt/ws", timeout=0.05)
    assert result.ok is False


async def test_request_info_returns_ok_false_when_send_json_raises_unexpected_exception() -> None:
    """回帰テスト: send_json()が(asyncio.TimeoutError以外の)予期しない例外を送出しても、
    request_infoはそれを伝播させずok=Falseで返す。実機で、appコンテナ再作成直後の
    opbase-agent再接続の混乱（フラッピング）中に、登録直後のwebsocketへの送信が失敗し、
    その例外がrequest_infoから漏れてStateCacheService.run_foreverごと停止したと考えられる
    事象への対策（design_log参照）。呼び出し元のrun_foreverループを巻き込んで停止させない
    ため、他の失敗パターン（未接続・タイムアウト）と同様にok=Falseへ変換する"""
    hub = AgentHub()
    ws = make_fake_websocket()
    ws.send_json = AsyncMock(side_effect=RuntimeError("connection broken"))
    hub.register("host-a", ws)

    result = await hub.request_info("host-a", "/opt/ws", timeout=1.0)

    assert result.ok is False


async def test_request_host_metrics_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0509: 対象hostnameが未接続の場合、request_host_metricsが即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_host_metrics("host-unknown", timeout=1.0)
    assert result.ok is False


async def test_request_host_metrics_sends_message_without_workspace_path() -> None:
    """OPB-REQ-F0509: type=host_metrics_requestを送信する（workspace_pathを含まない、
    ワークスペース単位のinfoとは異なりホスト単位で1回の問い合わせであるため）"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(hub.request_host_metrics("host-a", timeout=5.0))
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "host_metrics_request"
    assert "workspace_path" not in sent_message
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={"mem_total_bytes": 16000000000})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data == {"mem_total_bytes": 16000000000}


async def test_request_host_metrics_times_out_when_no_response() -> None:
    """OPB-REQ-F0509: タイムアウト内に応答が来ない場合、request_host_metricsがok=Falseを返す"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())

    result = await hub.request_host_metrics("host-a", timeout=0.05)
    assert result.ok is False


## ---- 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分 ----
##
## request_log_check(host_id, system_log_cursor, instances, monitored_processes,
##                    timeout=10.0) -> LogCheckResult
## 既存のrequest_info/request_host_metricsと同じrequest_id相関の仕組みで
## log_check_request/log_check_resultを送受信する（20-DESIGN-INTERNAL.md
## 「#### AgentHub（既存拡張）」参照）。戻り値の型名は"LogCheckResult"と明記されているが
## フィールド定義が20-DESIGN-INTERNAL.mdに無いため、本ファイルではAgentInfoResultと同じ
## `.ok`/`.data`属性を持つダックタイピングオブジェクトとして扱う（STEP4実装者はレビューのこと）。
##
## 対応要件: OPB-REQ-F0009, F0606, F0609


async def test_request_log_check_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0606: 対象hostnameが未接続の場合、request_log_checkが即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_log_check("host-unknown", None, [], [], timeout=1.0)
    assert result.ok is False


async def test_request_log_check_sends_expected_message_fields() -> None:
    """OPB-REQ-F0009, F0606, F0609: type=log_check_requestを送信し、
    system_log_cursor・instances・monitored_processesがそのまま含まれる"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    instances = [
        {
            "instance_key": "primary",
            "workspace_path": "/opt/redmine-workspaces/primary",
            "inode": "12345",
            "offset": 2048,
        }
    ]
    task = asyncio.ensure_future(
        hub.request_log_check("host-a", "s=abc123", instances, ["dockerd", "sshd"], timeout=5.0)
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "log_check_request"
    assert sent_message["system_log_cursor"] == "s=abc123"
    assert sent_message["instances"] == instances
    assert sent_message["monitored_processes"] == ["dockerd", "sshd"]
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={"processes": {"dockerd": True, "sshd": True}})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data == {"processes": {"dockerd": True, "sshd": True}}


async def test_request_log_check_times_out_when_no_response() -> None:
    """OPB-REQ-F0606: タイムアウト内に応答が来ない場合、request_log_checkがok=Falseを返す"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())

    result = await hub.request_log_check("host-a", None, [], [], timeout=0.05)
    assert result.ok is False


async def test_unregister_resolves_pending_futures_instead_of_hanging() -> None:
    """申し送り事項の回帰テスト: 応答前にunregisterされた場合、
    紐づくrequest_infoの呼び出し元がハングせず、ok=Falseで解決されること"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())

    task = asyncio.ensure_future(hub.request_info("host-a", "/opt/ws", timeout=30.0))
    await asyncio.sleep(0)

    hub.unregister("host-a")

    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is False


## ---- インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ----
##
## connected_hostnames() -> list[str]
## request_preflight_check/request_create_instance/request_provisioning_status/
## request_cancel_instance/request_discard_instance は、いずれも既存のrequest_info等と
## 同じ_request()共通処理を再利用する（20-DESIGN-INTERNAL.md
## 「#### targets/agent_hub.py（既存拡張）」参照。STEP3着手時に判明した記載漏れを
## 解消し追加されたメソッド群、design_log.md 2026-08-29 18:10エントリ参照）。
##
## 対応要件: OPB-REQ-F0702, F0703, F0705, F0706, F0709


def test_connected_hostnames_includes_registered_host() -> None:
    """OPB-REQ-F0702: register()後、connected_hostnames()に登録したhostnameが含まれる"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())
    assert "host-a" in hub.connected_hostnames()


def test_connected_hostnames_excludes_unregistered_host() -> None:
    """OPB-REQ-F0702: unregister()後、connected_hostnames()から除外される"""
    hub = AgentHub()
    hub.register("host-a", make_fake_websocket())
    hub.unregister("host-a")
    assert "host-a" not in hub.connected_hostnames()


async def test_request_preflight_check_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0709: 対象hostnameが未接続の場合、即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_preflight_check("host-unknown", "/opt/ws/new", timeout=1.0)
    assert result.ok is False


async def test_request_preflight_check_sends_expected_message_and_resolves() -> None:
    """OPB-REQ-F0709: type=preflight_check_requestを送信し、workspace_pathを含む。
    対応するpreflight_check_result受信（request_id一致）で結果が返る"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_preflight_check("host-a", "/opt/redmine-workspaces/new", timeout=5.0)
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "preflight_check_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/new"
    request_id = sent_message["request_id"]

    hub.resolve(
        request_id,
        ok=True,
        data={
            "directory_available": True,
            "writable": True,
            "rdc_clone_available": True,
            "disk_space_ok": True,
            "docker_daemon_ok": True,
        },
    )
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data["docker_daemon_ok"] is True


async def test_request_preflight_check_includes_relative_url_root_in_message() -> None:
    """OPB-REQ-F0709(i)（#20）: relative_url_rootを渡すと送信メッセージに含まれる
    （agent側のApache公開パス重複検出に使う）"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_preflight_check(
            "host-a",
            "/opt/redmine-workspaces/new",
            relative_url_root="/redmine-foo",
            timeout=5.0,
        )
    )
    await asyncio.sleep(0)

    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["relative_url_root"] == "/redmine-foo"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={})
    await asyncio.wait_for(task, timeout=1.0)


async def test_request_create_instance_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0703: 対象hostnameが未接続の場合、即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_create_instance(
        "host-unknown",
        "/opt/redmine-workspaces/redmine-foo",
        product="redmine",
        base_image="library/redmine:6.1.4",
        relative_url_root="/redmine-foo",
        include_solidqueue_plugin=True,
        timeout=1.0,
    )
    assert result.ok is False


async def test_request_create_instance_sends_expected_message_fields() -> None:
    """OPB-REQ-F0703: type=create_instance_requestを送信し、workspace_path・product・
    base_image・relative_url_root・include_solidqueue_pluginがそのまま含まれる
    （2026-09-01修正: workspace_pathが送信メッセージから欠落していたバグの回帰テスト。
    欠落するとagent側でrdc_runner.run_auto()へNoneが渡りTypeErrorになる）"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_create_instance(
            "host-a",
            "/opt/redmine-workspaces/redmine-foo",
            product="redmine",
            base_image="library/redmine:6.1.4",
            relative_url_root="/redmine-foo",
            include_solidqueue_plugin=True,
            timeout=5.0,
        )
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "create_instance_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/redmine-foo"
    assert sent_message["product"] == "redmine"
    assert sent_message["base_image"] == "library/redmine:6.1.4"
    assert sent_message["relative_url_root"] == "/redmine-foo"
    assert sent_message["include_solidqueue_plugin"] is True
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={"accepted": True})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data == {"accepted": True}


async def test_request_provisioning_status_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0704: 対象hostnameが未接続の場合、即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_provisioning_status("host-unknown", "/opt/ws/new", timeout=1.0)
    assert result.ok is False


async def test_request_provisioning_status_sends_expected_message_and_resolves() -> None:
    """OPB-REQ-F0704: type=provisioning_status_requestを送信し、workspace_pathを含む"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_provisioning_status("host-a", "/opt/redmine-workspaces/new", timeout=5.0)
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "provisioning_status_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/new"
    request_id = sent_message["request_id"]

    hub.resolve(
        request_id,
        ok=True,
        data={"status": "running", "steps": [{"name": "init", "state": "done"}], "message": None},
    )
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data["status"] == "running"


async def test_request_cancel_instance_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0705: 対象hostnameが未接続の場合、即座にok=Falseを返す"""
    hub = AgentHub()
    result = await hub.request_cancel_instance("host-unknown", "/opt/ws/new", timeout=1.0)
    assert result.ok is False


async def test_request_cancel_instance_sends_expected_message_and_resolves() -> None:
    """OPB-REQ-F0705: type=cancel_instance_requestを送信し、workspace_pathを含む"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_cancel_instance("host-a", "/opt/redmine-workspaces/new", timeout=5.0)
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "cancel_instance_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/new"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={"status": "cancelled"})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data == {"status": "cancelled"}


async def test_request_discard_instance_returns_ok_false_when_not_connected() -> None:
    """OPB-REQ-F0706: 対象hostnameが未接続の場合、即座にok=Falseを返す
    （旧request_clean_instance、18-DESIGN-provisioning-failure-recovery.md参照）"""
    hub = AgentHub()
    result = await hub.request_discard_instance("host-unknown", "/opt/ws/new", timeout=1.0)
    assert result.ok is False


async def test_request_discard_instance_sends_expected_message_and_resolves() -> None:
    """OPB-REQ-F0706: type=discard_instance_requestを送信し、workspace_pathを含む
    （旧type=clean_instance_request、18-DESIGN-provisioning-failure-recovery.md参照）"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_discard_instance("host-a", "/opt/redmine-workspaces/new", timeout=5.0)
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "discard_instance_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/new"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True


## ==== Proxyハブ機能（1D-DESIGN-proxyhub.md「4. 方式設計（#18の範囲）」）で新設 ====
## 対応要件: OPB-REQ-F0622, F0624, F0712, F0714


async def test_request_publish_instance_returns_ok_false_when_not_connected() -> None:
    hub = AgentHub()
    result = await hub.request_publish_instance(
        "host-unknown", workspace_path="/opt/ws/new", relative_url_root="/new", timeout=1.0
    )
    assert result.ok is False


async def test_request_publish_instance_sends_expected_message_and_resolves() -> None:
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_publish_instance(
            "host-a",
            workspace_path="/opt/redmine-workspaces/new",
            relative_url_root="/new",
            timeout=5.0,
        )
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "publish_instance_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/new"
    assert sent_message["relative_url_root"] == "/new"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True


async def test_request_unpublish_instance_returns_ok_false_when_not_connected() -> None:
    hub = AgentHub()
    result = await hub.request_unpublish_instance(
        "host-unknown", relative_url_root="/new", timeout=1.0
    )
    assert result.ok is False


async def test_request_unpublish_instance_sends_expected_message_and_resolves() -> None:
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_unpublish_instance("host-a", relative_url_root="/new", timeout=5.0)
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "unpublish_instance_request"
    assert sent_message["relative_url_root"] == "/new"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True


async def test_request_instance_detail_returns_ok_false_when_not_connected() -> None:
    hub = AgentHub()
    result = await hub.request_instance_detail(
        "host-unknown",
        workspace_path="/opt/ws/myredmine",
        relative_url_root="/myredmine",
        redmine_bind="127.0.0.1:38080",
        timeout=1.0,
    )
    assert result.ok is False


async def test_request_instance_detail_sends_expected_message_and_resolves() -> None:
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_instance_detail(
            "host-a",
            workspace_path="/opt/redmine-workspaces/myredmine",
            relative_url_root="/myredmine",
            redmine_bind="127.0.0.1:38080",
            timeout=5.0,
        )
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "instance_detail_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/myredmine"
    assert sent_message["relative_url_root"] == "/myredmine"
    assert sent_message["redmine_bind"] == "127.0.0.1:38080"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={"disk_usage": {}})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True
    assert result.data == {"disk_usage": {}}


async def test_request_instance_detail_sends_none_redmine_bind_when_not_cached() -> None:
    """state_cacheがまだ無い（起動直後等）場合、backend側はredmine_bind=Noneを渡してよい"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    asyncio.ensure_future(
        hub.request_instance_detail(
            "host-a",
            workspace_path="/opt/redmine-workspaces/myredmine",
            relative_url_root="/myredmine",
            redmine_bind=None,
            timeout=5.0,
        )
    )
    await asyncio.sleep(0)

    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["redmine_bind"] is None


async def test_request_start_instance_sends_expected_message_and_resolves() -> None:
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_start_instance(
            "host-a", workspace_path="/opt/redmine-workspaces/myredmine", timeout=5.0
        )
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "start_instance_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/myredmine"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True


async def test_request_start_instance_returns_ok_false_when_not_connected() -> None:
    hub = AgentHub()
    result = await hub.request_start_instance(
        "host-unknown", workspace_path="/opt/ws/myredmine", timeout=1.0
    )
    assert result.ok is False


async def test_request_stop_instance_sends_expected_message_and_resolves() -> None:
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)

    task = asyncio.ensure_future(
        hub.request_stop_instance(
            "host-a", workspace_path="/opt/redmine-workspaces/myredmine", timeout=5.0
        )
    )
    await asyncio.sleep(0)

    assert ws.send_json.await_count == 1
    sent_message = ws.send_json.await_args.args[0]
    assert sent_message["type"] == "stop_instance_request"
    assert sent_message["workspace_path"] == "/opt/redmine-workspaces/myredmine"
    request_id = sent_message["request_id"]

    hub.resolve(request_id, ok=True, data={})
    result = await asyncio.wait_for(task, timeout=1.0)
    assert result.ok is True


async def test_request_stop_instance_returns_ok_false_when_not_connected() -> None:
    hub = AgentHub()
    result = await hub.request_stop_instance(
        "host-unknown", workspace_path="/opt/ws/myredmine", timeout=1.0
    )
    assert result.ok is False


# ---- プラグインの反映（1G-DESIGN-plugin-management.md 7.4節・7.5節） ----


async def _send_and_resolve(hub: AgentHub, ws: Mock, coro) -> tuple[dict, object]:  # noqa: ANN001
    task = asyncio.ensure_future(coro)
    await asyncio.sleep(0)
    assert ws.send_json.await_count == 1
    sent = ws.send_json.await_args.args[0]
    hub.resolve(sent["request_id"], ok=True, data={"accepted": True})
    result = await asyncio.wait_for(task, timeout=1.0)
    return sent, result


async def test_request_plugin_reflect_preflight_sends_expected_message() -> None:
    """[OPB-REQ-F0815]"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)
    sent, result = await _send_and_resolve(
        hub, ws, hub.request_plugin_reflect_preflight("host-a", workspace_path="/opt/ws/foo", timeout=5.0)
    )
    assert sent["type"] == "plugin_reflect_preflight_request"
    assert sent["workspace_path"] == "/opt/ws/foo"
    assert result.ok is True


async def test_request_plugin_reflect_start_sends_expected_message() -> None:
    """[OPB-REQ-F0811, F0812, F0819]"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)
    reservations = [{"kind": "delete", "name": "bar", "url": None, "ref": None}]
    sent, result = await _send_and_resolve(
        hub,
        ws,
        hub.request_plugin_reflect_start(
            "host-a",
            workspace_path="/opt/ws/foo",
            display_name="foo",
            host_id="host-a",
            reservations=reservations,
            was_running=True,
            force_discard_backup=False,
            timeout=5.0,
        ),
    )
    assert sent["type"] == "plugin_reflect_start_request"
    assert sent["workspace_path"] == "/opt/ws/foo"
    assert sent["display_name"] == "foo"
    assert sent["host_id"] == "host-a"
    assert sent["reservations"] == reservations
    assert sent["was_running"] is True
    assert sent["force_discard_backup"] is False
    assert result.data == {"accepted": True}


@pytest.mark.parametrize(
    ("method", "message_type"),
    [
        ("request_plugin_reflect_status", "plugin_reflect_status_request"),
        ("request_plugin_reflect_cancel", "plugin_reflect_cancel_request"),
    ],
)
async def test_request_plugin_reflect_status_and_cancel_send_expected_message(
    method: str, message_type: str
) -> None:
    """[OPB-REQ-F0812, F0814]"""
    hub = AgentHub()
    ws = make_fake_websocket()
    hub.register("host-a", ws)
    sent, result = await _send_and_resolve(hub, ws, getattr(hub, method)("host-a", timeout=5.0))
    assert sent["type"] == message_type
    assert result.ok is True


@pytest.mark.parametrize(
    "call",
    [
        lambda hub: hub.request_plugin_reflect_preflight("host-x", workspace_path="/w", timeout=1.0),
        lambda hub: hub.request_plugin_reflect_status("host-x", timeout=1.0),
        lambda hub: hub.request_plugin_reflect_cancel("host-x", timeout=1.0),
    ],
)
async def test_request_plugin_reflect_returns_ok_false_when_not_connected(call) -> None:  # noqa: ANN001
    """[OPB-REQ-F0815] 異常系: 未接続ならok=False"""
    result = await call(AgentHub())
    assert result.ok is False

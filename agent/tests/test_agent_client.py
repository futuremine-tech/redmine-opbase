"""AgentClient (opbase_agent.client) の単体テスト

`websockets.serve()`によるモックWSサーバをテスト内で起動し、実opbaseコンテナに依存せず
接続・メッセージ交換・再接続バックオフを検証する
（20-DESIGN-INTERNAL.md「opbase-agent側WSクライアントのテスト方式」）。

【インターフェース前提（STEP4実装者はレビューのこと）】

    async def connect_once(settings: AgentSettings) -> None
        # settings.opbase_url へ websockets.connect() し、Authorization: Bearer <shared_secret>
        # + X-Opbase-Hostname: <resolve_hostname(settings)> ヘッダを送信する。
        # 受信した type=="info" メッセージについて rdc_runner.run_info(workspace_path) を呼び、
        # type=="info_result" で request_id を付けて返信する。接続が閉じられたら return する。
        # 13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）で追加: 受信した
        # type=="host_metrics_request" メッセージについて metrics.collect() を呼び、
        # type=="host_metrics_result" で request_id を付けて返信する
        # （_reply_infoと対になる_reply_host_metricsとして実装する想定。新しい並行タスクは
        # 追加しない、既存の受信ループ内で処理する）。

    async def run_forever(settings: AgentSettings) -> None
        # connect_once() を無限リトライする。接続確立に失敗/切断した場合、指数バックオフ
        # （初期1.0秒、上限60.0秒、2倍ずつ）で asyncio.sleep してから再接続する
        # （OPB-REQ-F0604）。

上記のうち `connect_once` を切り出したのは、`run_forever` のバックオフ挙動テスト
（test_run_forever_reconnects_with_exponential_backoff）で `connect_once` 自体を
monkeypatchして失敗を注入し、実際のネットワーク接続なしにバックオフ間隔だけを検証できる
ようにするための単体テスト容易性の判断（StateCacheService#run_cycle_once切り出しと同じ考え方）。

対応要件: OPB-REQ-F0601, OPB-REQ-F0604, OPB-REQ-F0509

---

【インスタンス作成機能で新設（20-DESIGN-INTERNAL.md「内部設計（追加6）」
#### client.py（opbase-agent側、既存拡張）」参照）】

`connect_once`のdispatchへ以下を追加（受信ループ内で処理、新しい並行タスクは追加しない）:

    type=="preflight_check_request" → rdc_runner.run_preflight_check()を呼び
        同期的にpreflight_check_resultで返信する。
    type=="create_instance_request" → rdc_runner.run_auto()を呼び、返された
        (process, output_tail)をモジュールレベルの_current_job（dict、
        {"process": ..., "output_tail": ...}）へ保持し、**即座に**
        {"ok": true, "data": {"accepted": true}}を返す（autoの完了を待たない）。
    type=="provisioning_status_request" → _current_job["process"]の生死
        （process.returncode is None）を確認し、生存中ならrdc_runner.run_status()＋
        map_to_progress_steps()でstatus="running"を返す。プロセス終了済みかつ
        returncode==0なら全ステップdoneでstatus="succeeded"、_current_job.get("cancelled")が
        Trueなら（returncodeが非0であっても）status="cancelled"（steps全pending、
        message/detailともNone）を返す。それ以外（cancelledでない非0終了）は
        rdc_runner.parse_failed_step(_current_job["output_tail"])で失敗ステップ名を
        特定しstatus="failed"、messageに"<ステップ名> に失敗しました"を設定する
        （ステップ名が特定できない場合は汎用メッセージへフォールバック）。
    type=="cancel_instance_request" → _current_job["process"]へprocess.terminate()を送り、
        _current_job["cancelled"]をTrueにする。

対応要件: OPB-REQ-F0013, F0703, F0705, F0706, F0708, F0709

---

【新規作成・破棄失敗時のUI再設計で改称・新設（18-DESIGN-provisioning-failure-recovery.md参照）】

    type=="discard_instance_request"（旧clean_instance_request）→ rdc_runner.run_discard()を
        呼ぶ。成功時は{"ok": true, "data": {}}。RdcRunnerError発生時は
        rdc_runner.write_failure_log(workspace_path, operation="discard", detail=str(exc))を
        呼んだうえで{"ok": false, "error": "破棄処理に失敗しました",
        "data": {"detail": str(exc)}}を返す（旧clear()の引き継ぎバグ修正——agentが
        成否・技術的出力の両方を確実にopbase側へ伝える）。
    provisioning_status_result（失敗時）のdataへ`detail`（output_tailを"\n"で結合、
        空ならNone）を追加する。失敗を検知した最初の1回のみ
        rdc_runner.write_failure_log(workspace_path, operation="auto", detail=...)を呼び、
        _current_job["failure_logged"]で二重書き込みを防止する。

対応要件: OPB-REQ-F0013, F0703, F0705, F0706, F0708, F0709, F0711

---

【Proxyハブ機能（1D-DESIGN-proxyhub.md「3. 機能設計（#18）」参照）で新設】

    type=="publish_instance_request" → rdc_runner.run_info(workspace_path)で取得した
        redmine_bindをrdc_runner.parse_redmine_bind_port()でポート番号へ変換し、
        apache_publisher.publish(settings, relative_url_root=..., redmine_bind=...)を
        呼ぶ。成功時は{"ok": true, "data": {}}、例外（RdcRunnerError・PublishError等）
        発生時は{"ok": false, "error": str(exc)}を返す。いずれの結果も、_current_jobが
        Noneでなければ_current_job["publish_result"] = {"ok": bool, "error": str | None}
        へ保存する（_current_jobがNoneの場合は保存をスキップし、直接の返信のみ行う。
        reloadをまたいだ結果の受け渡し、#18検討事項2）。
    type=="unpublish_instance_request" → apache_publisher.unpublish(settings,
        relative_url_root=...)を呼ぶ。成功時は{"ok": true, "data": {}}、例外発生時は
        {"ok": false, "error": str(exc)}を返す。_current_jobには一切触れない
        （#18検討事項3、将来の単独削除機能からの再利用を妨げない独立操作）。
    provisioning_status_result（全状態共通）のdataへ`publish`キーを追加する
        （_current_jobが無い、またはpublishが未実行の場合はNone。値は
        publish_instance_requestが保存した{"ok": bool, "error": str | None}そのもの）。

対応要件: OPB-REQ-F0622, F0624, F0712, F0714

---

【インスタンス詳細画面（情報表示）機能（1E-DESIGN-instance-detail-display.md参照）で新設】

    type=="instance_detail_request" → 実機確認で判明したレイテンシ問題（RDCの
        `info --json`自体が3.5秒級かかり、一覧画面の既存定期ポーリングと二重に
        呼んでいたのが原因）への対応で、本メッセージはもうRDCの`info --json`を呼ばない。
        Rubyバージョン・プラグイン一覧・コンテナ個別状態・DB接続情報は、backend側の
        state_cache（一覧画面の既存ポーリング結果）から渡されるため、本メッセージは
        コンテナ名・ディスク使用量・公開設定状態のみを取得して返す。

        受信payloadの`redmine_bind`（backendのstate_cacheキャッシュ値、文字列
        "127.0.0.1:38080"形式、未キャッシュ時はNone）がNoneでなければ
        rdc_runner.parse_redmine_bind_port()でポート番号を得て
        apache_publisher.check_status(settings, relative_url_root=..., redmine_bind=...)を
        呼ぶ。Noneの場合は公開設定チェック自体をスキップしpublish_status=Noneとする。

        rdc_runner.get_container_name(workspace_path, "redmine"|"db")・
        rdc_runner.get_disk_usage(workspace_path)は常に呼ぶ。以下のdataを持つ
        instance_detail_resultを返す（公開URLはagent側では持たない、backend側で
        TargetEntry.urlを使う）:

        {"redmine_container_name": str | None, "db_container_name": str | None,
         "disk_usage": dict, "publish_status": "normal"|"abnormal"|"unconfigured"|None}

        例外発生時は他の`_reply_*`と同じく{"ok": false, "error": str(exc)}を返す。

対応要件: OPB-REQ-F0801, F0802, F0803, F0804

---

【インスタンス詳細画面（起動・停止操作）機能（1F-DESIGN-instance-operations.md参照）で新設】

    type=="start_instance_request" → rdc_runner.start_containers(workspace_path)を呼び、
        start_instance_resultで返信する（`_reply_discard_instance`と同じ型:
        RdcRunnerErrorは専用メッセージ＋detail、その他例外はstr(exc)。失敗時は
        rdc_runner.write_failure_log(workspace_path, operation="start", detail=...)で
        opbase-failure.logへ追記する）。
    type=="stop_instance_request" → rdc_runner.stop_containers(workspace_path)を呼び、
        stop_instance_resultで返信する（同上、operation="stop"）。

対応要件: OPB-REQ-F0805, F0808

---

モジュールレベルの`_current_job`は、テストごとに`monkeypatch.setattr(
"opbase_agent.client._current_job", {...})`で直接注入することで、
`create_instance_request`を経由せずに任意の状態（プロセス生存中/終了済み等）を
シミュレートする（STEP4実装者はレビューのこと。design_log.md 2026-08-29 18:25エントリ
——run_auto()の戻り値がタプルへ変わった経緯——参照）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest
import websockets

from opbase_agent import apache_publisher
from opbase_agent.client import connect_once, run_forever
from opbase_agent.config import AgentSettings


@pytest.fixture(autouse=True)
def _no_startup_cleanup(monkeypatch):
    """run_forever()の起動時の片付け（dockerの呼び出し・保管領域の読み取り）を置き換える。
    片付けを呼ぶこと自体は test_run_forever_cleans_up_residual_job_containers_once_before_connecting
    で、片付けの中身は test_job_containers.py で検証する"""
    monkeypatch.setattr(
        "opbase_agent.plugin_reflect.cleanup_residual_job_containers", AsyncMock(return_value=None)
    )


async def _serve(handler):
    server = await websockets.serve(handler, "localhost", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def test_connect_sends_auth_and_hostname_headers() -> None:
    """OPB-REQ-F0601: 接続時にAuthorization/X-Opbase-Hostnameヘッダを送信する"""
    captured: dict[str, str] = {}

    async def handler(websocket):  # noqa: ANN001
        captured["authorization"] = websocket.request.headers.get("Authorization")
        captured["hostname"] = websocket.request.headers.get("X-Opbase-Hostname")
        # ヘッダ検証後は即座に接続を終える(closeでconnect_once側のasync forループが終了する)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert captured["authorization"] == "Bearer s3cr3t-agent-token"
    assert captured["hostname"] == "redmine-host-1"


async def test_info_message_triggers_rdc_runner_and_replies_with_info_result(
    monkeypatch, rdc_info_result: dict
) -> None:
    """type=infoメッセージ受信でRdcRunner.run_infoを呼びinfo_resultを返信する"""
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_info", lambda workspace_path: rdc_info_result
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "info",
                    "request_id": "req-1",
                    "workspace_path": "/opt/redmine-workspaces/primary",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "info_result"
    assert received["reply"]["request_id"] == "req-1"
    assert received["reply"]["ok"] is True
    assert received["reply"]["data"] == rdc_info_result


async def test_host_metrics_request_triggers_metrics_collect_and_replies(monkeypatch) -> None:
    """OPB-REQ-F0509: type=host_metrics_requestメッセージ受信でmetrics.collectを呼び
    host_metrics_resultを返信する"""
    fake_metrics = {
        "cpu_seconds": {"idle": 100.0},
        "mem_total_bytes": 1000,
        "mem_available_bytes": 500,
        "filesystems": [],
    }
    monkeypatch.setattr("opbase_agent.client.metrics.collect", lambda: fake_metrics)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps({"type": "host_metrics_request", "request_id": "req-2"})
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "host_metrics_result"
    assert received["reply"]["request_id"] == "req-2"
    assert received["reply"]["ok"] is True
    assert received["reply"]["data"] == fake_metrics


async def test_host_metrics_request_replies_ok_false_when_collect_raises(monkeypatch) -> None:
    """type=host_metrics_request処理中にmetrics.collectが例外を送出した場合、
    ok=False+errorで返信する（_reply_infoの異常系と同じパターン）"""
    monkeypatch.setattr(
        "opbase_agent.client.metrics.collect",
        lambda: (_ for _ in ()).throw(OSError("cannot read /proc/stat")),
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps({"type": "host_metrics_request", "request_id": "req-3"})
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "host_metrics_result"
    assert received["reply"]["ok"] is False
    assert "cannot read /proc/stat" in received["reply"]["error"]


async def test_host_metrics_request_includes_public_host_and_workspace_dir(monkeypatch) -> None:
    """OPB-REQ-F0611, F0612: host_metrics_resultのペイロードにagent.confの
    public_host/workspace_dirを含める（2026-08-29決定、専用の新規ポーリングチャネルは
    設けず既存host_metrics_resultへ相乗りさせる。STEP4着手時に判明した検証漏れの追加）"""
    fake_metrics = {
        "cpu_seconds": {"idle": 100.0},
        "mem_total_bytes": 1000,
        "mem_available_bytes": 500,
        "filesystems": [],
    }
    monkeypatch.setattr("opbase_agent.client.metrics.collect", lambda: fake_metrics)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps({"type": "host_metrics_request", "request_id": "req-6"})
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
            public_host="redmine-host-1.example.com",
            workspace_dir="/opt/redmine-workspaces",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["data"]["public_host"] == "redmine-host-1.example.com"
    assert received["reply"]["data"]["workspace_dir"] == "/opt/redmine-workspaces"
    assert received["reply"]["data"]["mem_total_bytes"] == 1000


async def test_run_forever_reconnects_with_exponential_backoff(monkeypatch) -> None:
    """OPB-REQ-F0604: 接続失敗時、指数バックオフ(初期1秒〜上限60秒程度)で再接続を試みる

    run_forever()の再接続ループを止める手段として、3回目のconnect_once()呼び出しで
    asyncio.CancelledErrorを送出させる。CancelledErrorはBaseException派生（Exceptionの
    サブクラスではない）ため、接続エラーのみを捕捉する `except Exception:` 相当の実装で
    あっても握りつぶされずテストまで伝播する（意図的にbare exceptで拾われないことを
    使ってループを止める、素朴だが確実なテスト技法）。
    """
    connect_mock = AsyncMock(
        side_effect=[ConnectionRefusedError(), ConnectionRefusedError(), asyncio.CancelledError()]
    )
    monkeypatch.setattr("opbase_agent.client.connect_once", connect_mock)

    sleep_mock = AsyncMock()
    monkeypatch.setattr("opbase_agent.client.asyncio.sleep", sleep_mock)

    settings = AgentSettings(
        opbase_url="ws://localhost:1/opbase/ws/agent",
        shared_secret="s3cr3t-agent-token",
        hostname_override="redmine-host-1",
    )

    with pytest.raises(asyncio.CancelledError):
        await run_forever(settings)

    assert connect_mock.await_count == 3
    assert sleep_mock.await_count == 2
    first_wait = sleep_mock.await_args_list[0].args[0]
    second_wait = sleep_mock.await_args_list[1].args[0]
    assert first_wait == pytest.approx(1.0)
    assert second_wait == pytest.approx(2.0)


# ---- 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分 ----
#
# connect_once は type=="log_check_request" メッセージについて log_reader.read_system_log /
# log_reader.read_redmine_log（インスタンス数分）/ log_reader.check_processes
# （monitored_processesが空でなければ）を呼び、type=="log_check_result" で応答する
# （_reply_infoと対になる_reply_log_checkとして実装される想定、20-DESIGN-INTERNAL.md
# 「#### AgentClient(opbase-agent側、既存拡張)」参照）。
#
# 対応要件: OPB-REQ-F0009, F0606, F0609


async def test_log_check_request_triggers_log_reader_and_replies_with_log_check_result(
    monkeypatch,
) -> None:
    """OPB-REQ-F0606: type=log_check_requestメッセージ受信でlog_readerを呼び
    log_check_resultを返信する"""
    fake_system_log_result = Mock(cursor="s=new", lines=[], truncated=False, cursor_invalid=False)
    fake_redmine_log_result = Mock(inode="999", offset=100, lines=[], truncated=False, log_gap=False)
    monkeypatch.setattr(
        "opbase_agent.client.log_reader.read_system_log",
        lambda cursor, limit=200: fake_system_log_result,
    )
    monkeypatch.setattr(
        "opbase_agent.client.log_reader.read_redmine_log",
        lambda log_path, inode, offset, limit=200: fake_redmine_log_result,
    )
    monkeypatch.setattr(
        "opbase_agent.client.log_reader.check_processes",
        lambda names: {name: True for name in names},
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "log_check_request",
                    "request_id": "req-4",
                    "system_log_cursor": None,
                    "instances": [
                        {
                            "instance_key": "primary",
                            "workspace_path": "/opt/redmine-workspaces/primary",
                            "inode": None,
                            "offset": 0,
                        }
                    ],
                    "monitored_processes": ["dockerd", "sshd"],
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "log_check_result"
    assert received["reply"]["request_id"] == "req-4"
    assert received["reply"]["ok"] is True


async def test_log_check_request_with_monitored_processes_calls_check_processes(
    monkeypatch,
) -> None:
    """OPB-REQ-F0609: monitored_processesが含まれる場合、log_reader.check_processesが
    呼ばれ結果がprocessesとして返信される（2026-08-24追加）"""
    monkeypatch.setattr(
        "opbase_agent.client.log_reader.read_system_log",
        lambda cursor, limit=200: Mock(cursor=None, lines=[], truncated=False, cursor_invalid=False),
    )
    check_processes_mock = Mock(return_value={"dockerd": True, "sshd": False})
    monkeypatch.setattr("opbase_agent.client.log_reader.check_processes", check_processes_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "log_check_request",
                    "request_id": "req-5",
                    "system_log_cursor": None,
                    "instances": [],
                    "monitored_processes": ["dockerd", "sshd"],
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    check_processes_mock.assert_called_once_with(["dockerd", "sshd"])
    assert received["reply"]["data"]["processes"] == {"dockerd": True, "sshd": False}


# ==== インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ====
# 対応要件: OPB-REQ-F0013, F0703, F0705, F0706, F0708, F0709


async def test_preflight_check_request_triggers_rdc_runner_and_replies(monkeypatch) -> None:
    """OPB-REQ-F0709: type=preflight_check_requestメッセージ受信でrun_preflight_checkを
    呼びpreflight_check_resultを返信する"""
    fake_result = {
        "directory_available": True,
        "writable": True,
        "rdc_clone_available": True,
        "disk_space_ok": True,
        "docker_daemon_ok": True,
    }
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_preflight_check",
        lambda workspace_path, rdc_clone_path: fake_result,
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "preflight_check_request",
                    "request_id": "req-pf-1",
                    "workspace_path": "/opt/redmine-workspaces/new",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "preflight_check_result"
    assert received["reply"]["request_id"] == "req-pf-1"
    assert received["reply"]["ok"] is True
    assert received["reply"]["data"] == fake_result


async def test_create_instance_request_replies_immediately_without_waiting_for_auto(
    monkeypatch,
) -> None:
    """OPB-REQ-F0703: type=create_instance_requestメッセージ受信でrun_autoを呼び、
    autoの完了を待たず即座にaccepted=trueで返信する"""
    run_auto_mock = AsyncMock(return_value=(Mock(returncode=None), deque(maxlen=200)))
    monkeypatch.setattr("opbase_agent.client.rdc_runner.run_auto", run_auto_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "create_instance_request",
                    "request_id": "req-ci-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    "product": "redmine",
                    "base_image": "library/redmine:6.1.4",
                    "relative_url_root": "/redmine-foo",
                    "include_solidqueue_plugin": False,
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "create_instance_result"
    assert received["reply"]["request_id"] == "req-ci-1"
    assert received["reply"]["ok"] is True
    assert received["reply"]["data"] == {"accepted": True}
    run_auto_mock.assert_awaited_once()


async def test_create_instance_request_does_not_block_subsequent_messages(monkeypatch) -> None:
    """OPB-REQ-F0703: create_instance_request応答後も同一接続で他のリクエスト
    （host_metrics_request）に正常応答できる（メッセージループがブロックされないことの確認、
    既存の_reply_infoとは異なり非ブロッキングとする設計の根拠テスト）"""
    run_auto_mock = AsyncMock(return_value=(Mock(returncode=None), deque(maxlen=200)))
    monkeypatch.setattr("opbase_agent.client.rdc_runner.run_auto", run_auto_mock)
    monkeypatch.setattr(
        "opbase_agent.client.metrics.collect",
        lambda: {"cpu_seconds": {"idle": 100.0}, "mem_total_bytes": 1000,
                 "mem_available_bytes": 500, "filesystems": []},
    )
    received: list[dict] = []

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "create_instance_request",
                    "request_id": "req-ci-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    "product": "redmine",
                    "base_image": "library/redmine:6.1.4",
                    "relative_url_root": "/redmine-foo",
                    "include_solidqueue_plugin": False,
                }
            )
        )
        received.append(json.loads(await asyncio.wait_for(websocket.recv(), timeout=5.0)))

        await websocket.send(json.dumps({"type": "host_metrics_request", "request_id": "req-hm"}))
        received.append(json.loads(await asyncio.wait_for(websocket.recv(), timeout=5.0)))

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received[0]["type"] == "create_instance_result"
    assert received[1]["type"] == "host_metrics_result"
    assert received[1]["ok"] is True


async def test_provisioning_status_request_returns_running_when_process_alive(monkeypatch) -> None:
    """OPB-REQ-F0704: プロセス生存中はrun_status()＋map_to_progress_stepsでstatus=runningを
    返す"""
    fake_process = Mock(returncode=None)
    monkeypatch.setattr(
        "opbase_agent.client._current_job",
        {"process": fake_process, "output_tail": deque(maxlen=200)},
    )
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_status",
        lambda workspace_path: {"steps": {}, "external": {}},
    )
    fake_steps = [{"name": "init", "state": "in_progress"}]
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.map_to_progress_steps",
        lambda status_json, *, include_solidqueue_plugin, process_alive: fake_steps,
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-ps-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "provisioning_status_result"
    assert received["reply"]["data"]["status"] == "running"
    assert received["reply"]["data"]["steps"] == fake_steps


async def test_provisioning_status_request_returns_succeeded_when_process_exited_zero(
    monkeypatch,
) -> None:
    """OPB-REQ-F0707: プロセスが終了コード0で終了した場合、全ステップdoneで
    status=succeededを返す"""
    fake_process = Mock(returncode=0)
    monkeypatch.setattr(
        "opbase_agent.client._current_job",
        {"process": fake_process, "output_tail": deque(maxlen=200)},
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-ps-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["data"]["status"] == "succeeded"
    assert all(s["state"] == "done" for s in received["reply"]["data"]["steps"])


async def test_provisioning_status_request_returns_failed_with_identified_step(
    monkeypatch,
) -> None:
    """OPB-REQ-F0708: プロセスが非0終了コードで終了した場合、parse_failed_stepで
    特定したステップをfailedとし、messageにステップ名を含む理由を設定する"""
    fake_process = Mock(returncode=1)
    monkeypatch.setattr(
        "opbase_agent.client._current_job",
        {"process": fake_process, "output_tail": deque(["auto: failed at step 'migrate'"], maxlen=200)},
    )
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.parse_failed_step", lambda output_tail: "migrate"
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-ps-3",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["data"]["status"] == "failed"
    failed_steps = [s for s in received["reply"]["data"]["steps"] if s["state"] == "failed"]
    assert len(failed_steps) == 1
    assert failed_steps[0]["name"] == "migrate"
    assert "migrate" in received["reply"]["data"]["message"]


async def test_provisioning_status_request_falls_back_to_generic_message_when_step_unknown(
    monkeypatch,
) -> None:
    """OPB-REQ-F0708: parse_failed_stepがNoneを返す場合（想定外の終了）、messageは
    汎用の失敗メッセージにフォールバックする"""
    fake_process = Mock(returncode=1)
    monkeypatch.setattr(
        "opbase_agent.client._current_job",
        {"process": fake_process, "output_tail": deque(maxlen=200)},
    )
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.parse_failed_step", lambda output_tail: None
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-ps-4",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["data"]["status"] == "failed"
    assert received["reply"]["data"]["message"]  # 空文字列でない汎用メッセージが設定される


async def test_cancel_instance_request_terminates_process(monkeypatch) -> None:
    """OPB-REQ-F0705: type=cancel_instance_request受信で_current_jobのプロセスへ
    terminate()相当が呼ばれる"""
    fake_process = Mock(returncode=None)
    monkeypatch.setattr(
        "opbase_agent.client._current_job",
        {"process": fake_process, "output_tail": deque(maxlen=200)},
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "cancel_instance_request",
                    "request_id": "req-cancel-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    fake_process.terminate.assert_called_once()
    assert received["reply"]["type"] == "cancel_instance_result"
    assert received["reply"]["ok"] is True


async def test_discard_instance_request_invokes_run_discard(monkeypatch) -> None:
    """OPB-REQ-F0706: type=discard_instance_request受信でrdc_runner.run_discardを呼ぶ
    （旧clean_instance_request/run_cleanの改称、18-DESIGN-provisioning-failure-recovery.md参照）"""
    run_discard_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.run_discard", run_discard_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "discard_instance_request",
                    "request_id": "req-discard-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    run_discard_mock.assert_called_once_with("/opt/redmine-workspaces/redmine-foo")
    assert received["reply"]["type"] == "discard_instance_result"
    assert received["reply"]["ok"] is True


async def test_discard_instance_request_logs_and_replies_detail_on_failure(monkeypatch) -> None:
    """OPB-REQ-F0706, F0708: run_discardがRdcRunnerErrorを送出した場合、
    write_failure_logがoperation="discard"で呼ばれ、返信のdata.detailへ
    技術的出力が含まれる（旧clear()の引き継ぎバグ修正——agentが失敗をそのまま
    opbase側へ伝える）"""
    from opbase_agent.rdc_runner import RdcRunnerError

    def _raise_run_discard(workspace_path):  # noqa: ANN001, ANN202
        raise RdcRunnerError("redmine-docker-workspace clean failed: cannot remove running containers")

    monkeypatch.setattr("opbase_agent.client.rdc_runner.run_discard", _raise_run_discard)
    write_failure_log_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.write_failure_log", write_failure_log_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "discard_instance_request",
                    "request_id": "req-discard-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    write_failure_log_mock.assert_called_once()
    call_kwargs = write_failure_log_mock.call_args.kwargs
    assert call_kwargs["operation"] == "discard"
    assert "cannot remove running containers" in call_kwargs["detail"]
    assert received["reply"]["ok"] is False
    assert "cannot remove running containers" in received["reply"]["data"]["detail"]


async def test_provisioning_status_request_includes_detail_and_logs_once_on_failure(
    monkeypatch,
) -> None:
    """OPB-REQ-F0708: 失敗時のprovisioning_status_resultにdetail（output_tailを結合した
    技術的出力）を含め、write_failure_logが最初の1回のみ呼ばれる（2回目以降のポーリングでは
    二重に書き込まない）"""
    fake_process = Mock(returncode=1)
    current_job = {
        "process": fake_process,
        "output_tail": deque(
            ["ERROR: bundle install failed", "solid_queue requires rails >= 7.0.3.1"],
            maxlen=200,
        ),
        "failure_logged": False,
    }
    monkeypatch.setattr("opbase_agent.client._current_job", current_job)
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.parse_failed_step", lambda output_tail: None
    )
    write_failure_log_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.write_failure_log", write_failure_log_mock)
    received: list[dict] = []

    async def handler(websocket):  # noqa: ANN001
        for i in range(2):
            await websocket.send(
                json.dumps(
                    {
                        "type": "provisioning_status_request",
                        "request_id": f"req-detail-{i}",
                        "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    }
                )
            )
            reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
            received.append(json.loads(reply))

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert "bundle install failed" in received[0]["data"]["detail"]
    assert "bundle install failed" in received[1]["data"]["detail"]
    write_failure_log_mock.assert_called_once()
    assert write_failure_log_mock.call_args.kwargs["operation"] == "auto"


async def test_cancel_then_status_request_returns_cancelled_not_failed(monkeypatch) -> None:
    """既存バグの修正確認（18-DESIGN-provisioning-failure-recovery.md 7節参照）:
    cancel_instance_request受信後は_current_job["cancelled"]がTrueになり、後続の
    provisioning_status_request（プロセスは非0終了コード）はstatus="cancelled"を返す
    （status="failed"へ意図せず上書きされない）"""
    fake_process = Mock(returncode=None)
    current_job = {"process": fake_process, "output_tail": deque(maxlen=200)}
    monkeypatch.setattr("opbase_agent.client._current_job", current_job)
    received: list[dict] = []

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "cancel_instance_request",
                    "request_id": "req-cancel-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        received.append(json.loads(await asyncio.wait_for(websocket.recv(), timeout=5.0)))

        # cancel_instance_result受信後、terminate()された想定でプロセスを終了済みにする
        fake_process.returncode = 1
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-ps-cancelled",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        received.append(json.loads(await asyncio.wait_for(websocket.recv(), timeout=5.0)))

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received[0]["type"] == "cancel_instance_result"
    assert received[1]["data"]["status"] == "cancelled"
    assert received[1]["data"]["status"] != "failed"


# ==== Proxyハブ機能（1D-DESIGN-proxyhub.md「3. 機能設計（#18）」）で新設 ====
# 対応要件: OPB-REQ-F0622, F0624, F0712, F0714


async def test_publish_instance_request_calls_apache_publisher_with_parsed_port(
    monkeypatch,
) -> None:
    """redmine_bind（"127.0.0.1:38080"形式）をポート番号へ変換してapache_publisher.publish
    を呼び、成功時は{"ok": true, "data": {}}を返す"""
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_info",
        lambda workspace_path: {"redmine_bind": "127.0.0.1:38080"},
    )
    publish_mock = create_autospec(apache_publisher.publish)
    monkeypatch.setattr("opbase_agent.client.apache_publisher.publish", publish_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "publish_instance_request",
                    "request_id": "req-publish-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    publish_mock.assert_called_once_with(
        settings, relative_url_root="/redmine-foo", redmine_bind=38080
    )
    assert received["reply"]["type"] == "publish_instance_result"
    assert received["reply"]["ok"] is True
    assert received["reply"]["data"] == {}


async def test_publish_instance_request_replies_ok_false_when_publish_raises(
    monkeypatch,
) -> None:
    """apache_publisher.PublishErrorが発生した場合、{"ok": false, "error": str(exc)}を返す"""
    from opbase_agent.apache_publisher import PublishError

    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_info",
        lambda workspace_path: {"redmine_bind": "127.0.0.1:38080"},
    )

    def _raise_publish(settings, *, relative_url_root, redmine_bind):  # noqa: ANN001
        raise PublishError("apache configtest failed: Syntax error on line 1")

    monkeypatch.setattr("opbase_agent.client.apache_publisher.publish", _raise_publish)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "publish_instance_request",
                    "request_id": "req-publish-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["ok"] is False
    assert "Syntax error on line 1" in received["reply"]["error"]


async def test_publish_instance_request_stores_result_in_current_job(monkeypatch) -> None:
    """#18検討事項2: publishの結果を_current_job["publish_result"]へ保存し、
    reloadをまたいだ再接続後のprovisioning_status_requestでも取得できるようにする"""
    current_job: dict = {"workspace_path": "/opt/redmine-workspaces/redmine-foo"}
    monkeypatch.setattr("opbase_agent.client._current_job", current_job)
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_info",
        lambda workspace_path: {"redmine_bind": "127.0.0.1:38080"},
    )
    monkeypatch.setattr(
        "opbase_agent.client.apache_publisher.publish", create_autospec(apache_publisher.publish)
    )

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "publish_instance_request",
                    "request_id": "req-publish-3",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        await asyncio.wait_for(websocket.recv(), timeout=5.0)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert current_job["publish_result"] == {"ok": True, "error": None}


async def test_publish_instance_request_skips_current_job_storage_when_none(
    monkeypatch,
) -> None:
    """_current_jobがNone（作成ジョブと無関係に呼ばれた等）の場合、結果の保存先が無くても
    例外を送出せず直接の返信のみ行う"""
    monkeypatch.setattr("opbase_agent.client._current_job", None)
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.run_info",
        lambda workspace_path: {"redmine_bind": "127.0.0.1:38080"},
    )
    monkeypatch.setattr(
        "opbase_agent.client.apache_publisher.publish", create_autospec(apache_publisher.publish)
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "publish_instance_request",
                    "request_id": "req-publish-4",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["ok"] is True


async def test_unpublish_instance_request_calls_apache_publisher_and_replies(
    monkeypatch,
) -> None:
    """apache_publisher.unpublishを呼び、成功時は{"ok": true, "data": {}}を返す"""
    unpublish_mock = create_autospec(apache_publisher.unpublish)
    monkeypatch.setattr("opbase_agent.client.apache_publisher.unpublish", unpublish_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "unpublish_instance_request",
                    "request_id": "req-unpublish-1",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    unpublish_mock.assert_called_once_with(settings, relative_url_root="/redmine-foo")
    assert received["reply"]["type"] == "unpublish_instance_result"
    assert received["reply"]["ok"] is True


async def test_unpublish_instance_request_replies_ok_false_when_unpublish_raises(
    monkeypatch,
) -> None:
    from opbase_agent.apache_publisher import PublishError

    def _raise_unpublish(settings, *, relative_url_root):  # noqa: ANN001
        raise PublishError("existing file is not managed by opbase")

    monkeypatch.setattr("opbase_agent.client.apache_publisher.unpublish", _raise_unpublish)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "unpublish_instance_request",
                    "request_id": "req-unpublish-2",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["ok"] is False
    assert "existing file is not managed by opbase" in received["reply"]["error"]


async def test_unpublish_instance_request_does_not_touch_current_job(monkeypatch) -> None:
    """#18検討事項3: unpublishは_current_jobに依存しない独立操作であり、
    既存の_current_jobの内容を変更しない"""
    current_job = {"workspace_path": "/opt/redmine-workspaces/redmine-foo"}
    monkeypatch.setattr("opbase_agent.client._current_job", current_job)
    monkeypatch.setattr(
        "opbase_agent.client.apache_publisher.unpublish", create_autospec(apache_publisher.unpublish)
    )

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "unpublish_instance_request",
                    "request_id": "req-unpublish-3",
                    "relative_url_root": "/redmine-foo",
                }
            )
        )
        await asyncio.wait_for(websocket.recv(), timeout=5.0)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert current_job == {"workspace_path": "/opt/redmine-workspaces/redmine-foo"}


async def test_provisioning_status_request_includes_publish_result_when_present(
    monkeypatch,
) -> None:
    """provisioning_status_result.dataへ、_current_job["publish_result"]の内容が
    "publish"キーとして含まれる（reloadをまたいだ結果の受け渡し）"""
    fake_process = Mock(returncode=0)
    current_job = {
        "process": fake_process,
        "output_tail": deque(maxlen=200),
        "publish_result": {"ok": False, "error": "apache configtest failed: ..."},
    }
    monkeypatch.setattr("opbase_agent.client._current_job", current_job)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-status-publish-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["data"]["publish"] == {
        "ok": False,
        "error": "apache configtest failed: ...",
    }


async def test_provisioning_status_request_includes_publish_none_when_not_attempted(
    monkeypatch,
) -> None:
    """publishが未実行（_current_jobに"publish_result"キーが無い）場合、
    "publish"キーはNoneとなる"""
    fake_process = Mock(returncode=0)
    current_job = {"process": fake_process, "output_tail": deque(maxlen=200)}
    monkeypatch.setattr("opbase_agent.client._current_job", current_job)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "provisioning_status_request",
                    "request_id": "req-status-publish-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["data"]["publish"] is None


# ==== opbase-agent接続状態ログ機能（20-DESIGN-INTERNAL.md「内部設計（追加8）」）====
# 対応要件: OPB-REQ-F0625, F0626, F0627


async def test_connect_once_logs_connected_on_successful_handshake(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OPB-REQ-F0625: 接続確立時、INFOレベルで接続確立のログが出力される"""

    async def handler(websocket):  # noqa: ANN001
        pass

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        with caplog.at_level(logging.INFO, logger="opbase_agent.client"):
            await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert any(
        r.levelno == logging.INFO and "connect" in r.getMessage().lower()
        for r in caplog.records
    )


async def test_connect_once_logs_disconnected_on_normal_close(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OPB-REQ-F0626: 受信ループが正常終了（サーバ側が正常クローズ）した場合、
    INFOレベルで切断のログが出力される"""

    async def handler(websocket):  # noqa: ANN001
        pass  # ハンドラのreturnで正常クローズ(code=1000)される

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        with caplog.at_level(logging.INFO, logger="opbase_agent.client"):
            await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert any(
        r.levelno == logging.INFO and "disconnect" in r.getMessage().lower()
        for r in caplog.records
    )


async def test_connect_once_logs_disconnected_on_abnormal_close(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OPB-REQ-F0626: 受信ループ中に異常切断（サーバ側がエラーコードでクローズ）した場合も、
    同様にINFOレベルで切断のログが出力され、例外はconnect_once の外へ伝播する"""

    async def handler(websocket):  # noqa: ANN001
        await websocket.close(code=1011, reason="boom")

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        with caplog.at_level(logging.INFO, logger="opbase_agent.client"):
            with pytest.raises(websockets.ConnectionClosedError):
                await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert any(
        r.levelno == logging.INFO and "disconnect" in r.getMessage().lower()
        for r in caplog.records
    )


async def test_run_forever_cleans_up_residual_job_containers_once_before_connecting(
    monkeypatch, tmp_path
) -> None:
    """[OPB-REQ-F0821] agentの起動時（接続を始める前）に、残存バックアップの反映のコンテナの片付けを
    1回だけ行う（再接続のたびには行わない）"""
    order: list[str] = []
    cleanup = AsyncMock(side_effect=lambda backup_dir: order.append("cleanup"))
    monkeypatch.setattr("opbase_agent.plugin_reflect.cleanup_residual_job_containers", cleanup)

    async def _connect(settings):  # noqa: ANN001, ANN202
        order.append("connect")
        if order.count("connect") >= 2:
            raise asyncio.CancelledError()
        raise ConnectionRefusedError()

    monkeypatch.setattr("opbase_agent.client.connect_once", _connect)
    monkeypatch.setattr("opbase_agent.client.asyncio.sleep", AsyncMock())
    settings = AgentSettings(
        opbase_url="ws://localhost:1/opbase/ws/agent",
        shared_secret="s3cr3t-agent-token",
        hostname_override="redmine-host-1",
        backup_dir=str(tmp_path / "backup"),
    )

    with pytest.raises(asyncio.CancelledError):
        await run_forever(settings)

    assert order == ["cleanup", "connect", "connect"]
    cleanup.assert_awaited_once()
    assert Path(cleanup.await_args.args[0]) == tmp_path / "backup"


async def test_run_forever_warning_includes_failure_reason_on_one_line(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OPB-REQ-F0627: 接続失敗時、WARNINGログのメッセージ本文に失敗理由
    （例外クラス名・メッセージ）が1行で含まれる"""
    connect_mock = AsyncMock(
        side_effect=[
            ConnectionRefusedError("connection refused by peer"),
            asyncio.CancelledError(),
        ]
    )
    monkeypatch.setattr("opbase_agent.client.connect_once", connect_mock)
    monkeypatch.setattr("opbase_agent.client.asyncio.sleep", AsyncMock())

    settings = AgentSettings(
        opbase_url="ws://localhost:1/opbase/ws/agent",
        shared_secret="s3cr3t-agent-token",
        hostname_override="redmine-host-1",
    )

    with caplog.at_level(logging.WARNING, logger="opbase_agent.client"):
        with pytest.raises(asyncio.CancelledError):
            await run_forever(settings)

    warning_records = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warning_records) == 1
    message = warning_records[0].getMessage()
    assert "ConnectionRefusedError" in message
    assert "connection refused by peer" in message
    assert warning_records[0].exc_info is None


async def test_run_forever_logs_full_traceback_at_debug_level(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OPB-REQ-F0627: 失敗の詳細スタックトレースは、WARNINGとは別にDEBUGレベルの
    ログレコードとして出力される（既定のINFOレベルでは出力されない）"""
    connect_mock = AsyncMock(
        side_effect=[
            ConnectionRefusedError("connection refused by peer"),
            asyncio.CancelledError(),
        ]
    )
    monkeypatch.setattr("opbase_agent.client.connect_once", connect_mock)
    monkeypatch.setattr("opbase_agent.client.asyncio.sleep", AsyncMock())

    settings = AgentSettings(
        opbase_url="ws://localhost:1/opbase/ws/agent",
        shared_secret="s3cr3t-agent-token",
        hostname_override="redmine-host-1",
    )

    with caplog.at_level(logging.DEBUG, logger="opbase_agent.client"):
        with pytest.raises(asyncio.CancelledError):
            await run_forever(settings)

    debug_records = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert len(debug_records) == 1
    assert debug_records[0].exc_info is not None


async def test_instance_detail_request_replies_with_merged_data(monkeypatch) -> None:
    """OPB-REQ-F0801〜F0803: コンテナ名・ディスク使用量・公開設定状態をまとめて返す
    （実機確認での改修により、Ruby/プラグイン/コンテナ状態/DB接続情報はbackend側の
    state_cacheから渡されるため、本メッセージはもうRDCのinfo --jsonを呼ばない）"""
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.get_container_name",
        lambda workspace_path, service: f"myredmine-{service}-1",
    )
    disk_usage = {
        "workspace_bytes": 1_200_000_000,
        "db_volume_bytes": 340_000_000,
        "disk_total_bytes": 50_000_000_000,
        "disk_used_bytes": 12_400_000_000,
        "disk_avail_bytes": 37_600_000_000,
    }
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.get_disk_usage", lambda workspace_path: disk_usage
    )
    monkeypatch.setattr(
        "opbase_agent.client.apache_publisher.check_status",
        lambda settings, *, relative_url_root, redmine_bind: {"status": "normal"},
    )
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "instance_detail_request",
                    "request_id": "req-detail-1",
                    "workspace_path": "/opt/redmine-workspaces/myredmine",
                    "relative_url_root": "/myredmine",
                    "redmine_bind": "127.0.0.1:38080",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "instance_detail_result"
    assert received["reply"]["ok"] is True
    assert received["reply"]["data"] == {
        "redmine_container_name": "myredmine-redmine-1",
        "db_container_name": "myredmine-db-1",
        "disk_usage": disk_usage,
        "publish_status": "normal",
    }


async def test_instance_detail_request_skips_publish_check_when_redmine_bind_not_cached(
    monkeypatch,
) -> None:
    """backend側state_cacheがまだ無い（起動直後等）場合、redmine_bindはNoneで届く。
    この場合は公開設定チェック自体をスキップしpublish_status=Noneを返す
    （コンテナ名・ディスク使用量の取得は引き続き行う）。"""
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.get_container_name",
        lambda workspace_path, service: f"myredmine-{service}-1",
    )
    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.get_disk_usage",
        lambda workspace_path: {
            "workspace_bytes": 0,
            "db_volume_bytes": None,
            "disk_total_bytes": 1,
            "disk_used_bytes": 1,
            "disk_avail_bytes": 0,
        },
    )
    check_status_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.apache_publisher.check_status", check_status_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "instance_detail_request",
                    "request_id": "req-detail-2",
                    "workspace_path": "/opt/redmine-workspaces/myredmine",
                    "relative_url_root": "/myredmine",
                    "redmine_bind": None,
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["ok"] is True
    assert received["reply"]["data"]["publish_status"] is None
    check_status_mock.assert_not_called()


async def test_instance_detail_request_replies_ok_false_when_get_disk_usage_raises(
    monkeypatch,
) -> None:
    """OPB-REQ-F0804: 取得自体が失敗した場合はok=falseで返す（画面全体の失敗表示用）"""

    def _raise(workspace_path):
        raise RuntimeError("agent disconnected")

    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.get_container_name",
        lambda workspace_path, service: f"myredmine-{service}-1",
    )
    monkeypatch.setattr("opbase_agent.client.rdc_runner.get_disk_usage", _raise)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "instance_detail_request",
                    "request_id": "req-detail-3",
                    "workspace_path": "/opt/redmine-workspaces/myredmine",
                    "relative_url_root": "/myredmine",
                    "redmine_bind": "127.0.0.1:38080",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    assert received["reply"]["type"] == "instance_detail_result"
    assert received["reply"]["ok"] is False
    assert received["reply"]["error"] == "agent disconnected"


async def test_start_instance_request_invokes_start_containers(monkeypatch) -> None:
    """OPB-REQ-F0805: type=start_instance_request受信でrdc_runner.start_containersを呼ぶ"""
    start_containers_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.start_containers", start_containers_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "start_instance_request",
                    "request_id": "req-start-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    start_containers_mock.assert_called_once_with("/opt/redmine-workspaces/redmine-foo")
    assert received["reply"]["type"] == "start_instance_result"
    assert received["reply"]["ok"] is True


async def test_start_instance_request_logs_and_replies_detail_on_failure(monkeypatch) -> None:
    """OPB-REQ-F0805, F0808: start_containersがRdcRunnerErrorを送出した場合、
    write_failure_logがoperation="start"で呼ばれ、返信のdata.detailへ技術的出力が含まれる"""
    from opbase_agent.rdc_runner import RdcRunnerError

    def _raise_start_containers(workspace_path):  # noqa: ANN001, ANN202
        raise RdcRunnerError("docker compose up -d failed: port is already allocated")

    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.start_containers", _raise_start_containers
    )
    write_failure_log_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.write_failure_log", write_failure_log_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "start_instance_request",
                    "request_id": "req-start-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    write_failure_log_mock.assert_called_once()
    call_kwargs = write_failure_log_mock.call_args.kwargs
    assert call_kwargs["operation"] == "start"
    assert "port is already allocated" in call_kwargs["detail"]
    assert received["reply"]["ok"] is False
    assert "port is already allocated" in received["reply"]["data"]["detail"]


async def test_stop_instance_request_invokes_stop_containers(monkeypatch) -> None:
    """OPB-REQ-F0805: type=stop_instance_request受信でrdc_runner.stop_containersを呼ぶ"""
    stop_containers_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.stop_containers", stop_containers_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "stop_instance_request",
                    "request_id": "req-stop-1",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    stop_containers_mock.assert_called_once_with("/opt/redmine-workspaces/redmine-foo")
    assert received["reply"]["type"] == "stop_instance_result"
    assert received["reply"]["ok"] is True


async def test_stop_instance_request_logs_and_replies_detail_on_failure(monkeypatch) -> None:
    """OPB-REQ-F0805, F0808: stop_containersがRdcRunnerErrorを送出した場合、
    write_failure_logがoperation="stop"で呼ばれ、返信のdata.detailへ技術的出力が含まれる"""
    from opbase_agent.rdc_runner import RdcRunnerError

    def _raise_stop_containers(workspace_path):  # noqa: ANN001, ANN202
        raise RdcRunnerError("docker compose stop failed: no such service")

    monkeypatch.setattr(
        "opbase_agent.client.rdc_runner.stop_containers", _raise_stop_containers
    )
    write_failure_log_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.write_failure_log", write_failure_log_mock)
    received: dict[str, dict] = {}

    async def handler(websocket):  # noqa: ANN001
        await websocket.send(
            json.dumps(
                {
                    "type": "stop_instance_request",
                    "request_id": "req-stop-2",
                    "workspace_path": "/opt/redmine-workspaces/redmine-foo",
                }
            )
        )
        reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        received["reply"] = json.loads(reply)

    server, port = await _serve(handler)
    try:
        settings = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
        )
        await asyncio.wait_for(connect_once(settings), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()

    write_failure_log_mock.assert_called_once()
    call_kwargs = write_failure_log_mock.call_args.kwargs
    assert call_kwargs["operation"] == "stop"
    assert "no such service" in call_kwargs["detail"]
    assert received["reply"]["ok"] is False
    assert "no such service" in received["reply"]["data"]["detail"]


# ---- プラグイン管理（1G-DESIGN-plugin-management.md 7.5節） ----
#
# PluginReflectJob・run_preflight・BackupSlotは置き換え、ディスパッチと応答の組み立て
# （入力の再検証・他のジョブとの排他・失敗時のログ）を検証する。

_RESERVATIONS = [
    {"kind": "add", "name": "foo", "url": "https://github.com/example/foo.git", "ref": None},
    {"kind": "delete", "name": "bar", "url": None, "ref": None},
]


class _FakeReflectJob:
    instances: list["_FakeReflectJob"] = []

    def __init__(self, **kwargs) -> None:  # noqa: ANN003
        self.kwargs = kwargs
        self.workspace_path = kwargs.get("workspace_path")
        self.ran = False
        self.status = {"status": "running", "steps": [], "message": None, "detail": None, "restored": False}
        self.cancel_result = True
        self.cancel_reasons: list[str | None] = []
        _FakeReflectJob.instances.append(self)

    async def run(self) -> None:
        self.ran = True

    def request_cancel(self, *, reason: str | None = None) -> bool:
        self.cancel_reasons.append(reason)
        return self.cancel_result

    def status_dict(self) -> dict:
        return self.status


@pytest.fixture
def reflect_env(monkeypatch, tmp_path):
    _FakeReflectJob.instances = []
    monkeypatch.setattr("opbase_agent.client.plugin_reflect.PluginReflectJob", _FakeReflectJob)
    monkeypatch.setattr("opbase_agent.client._current_reflect_job", None)
    monkeypatch.setattr("opbase_agent.client._current_job", None)
    return tmp_path


async def _exchange(settings: AgentSettings, messages: list[dict]) -> list[dict]:
    replies: list[dict] = []

    async def handler(websocket):  # noqa: ANN001
        for message in messages:
            await websocket.send(json.dumps(message))
            reply = await asyncio.wait_for(websocket.recv(), timeout=5.0)
            replies.append(json.loads(reply))
            await asyncio.sleep(0)

    server, port = await _serve(handler)
    try:
        connected = AgentSettings(
            opbase_url=f"ws://localhost:{port}",
            shared_secret="s3cr3t-agent-token",
            hostname_override="redmine-host-1",
            backup_dir=settings.backup_dir,
        )
        await asyncio.wait_for(connect_once(connected), timeout=5.0)
    finally:
        server.close()
        await server.wait_closed()
    return replies


def _settings(backup_dir) -> AgentSettings:  # noqa: ANN001
    return AgentSettings(opbase_url="ws://unused", shared_secret="x", backup_dir=str(backup_dir))


def _start_message(**overrides) -> dict:  # noqa: ANN003
    message = {
        "type": "plugin_reflect_start_request",
        "request_id": "req-reflect-start",
        "workspace_path": "/opt/redmine-workspaces/redmine-foo",
        "display_name": "redmine-foo",
        "host_id": "redmine-host-1",
        "reservations": _RESERVATIONS,
        "was_running": True,
        "force_discard_backup": False,
    }
    message.update(overrides)
    return message


async def test_plugin_reflect_preflight_request_calls_run_preflight(monkeypatch, reflect_env) -> None:
    """[OPB-REQ-F0815] plugin_reflect_preflight_requestでrun_preflightを呼び、結果をそのまま返す"""
    from pathlib import Path

    result = {
        "docker_available": True,
        "disk_space_ok": True,
        "backup_space_ok": True,
        "rdc_version_ok": True,
        "residual_backup": None,
    }
    run_preflight = AsyncMock(return_value=result)
    monkeypatch.setattr("opbase_agent.client.plugin_reflect.run_preflight", run_preflight)

    replies = await _exchange(
        _settings(reflect_env),
        [
            {
                "type": "plugin_reflect_preflight_request",
                "request_id": "req-reflect-pre",
                "workspace_path": "/opt/redmine-workspaces/redmine-foo",
            }
        ],
    )

    run_preflight.assert_awaited_once_with(
        Path("/opt/redmine-workspaces/redmine-foo"),
        backup_dir=Path(reflect_env),
        rdc_bin=Path("/opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace"),
    )
    assert replies[0]["type"] == "plugin_reflect_preflight_result"
    assert replies[0]["request_id"] == "req-reflect-pre"
    assert replies[0]["ok"] is True
    assert replies[0]["data"] == result


async def test_plugin_reflect_start_request_starts_job_in_background(reflect_env) -> None:
    """[OPB-REQ-F0812] 開始を受け付けた時点でaccepted=trueを返し、ジョブをバックグラウンドで実行する"""
    from pathlib import Path

    from opbase_agent import client

    replies = await _exchange(_settings(reflect_env), [_start_message()])

    assert replies[0]["type"] == "plugin_reflect_start_result"
    assert replies[0]["ok"] is True
    assert replies[0]["data"] == {"accepted": True}
    assert len(_FakeReflectJob.instances) == 1
    job = _FakeReflectJob.instances[0]
    assert job.kwargs == {
        "workspace_path": "/opt/redmine-workspaces/redmine-foo",
        "display_name": "redmine-foo",
        "host_id": "redmine-host-1",
        "reservations": _RESERVATIONS,
        "was_running": True,
        "backup_dir": Path(reflect_env),
        "rdc_bin": Path("/opt/opbase-agent/rdc-clone/bin/redmine-docker-workspace"),
    }
    assert client._current_reflect_job is job
    await asyncio.sleep(0.05)
    assert job.ran is True


async def test_plugin_reflect_start_request_rejects_invalid_reservation(reflect_env) -> None:
    """[OPB-REQ-F0811] 異常系: 予約を検証し直し、1件でも規則に合わなければ何も実行しない"""
    bad = [
        _RESERVATIONS[0],
        {"kind": "add", "name": "x", "url": "https://github.com/example/x;rm -rf /", "ref": None},
    ]
    replies = await _exchange(_settings(reflect_env), [_start_message(reservations=bad)])

    assert replies[0]["ok"] is False
    assert "url" in replies[0]["error"]
    assert _FakeReflectJob.instances == []


async def test_plugin_reflect_start_request_rejected_while_provisioning(monkeypatch, reflect_env) -> None:
    """[OPB-REQ-F0813] 異常系: 新規作成の実行中は開始を拒否する"""
    process = Mock()
    process.returncode = None
    monkeypatch.setattr("opbase_agent.client._current_job", {"process": process})

    replies = await _exchange(_settings(reflect_env), [_start_message()])

    assert replies[0]["ok"] is False
    assert "実行中" in replies[0]["error"]
    assert _FakeReflectJob.instances == []


async def test_plugin_reflect_start_request_rejected_while_reflecting(monkeypatch, reflect_env) -> None:
    """[OPB-REQ-F0813] 異常系: 反映の実行中は2件目の開始を拒否する"""
    running = _FakeReflectJob()
    monkeypatch.setattr("opbase_agent.client._current_reflect_job", running)
    _FakeReflectJob.instances = []

    replies = await _exchange(_settings(reflect_env), [_start_message()])

    assert replies[0]["ok"] is False
    assert "実行中" in replies[0]["error"]
    assert _FakeReflectJob.instances == []


async def test_plugin_reflect_start_request_discards_backup_when_forced(monkeypatch, reflect_env) -> None:
    """[OPB-REQ-F0819] force_discard_backup=trueの場合は、ジョブの作成前に保管領域を破棄する"""
    from pathlib import Path

    order: list[str] = []

    class _FakeSlot:
        def __init__(self, backup_dir) -> None:  # noqa: ANN001
            order.append(f"slot:{backup_dir}")

        async def discard(self) -> None:
            order.append("discard")

    monkeypatch.setattr("opbase_agent.client.plugin_reflect.BackupSlot", _FakeSlot)
    original_init = _FakeReflectJob.__init__

    def _recording_init(self, **kwargs) -> None:  # noqa: ANN001, ANN003
        order.append("job")
        original_init(self, **kwargs)

    monkeypatch.setattr(_FakeReflectJob, "__init__", _recording_init)

    replies = await _exchange(_settings(reflect_env), [_start_message(force_discard_backup=True)])

    assert replies[0]["ok"] is True
    assert order == [f"slot:{Path(reflect_env)}", "discard", "job"]


async def test_plugin_reflect_status_request_returns_idle_without_job(reflect_env) -> None:
    """[OPB-REQ-F0812] ジョブが無ければstatus=idle"""
    replies = await _exchange(
        _settings(reflect_env), [{"type": "plugin_reflect_status_request", "request_id": "req-s"}]
    )
    assert replies[0]["type"] == "plugin_reflect_status_result"
    assert replies[0]["ok"] is True
    assert replies[0]["data"] == {"status": "idle"}


async def test_plugin_reflect_status_request_returns_job_status_and_logs_failure_once(
    monkeypatch, reflect_env
) -> None:
    """[OPB-REQ-F0820] ジョブの状態を返す。失敗を最初に返す際に1回だけopbase-failure.logへ追記する"""
    job = _FakeReflectJob(workspace_path="/opt/redmine-workspaces/redmine-foo")
    job.status = {
        "status": "failed",
        "steps": [{"name": "docker compose build", "state": "failed", "rollback": False}],
        "message": "docker compose build に失敗しました",
        "detail": "ERROR: failed to solve",
        "restored": True,
    }
    monkeypatch.setattr("opbase_agent.client._current_reflect_job", job)
    write_failure_log = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.write_failure_log", write_failure_log)

    message = {"type": "plugin_reflect_status_request", "request_id": "req-s"}
    replies = await _exchange(_settings(reflect_env), [message, message])

    assert replies[0]["ok"] is True
    assert replies[0]["data"] == job.status
    assert replies[1]["data"] == job.status
    write_failure_log.assert_called_once_with(
        "/opt/redmine-workspaces/redmine-foo", operation="plugin_reflect", detail="ERROR: failed to solve"
    )


@pytest.mark.parametrize("accepted", [True, False])
async def test_plugin_reflect_cancel_request_forwards_to_job(monkeypatch, reflect_env, accepted: bool) -> None:
    """[OPB-REQ-F0814] 中止の要求をジョブへ伝え、受け付けたか（復元中は受け付けない）を返す"""
    job = _FakeReflectJob()
    job.cancel_result = accepted
    monkeypatch.setattr("opbase_agent.client._current_reflect_job", job)

    replies = await _exchange(
        _settings(reflect_env), [{"type": "plugin_reflect_cancel_request", "request_id": "req-c"}]
    )
    assert replies[0]["type"] == "plugin_reflect_cancel_result"
    assert replies[0]["ok"] is True
    assert replies[0]["data"] == {"accepted": accepted}


async def test_plugin_reflect_cancel_request_without_job_is_not_accepted(reflect_env) -> None:
    """[OPB-REQ-F0814] ジョブが無い場合は受け付けない"""
    replies = await _exchange(
        _settings(reflect_env), [{"type": "plugin_reflect_cancel_request", "request_id": "req-c"}]
    )
    assert replies[0]["ok"] is True
    assert replies[0]["data"] == {"accepted": False}


# ---- 反映ジョブの実行中に拒否する要求（1G-DESIGN-plugin-management.md 4.7節） ----

_REFLECT_WORKSPACE = "/opt/redmine-workspaces/redmine-foo"


def _create_message() -> dict:
    return {
        "type": "create_instance_request",
        "request_id": "req-ci-reflect",
        "workspace_path": "/opt/redmine-workspaces/redmine-new",
        "product": "redmine",
        "base_image": "library/redmine:6.1.4",
        "relative_url_root": "/redmine-new",
        "include_solidqueue_plugin": False,
    }


def _set_reflect_job(monkeypatch, *, status: str) -> _FakeReflectJob:  # noqa: ANN001
    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    job.status = {**job.status, "status": status}
    monkeypatch.setattr("opbase_agent.client._current_reflect_job", job)
    return job


async def test_create_instance_request_rejected_while_reflecting(monkeypatch, reflect_env) -> None:
    """[OPB-REQ-F0813] 異常系: 反映ジョブの実行中は新規作成を拒否し、run_autoを呼ばない
    （backendの排他が外れた後の最後の防御）"""
    run_auto_mock = AsyncMock(return_value=(Mock(returncode=None), deque(maxlen=200)))
    monkeypatch.setattr("opbase_agent.client.rdc_runner.run_auto", run_auto_mock)
    _set_reflect_job(monkeypatch, status="running")

    replies = await _exchange(_settings(reflect_env), [_create_message()])

    assert replies[0]["type"] == "create_instance_result"
    assert replies[0]["ok"] is False
    assert replies[0]["error"] == "プラグインの反映が実行中です"
    run_auto_mock.assert_not_awaited()


@pytest.mark.parametrize(
    ("request_type", "function_name"),
    [("start_instance_request", "start_containers"), ("stop_instance_request", "stop_containers")],
)
async def test_start_stop_request_rejected_for_reflecting_workspace(
    monkeypatch, reflect_env, request_type: str, function_name: str
) -> None:
    """[OPB-REQ-F0813] 異常系: 反映中のワークスペースへの起動・停止を拒否し、コンテナを操作しない"""
    containers_mock = Mock()
    monkeypatch.setattr(f"opbase_agent.client.rdc_runner.{function_name}", containers_mock)
    _set_reflect_job(monkeypatch, status="running")

    replies = await _exchange(
        _settings(reflect_env),
        [{"type": request_type, "request_id": "req-op", "workspace_path": _REFLECT_WORKSPACE}],
    )

    assert replies[0]["type"] == request_type.removesuffix("_request") + "_result"
    assert replies[0]["ok"] is False
    assert replies[0]["error"] == "プラグインの反映が実行中のため、起動・停止はできません"
    containers_mock.assert_not_called()


@pytest.mark.parametrize(
    ("request_type", "function_name"),
    [("start_instance_request", "start_containers"), ("stop_instance_request", "stop_containers")],
)
async def test_start_stop_request_accepted_for_other_workspace_while_reflecting(
    monkeypatch, reflect_env, request_type: str, function_name: str
) -> None:
    """[OPB-REQ-F0813] 境界値: 反映中でも、別のワークスペースへの起動・停止は受け付ける"""
    containers_mock = Mock()
    monkeypatch.setattr(f"opbase_agent.client.rdc_runner.{function_name}", containers_mock)
    _set_reflect_job(monkeypatch, status="running")
    other = "/opt/redmine-workspaces/redmine-other"

    replies = await _exchange(
        _settings(reflect_env),
        [{"type": request_type, "request_id": "req-op", "workspace_path": other}],
    )

    assert replies[0]["ok"] is True
    containers_mock.assert_called_once_with(other)


@pytest.mark.parametrize("final", ["succeeded", "failed", "cancelled"])
async def test_create_start_stop_accepted_after_reflect_finished(monkeypatch, reflect_env, final: str) -> None:
    """[OPB-REQ-F0813] 境界値: 反映ジョブが終了した後（結果の確認前でも）は、新規作成・同じ
    ワークスペースへの起動・停止を受け付ける"""
    run_auto_mock = AsyncMock(return_value=(Mock(returncode=None), deque(maxlen=200)))
    monkeypatch.setattr("opbase_agent.client.rdc_runner.run_auto", run_auto_mock)
    start_mock = Mock()
    stop_mock = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.start_containers", start_mock)
    monkeypatch.setattr("opbase_agent.client.rdc_runner.stop_containers", stop_mock)
    _set_reflect_job(monkeypatch, status=final)

    replies = await _exchange(
        _settings(reflect_env),
        [
            {"type": "start_instance_request", "request_id": "req-start", "workspace_path": _REFLECT_WORKSPACE},
            {"type": "stop_instance_request", "request_id": "req-stop", "workspace_path": _REFLECT_WORKSPACE},
            _create_message(),
        ],
    )

    assert [reply["ok"] for reply in replies] == [True, True, True]
    start_mock.assert_called_once_with(_REFLECT_WORKSPACE)
    stop_mock.assert_called_once_with(_REFLECT_WORKSPACE)
    run_auto_mock.assert_awaited_once()



# ---- opbaseからの状態の確認が途絶えた場合の打ち切り（1G-DESIGN-plugin-management.md 4.7節） ----

_SUPERVISION_REASON = "opbaseからの状態の確認が10分間途絶えたため、反映を中止しました。"


class _FakeClock:
    """opbase_agent.client.time の置き換え。asyncioのイベントループの時計には触れない"""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def watchdog_env(monkeypatch, reflect_env):
    from types import SimpleNamespace

    clock = _FakeClock()
    monkeypatch.setattr("opbase_agent.client.time", clock)
    monkeypatch.setattr("opbase_agent.client._SUPERVISION_CHECK_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr("opbase_agent.client._last_reflect_status_at", 0.0)
    failure_log = Mock()
    monkeypatch.setattr("opbase_agent.client.rdc_runner.write_failure_log", failure_log)
    return SimpleNamespace(clock=clock, failure_log=failure_log, backup_dir=reflect_env)


async def test_watchdog_cancels_when_status_requests_stop_for_timeout(monkeypatch, watchdog_env, caplog) -> None:
    """[OPB-REQ-F0821] 異常系: 最後の状態の問い合わせから10分経過したら、理由を付けて反映を中止し、
    WARNINGログとopbase-failure.logへ記録して終了する"""
    import logging

    from opbase_agent import client

    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    monkeypatch.setattr("opbase_agent.client._last_reflect_status_at", 1000.0)
    watchdog_env.clock.now = 1600.0

    with caplog.at_level(logging.WARNING, logger="opbase_agent.client"):
        await asyncio.wait_for(client._reflect_watchdog(job), timeout=2.0)

    assert job.cancel_reasons == [_SUPERVISION_REASON]
    watchdog_env.failure_log.assert_called_once_with(
        _REFLECT_WORKSPACE, operation="plugin_reflect", detail=_SUPERVISION_REASON
    )
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == "opbase_agent.client"]
    assert any("no status request from opbase for 600 seconds" in r.getMessage() for r in warnings)


async def test_watchdog_keeps_job_while_status_requests_arrive(monkeypatch, watchdog_env) -> None:
    """[OPB-REQ-F0821] 境界値: 問い合わせを受け取り続けている間は、反映が10分を超えても中止しない"""
    from opbase_agent import client

    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    calls = {"n": 0}

    def _status_dict() -> dict:
        calls["n"] += 1
        watchdog_env.clock.now += 300.0
        client._last_reflect_status_at = watchdog_env.clock.now - 5.0  # 5秒前に問い合わせがあった
        status = "running" if calls["n"] < 10 else "succeeded"
        return {**job.status, "status": status}

    job.status_dict = _status_dict  # type: ignore[method-assign]
    monkeypatch.setattr("opbase_agent.client._last_reflect_status_at", watchdog_env.clock.now)

    await asyncio.wait_for(client._reflect_watchdog(job), timeout=2.0)

    assert job.cancel_reasons == []
    watchdog_env.failure_log.assert_not_called()


async def test_watchdog_does_not_cancel_before_timeout(monkeypatch, watchdog_env) -> None:
    """[OPB-REQ-F0821] 境界値: 最後の問い合わせから10分未満のうちにジョブが終われば中止しない"""
    from opbase_agent import client

    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    calls = {"n": 0}

    def _status_dict() -> dict:
        calls["n"] += 1
        watchdog_env.clock.now = 1000.0 + 299.0 * min(calls["n"], 2)  # 最大598秒
        status = "running" if calls["n"] < 5 else "failed"
        return {**job.status, "status": status}

    job.status_dict = _status_dict  # type: ignore[method-assign]
    monkeypatch.setattr("opbase_agent.client._last_reflect_status_at", 1000.0)

    await asyncio.wait_for(client._reflect_watchdog(job), timeout=2.0)

    assert job.cancel_reasons == []


@pytest.mark.parametrize("final", ["succeeded", "failed", "cancelled"])
async def test_watchdog_ends_without_cancel_after_job_finished(monkeypatch, watchdog_env, final: str) -> None:
    """[OPB-REQ-F0821] 境界値: ジョブが終了していれば、経過時間にかかわらず中止せずに終わる"""
    from opbase_agent import client

    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    job.status = {**job.status, "status": final}
    monkeypatch.setattr("opbase_agent.client._last_reflect_status_at", 0.0)
    watchdog_env.clock.now = 5000.0

    await asyncio.wait_for(client._reflect_watchdog(job), timeout=2.0)

    assert job.cancel_reasons == []
    watchdog_env.failure_log.assert_not_called()


async def test_watchdog_does_not_log_when_cancel_is_refused_during_restore(monkeypatch, watchdog_env) -> None:
    """[OPB-REQ-F0821] 境界値: 復元中で中止が受け付けられなかった場合は、記録せずに終わる
    （復元は最後まで行われる）"""
    from opbase_agent import client

    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    job.cancel_result = False
    monkeypatch.setattr("opbase_agent.client._last_reflect_status_at", 1000.0)
    watchdog_env.clock.now = 1600.0

    await asyncio.wait_for(client._reflect_watchdog(job), timeout=2.0)

    assert job.cancel_reasons == [_SUPERVISION_REASON]
    watchdog_env.failure_log.assert_not_called()


async def test_status_request_records_last_status_time(monkeypatch, watchdog_env) -> None:
    """[OPB-REQ-F0821] 正常系: plugin_reflect_status_requestを受け取るたびに、受信時刻を記録する"""
    from opbase_agent import client

    job = _FakeReflectJob(workspace_path=_REFLECT_WORKSPACE)
    monkeypatch.setattr("opbase_agent.client._current_reflect_job", job)
    watchdog_env.clock.now = 4321.0

    await _exchange(
        _settings(watchdog_env.backup_dir),
        [{"type": "plugin_reflect_status_request", "request_id": "req-status"}],
    )

    assert client._last_reflect_status_at == 4321.0


async def test_start_request_initializes_status_time_and_starts_watchdog(monkeypatch, watchdog_env) -> None:
    """[OPB-REQ-F0821] 正常系: 反映の開始時に受信時刻を初期化し、ジョブとは別に監視タスクを起動する"""
    from opbase_agent import client

    watchdog = AsyncMock()
    monkeypatch.setattr("opbase_agent.client._reflect_watchdog", watchdog)
    watchdog_env.clock.now = 777.0

    replies = await _exchange(_settings(watchdog_env.backup_dir), [_start_message()])
    await asyncio.sleep(0)

    assert replies[0]["ok"] is True
    assert client._last_reflect_status_at == 777.0
    job = _FakeReflectJob.instances[-1]
    watchdog.assert_awaited_once_with(job)

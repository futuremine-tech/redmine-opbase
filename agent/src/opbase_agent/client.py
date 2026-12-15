"""opbaseへのWebSocket接続(AgentClient)

opbase側の`/ws/agent`へoutbound接続し、認証ヘッダ送信・`type=info`メッセージへの応答・
切断時の指数バックオフ再接続を行う
(20-DESIGN-INTERNAL.md「#### AgentClient(opbase-agent側)」参照)。

対応要件: OPB-REQ-F0601, OPB-REQ-F0604

---

インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」#### client.py
（opbase-agent側、既存拡張）」参照）で新設。`create_instance_request`のみ非ブロッキング・
即時受理応答とし、他の新設メッセージ種別は既存の同期request/responseパターンを踏襲する。

対応要件: OPB-REQ-F0013, F0703, F0705, F0706, F0708, F0709
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from pathlib import Path

import websockets

from opbase_agent import apache_publisher, log_reader, metrics, plugin_input, plugin_reflect, rdc_runner
from opbase_agent.config import DEFAULT_BACKUP_DIR, AgentSettings, resolve_hostname

logger = logging.getLogger(__name__)

INITIAL_BACKOFF_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 60.0

#: グローバルRDCクローンの固定パス（install.shが取得する想定、20-DESIGN-INTERNAL.md参照）
GLOBAL_RDC_CLONE_PATH = "/opt/opbase-agent/rdc-clone"

#: 実行中/直近のcreate_instance_requestジョブ（{"process": ..., "output_tail": ...}）。
#: workspace_pathをキーにした複数ジョブ管理は行わず、システム全体で1件のみ保持する
#: （backend側ProvisioningServiceの単一ジョブ制約とあわせる）。
_current_job: dict | None = None

#: 実行中/直近のプラグインの反映ジョブ（1G-DESIGN-plugin-management.md 7.5節）。
#: システム全体で1件のみ保持する。
_current_reflect_job: "plugin_reflect.PluginReflectJob | None" = None

#: _current_reflect_jobの失敗をopbase-failure.logへ追記済みか（1回だけ追記するため）
_reflect_failure_logged = False

#: バックグラウンドで実行中の反映ジョブのタスク（ガベージコレクションで消えないよう保持する）
_reflect_tasks: set[asyncio.Task] = set()

#: opbaseからの状態の問い合わせがこの秒数途絶えたら、反映を中止する（1G-DESIGN 4.7節）
_SUPERVISION_TIMEOUT_SECONDS = 600.0
#: 上記の経過を確かめる間隔
_SUPERVISION_CHECK_INTERVAL_SECONDS = 30.0
#: plugin_reflect_status_requestを最後に受け取った時刻（time.monotonic()）
_last_reflect_status_at = 0.0

#: 打ち切りの理由（終了時のmessageの先頭、opbase-failure.logへの記録）
_SUPERVISION_CANCEL_REASON = "opbaseからの状態の確認が10分間途絶えたため、反映を中止しました。"

#: プラグインの反映で使う、グローバルRDCクローンの実行ファイル
GLOBAL_RDC_BIN = f"{GLOBAL_RDC_CLONE_PATH}/bin/redmine-docker-workspace"


async def connect_once(settings: AgentSettings) -> None:
    """opbaseへ1回接続し、切断されるまでメッセージ受信ループを回す

    接続時にAuthorization/X-Opbase-Hostnameヘッダを送信する(OPB-REQ-F0601)。
    `type=info`メッセージを受信するとRdcRunner.run_infoを呼び、`info_result`で返信する。

    接続確立直後にINFOログを出力し(OPB-REQ-F0625)、受信ループを抜けた時点
    （正常クローズ・異常切断のいずれも）でINFOログを出力する(OPB-REQ-F0626)。
    `websockets.connect()`自体が失敗した場合は`async with`の内側に入らないため、
    これらのログは出力されない(その場合はrun_forever側の失敗ログのみが発火する、
    OPB-REQ-F0627)。
    """
    headers = {
        "Authorization": f"Bearer {settings.shared_secret}",
        "X-Opbase-Hostname": resolve_hostname(settings),
    }
    async with websockets.connect(settings.opbase_url, additional_headers=headers) as websocket:
        logger.info("opbase-agent: connected to %s", settings.opbase_url)
        try:
            async for message in websocket:
                data = json.loads(message)
                if data.get("type") == "info":
                    await _reply_info(websocket, data)
                elif data.get("type") == "host_metrics_request":
                    await _reply_host_metrics(websocket, data, settings)
                elif data.get("type") == "log_check_request":
                    await _reply_log_check(websocket, data)
                elif data.get("type") == "preflight_check_request":
                    await _reply_preflight_check(websocket, data, settings)
                elif data.get("type") == "create_instance_request":
                    await _reply_create_instance(websocket, data)
                elif data.get("type") == "provisioning_status_request":
                    await _reply_provisioning_status(websocket, data)
                elif data.get("type") == "cancel_instance_request":
                    await _reply_cancel_instance(websocket, data)
                elif data.get("type") == "discard_instance_request":
                    await _reply_discard_instance(websocket, data)
                elif data.get("type") == "publish_instance_request":
                    await _reply_publish_instance(websocket, data, settings)
                elif data.get("type") == "unpublish_instance_request":
                    await _reply_unpublish_instance(websocket, data, settings)
                elif data.get("type") == "instance_detail_request":
                    await _reply_instance_detail(websocket, data, settings)
                elif data.get("type") == "start_instance_request":
                    await _reply_start_instance(websocket, data)
                elif data.get("type") == "stop_instance_request":
                    await _reply_stop_instance(websocket, data)
                elif data.get("type") in _PLUGIN_REFLECT_REQUESTS:
                    await _reply_plugin_reflect(websocket, data, settings)
        finally:
            logger.info("opbase-agent: disconnected from %s", settings.opbase_url)


async def _reply_info(websocket, data: dict) -> None:
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    try:
        info_data = rdc_runner.run_info(workspace_path)
        reply = {
            "type": "info_result",
            "request_id": request_id,
            "ok": True,
            "data": info_data,
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "info_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_host_metrics(websocket, data: dict, settings: AgentSettings) -> None:
    """13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）: type=host_metrics_request
    受信時にmetrics.collect()を呼びhost_metrics_resultで返信する（_reply_infoと対になる）。

    インスタンス作成機能（OPB-REQ-F0611, F0612）: agent.confのpublic_host/workspace_dirを
    ペイロードへ相乗りさせる（専用の新規ポーリングチャネルは設けない、2026-08-29決定）。
    """
    request_id = data.get("request_id")
    try:
        metrics_data = metrics.collect()
        metrics_data["public_host"] = settings.public_host
        metrics_data["workspace_dir"] = settings.workspace_dir
        # #20（1D-DESIGN-proxyhub.md「5.2」）: 公開設定の自動化が設定済みかどうかの
        # 真偽値とURLスキームも、同じ相乗り方式でbackendへ渡す。
        metrics_data["apache_publish_configured"] = settings.apache_publish_dir is not None
        metrics_data["public_scheme"] = settings.public_scheme
        reply = {
            "type": "host_metrics_result",
            "request_id": request_id,
            "ok": True,
            "data": metrics_data,
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "host_metrics_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_preflight_check(websocket, data: dict, settings: AgentSettings) -> None:
    """OPB-REQ-F0709: type=preflight_check_request受信でrun_preflight_checkを呼び
    preflight_check_resultで返信する。OPB-REQ-F0709(i)（#20）: relative_url_rootを
    受け取り、apache_publisher.check_preflightの結果もマージして返す。"""
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    relative_url_root = data.get("relative_url_root")
    try:
        result = rdc_runner.run_preflight_check(workspace_path, GLOBAL_RDC_CLONE_PATH)
        result.update(apache_publisher.check_preflight(settings, relative_url_root=relative_url_root))
        reply = {
            "type": "preflight_check_result",
            "request_id": request_id,
            "ok": True,
            "data": result,
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "preflight_check_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


#: 反映ジョブの実行中に拒否する要求の理由（1G-DESIGN-plugin-management.md 4.7節）
_REFLECT_RUNNING_CREATE_ERROR = "プラグインの反映が実行中です"
_REFLECT_RUNNING_OPERATION_ERROR = "プラグインの反映が実行中のため、起動・停止はできません"


def _running_reflect_job() -> "plugin_reflect.PluginReflectJob | None":
    """実行中（status=running）の反映ジョブ。無ければNone"""
    job = _current_reflect_job
    if job is not None and job.status_dict().get("status") == "running":
        return job
    return None


def _is_reflecting_workspace(workspace_path: object) -> bool:
    """反映中のワークスペースへの要求か（backendの排他が外れた後の防御、4.7節）"""
    job = _running_reflect_job()
    if job is None or not isinstance(workspace_path, str) or not workspace_path:
        return False
    return Path(workspace_path) == Path(str(job.workspace_path))


async def _reply_create_instance(websocket, data: dict) -> None:
    """OPB-REQ-F0703: type=create_instance_request受信でrun_autoを呼び、autoの完了を
    待たず即座にaccepted=trueで返信する（非ブロッキング。他のメッセージ処理を止めない
    ための必須要件、20-DESIGN-INTERNAL.md「実装エージェントへの申し送り」参照）。"""
    global _current_job
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    if _running_reflect_job() is not None:
        await websocket.send(json.dumps({
            "type": "create_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": _REFLECT_RUNNING_CREATE_ERROR,
        }))
        return
    try:
        process, output_tail = await rdc_runner.run_auto(
            GLOBAL_RDC_CLONE_PATH,
            workspace_path,
            base_image=data.get("base_image"),
            relative_url_root=data.get("relative_url_root"),
            include_solidqueue_plugin=bool(data.get("include_solidqueue_plugin")),
        )
        _current_job = {
            "workspace_path": workspace_path,
            "process": process,
            "output_tail": output_tail,
            "include_solidqueue_plugin": bool(data.get("include_solidqueue_plugin")),
            "cancelled": False,
            "failure_logged": False,
        }
        reply = {
            "type": "create_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {"accepted": True},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "create_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_provisioning_status(websocket, data: dict) -> None:
    """OPB-REQ-F0704, F0707, F0708: type=provisioning_status_request受信で_current_job
    のプロセスの生死・終了コードに応じてstatus/steps/messageを組み立てて返信する。"""
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    try:
        job = _current_job
        include_plugin = bool(job.get("include_solidqueue_plugin")) if job else False
        process = job.get("process") if job else None

        if process is not None and process.returncode is None:
            status_json = rdc_runner.run_status(workspace_path)
            steps = rdc_runner.map_to_progress_steps(
                status_json, include_solidqueue_plugin=include_plugin, process_alive=True
            )
            result_data = {"status": "running", "steps": steps, "message": None}
        elif process is not None and process.returncode == 0:
            steps = rdc_runner.map_to_progress_steps(
                {"steps": {}, "external": {}},
                include_solidqueue_plugin=include_plugin,
                process_alive=False,
            )
            steps = [{"name": s["name"], "state": "done"} for s in steps]
            result_data = {"status": "succeeded", "steps": steps, "message": None}
        elif job is not None and job.get("cancelled"):
            # 中止済み既存バグの修正（18-DESIGN-provisioning-failure-recovery.md 7節参照）:
            # 中止されたプロセスはreturncode==0にならないため、この判定を失敗分岐より
            # 先に置かないとFAILEDへ意図せず上書きされてしまう。
            steps = rdc_runner.map_to_progress_steps(
                {"steps": {}, "external": {}},
                include_solidqueue_plugin=include_plugin,
                process_alive=False,
            )
            result_data = {"status": "cancelled", "steps": steps, "message": None, "detail": None}
        else:
            # 失敗時はstatus --jsonを問い合わせない（プロセス終了直後は.rdc_stateの
            # 整合性が保証されないため、parse_failed_step()で特定した失敗ステップの
            # みを信頼する。それ以外のステップは空のstatus_jsonからpending扱いになる）
            output_tail = job.get("output_tail") if job else deque(maxlen=200)
            failed_step = rdc_runner.parse_failed_step(output_tail) if job else None
            detail = "\n".join(output_tail) if output_tail else None
            steps = rdc_runner.map_to_progress_steps(
                {"steps": {}, "external": {}},
                include_solidqueue_plugin=include_plugin,
                process_alive=False,
            )
            if failed_step is not None:
                steps = [
                    {"name": s["name"], "state": "failed"} if s["name"] == failed_step else s
                    for s in steps
                ]
                message = f"{failed_step} に失敗しました"
            else:
                message = "不明な理由で失敗しました"
            if job is not None and not job.get("failure_logged"):
                if detail:
                    rdc_runner.write_failure_log(workspace_path, operation="auto", detail=detail)
                job["failure_logged"] = True
            result_data = {"status": "failed", "steps": steps, "message": message, "detail": detail}

        # Proxyハブ機能（1D-DESIGN-proxyhub.md「3. 機能設計（#18）」検討事項2）: reloadを
        # またいだ結果の受け渡し。publish_instance_requestの直接の返信を取り損ねても、
        # 再接続後の本リクエストで結果を確認できるようにする。
        result_data["publish"] = job.get("publish_result") if job else None

        reply = {
            "type": "provisioning_status_result",
            "request_id": request_id,
            "ok": True,
            "data": result_data,
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "provisioning_status_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_cancel_instance(websocket, data: dict) -> None:
    """OPB-REQ-F0705: type=cancel_instance_request受信で_current_jobのプロセスへ
    terminate()を送る。"""
    request_id = data.get("request_id")
    try:
        if _current_job is not None:
            _current_job["process"].terminate()
            _current_job["cancelled"] = True
        reply = {
            "type": "cancel_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {"status": "cancelled"},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "cancel_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_discard_instance(websocket, data: dict) -> None:
    """OPB-REQ-F0706: type=discard_instance_request受信でrun_discardを呼ぶ（旧
    type=clean_instance_request/run_clean、18-DESIGN-provisioning-failure-recovery.md参照）。
    失敗時はopbase-failure.logへ書き込んだうえで、技術的出力をdataへ含めて返す
    （旧clear()の引き継ぎバグ修正——agentが成否・技術的出力の両方を確実にopbase側へ伝える）。"""
    global _current_job
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    try:
        rdc_runner.run_discard(workspace_path)
        _current_job = None
        reply = {
            "type": "discard_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {},
        }
    except rdc_runner.RdcRunnerError as exc:
        detail = str(exc)
        rdc_runner.write_failure_log(workspace_path, operation="discard", detail=detail)
        reply = {
            "type": "discard_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": "破棄処理に失敗しました",
            "data": {"detail": detail},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "discard_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_publish_instance(websocket, data: dict, settings: AgentSettings) -> None:
    """OPB-REQ-F0712, F0624: type=publish_instance_request受信で、workspace_pathから
    redmine_bindを取得してポート番号へ変換し、apache_publisher.publishを呼ぶ。結果は
    _current_jobが存在する場合publish_resultとして保存する（reloadをまたいだ結果の
    受け渡し、1D-DESIGN-proxyhub.md「3. 機能設計（#18）」検討事項2参照）。"""
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    relative_url_root = data.get("relative_url_root")
    try:
        info_result = rdc_runner.run_info(workspace_path)
        redmine_bind = rdc_runner.parse_redmine_bind_port(info_result["redmine_bind"])
        apache_publisher.publish(
            settings, relative_url_root=relative_url_root, redmine_bind=redmine_bind
        )
        publish_result = {"ok": True, "error": None}
        reply = {
            "type": "publish_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        publish_result = {"ok": False, "error": str(exc)}
        reply = {
            "type": "publish_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    if _current_job is not None:
        _current_job["publish_result"] = publish_result
    await websocket.send(json.dumps(reply))


async def _reply_start_instance(websocket, data: dict) -> None:
    """OPB-REQ-F0805: type=start_instance_request受信でrdc_runner.start_containersを呼ぶ
    （1F-DESIGN-instance-operations.md参照）。"""
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    if _is_reflecting_workspace(workspace_path):
        await websocket.send(json.dumps({
            "type": "start_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": _REFLECT_RUNNING_OPERATION_ERROR,
        }))
        return
    try:
        rdc_runner.start_containers(workspace_path)
        reply = {
            "type": "start_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {},
        }
    except rdc_runner.RdcRunnerError as exc:
        detail = str(exc)
        rdc_runner.write_failure_log(workspace_path, operation="start", detail=detail)
        reply = {
            "type": "start_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": "起動処理に失敗しました",
            "data": {"detail": detail},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "start_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_stop_instance(websocket, data: dict) -> None:
    """OPB-REQ-F0805: type=stop_instance_request受信でrdc_runner.stop_containersを呼ぶ
    （1F-DESIGN-instance-operations.md参照）。"""
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    if _is_reflecting_workspace(workspace_path):
        await websocket.send(json.dumps({
            "type": "stop_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": _REFLECT_RUNNING_OPERATION_ERROR,
        }))
        return
    try:
        rdc_runner.stop_containers(workspace_path)
        reply = {
            "type": "stop_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {},
        }
    except rdc_runner.RdcRunnerError as exc:
        detail = str(exc)
        rdc_runner.write_failure_log(workspace_path, operation="stop", detail=detail)
        reply = {
            "type": "stop_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": "停止処理に失敗しました",
            "data": {"detail": detail},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "stop_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_unpublish_instance(websocket, data: dict, settings: AgentSettings) -> None:
    """OPB-REQ-F0714, F0624: type=unpublish_instance_request受信で
    apache_publisher.unpublishを呼ぶ。_current_jobには一切触れない独立操作
    （1D-DESIGN-proxyhub.md「3. 機能設計（#18）」検討事項3参照）。"""
    request_id = data.get("request_id")
    relative_url_root = data.get("relative_url_root")
    try:
        apache_publisher.unpublish(settings, relative_url_root=relative_url_root)
        reply = {
            "type": "unpublish_instance_result",
            "request_id": request_id,
            "ok": True,
            "data": {},
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "unpublish_instance_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_log_check(websocket, data: dict) -> None:
    """運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）:
    type=log_check_request受信時にlog_reader.read_system_log・read_redmine_log
    （インスタンス数分）・check_processes（monitored_processesが空でなければ）を呼び
    log_check_resultで返信する（_reply_infoと対になる）。

    対応要件: OPB-REQ-F0009, F0606, F0609
    """
    request_id = data.get("request_id")
    try:
        system_log_result = log_reader.read_system_log(data.get("system_log_cursor"))
        system_log_data = {
            "cursor": system_log_result.cursor,
            "lines": system_log_result.lines,
            "truncated": system_log_result.truncated,
        }

        instances_data = []
        for instance in data.get("instances", []):
            log_path = f"{instance['workspace_path']}/log/production.log"
            result = log_reader.read_redmine_log(
                log_path, instance.get("inode"), instance.get("offset", 0)
            )
            instances_data.append(
                {
                    "instance_key": instance.get("instance_key"),
                    "inode": result.inode,
                    "offset": result.offset,
                    "lines": result.lines,
                    "truncated": result.truncated,
                    "log_gap": result.log_gap,
                }
            )

        monitored_processes = data.get("monitored_processes") or []
        processes_data = log_reader.check_processes(monitored_processes) if monitored_processes else {}

        reply = {
            "type": "log_check_result",
            "request_id": request_id,
            "ok": True,
            "data": {
                "system_log": system_log_data,
                "instances": instances_data,
                "processes": processes_data,
            },
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "log_check_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


async def _reply_instance_detail(websocket, data: dict, settings: AgentSettings) -> None:
    """OPB-REQ-F0801〜F0804: type=instance_detail_request受信で、コンテナ名・ディスク
    使用量・公開設定状態を取得しinstance_detail_resultで返信する。Rubyバージョン・
    プラグイン一覧・コンテナ個別状態・DB接続情報は、一覧画面向けの既存定期ポーリング
    （backend側state_cache）から渡されるため、本関数はもうRDCの`info --json`を呼ばない
    （実機確認でこの重複呼び出しが3.5秒級の遅延の主因と判明したための変更、
    1E-DESIGN-instance-detail-display.md・design_log参照）。`redmine_bind`
    （backendのstate_cacheキャッシュ値、未キャッシュならNone）が無い場合は公開設定チェックを
    スキップしpublish_status=Noneを返す。"""
    request_id = data.get("request_id")
    workspace_path = data.get("workspace_path")
    relative_url_root = data.get("relative_url_root")
    redmine_bind_raw = data.get("redmine_bind")
    try:
        redmine_container_name = rdc_runner.get_container_name(workspace_path, "redmine")
        db_container_name = rdc_runner.get_container_name(workspace_path, "db")
        disk_usage = rdc_runner.get_disk_usage(workspace_path)

        if redmine_bind_raw is not None:
            redmine_bind = rdc_runner.parse_redmine_bind_port(redmine_bind_raw)
            publish_status = apache_publisher.check_status(
                settings, relative_url_root=relative_url_root, redmine_bind=redmine_bind
            )["status"]
        else:
            publish_status = None

        reply = {
            "type": "instance_detail_result",
            "request_id": request_id,
            "ok": True,
            "data": {
                "redmine_container_name": redmine_container_name,
                "db_container_name": db_container_name,
                "disk_usage": disk_usage,
                "publish_status": publish_status,
            },
        }
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {
            "type": "instance_detail_result",
            "request_id": request_id,
            "ok": False,
            "error": str(exc),
        }
    await websocket.send(json.dumps(reply))


_PLUGIN_REFLECT_REQUESTS = (
    "plugin_reflect_preflight_request",
    "plugin_reflect_start_request",
    "plugin_reflect_status_request",
    "plugin_reflect_cancel_request",
)


async def _reply_plugin_reflect(websocket, data: dict, settings: AgentSettings) -> None:
    """OPB-REQ-F0811〜F0820: プラグインの反映の4種の要求（1G-DESIGN-plugin-management.md
    7.5節）。"""
    request_id = data.get("request_id")
    request_type = data["type"]
    result_type = request_type.removesuffix("_request") + "_result"
    handlers = {
        "plugin_reflect_preflight_request": _plugin_reflect_preflight,
        "plugin_reflect_start_request": _plugin_reflect_start,
        "plugin_reflect_status_request": _plugin_reflect_status,
        "plugin_reflect_cancel_request": _plugin_reflect_cancel,
    }
    try:
        result_data = await handlers[request_type](data, settings)
        reply = {"type": result_type, "request_id": request_id, "ok": True, "data": result_data}
    except Exception as exc:  # noqa: BLE001 - agent側エラーとしてopbaseへ返す
        reply = {"type": result_type, "request_id": request_id, "ok": False, "error": str(exc)}
    await websocket.send(json.dumps(reply))


def _backup_dir(settings: AgentSettings) -> Path:
    return Path(settings.backup_dir or DEFAULT_BACKUP_DIR)


class _ReflectRejected(RuntimeError):
    """反映の開始要求を受け付けない（入力の再検証の失敗・他のジョブの実行中）"""


async def _plugin_reflect_preflight(data: dict, settings: AgentSettings) -> dict:
    return await plugin_reflect.run_preflight(
        Path(data["workspace_path"]),
        backup_dir=_backup_dir(settings),
        rdc_bin=Path(GLOBAL_RDC_BIN),
    )


async def _plugin_reflect_start(data: dict, settings: AgentSettings) -> dict:
    global _current_reflect_job, _reflect_failure_logged, _last_reflect_status_at
    provisioning = _current_job
    if provisioning is not None and provisioning["process"].returncode is None:
        raise _ReflectRejected("他の処理（新規作成）が実行中です")
    if _running_reflect_job() is not None:
        raise _ReflectRejected("他の処理（プラグインの反映）が実行中です")

    reservations = data.get("reservations")
    if not isinstance(reservations, list) or not reservations:
        raise _ReflectRejected("予約がありません")
    for reservation in reservations:
        # 1件でも規則に合わなければ何も実行しない（1G-DESIGN-plugin-management.md 6.2節）
        plugin_input.validate_reservation(reservation)

    backup_dir = _backup_dir(settings)
    if data.get("force_discard_backup"):
        await plugin_reflect.BackupSlot(backup_dir).discard()

    job = plugin_reflect.PluginReflectJob(
        workspace_path=data["workspace_path"],
        display_name=data.get("display_name") or "",
        host_id=data.get("host_id") or "",
        reservations=reservations,
        was_running=bool(data.get("was_running")),
        backup_dir=backup_dir,
        rdc_bin=Path(GLOBAL_RDC_BIN),
    )
    _current_reflect_job = job
    _reflect_failure_logged = False
    _last_reflect_status_at = time.monotonic()
    for coro in (job.run(), _reflect_watchdog(job)):
        task = asyncio.create_task(coro)
        _reflect_tasks.add(task)
        task.add_done_callback(_reflect_tasks.discard)
    return {"accepted": True}


async def _plugin_reflect_status(data: dict, settings: AgentSettings) -> dict:
    global _reflect_failure_logged, _last_reflect_status_at
    # opbaseが反映を確認している（4.7節の監視の起点を更新する）
    _last_reflect_status_at = time.monotonic()
    job = _current_reflect_job
    if job is None:
        return {"status": "idle"}
    status = job.status_dict()
    if status.get("status") == "failed" and not _reflect_failure_logged:
        _reflect_failure_logged = True
        try:
            rdc_runner.write_failure_log(
                str(job.workspace_path),
                operation="plugin_reflect",
                detail=status.get("detail") or status.get("message") or "",
            )
        except Exception:  # noqa: BLE001 - ログの追記の失敗で状態の応答を止めない
            logger.exception("opbase-agent: failed to write plugin reflect failure log")
    return status


async def _plugin_reflect_cancel(data: dict, settings: AgentSettings) -> dict:
    job = _current_reflect_job
    if job is None:
        return {"accepted": False}
    return {"accepted": bool(job.request_cancel())}


async def _reflect_watchdog(job: "plugin_reflect.PluginReflectJob") -> None:
    """反映ジョブの実行中、opbaseからの状態の問い合わせが途絶えたら反映を中止する（4.7節）"""
    while True:
        if job.status_dict().get("status") != "running":
            return
        elapsed = time.monotonic() - _last_reflect_status_at
        if elapsed >= _SUPERVISION_TIMEOUT_SECONDS:
            # 復元中は中止を受け付けない（復元は最後まで行われる）ため、記録もしない
            if job.request_cancel(reason=_SUPERVISION_CANCEL_REASON):
                logger.warning(
                    "opbase-agent: plugin reflect cancelled: no status request from opbase for %d seconds",
                    int(elapsed),
                )
                try:
                    rdc_runner.write_failure_log(
                        str(job.workspace_path),
                        operation="plugin_reflect",
                        detail=_SUPERVISION_CANCEL_REASON,
                    )
                except Exception:  # noqa: BLE001 - 記録の失敗で監視を止めない
                    logger.exception("opbase-agent: failed to write plugin reflect failure log")
            return
        await asyncio.sleep(_SUPERVISION_CHECK_INTERVAL_SECONDS)


async def run_forever(settings: AgentSettings) -> None:
    """connect_once()を無限リトライする(OPB-REQ-F0604)

    接続確立に失敗、または確立後に切断された場合、指数バックオフ(初期1.0秒、上限60.0秒、
    2倍ずつ)でasyncio.sleepしてから再接続する。接続が確立し正常に終了した場合はバック
    オフを初期値へ戻す。
    """
    # 停止・再起動の前の反映で残ったコンテナ（migrate等）を、接続の前に片付ける（1G-DESIGN 4.7節）
    await plugin_reflect.cleanup_residual_job_containers(_backup_dir(settings))

    backoff = INITIAL_BACKOFF_SECONDS
    while True:
        connected_ok = False
        try:
            await connect_once(settings)
            connected_ok = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 接続エラー全般を捕捉し再接続する
            # 失敗理由を1行で分かるようにする(OPB-REQ-F0627)。フルスタックトレースは
            # 既定のINFOレベルでは出力されないDEBUGログへ分離する（必要な場合のみ
            # ログレベルを下げて確認する）。
            logger.warning(
                "opbase-agent: connection to %s failed (%s: %s), retrying in %.1fs",
                settings.opbase_url,
                type(exc).__name__,
                exc,
                backoff,
            )
            logger.debug("opbase-agent: connection failure detail", exc_info=True)

        await asyncio.sleep(backoff)
        if connected_ok:
            backoff = INITIAL_BACKOFF_SECONDS
        else:
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)

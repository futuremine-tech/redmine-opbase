"""AgentRoutes (opbase.targets.agent_routes) の単体テスト

StarletteのTestClient websocket_connect を用いた同一プロセス内テスト
（20-DESIGN-INTERNAL.md「opbase側WSエンドポイントのテスト方式」参照、実ネットワークを介さない）。

【インターフェース前提（STEP4実装者はレビューのこと）】

    def create_router(agent_hub: AgentHub, shared_secret: str) -> APIRouter
        # WS /ws/agent
        # ハンドシェイク: Authorization: Bearer <shared_secret> + X-Opbase-Hostname: <hostname>
        # 検証成功時のみ accept() し、agent_hub.register(hostname, websocket) を呼ぶ。
        # 不一致の場合は accept() せず接続を拒否する（TestClient側ではwebsocket_connect()の
        # コンテキストマネージャ入場時に WebSocketDisconnect が送出される）。
        # 切断時（WebSocketDisconnect捕捉）は agent_hub.unregister(hostname) を呼ぶ。
        # 共有シークレットの比較は secrets.compare_digest 等の定数時間比較を用いること
        # （タイミング攻撃対策、20-DESIGN-INTERNAL.md「実装エージェントへの申し送り」）。
        # 13-DESIGN-host-selection-and-metrics.md（OPB-REQ-F0509）で追加: type=="host_metrics_result"
        # メッセージも、type=="info_result"と同じ形でagent_hub.resolve(...)へ委譲する
        # （新しい受信経路は設けず、既存のresolve()を共用する）。
        # インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で追加:
        # type=="preflight_check_result"/"create_instance_result"/
        # "provisioning_status_result"/"cancel_instance_result"/"discard_instance_result"の
        # 5種別も同様にagent_hub.resolve(...)へ委譲する（"discard_instance_result"は旧
        # "clean_instance_result"の改称、18-DESIGN-provisioning-failure-recovery.md参照）。
        # 2026-08-26のlog_check_result回帰（dispatchタプルへの追記漏れでリクエストが
        # 常にタイムアウトしていた）と同種の見落としを防ぐため、5種別すべてを個別にテストする。
        # opbase-agent接続状態ログ機能（20-DESIGN-INTERNAL.md「内部設計（追加8）」）で追加:
        # モジュール冒頭にlogger = logging.getLogger(__name__)を新設し、
        # agent_hub.register(hostname, websocket)の直後、およびfinally節の
        # agent_hub.unregister(hostname)に続けて、hostnameを含むINFOログを出力する
        # （OPB-REQ-F0628。正常切断・異常切断いずれもfinallyを通るため区別なく記録される）。
        # Proxyハブ機能（1D-DESIGN-proxyhub.md「4. 方式設計（#18の範囲）」参照）で追加:
        # type=="publish_instance_result"/"unpublish_instance_result"もdispatchタプルへ
        # 追加し、同様にagent_hub.resolve(...)へ委譲する。2026-08-26のlog_check_result
        # 回帰（dispatchタプルへの追記漏れ）と同種の見落としを防ぐため、個別にテストする。

対応要件: OPB-REQ-F0601, OPB-REQ-F0603, OPB-REQ-F0509, OPB-REQ-F0703, F0705, F0706, F0709, F0628,
F0622, F0624
"""
from __future__ import annotations

import logging
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from opbase.targets.agent_hub import AgentHub
from opbase.targets.agent_routes import create_router

SHARED_SECRET = "s3cr3t-agent-token"


def make_client(agent_hub: AgentHub) -> TestClient:
    app = FastAPI()
    app.include_router(create_router(agent_hub, SHARED_SECRET))
    return TestClient(app)


def test_connect_with_valid_secret_registers_in_agent_hub() -> None:
    """OPB-REQ-F0601: 正しい共有シークレット+hostnameヘッダで接続確立しAgentHubへ登録される"""
    agent_hub = AgentHub()
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ):
        assert agent_hub.is_connected("redmine-host-1") is True


def test_connect_with_invalid_secret_rejected() -> None:
    """OPB-REQ-F0603: 共有シークレット不一致で接続が拒否される"""
    agent_hub = AgentHub()
    client = make_client(agent_hub)

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws/agent",
            headers={
                "Authorization": "Bearer wrong-secret",
                "X-Opbase-Hostname": "redmine-host-1",
            },
        ):
            pass

    assert agent_hub.is_connected("redmine-host-1") is False


def test_host_metrics_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0509: type=host_metrics_resultメッセージ受信でagent_hub.resolveが呼ばれる
    （info_resultと同じrequest_id相関の仕組みを共用する）"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "host_metrics_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"mem_total_bytes": 16000000000},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1", ok=True, data={"mem_total_bytes": 16000000000}, error=None
    )


def test_log_check_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0606, F0609: type=log_check_resultメッセージ受信でagent_hub.resolveが
    呼ばれる（info_result/host_metrics_resultと同じrequest_id相関の仕組みを共用する）。

    実機確認で判明したバグの回帰テスト（2026-08-26）: agent_routes.pyのWS受信ディスパッチが
    "info_result"/"host_metrics_result"のみを対象としており、event監視機能で追加した
    "log_check_result"が含まれていなかったため、log_check_requestが常にタイムアウトし
    （agent_hub.resolveが一切呼ばれない）、ログ異常・プロセス異常検知が実機で完全に無効化
    されていた。"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "log_check_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"system_log": {"cursor": None, "lines": []}, "instances": [], "processes": {}},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1",
        ok=True,
        data={"system_log": {"cursor": None, "lines": []}, "instances": [], "processes": {}},
        error=None,
    )


## ==== インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ====
## 2026-08-26のlog_check_result回帰と同種の見落としを防ぐため、新設5種別すべてを
## 個別にカバーする（20-DESIGN-INTERNAL.md「#### targets/agent_routes.py（既存拡張）」参照）。
## 対応要件: OPB-REQ-F0703, F0705, F0706, F0709


def test_preflight_check_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0709: type=preflight_check_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "preflight_check_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"docker_daemon_ok": True},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1", ok=True, data={"docker_daemon_ok": True}, error=None
    )


def test_create_instance_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0703: type=create_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "create_instance_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"accepted": True},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1", ok=True, data={"accepted": True}, error=None
    )


def test_provisioning_status_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0703: type=provisioning_status_resultメッセージ受信でagent_hub.resolveが
    呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "provisioning_status_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"status": "running", "steps": [], "message": None},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1", ok=True, data={"status": "running", "steps": [], "message": None}, error=None
    )


def test_cancel_instance_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0705: type=cancel_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "cancel_instance_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"status": "cancelled"},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1", ok=True, data={"status": "cancelled"}, error=None
    )


def test_discard_instance_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0706: type=discard_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる
    （旧type=clean_instance_result、18-DESIGN-provisioning-failure-recovery.md参照）"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "discard_instance_result",
                "request_id": "req-1",
                "ok": True,
                "data": {},
            }
        )

    agent_hub.resolve.assert_called_once_with("req-1", ok=True, data={}, error=None)


## ==== Proxyハブ機能（1D-DESIGN-proxyhub.md「4. 方式設計（#18の範囲）」）で新設 ====
## 対応要件: OPB-REQ-F0622, F0624


def test_publish_instance_result_message_calls_agent_hub_resolve() -> None:
    """type=publish_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "publish_instance_result",
                "request_id": "req-1",
                "ok": True,
                "data": {},
            }
        )

    agent_hub.resolve.assert_called_once_with("req-1", ok=True, data={}, error=None)


def test_unpublish_instance_result_message_calls_agent_hub_resolve() -> None:
    """type=unpublish_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "unpublish_instance_result",
                "request_id": "req-1",
                "ok": True,
                "data": {},
            }
        )

    agent_hub.resolve.assert_called_once_with("req-1", ok=True, data={}, error=None)


def test_disconnect_calls_unregister() -> None:
    """切断時にAgentHub.unregisterが呼ばれる（呼び出し回数で検証）"""
    agent_hub = Mock(spec=AgentHub)
    agent_hub.is_connected.return_value = False
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ):
        assert agent_hub.register.call_count == 1
        assert agent_hub.register.call_args.args[0] == "redmine-host-1"

    agent_hub.unregister.assert_called_once_with("redmine-host-1")


## ==== opbase-agent接続状態ログ機能（20-DESIGN-INTERNAL.md「内部設計（追加8）」） ====
## 対応要件: OPB-REQ-F0628


def test_connect_logs_agent_connected_with_hostname(caplog: pytest.LogCaptureFixture) -> None:
    """OPB-REQ-F0628: 接続確立時、hostnameを含むINFOログが出力される"""
    agent_hub = AgentHub()
    client = make_client(agent_hub)

    with caplog.at_level(logging.INFO, logger="opbase.targets.agent_routes"):
        with client.websocket_connect(
            "/ws/agent",
            headers={
                "Authorization": f"Bearer {SHARED_SECRET}",
                "X-Opbase-Hostname": "redmine-host-1",
            },
        ):
            pass

    connect_records = [r for r in caplog.records if "redmine-host-1" in r.getMessage()]
    assert any(r.levelno == logging.INFO for r in connect_records)
    assert any("connect" in r.getMessage().lower() for r in connect_records)


def test_disconnect_logs_agent_disconnected_with_hostname(caplog: pytest.LogCaptureFixture) -> None:
    """OPB-REQ-F0628: 切断時、hostnameを含むINFOログが出力される"""
    agent_hub = AgentHub()
    client = make_client(agent_hub)

    with caplog.at_level(logging.INFO, logger="opbase.targets.agent_routes"):
        with client.websocket_connect(
            "/ws/agent",
            headers={
                "Authorization": f"Bearer {SHARED_SECRET}",
                "X-Opbase-Hostname": "redmine-host-1",
            },
        ):
            pass

    disconnect_records = [
        r
        for r in caplog.records
        if "redmine-host-1" in r.getMessage() and "disconnect" in r.getMessage().lower()
    ]
    assert len(disconnect_records) == 1
    assert disconnect_records[0].levelno == logging.INFO


def test_connect_with_invalid_secret_does_not_log_connected(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OPB-REQ-F0628: 共有シークレット不一致で拒否された接続は、acceptされないため
    接続ログを出力しない（F0603の権限違いとの切り分け）"""
    agent_hub = AgentHub()
    client = make_client(agent_hub)

    with caplog.at_level(logging.INFO, logger="opbase.targets.agent_routes"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/ws/agent",
                headers={
                    "Authorization": "Bearer wrong-secret",
                    "X-Opbase-Hostname": "redmine-host-1",
                },
            ):
                pass

    assert not any("redmine-host-1" in r.getMessage() for r in caplog.records)


def test_instance_detail_result_message_calls_agent_hub_resolve() -> None:
    """type=instance_detail_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {
                "type": "instance_detail_result",
                "request_id": "req-1",
                "ok": True,
                "data": {"ruby_version": "4.0.10"},
            }
        )

    agent_hub.resolve.assert_called_once_with(
        "req-1", ok=True, data={"ruby_version": "4.0.10"}, error=None
    )


def test_start_instance_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0805: type=start_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {"type": "start_instance_result", "request_id": "req-1", "ok": True, "data": {}}
        )

    agent_hub.resolve.assert_called_once_with("req-1", ok=True, data={}, error=None)


def test_stop_instance_result_message_calls_agent_hub_resolve() -> None:
    """OPB-REQ-F0805: type=stop_instance_resultメッセージ受信でagent_hub.resolveが呼ばれる"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {"type": "stop_instance_result", "request_id": "req-1", "ok": True, "data": {}}
        )

    agent_hub.resolve.assert_called_once_with("req-1", ok=True, data={}, error=None)


@pytest.mark.parametrize(
    "message_type",
    [
        "plugin_reflect_preflight_result",
        "plugin_reflect_start_result",
        "plugin_reflect_status_result",
        "plugin_reflect_cancel_result",
    ],
)
def test_plugin_reflect_result_messages_call_agent_hub_resolve(message_type: str) -> None:
    """[OPB-REQ-F0812, F0814, F0815] プラグインの反映の4種の結果メッセージでagent_hub.resolveが
    呼ばれる（許可リストへの追記漏れの回帰防止、1G-DESIGN-plugin-management.md 7.4節）"""
    agent_hub = Mock(spec=AgentHub)
    client = make_client(agent_hub)

    with client.websocket_connect(
        "/ws/agent",
        headers={
            "Authorization": f"Bearer {SHARED_SECRET}",
            "X-Opbase-Hostname": "redmine-host-1",
        },
    ) as websocket:
        websocket.send_json(
            {"type": message_type, "request_id": "req-1", "ok": True, "data": {"accepted": True}}
        )

    agent_hub.resolve.assert_called_once_with("req-1", ok=True, data={"accepted": True}, error=None)

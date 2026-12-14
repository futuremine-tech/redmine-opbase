"""register_client.py の単体テスト（1H-DESIGN-agent-setup-negotiation.md 6節参照）

STEP3（テストRED）時点: register_client.pyの各関数はスタブ（NotImplementedError送出）の
ため、本ファイルの全テストはまだ失敗する。STEP4（実装）で通過させる。
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

import register_client


# ---- upsert_conf_value / read_conf_value ----

def test_upsert_conf_value_replaces_existing_line() -> None:
    text = "OPBASE_URL=old\nOPBASE_AGENT_SHARED_SECRET=keep\n"
    result = register_client.upsert_conf_value(text, "OPBASE_URL", "new")
    assert result == "OPBASE_URL=new\nOPBASE_AGENT_SHARED_SECRET=keep\n"


def test_upsert_conf_value_appends_when_missing() -> None:
    text = "# agent.conf sample\n"
    result = register_client.upsert_conf_value(text, "OPBASE_URL", "ws://x/ws/agent")
    assert result == "# agent.conf sample\nOPBASE_URL=ws://x/ws/agent\n"


def test_read_conf_value_returns_none_when_missing() -> None:
    assert register_client.read_conf_value("OPBASE_URL=\n", "OPBASE_URL") is None


# ---- resolve_hostname ----

def test_resolve_hostname_prefers_explicit_override() -> None:
    conf_text = "OPBASE_AGENT_HOSTNAME_OVERRIDE=from-conf\n"
    assert register_client.resolve_hostname(conf_text, "from-cli") == "from-cli"


def test_resolve_hostname_uses_conf_override_when_no_explicit_override() -> None:
    conf_text = "OPBASE_AGENT_HOSTNAME_OVERRIDE=from-conf\n"
    assert register_client.resolve_hostname(conf_text, None) == "from-conf"


def test_resolve_hostname_falls_back_to_socket_gethostname(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(register_client.socket, "gethostname", lambda: "fallback-host")
    assert register_client.resolve_hostname("", None) == "fallback-host"


# ---- request_registration（標準ライブラリのフェイクopbase側サーバで結合テスト） ----

class _FakeOpbaseHandler(http.server.BaseHTTPRequestHandler):
    response_status: int = 200
    response_body: dict = {"shared_secret": "s3cr3t", "opbase_url": "ws://192.0.2.10/ws/agent"}

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.received_body = json.loads(self.rfile.read(length) or b"{}")
        self.send_response(self.response_status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(self.response_body).encode("utf-8"))

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - silence test output
        pass


def _run_fake_server(status: int, body: dict) -> http.server.HTTPServer:
    handler = type("Handler", (_FakeOpbaseHandler,), {"response_status": status, "response_body": body})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    # STEP3時点ではrequest_registrationがスタブ（即NotImplementedError）のため、本サーバへ
    # 実際のリクエストが届かないままテストが終わりうる。daemonスレッドにし、テストプロセスの
    # 終了をブロックしないようにする（実装後の通常ケースでは速やかに1件処理して終了する）。
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    server._test_thread = thread  # type: ignore[attr-defined]
    return server


def test_request_registration_returns_values_on_200() -> None:
    server = _run_fake_server(200, {"shared_secret": "s3cr3t", "opbase_url": "ws://192.0.2.10/ws/agent"})
    try:
        result = register_client.request_registration(
            f"127.0.0.1:{server.server_port}", "agent-01", timeout=5.0
        )
        assert result == {"shared_secret": "s3cr3t", "opbase_url": "ws://192.0.2.10/ws/agent"}
    finally:
        server._test_thread.join(timeout=5)  # type: ignore[attr-defined]


def test_request_registration_raises_declined_on_403() -> None:
    server = _run_fake_server(403, {"error": "registration declined by operator"})
    try:
        with pytest.raises(register_client.RegistrationDeclined):
            register_client.request_registration(f"127.0.0.1:{server.server_port}", "agent-01", timeout=5.0)
    finally:
        server._test_thread.join(timeout=5)  # type: ignore[attr-defined]


def test_request_registration_raises_connection_failed_when_unreachable() -> None:
    with pytest.raises(register_client.ConnectionFailed):
        # ポート0番への接続は即座に失敗する（到達不可の代わり）
        register_client.request_registration("127.0.0.1:0", "agent-01", timeout=1.0)


# ---- apply_result ----

def test_apply_result_upserts_url_and_secret(tmp_path: Path) -> None:
    conf_path = tmp_path / "agent.conf"
    sample_path = tmp_path / "agent.conf.sample"
    sample_path.write_text("# sample\n", encoding="utf-8")
    conf_path.write_text("OPBASE_URL=\nOPBASE_AGENT_SHARED_SECRET=\n", encoding="utf-8")

    register_client.apply_result(
        conf_path, sample_path,
        shared_secret="s3cr3t",
        opbase_url="ws://192.0.2.10/ws/agent",
        hostname_override=None,
    )

    written = conf_path.read_text(encoding="utf-8")
    assert "OPBASE_URL=ws://192.0.2.10/ws/agent" in written
    assert "OPBASE_AGENT_SHARED_SECRET=s3cr3t" in written
    assert "OPBASE_AGENT_HOSTNAME_OVERRIDE=" not in written


def test_apply_result_initializes_from_sample_when_absent(tmp_path: Path) -> None:
    conf_path = tmp_path / "agent.conf"
    sample_path = tmp_path / "agent.conf.sample"
    sample_path.write_text("# sample\nOPBASE_AGENT_PUBLIC_HOST=\n", encoding="utf-8")

    register_client.apply_result(
        conf_path, sample_path,
        shared_secret="s3cr3t",
        opbase_url="ws://192.0.2.10/ws/agent",
        hostname_override="agent-01",
    )

    written = conf_path.read_text(encoding="utf-8")
    assert "# sample" in written
    assert "OPBASE_AGENT_HOSTNAME_OVERRIDE=agent-01" in written

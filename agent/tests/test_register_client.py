"""register_client.py の単体テスト（1H-DESIGN-agent-setup-negotiation.md 6節参照）

STEP3（テストRED）時点: register_client.pyの各関数はスタブ（NotImplementedError送出）の
ため、本ファイルの全テストはまだ失敗する。STEP4（実装）で通過させる。
"""
from __future__ import annotations

import http.server
import json
import os
import socket
import stat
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
            f"127.0.0.1:{server.server_port}", "agent-01", connect_timeout=5.0, approval_timeout=5.0
        )
        assert result == {"shared_secret": "s3cr3t", "opbase_url": "ws://192.0.2.10/ws/agent"}
    finally:
        server._test_thread.join(timeout=5)  # type: ignore[attr-defined]


def test_request_registration_raises_declined_on_403() -> None:
    server = _run_fake_server(403, {"error": "registration declined by operator"})
    try:
        with pytest.raises(register_client.RegistrationDeclined):
            register_client.request_registration(f"127.0.0.1:{server.server_port}", "agent-01", connect_timeout=5.0, approval_timeout=5.0)
    finally:
        server._test_thread.join(timeout=5)  # type: ignore[attr-defined]


def test_request_registration_raises_connection_failed_when_unreachable() -> None:
    with pytest.raises(register_client.ConnectionFailed):
        # ポート0番への接続は即座に失敗する（到達不可の代わり）
        register_client.request_registration("127.0.0.1:0", "agent-01", connect_timeout=1.0)


def _run_raw_server(*, respond_after: float | None) -> tuple[socket.socket, threading.Event, threading.Thread]:
    """リクエストを受け取った後、`respond_after`秒待ってから200を返す（`None`なら応答せず、
    `stop`がセットされるまで接続を保持する）フェイクの登録ツール。承認待ちを人間の代わりに
    時間経過で再現する。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    stop = threading.Event()

    def serve() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            if respond_after is None:
                stop.wait(10)
                return
            if stop.wait(respond_after):
                return
            body = json.dumps({"shared_secret": "s3cr3t", "opbase_url": "ws://192.0.2.10/ws/agent"}).encode()
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener, stop, thread


def test_request_registration_raises_approval_timed_out_when_no_response() -> None:
    listener, stop, thread = _run_raw_server(respond_after=None)
    try:
        with pytest.raises(register_client.ApprovalTimedOut):
            register_client.request_registration(
                f"127.0.0.1:{listener.getsockname()[1]}", "agent-01",
                connect_timeout=5.0, approval_timeout=0.5,
            )
    finally:
        stop.set()
        thread.join(timeout=5)
        listener.close()


def test_request_registration_succeeds_when_response_slower_than_connect_timeout() -> None:
    listener, stop, thread = _run_raw_server(respond_after=0.8)
    try:
        result = register_client.request_registration(
            f"127.0.0.1:{listener.getsockname()[1]}", "agent-01",
            connect_timeout=0.3, approval_timeout=5.0,
        )
        assert result == {"shared_secret": "s3cr3t", "opbase_url": "ws://192.0.2.10/ws/agent"}
    finally:
        stop.set()
        thread.join(timeout=5)
        listener.close()


def test_main_reports_approval_timeout_and_keeps_agent_conf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    conf_path = tmp_path / "agent.conf"
    original = "OPBASE_URL=ws://old/ws/agent\nOPBASE_AGENT_SHARED_SECRET=old\n"
    conf_path.write_text(original, encoding="utf-8")

    def fake_request_registration(target: str, hostname: str, **_: object) -> dict:
        raise register_client.ApprovalTimedOut(f"no response from {target!r}")

    monkeypatch.setattr(register_client, "request_registration", fake_request_registration)
    exit_code = register_client.main(["--target", "127.0.0.1:38380", "--config", str(conf_path)])

    assert exit_code == 1
    err = capsys.readouterr().err
    assert "承認待ちがタイムアウトしました" in err
    assert "opbase側で既に承認・保存されている可能性があります" in err
    assert "承認待ちがタイムアウトしました（120秒）" in err
    assert "no response" not in err  # 英語の例外メッセージは表示しない
    assert conf_path.read_text(encoding="utf-8") == original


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


@pytest.fixture
def umask_022():
    """開発環境のumaskに依存せず、一般的な既定値（022）でパーミッションを検証する。"""
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_write_text_atomic_preserves_existing_mode(tmp_path: Path, umask_022: None, mode: int) -> None:
    path = tmp_path / "agent.conf"
    path.write_text("OLD=1\n", encoding="utf-8")
    path.chmod(mode)

    register_client.write_text_atomic(path, "NEW=1\n")

    assert path.read_text(encoding="utf-8") == "NEW=1\n"
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert (path.stat().st_uid, path.stat().st_gid) == (os.getuid(), os.getgid())


def test_write_text_atomic_creates_new_file_with_0600(tmp_path: Path, umask_022: None) -> None:
    path = tmp_path / "agent.conf"

    register_client.write_text_atomic(path, "NEW=1\n")

    assert path.read_text(encoding="utf-8") == "NEW=1\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob(".*.tmp"))


def test_apply_result_rerun_with_same_values_keeps_content_and_mode(tmp_path: Path, umask_022: None) -> None:
    conf_path = tmp_path / "agent.conf"
    sample_path = tmp_path / "agent.conf.sample"
    sample_path.write_text("# sample\n", encoding="utf-8")
    conf_path.write_text("# comment\nOPBASE_URL=\nOPBASE_AGENT_SHARED_SECRET=\n", encoding="utf-8")
    conf_path.chmod(0o600)  # install.shのfirst_installと同じ
    kwargs = dict(shared_secret="s3cr3t", opbase_url="ws://192.0.2.10/ws/agent", hostname_override="agent-01")

    register_client.apply_result(conf_path, sample_path, **kwargs)
    first = conf_path.read_text(encoding="utf-8")
    register_client.apply_result(conf_path, sample_path, **kwargs)

    assert conf_path.read_text(encoding="utf-8") == first
    assert stat.S_IMODE(conf_path.stat().st_mode) == 0o600


def test_apply_result_creates_conf_from_sample_with_0600(tmp_path: Path, umask_022: None) -> None:
    conf_path = tmp_path / "agent.conf"
    sample_path = tmp_path / "agent.conf.sample"
    sample_path.write_text("# sample\n", encoding="utf-8")
    sample_path.chmod(0o644)

    register_client.apply_result(
        conf_path, sample_path, shared_secret="s3cr3t", opbase_url="ws://192.0.2.10/ws/agent", hostname_override=None
    )

    assert stat.S_IMODE(conf_path.stat().st_mode) == 0o600


# ---- 登録結果の表示 ----

URL = "ws://192.0.2.10/ws/agent"


def test_apply_result_reports_changes_per_key(tmp_path: Path) -> None:
    conf_path = tmp_path / "agent.conf"
    sample_path = tmp_path / "agent.conf.sample"
    sample_path.write_text("# sample\n", encoding="utf-8")
    conf_path.write_text("OPBASE_URL=ws://old/ws/agent\nOPBASE_AGENT_SHARED_SECRET=\n", encoding="utf-8")

    report = register_client.apply_result(
        conf_path, sample_path, shared_secret="s3cr3t", opbase_url=URL, hostname_override=None
    )

    assert report == {
        "created": False,
        "changes": {"OPBASE_URL": "updated", "OPBASE_AGENT_SHARED_SECRET": "added"},
    }


def test_apply_result_reports_unchanged_on_rerun_and_created_from_sample(tmp_path: Path) -> None:
    conf_path = tmp_path / "agent.conf"
    sample_path = tmp_path / "agent.conf.sample"
    sample_path.write_text("# sample\n", encoding="utf-8")
    kwargs = dict(shared_secret="s3cr3t", opbase_url=URL, hostname_override="agent-01")

    first = register_client.apply_result(conf_path, sample_path, **kwargs)
    second = register_client.apply_result(conf_path, sample_path, **kwargs)

    assert first["created"] is True
    assert first["changes"]["OPBASE_AGENT_HOSTNAME_OVERRIDE"] == "added"
    assert second == {
        "created": False,
        "changes": {
            "OPBASE_URL": "unchanged",
            "OPBASE_AGENT_SHARED_SECRET": "unchanged",
            "OPBASE_AGENT_HOSTNAME_OVERRIDE": "unchanged",
        },
    }


def test_format_result_message_for_updated_conf(tmp_path: Path) -> None:
    conf_path = tmp_path / "agent.conf"
    report = {"created": False, "changes": {"OPBASE_URL": "unchanged", "OPBASE_AGENT_SHARED_SECRET": "updated"}}

    text = register_client.format_result_message(conf_path, report, opbase_url=URL, hostname_override=None)

    assert text.splitlines()[0] == f"登録しました: {conf_path} を更新しました"
    assert f"OPBASE_URL: {URL}（変更なし）" in text
    assert "OPBASE_AGENT_SHARED_SECRET: 更新" in text
    assert "OPBASE_AGENT_HOSTNAME_OVERRIDE" not in text


def test_format_result_message_for_created_conf_with_hostname_override(tmp_path: Path) -> None:
    conf_path = tmp_path / "agent.conf"
    report = {
        "created": True,
        "changes": {
            "OPBASE_URL": "added",
            "OPBASE_AGENT_SHARED_SECRET": "added",
            "OPBASE_AGENT_HOSTNAME_OVERRIDE": "added",
        },
    }

    text = register_client.format_result_message(conf_path, report, opbase_url=URL, hostname_override="agent-01")

    assert text.splitlines()[0] == f"登録しました: {conf_path} を作成しました"
    assert f"OPBASE_URL: {URL}（追加）" in text
    assert "OPBASE_AGENT_SHARED_SECRET: 追加" in text
    assert "OPBASE_AGENT_HOSTNAME_OVERRIDE: agent-01（追加）" in text


def test_main_prints_result_without_secret(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text("OPBASE_URL=\nOPBASE_AGENT_SHARED_SECRET=\n", encoding="utf-8")
    server = _run_fake_server(200, {"shared_secret": "s3cr3t", "opbase_url": URL})
    try:
        exit_code = register_client.main([
            "--target", f"127.0.0.1:{server.server_port}", "--config", str(conf_path),
        ])
    finally:
        server._test_thread.join(timeout=5)  # type: ignore[attr-defined]

    assert exit_code == 0
    out = capsys.readouterr().out
    assert f"登録しました: {conf_path} を更新しました" in out
    assert f"OPBASE_URL: {URL}（追加）" in out
    assert "s3cr3t" not in out


def test_main_prints_japanese_message_when_declined(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    conf_path = tmp_path / "agent.conf"
    original = "OPBASE_URL=\n"
    conf_path.write_text(original, encoding="utf-8")
    server = _run_fake_server(403, {"error": "registration declined by operator"})
    try:
        exit_code = register_client.main([
            "--target", f"127.0.0.1:{server.server_port}", "--config", str(conf_path),
        ])
    finally:
        server._test_thread.join(timeout=5)  # type: ignore[attr-defined]

    assert exit_code == 1
    assert "opbase側で登録が却下されました。agent.confは変更していません。" in capsys.readouterr().err
    assert conf_path.read_text(encoding="utf-8") == original


# ---- upsert_conf_value: コメントアウトされた記入欄（# KEY=）の置換 ----

def test_upsert_conf_value_replaces_commented_placeholder_in_place() -> None:
    text = (
        "# [任意] 説明\n"
        "# OPBASE_AGENT_HOSTNAME_OVERRIDE=\n"
        "\n"
        "OTHER=1\n"
    )
    result = register_client.upsert_conf_value(text, "OPBASE_AGENT_HOSTNAME_OVERRIDE", "agent-01")
    assert result == (
        "# [任意] 説明\n"
        "OPBASE_AGENT_HOSTNAME_OVERRIDE=agent-01\n"
        "\n"
        "OTHER=1\n"
    )


def test_upsert_conf_value_replaces_commented_placeholder_with_default_value() -> None:
    text = "#   OPBASE_AGENT_HOSTNAME_OVERRIDE=default\nOTHER=1\n"
    result = register_client.upsert_conf_value(text, "OPBASE_AGENT_HOSTNAME_OVERRIDE", "agent-01")
    assert result == "OPBASE_AGENT_HOSTNAME_OVERRIDE=agent-01\nOTHER=1\n"


def test_upsert_conf_value_prefers_active_line_over_commented_placeholder() -> None:
    text = "# OPBASE_AGENT_HOSTNAME_OVERRIDE=\nOPBASE_AGENT_HOSTNAME_OVERRIDE=old\n"
    result = register_client.upsert_conf_value(text, "OPBASE_AGENT_HOSTNAME_OVERRIDE", "agent-01")
    assert result == "# OPBASE_AGENT_HOSTNAME_OVERRIDE=\nOPBASE_AGENT_HOSTNAME_OVERRIDE=agent-01\n"


def test_upsert_conf_value_does_not_treat_explanatory_comment_as_placeholder() -> None:
    text = "# 例: OPBASE_AGENT_HOSTNAME_OVERRIDE=/example\nOTHER=1\n"
    result = register_client.upsert_conf_value(text, "OPBASE_AGENT_HOSTNAME_OVERRIDE", "agent-01")
    assert result == "# 例: OPBASE_AGENT_HOSTNAME_OVERRIDE=/example\nOTHER=1\nOPBASE_AGENT_HOSTNAME_OVERRIDE=agent-01\n"

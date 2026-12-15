"""register.py の単体テスト（1H-DESIGN-agent-setup-negotiation.md 6節参照）

STEP3（テストRED）時点: register.pyの各関数はスタブ（NotImplementedError送出）のため、
本ファイルの全テストはまだ失敗する。STEP4（実装）で通過させる。
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import stat
import threading
import time
from pathlib import Path

import pytest

import register


# ---- upsert_conf_value ----

def test_upsert_conf_value_replaces_existing_line() -> None:
    text = "FOO=old\nBAR=keep\n"
    result = register.upsert_conf_value(text, "FOO", "new")
    assert result == "FOO=new\nBAR=keep\n"


def test_upsert_conf_value_appends_when_missing() -> None:
    text = "# comment\nBAR=keep\n"
    result = register.upsert_conf_value(text, "FOO", "new")
    assert result == "# comment\nBAR=keep\nFOO=new\n"


def test_upsert_conf_value_preserves_comments_and_other_lines() -> None:
    text = (
        "# opbase.cnf サンプル\n"
        "\n"
        "OPBASE_AGENT_SHARED_SECRET=\n"
        "# OPBASE_RELATIVE_URL_ROOT=\n"
        "OPBASE_APP_TITLE=Redmine運用基盤(opbase)\n"
    )
    result = register.upsert_conf_value(text, "OPBASE_AGENT_SHARED_SECRET", "abc123")
    assert "# opbase.cnf サンプル" in result
    assert "# OPBASE_RELATIVE_URL_ROOT=" in result
    assert "OPBASE_APP_TITLE=Redmine運用基盤(opbase)" in result
    assert "OPBASE_AGENT_SHARED_SECRET=abc123" in result
    assert "OPBASE_AGENT_SHARED_SECRET=\n" not in result


# ---- read_conf_value ----

def test_read_conf_value_returns_existing_value() -> None:
    assert register.read_conf_value("FOO=bar\n", "FOO") == "bar"


def test_read_conf_value_returns_none_when_missing_or_empty() -> None:
    assert register.read_conf_value("FOO=\n", "FOO") is None
    assert register.read_conf_value("BAR=baz\n", "FOO") is None


# ---- compute_opbase_url ----

def test_compute_opbase_url_omits_default_port_80() -> None:
    url = register.compute_opbase_url("192.0.2.10", port=80, relative_url_root=None)
    assert url == "ws://192.0.2.10/ws/agent"


def test_compute_opbase_url_includes_non_default_port() -> None:
    url = register.compute_opbase_url("192.0.2.10", port=8080, relative_url_root=None)
    assert url == "ws://192.0.2.10:8080/ws/agent"


def test_compute_opbase_url_includes_relative_url_root() -> None:
    url = register.compute_opbase_url("192.0.2.10", port=80, relative_url_root="/opbase")
    assert url == "ws://192.0.2.10/opbase/ws/agent"


# ---- RegistrationService ----

@pytest.fixture
def sample_cnf(tmp_path: Path) -> Path:
    sample = tmp_path / "opbase.cnf.sample"
    sample.write_text(
        "# sample\nOPBASE_AGENT_SHARED_SECRET=\n# OPBASE_RELATIVE_URL_ROOT=\n",
        encoding="utf-8",
    )
    return sample


def test_service_generates_new_secret_when_opbase_cnf_absent(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(cnf_path, sample_cnf)

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["generated_new_secret"] is True
    assert result["opbase_url"] == "ws://192.0.2.10/ws/agent"
    written = cnf_path.read_text(encoding="utf-8")
    assert f"OPBASE_AGENT_SHARED_SECRET={result['shared_secret']}" in written


def test_service_reuses_existing_secret(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    cnf_path.write_text("OPBASE_AGENT_SHARED_SECRET=existing-secret\n", encoding="utf-8")
    service = register.RegistrationService(cnf_path, sample_cnf)

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["shared_secret"] == "existing-secret"
    assert result["generated_new_secret"] is False
    assert cnf_path.read_text(encoding="utf-8") == "OPBASE_AGENT_SHARED_SECRET=existing-secret\n"


def test_service_declined_raises_and_does_not_write(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    before = "OPBASE_AGENT_SHARED_SECRET=existing-secret\n"
    cnf_path.write_text(before, encoding="utf-8")
    service = register.RegistrationService(cnf_path, sample_cnf)

    with pytest.raises(register.RegistrationDeclined):
        service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: False)

    assert cnf_path.read_text(encoding="utf-8") == before


def test_service_opbase_url_override_takes_precedence(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(
        cnf_path, sample_cnf,
        port_override=8080,
        opbase_url_override="ws://override.example/ws/agent",
    )

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["opbase_url"] == "ws://override.example/ws/agent"


def test_service_port_override_used_when_no_full_override(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(cnf_path, sample_cnf, port_override=8080)

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["opbase_url"] == "ws://192.0.2.10:8080/ws/agent"


def test_service_includes_relative_url_root_from_cnf(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    cnf_path.write_text(
        "OPBASE_AGENT_SHARED_SECRET=existing-secret\nOPBASE_RELATIVE_URL_ROOT=/opbase\n",
        encoding="utf-8",
    )
    service = register.RegistrationService(cnf_path, sample_cnf)

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["opbase_url"] == "ws://192.0.2.10/opbase/ws/agent"


# ---- parse_register_body ----

def test_parse_register_body_returns_hostname() -> None:
    assert register.parse_register_body(b'{"hostname": "agent-01"}') == "agent-01"


def test_parse_register_body_missing_hostname_raises() -> None:
    with pytest.raises(register.RegisterError):
        register.parse_register_body(b"{}")


def test_parse_register_body_invalid_json_raises() -> None:
    with pytest.raises(register.RegisterError):
        register.parse_register_body(b"not json")


def test_parse_register_body_empty_hostname_raises() -> None:
    with pytest.raises(register.RegisterError):
        register.parse_register_body(b'{"hostname": ""}')


# ---- confirm_registration ----

@pytest.mark.parametrize("answer", ["y", "Y"])
def test_confirm_registration_accepts_y(answer: str) -> None:
    assert register.confirm_registration("agent-01", "192.0.2.10", input_func=lambda _: answer) is True


@pytest.mark.parametrize("answer", ["n", "N", "", "yes"])
def test_confirm_registration_rejects_others(answer: str) -> None:
    assert register.confirm_registration("agent-01", "192.0.2.10", input_func=lambda _: answer) is False


# ---- HTTPサーバ結合テスト（confirmのみ固定関数に差し替え、HTTP層・RegistrationServiceの
#      実ロジックはモックしない） ----

def _start_server(tmp_path: Path, sample_cnf: Path, *, confirm) -> register._RegistrationHTTPServer:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(cnf_path, sample_cnf)
    server = register._RegistrationHTTPServer(("127.0.0.1", 0), register._RegisterRequestHandler)
    server.service = service
    server.confirm = confirm
    server.done = False
    return server


def test_http_server_approves_registration_end_to_end(tmp_path: Path, sample_cnf: Path) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: True)
    thread = threading.Thread(target=register.serve_one_registration, args=(server,))
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/register", body=json.dumps({"hostname": "agent-01"}))
        resp = conn.getresponse()
        assert resp.status == 200
        data = json.loads(resp.read())
        assert data["opbase_url"] == "ws://127.0.0.1/ws/agent"
        assert "shared_secret" in data
    finally:
        thread.join(timeout=5)
    assert server.done is True


def test_http_server_declines_registration_end_to_end(tmp_path: Path, sample_cnf: Path) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: False)
    thread = threading.Thread(target=register.serve_one_registration, args=(server,))
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/register", body=json.dumps({"hostname": "agent-01"}))
        resp = conn.getresponse()
        assert resp.status == 403
        resp.read()
    finally:
        thread.join(timeout=5)
    assert server.done is True
    assert not (tmp_path / "opbase.cnf").exists()


# ---- agent側が切断した後の承認・却下（応答失敗時に異常終了・待ち受け継続をしない） ----

def test_peer_disconnected_false_while_peer_open() -> None:
    a, b = socket.socketpair()
    try:
        assert register.peer_disconnected(a) is False
    finally:
        a.close()
        b.close()


def test_peer_disconnected_true_after_peer_closed() -> None:
    a, b = socket.socketpair()
    try:
        b.close()
        assert register.peer_disconnected(a) is True
    finally:
        a.close()


def _serve_with_disconnecting_client(server: register._RegistrationHTTPServer, approve: bool):
    """`confirm`の中でクライアント側のソケットを閉じてから`approve`を返す（承認待ちの間に
    agent側がタイムアウトして切断した状況の再現）。serve_one_registrationのスレッドを返す。"""
    client = socket.create_connection(("127.0.0.1", server.server_port), timeout=5)

    def confirm(hostname: str, remote_host: str) -> bool:
        client.close()
        time.sleep(0.2)  # FINがサーバ側へ届くのを待つ
        return approve

    server.confirm = confirm
    # handle_requestが無限に待たないようにし、テスト失敗時もスレッドを止められるようにする
    server.timeout = 0.5
    thread = threading.Thread(target=register.serve_one_registration, args=(server,), daemon=True)
    thread.start()
    body = json.dumps({"hostname": "agent-01"}).encode()
    client.sendall(
        b"POST /register HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode() + body
    )
    return thread


def test_http_server_finishes_when_agent_disconnected_before_approval(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: True)
    try:
        thread = _serve_with_disconnecting_client(server, approve=True)
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert server.done is True
        assert register.read_conf_value(
            (tmp_path / "opbase.cnf").read_text(encoding="utf-8"), "OPBASE_AGENT_SHARED_SECRET"
        )
        captured = capsys.readouterr()
        assert "opbase.cnfへの書き込みは完了しましたが、agent側への応答に失敗しました" in captured.out
        assert "必要に応じて再実行してください" in captured.out
        assert "Traceback" not in captured.err
    finally:
        server.done = True
        server.server_close()


def test_http_server_finishes_when_agent_disconnected_before_decline(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: False)
    try:
        thread = _serve_with_disconnecting_client(server, approve=False)
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert server.done is True
        assert not (tmp_path / "opbase.cnf").exists()
        captured = capsys.readouterr()
        assert "却下" in captured.out
        assert "Traceback" not in captured.err
    finally:
        server.done = True
        server.server_close()


# ---- main: ポート使用中などの起動時エラー ----

def test_main_reports_clear_error_when_listen_port_in_use(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    try:
        cnf_path = tmp_path / "opbase.cnf"
        exit_code = register.main([
            "--listen-host", "127.0.0.1",
            "--listen-port", str(blocker.getsockname()[1]),
            "--cnf", str(cnf_path),
        ])
        assert exit_code != 0
        err = capsys.readouterr().err
        assert "in use" in err.lower() or "使用中" in err
    finally:
        blocker.close()


def test_http_server_ignores_unknown_path_and_keeps_serving(tmp_path: Path, sample_cnf: Path) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: True)
    thread = threading.Thread(target=register.serve_one_registration, args=(server,))
    thread.start()
    try:
        bogus = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        bogus.request("GET", "/")
        bogus_resp = bogus.getresponse()
        assert bogus_resp.status == 404
        bogus_resp.read()
        assert server.done is False

        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/register", body=json.dumps({"hostname": "agent-01"}))
        resp = conn.getresponse()
        assert resp.status == 200
        resp.read()
    finally:
        thread.join(timeout=5)
    assert server.done is True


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
    path = tmp_path / "opbase.cnf"
    path.write_text("OLD=1\n", encoding="utf-8")
    path.chmod(mode)

    register.write_text_atomic(path, "NEW=1\n")

    assert path.read_text(encoding="utf-8") == "NEW=1\n"
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert (path.stat().st_uid, path.stat().st_gid) == (os.getuid(), os.getgid())


def test_write_text_atomic_creates_new_file_with_0600(tmp_path: Path, umask_022: None) -> None:
    path = tmp_path / "opbase.cnf"

    register.write_text_atomic(path, "NEW=1\n")

    assert path.read_text(encoding="utf-8") == "NEW=1\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob(".*.tmp"))


def test_service_rerun_keeps_cnf_content_and_mode(tmp_path: Path, sample_cnf: Path, umask_022: None) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    cnf_path.write_text("# comment\nOPBASE_AGENT_SHARED_SECRET=\n", encoding="utf-8")
    cnf_path.chmod(0o600)
    service = register.RegistrationService(cnf_path, sample_cnf)

    first = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)
    first_text = cnf_path.read_text(encoding="utf-8")
    second = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert second["shared_secret"] == first["shared_secret"]
    assert second["opbase_url"] == first["opbase_url"]
    assert cnf_path.read_text(encoding="utf-8") == first_text
    assert stat.S_IMODE(cnf_path.stat().st_mode) == 0o600


def test_service_creates_cnf_from_sample_with_0600(tmp_path: Path, sample_cnf: Path, umask_022: None) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    sample_cnf.chmod(0o644)
    service = register.RegistrationService(cnf_path, sample_cnf)

    service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert stat.S_IMODE(cnf_path.stat().st_mode) == 0o600


# ---- 登録結果の表示 ----

def test_service_reports_whether_cnf_existed(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(cnf_path, sample_cnf)

    first = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)
    second = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert first["cnf_existed"] is False
    assert second["cnf_existed"] is True


def _summary(tmp_path: Path, *, generated_new_secret: bool, cnf_existed: bool) -> str:
    return register.format_registration_summary(
        "agent-01", "192.0.2.10", tmp_path / "opbase.cnf",
        {
            "shared_secret": "do-not-print-this-secret",
            "opbase_url": "ws://192.0.2.10/ws/agent",
            "generated_new_secret": generated_new_secret,
            "cnf_existed": cnf_existed,
        },
    )


def test_format_registration_summary_with_reused_secret(tmp_path: Path) -> None:
    text = _summary(tmp_path, generated_new_secret=False, cnf_existed=True)

    assert "登録しました: hostname=agent-01 接続元=192.0.2.10" in text
    assert str((tmp_path / "opbase.cnf").resolve()) in text
    assert "OPBASE_AGENT_SHARED_SECRET: 変更なし（既存の値をagentへ通知）" in text
    assert "agentへ通知したOPBASE_URL: ws://192.0.2.10/ws/agent" in text
    assert "do-not-print-this-secret" not in text
    assert "docker compose up -d" not in text


def test_format_registration_summary_new_secret_with_existing_cnf_guides_restart(tmp_path: Path) -> None:
    text = _summary(tmp_path, generated_new_secret=True, cnf_existed=True)

    assert "OPBASE_AGENT_SHARED_SECRET: 新規生成して書き込み" in text
    assert "docker compose up -d" in text
    assert "do-not-print-this-secret" not in text


def test_format_registration_summary_new_secret_without_cnf_has_no_restart_guide(tmp_path: Path) -> None:
    text = _summary(tmp_path, generated_new_secret=True, cnf_existed=False)

    assert "OPBASE_AGENT_SHARED_SECRET: 新規生成して書き込み" in text
    assert "docker compose up -d" not in text


def _post_register(server: register._RegistrationHTTPServer) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    conn.request("POST", "/register", body=json.dumps({"hostname": "agent-01"}))
    resp = conn.getresponse()
    resp.read()
    return resp.status


def test_http_server_prints_summary_without_access_log_on_approval(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: True)
    thread = threading.Thread(target=register.serve_one_registration, args=(server,))
    thread.start()
    try:
        assert _post_register(server) == 200
    finally:
        thread.join(timeout=5)
        server.server_close()
    captured = capsys.readouterr()
    assert "登録しました: hostname=agent-01 接続元=127.0.0.1" in captured.out
    assert "POST /register" not in captured.err


def test_http_server_prints_unchanged_notice_without_access_log_on_decline(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: False)
    thread = threading.Thread(target=register.serve_one_registration, args=(server,))
    thread.start()
    try:
        assert _post_register(server) == 403
    finally:
        thread.join(timeout=5)
        server.server_close()
    captured = capsys.readouterr()
    assert "登録を却下しました。opbase.cnfは変更していません。" in captured.out
    assert "POST /register" not in captured.err


def test_http_server_keeps_access_log_for_ignored_requests(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _start_server(tmp_path, sample_cnf, confirm=lambda h, r: True)
    thread = threading.Thread(target=register.serve_one_registration, args=(server,))
    thread.start()
    try:
        bogus = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        bogus.request("GET", "/")
        bogus.getresponse().read()
        assert _post_register(server) == 200
    finally:
        thread.join(timeout=5)
        server.server_close()
    assert '"GET / HTTP/1.1" 404' in capsys.readouterr().err


# ---- --relative-url-root（OPBASE_URLのサブパス指定とopbase.cnfへの書き込み） ----

def test_service_relative_url_root_override_is_used_and_written(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    cnf_path.write_text("OPBASE_AGENT_SHARED_SECRET=existing\n# OPBASE_RELATIVE_URL_ROOT=\n", encoding="utf-8")
    service = register.RegistrationService(cnf_path, sample_cnf, relative_url_root_override="/opbase")

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["opbase_url"] == "ws://192.0.2.10/opbase/ws/agent"
    assert result["relative_url_root"] == "/opbase"
    assert result["relative_url_root_change"] == "added"
    text = cnf_path.read_text(encoding="utf-8")
    assert register.read_conf_value(text, "OPBASE_RELATIVE_URL_ROOT") == "/opbase"
    assert register.read_conf_value(text, "OPBASE_AGENT_SHARED_SECRET") == "existing"


def test_service_relative_url_root_override_takes_precedence_over_cnf(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    cnf_path.write_text("OPBASE_AGENT_SHARED_SECRET=existing\nOPBASE_RELATIVE_URL_ROOT=/old\n", encoding="utf-8")
    service = register.RegistrationService(cnf_path, sample_cnf, relative_url_root_override="/new")

    first = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)
    second = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert first["opbase_url"] == "ws://192.0.2.10/new/ws/agent"
    assert first["relative_url_root_change"] == "updated"
    assert second["relative_url_root_change"] == "unchanged"
    assert register.read_conf_value(cnf_path.read_text(encoding="utf-8"), "OPBASE_RELATIVE_URL_ROOT") == "/new"


def test_service_without_relative_url_root_override_reports_none(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    cnf_path.write_text("OPBASE_AGENT_SHARED_SECRET=existing\nOPBASE_RELATIVE_URL_ROOT=/opbase\n", encoding="utf-8")
    service = register.RegistrationService(cnf_path, sample_cnf)

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["opbase_url"] == "ws://192.0.2.10/opbase/ws/agent"
    assert result["relative_url_root"] is None
    assert result["relative_url_root_change"] is None


def test_service_opbase_url_override_with_relative_url_root_still_writes_cnf(
    tmp_path: Path, sample_cnf: Path
) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(
        cnf_path, sample_cnf,
        opbase_url_override="wss://ops.example.com/opbase/ws/agent",
        relative_url_root_override="/opbase",
    )

    result = service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: True)

    assert result["opbase_url"] == "wss://ops.example.com/opbase/ws/agent"
    assert register.read_conf_value(cnf_path.read_text(encoding="utf-8"), "OPBASE_RELATIVE_URL_ROOT") == "/opbase"


def test_service_declined_with_relative_url_root_does_not_write(tmp_path: Path, sample_cnf: Path) -> None:
    cnf_path = tmp_path / "opbase.cnf"
    service = register.RegistrationService(cnf_path, sample_cnf, relative_url_root_override="/opbase")

    with pytest.raises(register.RegistrationDeclined):
        service.handle("agent-01", "192.0.2.10", confirm=lambda h, r: False)

    assert not cnf_path.exists()


@pytest.mark.parametrize("value", ["/opbase", "/a/b"])
def test_validate_relative_url_root_accepts_valid_values(value: str) -> None:
    assert register.validate_relative_url_root(value) == value


@pytest.mark.parametrize("value", ["opbase", "/opbase/", "/", ""])
def test_validate_relative_url_root_rejects_invalid_values(value: str) -> None:
    with pytest.raises(register.RegisterError):
        register.validate_relative_url_root(value)


def test_main_rejects_invalid_relative_url_root_before_listening(
    tmp_path: Path, sample_cnf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = register.main([
        "--listen-host", "127.0.0.1", "--listen-port", "0",
        "--cnf", str(tmp_path / "opbase.cnf"),
        "--relative-url-root", "opbase/",
    ])

    assert exit_code != 0
    captured = capsys.readouterr()
    assert "OPBASE_RELATIVE_URL_ROOT" in captured.err or "--relative-url-root" in captured.err
    assert "Listening" not in captured.out
    assert not (tmp_path / "opbase.cnf").exists()


def _summary_with_root(tmp_path: Path, *, change: str, cnf_existed: bool) -> str:
    return register.format_registration_summary(
        "agent-01", "192.0.2.10", tmp_path / "opbase.cnf",
        {
            "shared_secret": "do-not-print-this-secret",
            "opbase_url": "ws://192.0.2.10/opbase/ws/agent",
            "generated_new_secret": False,
            "cnf_existed": cnf_existed,
            "relative_url_root": "/opbase",
            "relative_url_root_change": change,
        },
    )


def test_format_registration_summary_shows_relative_url_root_and_guides_restart_when_added(tmp_path: Path) -> None:
    text = _summary_with_root(tmp_path, change="added", cnf_existed=True)

    assert "OPBASE_RELATIVE_URL_ROOT: /opbase（追加）" in text
    assert "docker compose up -d" in text


def test_format_registration_summary_no_restart_guide_when_relative_url_root_unchanged(tmp_path: Path) -> None:
    text = _summary_with_root(tmp_path, change="unchanged", cnf_existed=True)

    assert "OPBASE_RELATIVE_URL_ROOT: /opbase（変更なし）" in text
    assert "docker compose up -d" not in text


# ---- upsert_conf_value: コメントアウトされた記入欄（# KEY=）の置換 ----

def test_upsert_conf_value_replaces_commented_placeholder_in_place() -> None:
    text = (
        "# [任意] 説明\n"
        "# OPBASE_RELATIVE_URL_ROOT=\n"
        "\n"
        "OTHER=1\n"
    )
    result = register.upsert_conf_value(text, "OPBASE_RELATIVE_URL_ROOT", "/opbase")
    assert result == (
        "# [任意] 説明\n"
        "OPBASE_RELATIVE_URL_ROOT=/opbase\n"
        "\n"
        "OTHER=1\n"
    )


def test_upsert_conf_value_replaces_commented_placeholder_with_default_value() -> None:
    text = "#   OPBASE_RELATIVE_URL_ROOT=default\nOTHER=1\n"
    result = register.upsert_conf_value(text, "OPBASE_RELATIVE_URL_ROOT", "/opbase")
    assert result == "OPBASE_RELATIVE_URL_ROOT=/opbase\nOTHER=1\n"


def test_upsert_conf_value_prefers_active_line_over_commented_placeholder() -> None:
    text = "# OPBASE_RELATIVE_URL_ROOT=\nOPBASE_RELATIVE_URL_ROOT=old\n"
    result = register.upsert_conf_value(text, "OPBASE_RELATIVE_URL_ROOT", "/opbase")
    assert result == "# OPBASE_RELATIVE_URL_ROOT=\nOPBASE_RELATIVE_URL_ROOT=/opbase\n"


def test_upsert_conf_value_does_not_treat_explanatory_comment_as_placeholder() -> None:
    text = "# 例: OPBASE_RELATIVE_URL_ROOT=/example\nOTHER=1\n"
    result = register.upsert_conf_value(text, "OPBASE_RELATIVE_URL_ROOT", "/opbase")
    assert result == "# 例: OPBASE_RELATIVE_URL_ROOT=/example\nOTHER=1\nOPBASE_RELATIVE_URL_ROOT=/opbase\n"

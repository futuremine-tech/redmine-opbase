"""register.py の単体テスト（1H-DESIGN-agent-setup-negotiation.md 6節参照）

STEP3（テストRED）時点: register.pyの各関数はスタブ（NotImplementedError送出）のため、
本ファイルの全テストはまだ失敗する。STEP4（実装）で通過させる。
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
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

"""opbase_auth.server（UDS上のHTTPサーバ）の結合テスト

実際のUnixドメインソケットにサーバを立ててHTTP往復を検証する。判定（authorizer.decide）は
PAM等の外部I/Oを伴うため差し替えるが、HTTPの解釈・応答・ログ出力は実物を使う。
ソケットパスの長さ制限（108バイト）のため、tmp_pathではなく/tmp直下の短い一時ディレクトリを使う。

根拠: 1I-DESIGN-pam-authentication.md 3節「認証コンポーネントのHTTP API」・5.3節
対応要件: OPB-REQ-F0630, F0631, F0632, F0633
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from opbase_auth import authorizer, server
from opbase_auth.config import AuthSettings


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: Path, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = str(socket_path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def _request(
    socket_path: Path, method: str, path: str, body: bytes | None = None, timeout: float = 5.0
) -> tuple[int, bytes]:
    conn = _UnixHTTPConnection(socket_path, timeout=timeout)
    try:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


@pytest.fixture
def short_dir():
    d = tempfile.mkdtemp(prefix="oa-", dir="/tmp")
    yield Path(d)
    shutil.rmtree(d, ignore_errors=True)


class _Recorder:
    def __init__(self, decision: authorizer.Decision | None = None, delay: float = 0.0,
                 error: Exception | None = None) -> None:
        self.decision = decision or authorizer.Decision(allowed=True)
        self.delay = delay
        self.error = error
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, username: str, password: str, allowed_group: str, **_kwargs):
        self.calls.append((username, password, allowed_group))
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.decision


@pytest.fixture
def run_server(short_dir):
    started: list[server.AuthServer] = []

    def _start(decide: _Recorder, settings: AuthSettings | None = None) -> Path:
        socket_path = short_dir / "auth.sock"
        srv = server.AuthServer(socket_path, settings or AuthSettings(allowed_group="ops"), decide)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        started.append(srv)
        return socket_path

    yield _start
    for srv in started:
        srv.shutdown()
        srv.server_close()


def _auth_body(username: str = "alice", password: str = "secret") -> bytes:
    return json.dumps({"username": username, "password": password}).encode()


# ---- 正常系 ----


def test_authenticate_allowed(run_server) -> None:
    """[OPB-REQ-F0631] 許可の場合は200 {"result": "allowed"}を返し、設定の許可グループで判定する"""
    decide = _Recorder(authorizer.Decision(allowed=True))
    sock = run_server(decide)
    status, body = _request(sock, "POST", "/authenticate", _auth_body())
    assert status == 200
    assert json.loads(body) == {"result": "allowed"}
    assert decide.calls == [("alice", "secret", "ops")]


@pytest.mark.parametrize("reason", ["invalid_input", "pam_failed", "group_missing", "not_in_group"])
def test_authenticate_denied_does_not_reveal_reason(run_server, reason) -> None:
    """[OPB-REQ-F0631] 拒否の場合は理由を問わず200 {"result": "denied"}だけを返す"""
    sock = run_server(_Recorder(authorizer.Decision(allowed=False, reason=reason)))
    status, body = _request(sock, "POST", "/authenticate", _auth_body())
    assert status == 200
    assert json.loads(body) == {"result": "denied"}


def test_health_returns_ok_without_calling_decide(run_server) -> None:
    """[OPB-REQ-F0633] /healthは資格情報もPAMも使わずに200 {"status": "ok"}を返す"""
    decide = _Recorder()
    sock = run_server(decide)
    status, body = _request(sock, "GET", "/health")
    assert status == 200
    assert json.loads(body) == {"status": "ok"}
    assert decide.calls == []


def test_health_responds_while_authentication_is_in_progress(run_server) -> None:
    """[OPB-REQ-F0631] PAMの失敗遅延で認証処理が止まっている間も/healthは応答する"""
    decide = _Recorder(authorizer.Decision(allowed=False, reason="pam_failed"), delay=2.0)
    sock = run_server(decide)
    t = threading.Thread(target=_request, args=(sock, "POST", "/authenticate", _auth_body()))
    t.start()
    try:
        time.sleep(0.2)
        started = time.monotonic()
        status, _ = _request(sock, "GET", "/health", timeout=1.5)
        assert status == 200
        assert time.monotonic() - started < 1.0
    finally:
        t.join()


# ---- 異常系 ----


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"username": "alice"}',
        b'{"password": "secret"}',
        b'{"username": 1, "password": "secret"}',
        b'{"username": "alice", "password": null}',
    ],
)
def test_authenticate_bad_request_returns_400(run_server, body) -> None:
    """[OPB-REQ-F0631] JSONとして解釈できない・型が不正な要求は400を返し、判定しない"""
    decide = _Recorder()
    sock = run_server(decide)
    status, _ = _request(sock, "POST", "/authenticate", body)
    assert status == 400
    assert decide.calls == []


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/authenticate"), ("POST", "/health"), ("GET", "/"), ("POST", "/other")],
)
def test_unknown_path_or_method_returns_404(run_server, method, path) -> None:
    """[OPB-REQ-F0631] 未定義のパス・メソッドは404を返す"""
    decide = _Recorder()
    sock = run_server(decide)
    status, _ = _request(sock, method, path, _auth_body() if method == "POST" else None)
    assert status == 404
    assert decide.calls == []


def test_unexpected_exception_returns_500(run_server) -> None:
    """[OPB-REQ-F0631] 判定中の予期しない例外は500を返す（サーバは動き続ける）"""
    sock = run_server(_Recorder(error=RuntimeError("boom")))
    status, _ = _request(sock, "POST", "/authenticate", _auth_body())
    assert status == 500
    status, _ = _request(sock, "GET", "/health")
    assert status == 200


# ---- 境界値 ----


def test_body_at_limit_is_accepted(run_server) -> None:
    """[OPB-REQ-F0631] 要求本文はちょうど8KiBまで受け付ける"""
    decide = _Recorder()
    sock = run_server(decide)
    base = _auth_body(password="")
    padding = server.MAX_BODY_BYTES - len(base)
    body = _auth_body(password="p" * padding)
    assert len(body) == server.MAX_BODY_BYTES
    status, _ = _request(sock, "POST", "/authenticate", body)
    assert status == 200


def test_body_over_limit_returns_413(run_server) -> None:
    """[OPB-REQ-F0631] 8KiBを超える要求本文は413を返し、判定しない"""
    decide = _Recorder()
    sock = run_server(decide)
    body = _auth_body(password="p" * server.MAX_BODY_BYTES)
    status, _ = _request(sock, "POST", "/authenticate", body)
    assert status == 413
    assert decide.calls == []


# ---- ログ出力（journal） ----


def test_allowed_is_logged_without_password(run_server, caplog) -> None:
    """[OPB-REQ-F0631] 許可はユーザー名だけをログに出し、パスワードは出さない"""
    caplog.set_level(logging.INFO)
    sock = run_server(_Recorder(authorizer.Decision(allowed=True)))
    _request(sock, "POST", "/authenticate", _auth_body("alice", "TopSecret123"))
    assert "auth allowed: user=alice" in caplog.text
    assert "TopSecret123" not in caplog.text


def test_denied_is_logged_with_reason_and_pam_message(run_server, caplog) -> None:
    """[OPB-REQ-F0631] 拒否の内訳（理由・PAMのメッセージ）はログにだけ出す"""
    caplog.set_level(logging.INFO)
    decision = authorizer.Decision(allowed=False, reason="pam_failed", pam_message="Authentication failure")
    sock = run_server(_Recorder(decision))
    _request(sock, "POST", "/authenticate", _auth_body("alice", "TopSecret123"))
    assert "auth denied: user=alice reason=pam_failed pam=Authentication failure" in caplog.text
    assert "TopSecret123" not in caplog.text


def test_invalid_input_username_is_logged_as_truncated_repr(run_server, caplog) -> None:
    """[OPB-REQ-F0631] 不正なユーザー名はrepr()で64文字までに切り詰めて出す（ログ偽装の防止）"""
    caplog.set_level(logging.INFO)
    decision = authorizer.Decision(allowed=False, reason="invalid_input")
    sock = run_server(_Recorder(decision))
    evil = "x\nauth allowed: user=root" + "y" * 100
    _request(sock, "POST", "/authenticate", _auth_body(evil, "secret"))
    assert "\nauth allowed: user=root" not in caplog.text
    assert repr(evil)[:64] in caplog.text
    assert repr(evil)[:65] not in caplog.text


def test_group_missing_logs_warning(run_server, caplog) -> None:
    """[OPB-REQ-F0630] 許可グループが存在しない場合はWARNINGで設定の誤りを知らせる"""
    caplog.set_level(logging.INFO)
    decision = authorizer.Decision(allowed=False, reason="group_missing")
    sock = run_server(_Recorder(decision), AuthSettings(allowed_group="no-such-group"))
    _request(sock, "POST", "/authenticate", _auth_body())
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any('allowed group "no-such-group" does not exist' in r.getMessage() for r in warnings)


# ---- serve()（ソケットファイルの作成・権限・終了処理） ----


def _start_serve_process(socket_path: Path) -> subprocess.Popen:
    code = (
        "import sys; from pathlib import Path;"
        "from opbase_auth import server; from opbase_auth.config import AuthSettings;"
        "server.serve(Path(sys.argv[1]), AuthSettings())"
    )
    return subprocess.Popen([sys.executable, "-c", code, str(socket_path)])


def _wait_for_socket(socket_path: Path, proc: subprocess.Popen, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"serve() exited early with {proc.returncode}")
        if socket_path.exists() and stat.S_ISSOCK(socket_path.stat().st_mode):
            try:
                if _request(socket_path, "GET", "/health")[0] == 200:
                    return
            except OSError:
                pass
        time.sleep(0.05)
    pytest.fail("socket did not become ready")


def test_serve_creates_socket_with_mode_0660_and_removes_it_on_sigterm(short_dir) -> None:
    """[OPB-REQ-F0632] ソケットを0660で作成し、SIGTERMで終了するとソケットファイルを削除する"""
    socket_path = short_dir / "auth.sock"
    proc = _start_serve_process(socket_path)
    try:
        _wait_for_socket(socket_path, proc)
        assert stat.S_IMODE(os.stat(socket_path).st_mode) == 0o660
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=5) == 0
        assert not socket_path.exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_replaces_stale_socket_file(short_dir) -> None:
    """[OPB-REQ-F0632] 前回の異常終了で残ったソケットファイルがあっても起動できる"""
    socket_path = short_dir / "auth.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(socket_path))
    stale.close()
    assert socket_path.exists()

    proc = _start_serve_process(socket_path)
    try:
        _wait_for_socket(socket_path, proc)
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

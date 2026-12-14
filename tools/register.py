"""opbase側: エージェント登録ネゴシエーションツール

`opbase.cnf`と`agent/agent.conf`の間で一致させる必要がある設定値（共有シークレット・
`OPBASE_URL`・ホスト識別子）を、利用者が手作業で両方のファイルへ書き写す負担を軽減するための
一時HTTP待ち受けツール。`docker compose`に依存せず、標準ライブラリのみで動作する
（`develop/docs/1H-DESIGN-agent-setup-negotiation.md`参照）。

対応要件: OPB-REQ-F0901〜OPB-REQ-F0909

使い方:
    python3 tools/register.py [--listen-host 0.0.0.0] [--listen-port 38380]
        [--port 80] [--opbase-url <url>] [--cnf ./opbase.cnf]
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Callable

#: 一時HTTP待ち受けの既定ポート（1H-DESIGN 3節「CLIオプション」参照）
DEFAULT_LISTEN_PORT = 38380
#: 一時HTTP待ち受けの既定bindアドレス
DEFAULT_LISTEN_HOST = "0.0.0.0"
#: 算出するOPBASE_URLの既定ポート（F0905、ws既定ポート）
DEFAULT_OPBASE_URL_PORT = 80
#: OPBASE_URLの固定内部パス（F0905）
WS_PATH = "/ws/agent"


class RegisterError(RuntimeError):
    """登録処理そのものの失敗（不正なリクエスト等）"""


class RegistrationDeclined(RegisterError):
    """利用者が承認プロンプトで却下した（F0904）"""


def upsert_conf_value(text: str, key: str, value: str) -> str:
    """`KEY=VALUE`形式のテキストに対し、`^{key}=`に一致する行を`value`で置換する。
    一致する行が無ければ末尾に追記する（既存のコメント・他の行は変更しない）。"""
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    new_line = f"{key}={value}"
    if pattern.search(text):
        return pattern.sub(new_line, text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + new_line + "\n"


def read_conf_value(text: str, key: str) -> str | None:
    """`^{key}=`に一致する行の値。無い・空文字なら`None`を返す。"""
    pattern = re.compile(rf"^{re.escape(key)}=(.*)$", re.MULTILINE)
    match = pattern.search(text)
    if match is None:
        return None
    return match.group(1) or None


def generate_shared_secret() -> str:
    """`secrets.token_hex(32)`を返す（F0906の新規生成時）。"""
    return secrets.token_hex(32)


def compute_opbase_url(
    host: str,
    *,
    port: int = DEFAULT_OPBASE_URL_PORT,
    relative_url_root: str | None = None,
) -> str:
    """`ws://<host>[:<port>]<relative_url_root or ''>/ws/agent`を返す。
    `port`が80の場合は`:<port>`部分を省略する（F0905）。"""
    port_part = "" if port == DEFAULT_OPBASE_URL_PORT else f":{port}"
    root_part = relative_url_root or ""
    return f"ws://{host}{port_part}{root_part}{WS_PATH}"


def load_or_init_cnf_text(cnf_path: Path, sample_path: Path) -> str:
    """`cnf_path`が存在すればその内容、無ければ`sample_path`の内容を返す
    （ファイルへはまだ書き込まない、F0901）。"""
    if cnf_path.exists():
        return cnf_path.read_text(encoding="utf-8")
    return sample_path.read_text(encoding="utf-8")


def write_text_atomic(path: Path, text: str) -> None:
    """同じディレクトリの一時ファイルへ書いてから`os.replace()`で原子的に置換する。"""
    tmp_path = path.with_name(f".{path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


class RegistrationService:
    """HTTPサーバ層を持たない、承認・算出・書き込みのロジック本体
    （単体テスト容易性のための分離、1H-DESIGN 5.1節参照）。"""

    def __init__(
        self,
        cnf_path: Path,
        sample_path: Path,
        *,
        port_override: int | None = None,
        opbase_url_override: str | None = None,
    ) -> None:
        self.cnf_path = cnf_path
        self.sample_path = sample_path
        self.port_override = port_override
        self.opbase_url_override = opbase_url_override

    def handle(
        self,
        hostname: str,
        remote_host: str,
        *,
        confirm: Callable[[str, str], bool],
    ) -> dict:
        """`confirm(hostname, remote_host)`を呼び、`False`なら`RegistrationDeclined`を
        送出する（`opbase.cnf`は変更しない）。`True`なら共有シークレット（既存値の再利用、
        または新規生成）・`OPBASE_URL`（`opbase_url_override`優先、無ければ
        `compute_opbase_url(remote_host, ...)`）を算出し、`opbase.cnf`へ共有シークレットを
        反映してから`{"shared_secret": str, "opbase_url": str, "generated_new_secret": bool}`
        を返す。"""
        if not confirm(hostname, remote_host):
            raise RegistrationDeclined(f"registration declined for host {hostname!r}")

        cnf_text = load_or_init_cnf_text(self.cnf_path, self.sample_path)
        existing_secret = read_conf_value(cnf_text, "OPBASE_AGENT_SHARED_SECRET")
        generated_new_secret = existing_secret is None
        shared_secret = existing_secret or generate_shared_secret()

        if self.opbase_url_override:
            opbase_url = self.opbase_url_override
        else:
            relative_url_root = read_conf_value(cnf_text, "OPBASE_RELATIVE_URL_ROOT")
            port = DEFAULT_OPBASE_URL_PORT if self.port_override is None else self.port_override
            opbase_url = compute_opbase_url(remote_host, port=port, relative_url_root=relative_url_root)

        new_cnf_text = upsert_conf_value(cnf_text, "OPBASE_AGENT_SHARED_SECRET", shared_secret)
        write_text_atomic(self.cnf_path, new_cnf_text)

        return {
            "shared_secret": shared_secret,
            "opbase_url": opbase_url,
            "generated_new_secret": generated_new_secret,
        }


def parse_register_body(raw: bytes) -> str:
    """JSON `{"hostname": str}` から`hostname`を取り出して返す。
    不正なJSON・`hostname`欠落・空文字の場合は`RegisterError`を送出する。"""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RegisterError(f"invalid JSON body: {exc}") from exc
    if not isinstance(data, dict):
        raise RegisterError("request body must be a JSON object")
    hostname = data.get("hostname")
    if not isinstance(hostname, str) or not hostname:
        raise RegisterError("hostname is required")
    return hostname


def confirm_registration(
    hostname: str,
    remote_host: str,
    *,
    input_func: Callable[[str], str] = input,
) -> bool:
    """承認プロンプトを表示し、入力が`y`または`Y`の場合のみ`True`を返す（F0904）。"""
    answer = input_func(
        f"opbase-agentからの接続: hostname={hostname} 接続元={remote_host}\n"
        "このホストを登録しますか? [y/N]: "
    )
    return answer.strip().lower() == "y"


class _RegistrationHTTPServer(http.server.HTTPServer):
    """`service`・`confirm`・`done`（正当な登録1件を処理したら`True`）を保持するサーバ。"""

    service: RegistrationService
    confirm: Callable[[str, str], bool]
    done: bool = False


class _RegisterRequestHandler(http.server.BaseHTTPRequestHandler):
    server: _RegistrationHTTPServer

    def _respond(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandlerの命名規則
        self._respond(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandlerの命名規則
        """パスが`/register`以外、または本文が不正なら404/400を返し`self.server.done`は
        変更しない（F0902、ノイズで1件分を消費しない）。正当なリクエストなら
        `self.connection.getsockname()[0]`をremote_hostとして
        `self.server.service.handle(...)`を呼び、結果を200/403として返してから
        `self.server.done = True`にする。"""
        if self.path != "/register":
            self._respond(404, {"error": "not found"})
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b""
        try:
            hostname = parse_register_body(raw)
        except RegisterError as exc:
            self._respond(400, {"error": str(exc)})
            return

        remote_host = self.connection.getsockname()[0]
        try:
            result = self.server.service.handle(hostname, remote_host, confirm=self.server.confirm)
        except RegistrationDeclined as exc:
            self._respond(403, {"error": str(exc)})
            self.server.done = True
            return

        self._respond(200, {
            "shared_secret": result["shared_secret"],
            "opbase_url": result["opbase_url"],
        })
        self.server.done = True

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        sys.stderr.write(f"{self.address_string()} - {format % args}\n")


def serve_one_registration(server: _RegistrationHTTPServer) -> None:
    """`server.done`が`True`になるまで`server.handle_request()`をループする（F0902）。"""
    while not server.done:
        server.handle_request()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="opbase-agent registration tool")
    parser.add_argument("--listen-host", default=DEFAULT_LISTEN_HOST)
    parser.add_argument("--listen-port", type=int, default=DEFAULT_LISTEN_PORT)
    parser.add_argument("--port", type=int, default=DEFAULT_OPBASE_URL_PORT)
    parser.add_argument("--opbase-url", default=None)
    parser.add_argument("--cnf", default="./opbase.cnf")
    args = parser.parse_args(argv)

    cnf_path = Path(args.cnf)
    sample_path = cnf_path.parent / f"{cnf_path.name}.sample"
    service = RegistrationService(
        cnf_path, sample_path,
        port_override=args.port,
        opbase_url_override=args.opbase_url,
    )

    try:
        httpd = _RegistrationHTTPServer((args.listen_host, args.listen_port), _RegisterRequestHandler)
    except OSError as exc:
        print(
            f"listen port {args.listen_port} is already in use: {exc}",
            file=sys.stderr,
        )
        return 1

    httpd.service = service
    httpd.confirm = confirm_registration
    httpd.done = False

    print(f"Listening on {args.listen_host}:{args.listen_port} for a single opbase-agent registration...")
    try:
        serve_one_registration(httpd)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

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
import select
import socket
import stat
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
    一致する行が無ければ、コメントアウトされた記入欄（`^#\\s*{key}=`に一致する最初の行）を
    置換し、それも無ければ末尾に追記する（置換対象の行以外のコメント・他の行は変更しない）。"""
    new_line = f"{key}={value}"
    for pattern in (
        re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE),
        # .sampleの記入欄としてコメントアウトされた行（例: `# KEY=`・`# KEY=既定値`）
        re.compile(rf"^#\s*{re.escape(key)}=.*$", re.MULTILINE),
    ):
        if pattern.search(text):
            # 置換文字列中の`\`等を後方参照として解釈させないよう、関数で置換する
            return pattern.sub(lambda _m: new_line, text, count=1)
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
    """同じディレクトリの一時ファイル（パーミッション600で作成）へ書き、`path`が既に
    あればそのモード・所有者（変更できる場合のみ）を一時ファイルへ設定してから
    `os.replace()`で原子的に置換する。`path`が無ければパーミッション600のまま置換する。"""
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        original = path.stat()
    except FileNotFoundError:
        original = None
    # 共有シークレットを含むため、書き込み途中も他ユーザーから読めないよう600で作成する
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)  # 前回の異常終了で残った一時ファイルのモードも確実に600にする
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if original is not None:
            try:
                os.chown(tmp_path, original.st_uid, original.st_gid)
            except PermissionError:
                pass  # 所有者を変更する権限が無い場合は実行ユーザーのままとする
            os.chmod(tmp_path, stat.S_IMODE(original.st_mode))
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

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
        relative_url_root_override: str | None = None,
    ) -> None:
        self.cnf_path = cnf_path
        self.sample_path = sample_path
        self.port_override = port_override
        self.opbase_url_override = opbase_url_override
        self.relative_url_root_override = relative_url_root_override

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

        cnf_existed = self.cnf_path.exists()
        cnf_text = load_or_init_cnf_text(self.cnf_path, self.sample_path)
        existing_secret = read_conf_value(cnf_text, "OPBASE_AGENT_SHARED_SECRET")
        generated_new_secret = existing_secret is None
        shared_secret = existing_secret or generate_shared_secret()

        existing_root = read_conf_value(cnf_text, "OPBASE_RELATIVE_URL_ROOT")
        relative_url_root = self.relative_url_root_override or existing_root
        if self.opbase_url_override:
            opbase_url = self.opbase_url_override
        else:
            port = DEFAULT_OPBASE_URL_PORT if self.port_override is None else self.port_override
            opbase_url = compute_opbase_url(remote_host, port=port, relative_url_root=relative_url_root)

        new_cnf_text = upsert_conf_value(cnf_text, "OPBASE_AGENT_SHARED_SECRET", shared_secret)
        relative_url_root_change = None
        if self.relative_url_root_override:
            # opbase本体とagentが同じサブパスを参照するよう、opbase.cnfへも書き込む
            if existing_root is None:
                relative_url_root_change = "added"
            elif existing_root == self.relative_url_root_override:
                relative_url_root_change = "unchanged"
            else:
                relative_url_root_change = "updated"
            new_cnf_text = upsert_conf_value(
                new_cnf_text, "OPBASE_RELATIVE_URL_ROOT", self.relative_url_root_override
            )
        write_text_atomic(self.cnf_path, new_cnf_text)

        return {
            "shared_secret": shared_secret,
            "opbase_url": opbase_url,
            "generated_new_secret": generated_new_secret,
            "cnf_existed": cnf_existed,
            "relative_url_root": self.relative_url_root_override,
            "relative_url_root_change": relative_url_root_change,
        }


def validate_relative_url_root(value: str) -> str:
    """`/`で始まり`/`で終わらない値ならそのまま返す。違反する場合は`RegisterError`を送出する
    （app/backendの`OPBASE_RELATIVE_URL_ROOT`の起動時検証と同じ規則。独立スクリプトのため複製）。"""
    if not value.startswith("/"):
        raise RegisterError(f"--relative-url-root must start with '/': {value!r}")
    if value.endswith("/"):
        raise RegisterError(f"--relative-url-root must not end with '/': {value!r}")
    return value


def format_registration_summary(hostname: str, remote_host: str, cnf_path: Path, result: dict) -> str:
    """登録完了時の表示内容を返す。登録したホスト（hostname・接続元）、`cnf_path`の絶対パスと
    共有シークレットの扱い、agentへ通知した`OPBASE_URL`を含む。`generated_new_secret`かつ
    `cnf_existed`なら`docker compose up -d`の実行の案内を加える。共有シークレットの値は
    含めない。"""
    if result["generated_new_secret"]:
        secret_line = "新規生成して書き込み"
    else:
        secret_line = "変更なし（既存の値をagentへ通知）"
    lines = [
        f"登録しました: hostname={hostname} 接続元={remote_host}",
        f"  {cnf_path.resolve()}",
        f"    OPBASE_AGENT_SHARED_SECRET: {secret_line}",
    ]
    root_change = result.get("relative_url_root_change")
    if root_change is not None:
        lines.append(f"    OPBASE_RELATIVE_URL_ROOT: {result['relative_url_root']}（{_CHANGE_LABELS[root_change]}）")
    lines.append(f"  agentへ通知したOPBASE_URL: {result['opbase_url']}")
    lines.extend(_restart_guide_lines(result))
    return "\n".join(lines)


def _restart_guide_lines(result: dict) -> list[str]:
    """稼働中のopbaseへ新しい共有シークレットを反映するための案内（1H-DESIGN C節4.）。
    稼働中かどうかは問い合わせず、書き込み前に`opbase.cnf`が存在したかで判定する。"""
    if not result["cnf_existed"]:
        return []
    if result["generated_new_secret"]:
        return ["新しい共有シークレットを有効にするには、opbaseのディレクトリで `docker compose up -d` を実行してください。"]
    if result.get("relative_url_root_change") in ("added", "updated"):
        return ["OPBASE_RELATIVE_URL_ROOTの変更を有効にするには、opbaseのディレクトリで `docker compose up -d` を実行してください。"]
    return []


_CHANGE_LABELS = {"unchanged": "変更なし", "updated": "更新", "added": "追加"}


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


def peer_disconnected(sock: socket.socket) -> bool:
    """相手（agent側）が既に切断しているかをブロックせずに判定する。`select`で即時に
    読み取り可能、かつ`recv(1, MSG_PEEK)`が空（FIN受信済み）、または
    `ConnectionResetError`なら`True`。"""
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        if not readable:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except (ConnectionResetError, BrokenPipeError):
        return True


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
        `self.server.service.handle(...)`を呼び、戻った時点（承認・却下とも）で
        `self.server.done = True`にしてから結果を200/403として返す。agent側が既に切断して
        いた場合（`peer_disconnected`、または送信時の`BrokenPipeError`・`ConnectionResetError`）は
        送信を諦め、承認時は`opbase.cnf`への書き込み完了と再実行の案内、却下時は却下済みである
        旨をstdoutへ表示する（例外は送出しない）。"""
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

        # 正当な登録リクエストは、アクセスログの代わりに登録結果を表示する
        self._registration_request = True
        remote_host = self.connection.getsockname()[0]
        try:
            result = self.server.service.handle(hostname, remote_host, confirm=self.server.confirm)
        except RegistrationDeclined as exc:
            # 1件を処理し終えたので、応答の成否にかかわらず終了を確定させる（F0902）
            self.server.done = True
            if self._try_respond(403, {"error": str(exc)}):
                print("登録を却下しました。opbase.cnfは変更していません。")
            else:
                print(
                    "登録を却下しました。opbase.cnfは変更していません"
                    "（agent側は既に切断していたため、応答は送信していません）。"
                )
            return

        self.server.done = True
        delivered = not peer_disconnected(self.connection) and self._try_respond(200, {
            "shared_secret": result["shared_secret"],
            "opbase_url": result["opbase_url"],
        })
        if delivered:
            print(format_registration_summary(hostname, remote_host, self.server.service.cnf_path, result))
        else:
            print(
                "opbase.cnfへの書き込みは完了しましたが、agent側への応答に失敗しました。"
                "必要に応じて再実行してください。"
            )
            for line in _restart_guide_lines(result):
                print(line)

    def _try_respond(self, status: int, body: dict) -> bool:
        """`_respond`を試み、agent側の切断による送信失敗なら`False`を返す。送信できなかった
        応答を`BaseHTTPRequestHandler`が後処理で再送しようとしないよう、接続を閉じる扱いにする。"""
        try:
            self._respond(status, body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return False
        return True

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """正当な登録リクエストのアクセスログは出さない（登録結果の表示で代える）。404/400で
        無視するリクエストは、想定外の接続に気づけるよう従来どおり出す。"""
        if getattr(self, "_registration_request", False):
            return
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
    parser.add_argument("--relative-url-root", default=None)
    parser.add_argument("--cnf", default="./opbase.cnf")
    args = parser.parse_args(argv)

    if args.relative_url_root is not None:
        try:
            validate_relative_url_root(args.relative_url_root)
        except RegisterError as exc:
            print(f"{exc}（OPBASE_RELATIVE_URL_ROOTと同じく、/で始まり/で終わらない値を指定してください）", file=sys.stderr)
            return 1
    cnf_path = Path(args.cnf)
    sample_path = cnf_path.parent / f"{cnf_path.name}.sample"
    service = RegistrationService(
        cnf_path, sample_path,
        port_override=args.port,
        opbase_url_override=args.opbase_url,
        relative_url_root_override=args.relative_url_root,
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

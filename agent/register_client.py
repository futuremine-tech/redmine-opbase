"""agent側: エージェント登録ネゴシエーションクライアント

`agent/install.sh`から呼び出され、opbase側の登録ツール（`tools/register.py`）へ
`POST /register`を送り、返ってきた共有シークレット・`OPBASE_URL`を`agent.conf`へ反映する。
`opbase_agent`パッケージ（`src/opbase_agent/`）には依存しない単体スクリプト
（`install.sh`がPythonを選択した直後、venv構築前から実行できるようにするため）。
標準ライブラリのみで動作する（`develop/docs/1H-DESIGN-agent-setup-negotiation.md`参照）。

対応要件: OPB-REQ-F0903, OPB-REQ-F0905, OPB-REQ-F0906, OPB-REQ-F0908

使い方:
    python3 register_client.py --target <host>:<port> --config /etc/opbase-agent/agent.conf
        [--hostname-override <name>]
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import stat
import sys
from pathlib import Path

#: opbase側登録ツールへのTCP接続確立のタイムアウト（秒）
CONNECT_TIMEOUT_SECONDS = 10.0
#: 接続後、承認・却下の応答を受け取るまでのタイムアウト（秒）。登録ツールは人間の承認
#: （F0904）が終わるまで応答しないため、承認操作に要する時間を見込んだ長さにする
APPROVAL_TIMEOUT_SECONDS = 120.0


class RegisterClientError(RuntimeError):
    """登録処理そのものの失敗"""


class RegistrationDeclined(RegisterClientError):
    """opbase側の操作者が承認プロンプトで却下した（F0904）"""


class ConnectionFailed(RegisterClientError):
    """opbase側の登録ツールへ到達できなかった（接続不可・タイムアウト）"""


class ApprovalTimedOut(RegisterClientError):
    """接続後、承認・却下の応答を待つ間にタイムアウトした"""


def upsert_conf_value(text: str, key: str, value: str) -> str:
    """`tools/register.py`の同名関数と同じロジック（独立スクリプトのため複製、
    1H-DESIGN 2節参照）。`^{key}=`に一致する行を`value`で置換する。無ければ、コメントアウト
    された記入欄（`^#\\s*{key}=`に一致する最初の行）を置換し、それも無ければ末尾に追記する。"""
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


def resolve_hostname(conf_text: str, override: str | None) -> str:
    """`override`が指定されていればそれを使う。無ければ`conf_text`の
    `OPBASE_AGENT_HOSTNAME_OVERRIDE`、どちらも無ければ`socket.gethostname()`を返す
    （`agent/src/opbase_agent/config.py`の`resolve_hostname()`と同じ考え方。本関数は同
    パッケージに依存しない独立実装であり、`config.py`側は変更しない）。"""
    if override:
        return override
    conf_override = read_conf_value(conf_text, "OPBASE_AGENT_HOSTNAME_OVERRIDE")
    if conf_override:
        return conf_override
    return socket.gethostname()


def request_registration(
    target: str,
    hostname: str,
    *,
    connect_timeout: float = CONNECT_TIMEOUT_SECONDS,
    approval_timeout: float = APPROVAL_TIMEOUT_SECONDS,
) -> dict:
    """`POST http://<target>/register` に`{"hostname": hostname}`を送る。200なら
    `{"shared_secret": str, "opbase_url": str}`を返す。

    TCP接続の確立は`connect_timeout`、接続後の応答待ち（opbase側の承認待ち）は
    `approval_timeout`で打ち切る（`urllib.request`は単一のタイムアウトしか指定できないため、
    `http.client`で接続した後にソケットのタイムアウトを切り替える）。403は
    `RegistrationDeclined`、接続確立までの失敗・タイムアウトおよび想定外のHTTPステータスは
    `ConnectionFailed`、接続後の応答待ちのタイムアウトは`ApprovalTimedOut`を送出する。"""
    body = json.dumps({"hostname": hostname}).encode("utf-8")
    conn = http.client.HTTPConnection(target, timeout=connect_timeout)
    try:
        try:
            conn.connect()
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            raise ConnectionFailed(f"could not reach opbase host {target!r}: {exc}") from exc

        conn.sock.settimeout(approval_timeout)
        try:
            conn.request("POST", "/register", body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            payload = response.read()
        except TimeoutError as exc:
            raise ApprovalTimedOut(
                f"no response from opbase host {target!r} within {approval_timeout:g} seconds"
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise ConnectionFailed(f"connection to opbase host {target!r} failed: {exc}") from exc
    finally:
        conn.close()

    if response.status == 200:
        return json.loads(payload.decode("utf-8"))
    if response.status == 403:
        raise RegistrationDeclined(f"registration declined by opbase host {target!r}")
    raise ConnectionFailed(f"unexpected response from opbase host {target!r}: HTTP {response.status}")


def write_text_atomic(path: Path, text: str) -> None:
    """`tools/register.py`の同名関数と同じロジック（独立スクリプトのため複製、1H-DESIGN 2節参照）。
    同じディレクトリの一時ファイル（パーミッション600で作成）へ書き、`path`が既にあれば
    そのモード・所有者（変更できる場合のみ）を一時ファイルへ設定してから`os.replace()`で
    原子的に置換する。`path`が無ければパーミッション600のまま置換する。"""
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


def apply_result(
    conf_path: Path,
    sample_path: Path,
    *,
    shared_secret: str,
    opbase_url: str,
    hostname_override: str | None,
) -> dict:
    """`agent.conf`へ`OPBASE_URL`・`OPBASE_AGENT_SHARED_SECRET`
    （`hostname_override`指定時は`OPBASE_AGENT_HOSTNAME_OVERRIDE`も）を反映する。
    ファイルが無ければ`sample_path`の内容を初期値として書き込む。

    `{"created": bool, "changes": {キー: "unchanged" | "updated" | "added"}}`を返す。
    書き込み前の値が無い・空なら`"added"`、同じ値なら`"unchanged"`、異なる値なら`"updated"`。"""
    created = not conf_path.exists()
    if created:
        text = sample_path.read_text(encoding="utf-8")
    else:
        text = conf_path.read_text(encoding="utf-8")
    values = {"OPBASE_URL": opbase_url, "OPBASE_AGENT_SHARED_SECRET": shared_secret}
    if hostname_override:
        values["OPBASE_AGENT_HOSTNAME_OVERRIDE"] = hostname_override
    changes: dict[str, str] = {}
    for key, value in values.items():
        old = read_conf_value(text, key)
        if old is None:
            changes[key] = "added"
        elif old == value:
            changes[key] = "unchanged"
        else:
            changes[key] = "updated"
        text = upsert_conf_value(text, key, value)
    write_text_atomic(conf_path, text)
    return {"created": created, "changes": changes}


_CHANGE_LABELS = {"unchanged": "変更なし", "updated": "更新", "added": "追加"}


def format_result_message(
    conf_path: Path,
    report: dict,
    *,
    opbase_url: str,
    hostname_override: str | None,
) -> str:
    """登録完了時の表示内容を返す。1行目は`agent.conf`のパスと作成・更新の別、続けて
    書き込んだ各キーの変化（変更なし／更新／追加）。共有シークレットの値は含めない。"""
    changes = report["changes"]
    action = "作成しました" if report["created"] else "更新しました"
    lines = [
        f"登録しました: {conf_path} を{action}",
        f"  OPBASE_URL: {opbase_url}（{_CHANGE_LABELS[changes['OPBASE_URL']]}）",
        f"  OPBASE_AGENT_SHARED_SECRET: {_CHANGE_LABELS[changes['OPBASE_AGENT_SHARED_SECRET']]}",
    ]
    if hostname_override:
        label = _CHANGE_LABELS[changes["OPBASE_AGENT_HOSTNAME_OVERRIDE"]]
        lines.append(f"  OPBASE_AGENT_HOSTNAME_OVERRIDE: {hostname_override}（{label}）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="opbase-agent registration client")
    parser.add_argument("--target", required=True, help="opbase側登録ツールの<host>:<port>")
    parser.add_argument("--config", required=True, help="agent.confのパス")
    parser.add_argument("--hostname-override", default=None)
    args = parser.parse_args(argv)

    conf_path = Path(args.config)
    sample_path = conf_path.parent / f"{conf_path.name}.sample"
    if conf_path.exists():
        conf_text = conf_path.read_text(encoding="utf-8")
    elif sample_path.exists():
        conf_text = sample_path.read_text(encoding="utf-8")
    else:
        conf_text = ""
    hostname = resolve_hostname(conf_text, args.hostname_override)

    try:
        result = request_registration(args.target, hostname)
    except RegistrationDeclined:
        print("opbase側で登録が却下されました。agent.confは変更していません。", file=sys.stderr)
        return 1
    except ConnectionFailed as exc:
        print(f"opbase側の登録ツールに接続できませんでした（{exc}）。", file=sys.stderr)
        return 1
    except ApprovalTimedOut:
        # 再実行の案内は、続けてinstall.shが表示する失敗時のメッセージに任せる
        print(
            f"承認待ちがタイムアウトしました（{APPROVAL_TIMEOUT_SECONDS:g}秒）。opbase側で既に"
            "承認・保存されている可能性がありますが、このホストには反映されていません。",
            file=sys.stderr,
        )
        return 1

    report = apply_result(
        conf_path,
        sample_path,
        shared_secret=result["shared_secret"],
        opbase_url=result["opbase_url"],
        hostname_override=args.hostname_override,
    )
    print(format_result_message(
        conf_path, report, opbase_url=result["opbase_url"], hostname_override=args.hostname_override,
    ))
    return 0


if __name__ == "__main__":
    sys.exit(main())

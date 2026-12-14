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

STEP3（テストRED）時点のスタブ: 各関数はシグネチャのみで、本体は`NotImplementedError`を
送出する。STEP4（実装）で中身を実装する。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

#: opbase側登録ツールへの接続タイムアウト（秒）
DEFAULT_TIMEOUT_SECONDS = 10.0


class RegisterClientError(RuntimeError):
    """登録処理そのものの失敗"""


class RegistrationDeclined(RegisterClientError):
    """opbase側の操作者が承認プロンプトで却下した（F0904）"""


class ConnectionFailed(RegisterClientError):
    """opbase側の登録ツールへ到達できなかった（接続不可・タイムアウト）"""


def upsert_conf_value(text: str, key: str, value: str) -> str:
    """`tools/register.py`の同名関数と同じロジック（独立スクリプトのため複製、
    1H-DESIGN 2節参照）。`^{key}=`に一致する行を`value`で置換する。無ければ末尾に追記する。"""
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


def request_registration(target: str, hostname: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    """`POST http://<target>/register` に`{"hostname": hostname}`を送る。200なら
    `{"shared_secret": str, "opbase_url": str}`を返す。403は`RegistrationDeclined`、
    接続不可・タイムアウトは`ConnectionFailed`を送出する。"""
    url = f"http://{target}/register"
    body = json.dumps({"hostname": hostname}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise RegistrationDeclined(f"registration declined by opbase host {target!r}") from exc
        raise ConnectionFailed(f"unexpected response from opbase host {target!r}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ConnectionFailed(f"could not reach opbase host {target!r}: {exc}") from exc


def apply_result(
    conf_path: Path,
    sample_path: Path,
    *,
    shared_secret: str,
    opbase_url: str,
    hostname_override: str | None,
) -> None:
    """`agent.conf`へ`OPBASE_URL`・`OPBASE_AGENT_SHARED_SECRET`
    （`hostname_override`指定時は`OPBASE_AGENT_HOSTNAME_OVERRIDE`も）を反映する。
    ファイルが無ければ`sample_path`の内容を初期値として書き込む。"""
    if conf_path.exists():
        text = conf_path.read_text(encoding="utf-8")
    else:
        text = sample_path.read_text(encoding="utf-8")
    text = upsert_conf_value(text, "OPBASE_URL", opbase_url)
    text = upsert_conf_value(text, "OPBASE_AGENT_SHARED_SECRET", shared_secret)
    if hostname_override:
        text = upsert_conf_value(text, "OPBASE_AGENT_HOSTNAME_OVERRIDE", hostname_override)
    tmp_path = conf_path.with_name(f".{conf_path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, conf_path)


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
    except RegistrationDeclined as exc:
        print(f"registration declined: {exc}", file=sys.stderr)
        return 1
    except ConnectionFailed as exc:
        print(f"registration failed: {exc}", file=sys.stderr)
        return 1

    apply_result(
        conf_path,
        sample_path,
        shared_secret=result["shared_secret"],
        opbase_url=result["opbase_url"],
        hostname_override=args.hostname_override,
    )
    print(f"registration succeeded: OPBASE_URL={result['opbase_url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""auth.conf の読み込み（1I-DESIGN-pam-authentication.md 3節「設定ファイル」・5.1節）

`agent.conf`と同じ`KEY=VALUE`形式。ファイルが無い場合・値が空の場合は既定値を使う。

対応要件: OPB-REQ-F0630, OPB-REQ-F0632
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("/etc/opbase-agent/auth.conf")
DEFAULT_ALLOWED_GROUP = "opbase-admin"
# backend（appコンテナ）へはディレクトリ`/run/opbase-auth`ごとバインドマウントする
SOCKET_PATH = Path("/run/opbase-auth/auth.sock")


@dataclass(frozen=True)
class AuthSettings:
    allowed_group: str = DEFAULT_ALLOWED_GROUP


def load(path: Path = DEFAULT_CONFIG_PATH) -> AuthSettings:
    values: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    except FileNotFoundError:
        pass

    return AuthSettings(
        allowed_group=values.get("OPBASE_AUTH_ALLOWED_GROUP") or DEFAULT_ALLOWED_GROUP
    )

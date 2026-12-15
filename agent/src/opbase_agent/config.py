"""agent.conf の読み込み(AgentConfig)

`agent.conf`は`KEY=VALUE`形式のシンプルな設定ファイルで、opbaseの接続先URL・共有
シークレット・hostname上書き設定を保持する
(11-DESIGN-registry-and-opbase-agent.md 3節「opbase-agent設定ファイル」参照)。

対応要件: (11-DESIGN-registry-and-opbase-agent.md 3節)
"""
from __future__ import annotations

import socket
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("/etc/opbase-agent/agent.conf")

#: OPBASE_AGENT_BACKUP_DIRの既定値（1G-DESIGN-plugin-management.md 4.2節）
DEFAULT_BACKUP_DIR = "/var/lib/opbase-agent/backup"


class AgentConfigError(ValueError):
    """agent.confの設定値が不正な場合に送出する例外。OPB-REQ-F0622"""


@dataclass(frozen=True)
class AgentSettings:
    opbase_url: str
    shared_secret: str
    hostname_override: str | None = None
    # インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）で新設。
    # OPB-REQ-F0611, F0612
    public_host: str | None = None
    workspace_dir: str | None = None
    # Proxyハブ機能（1D-DESIGN-proxyhub.md、20-DESIGN-INTERNAL.md「内部設計（追加9）」）で
    # 新設。OPB-REQ-F0622。
    apache_publish_dir: str | None = None
    apache_configtest_cmd: str = "apachectl configtest"
    apache_reload_cmd: str = "systemctl reload httpd"
    # #20（新規作成・破棄フローへの公開設定の組み込み、1D-DESIGN-proxyhub.md）で新設。
    # OPB-REQ-F0623, F0709(i)。
    public_scheme: str = "http"
    apache_includes_cmd: str = "apachectl -t -D DUMP_INCLUDES"
    # プラグイン管理（1G-DESIGN-plugin-management.md 7.7節）で新設。反映前のバックアップの
    # 保管領域（システム全体で1世代分）。OPB-REQ-F0816
    backup_dir: str | None = None


def load(path: Path = DEFAULT_CONFIG_PATH) -> AgentSettings:
    """`agent.conf`(KEY=VALUE形式)を読み込みAgentSettingsを返す"""
    values: dict[str, str] = {}
    with open(path, encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()

    hostname_override = values.get("OPBASE_AGENT_HOSTNAME_OVERRIDE") or None
    public_host = values.get("OPBASE_AGENT_PUBLIC_HOST") or None
    workspace_dir = values.get("OPBASE_AGENT_WORKSPACE_DIR") or None

    apache_publish_dir = values.get("OPBASE_AGENT_APACHE_PUBLISH_DIR") or None
    if apache_publish_dir is not None and not apache_publish_dir.startswith("/"):
        raise AgentConfigError(
            "OPBASE_AGENT_APACHE_PUBLISH_DIR must be an absolute path: "
            f"{apache_publish_dir!r}"
        )
    apache_configtest_cmd = (
        values.get("OPBASE_AGENT_APACHE_CONFIGTEST_CMD") or "apachectl configtest"
    )
    apache_reload_cmd = (
        values.get("OPBASE_AGENT_APACHE_RELOAD_CMD") or "systemctl reload httpd"
    )
    apache_includes_cmd = (
        values.get("OPBASE_AGENT_APACHE_INCLUDES_CMD") or "apachectl -t -D DUMP_INCLUDES"
    )

    backup_dir = values.get("OPBASE_AGENT_BACKUP_DIR") or DEFAULT_BACKUP_DIR
    if not backup_dir.startswith("/"):
        raise AgentConfigError(
            f"OPBASE_AGENT_BACKUP_DIR must be an absolute path: {backup_dir!r}"
        )

    public_scheme = values.get("OPBASE_AGENT_PUBLIC_SCHEME") or "http"
    if public_scheme not in ("http", "https"):
        raise AgentConfigError(
            f"OPBASE_AGENT_PUBLIC_SCHEME must be 'http' or 'https': {public_scheme!r}"
        )

    return AgentSettings(
        opbase_url=values["OPBASE_URL"],
        shared_secret=values["OPBASE_AGENT_SHARED_SECRET"],
        hostname_override=hostname_override,
        public_host=public_host,
        workspace_dir=workspace_dir,
        apache_publish_dir=apache_publish_dir,
        apache_configtest_cmd=apache_configtest_cmd,
        apache_reload_cmd=apache_reload_cmd,
        public_scheme=public_scheme,
        apache_includes_cmd=apache_includes_cmd,
        backup_dir=backup_dir,
    )


def ensure_backup_dir(settings: AgentSettings) -> Path:
    """バックアップの保管領域を、存在しなければ権限0700で作成して返す（起動時に呼ぶ）。

    既存の中身（残存バックアップ）は変更しない。権限は既存の場合も0700に揃える。
    """
    backup_dir = Path(settings.backup_dir or DEFAULT_BACKUP_DIR)
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_dir.chmod(0o700)
    return backup_dir


def resolve_hostname(settings: AgentSettings) -> str:
    """OPBASE_AGENT_HOSTNAME_OVERRIDEが設定されていればその値、無ければ
    socket.gethostname()を返す"""
    if settings.hostname_override:
        return settings.hostname_override
    return socket.gethostname()

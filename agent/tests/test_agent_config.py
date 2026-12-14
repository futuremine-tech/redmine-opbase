"""AgentConfig (opbase_agent.config) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    class AgentConfigError(ValueError): ...  # Proxyハブ拡張分で新設

    @dataclass(frozen=True)
    class AgentSettings:
        opbase_url: str
        shared_secret: str
        hostname_override: str | None = None
        public_host: str | None = None       # インスタンス作成機能で新設（2026-08-29）
        workspace_dir: str | None = None      # インスタンス作成機能で新設（2026-08-29）
        apache_publish_dir: str | None = None              # Proxyハブ拡張分で新設
        apache_configtest_cmd: str = "apachectl configtest"  # Proxyハブ拡張分で新設
        apache_reload_cmd: str = "systemctl reload httpd"    # Proxyハブ拡張分で新設
        public_scheme: str = "http"                          # #20で新設
        apache_includes_cmd: str = "apachectl -t -D DUMP_INCLUDES"  # #20で新設

    def load(path: Path = Path("/etc/opbase-agent/agent.conf")) -> AgentSettings: ...
    def resolve_hostname(settings: AgentSettings) -> str: ...

agent.conf は `KEY=VALUE` 形式（11-DESIGN-registry-and-opbase-agent.md 3節「opbase-agent設定
ファイル」参照）で、`OPBASE_URL` / `OPBASE_AGENT_SHARED_SECRET` / 任意の
`OPBASE_AGENT_HOSTNAME_OVERRIDE` を読み込む。

`public_host`/`workspace_dir`はインスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計
（追加6）」#### config.py（opbase-agent側、既存拡張）」参照）で新設。`agent.conf`の
`OPBASE_AGENT_PUBLIC_HOST`/`OPBASE_AGENT_WORKSPACE_DIR`から、既存の`hostname_override`と
同じ`.get(...) or None`パターンで読み込む任意項目。

`apache_publish_dir`/`apache_configtest_cmd`/`apache_reload_cmd`はProxyハブ機能
（1D-DESIGN-proxyhub.md参照）で新設。`agent.conf`の`OPBASE_AGENT_APACHE_PUBLISH_DIR`/
`OPBASE_AGENT_APACHE_CONFIGTEST_CMD`/`OPBASE_AGENT_APACHE_RELOAD_CMD`から読み込む。
コマンド2項目は未設定時に既定値（Rocky Linux等のRHEL系）を使う。
`OPBASE_AGENT_APACHE_PUBLISH_DIR`は、Apache側の`IncludeOptional`が指すディレクトリと一致
している必要があり相対パスでは意味を持たないため、設定されているにもかかわらず`/`始まり
でない場合は`AgentConfigError`を送出して`opbase-agent`の起動を失敗させる
（[OPB-REQ-F0622]、[OPB-REQ-F0623]の既存fail-fast方針に合わせる）。

`public_scheme`/`apache_includes_cmd`は#20（1D-DESIGN-proxyhub.md「5.1」「5.4」参照）で新設。
`OPBASE_AGENT_PUBLIC_SCHEME`は`http`/`https`のいずれかを読み込み、未設定時は`http`とする。
`http`/`https`以外の値が設定されている場合は`AgentConfigError`を送出する（[OPB-REQ-F0623]の
fail-fast方針）。`OPBASE_AGENT_APACHE_INCLUDES_CMD`は`apache_configtest_cmd`等と同じ
`.get(...) or <既定値>`パターンで読み込む。

対応要件: (11-DESIGN-registry-and-opbase-agent.md 3節), OPB-REQ-F0611, F0612, F0622, F0623
"""
from __future__ import annotations

from pathlib import Path

import pytest

from opbase_agent.config import AgentConfigError, AgentSettings, load, resolve_hostname


def test_load_parses_agent_conf_file(tmp_path: Path) -> None:
    """agent.conf(KEY=VALUE形式)からOPBASE_URL/OPBASE_AGENT_SHARED_SECRETを読み込む"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.opbase_url == "wss://opbase.example.com/opbase/ws/agent"
    assert settings.shared_secret == "s3cr3t"
    assert settings.hostname_override is None


def test_load_reads_hostname_override_when_present(tmp_path: Path) -> None:
    """OPBASE_AGENT_HOSTNAME_OVERRIDE行がある場合、hostname_overrideへ反映する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_HOSTNAME_OVERRIDE=custom-hostname\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.hostname_override == "custom-hostname"


def test_resolve_hostname_returns_override_when_set() -> None:
    """OPBASE_AGENT_HOSTNAME_OVERRIDE設定時はその値を返す"""
    settings = AgentSettings(
        opbase_url="wss://opbase.example.com/opbase/ws/agent",
        shared_secret="s3cr3t",
        hostname_override="custom-hostname",
    )
    assert resolve_hostname(settings) == "custom-hostname"


def test_resolve_hostname_falls_back_to_socket_gethostname(monkeypatch) -> None:
    """未設定時はsocket.gethostname()を返す"""
    monkeypatch.setattr("socket.gethostname", lambda: "auto-detected-host")
    settings = AgentSettings(
        opbase_url="wss://opbase.example.com/opbase/ws/agent",
        shared_secret="s3cr3t",
        hostname_override=None,
    )
    assert resolve_hostname(settings) == "auto-detected-host"


## ---- インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ----
## OPB-REQ-F0611, F0612


def test_load_reads_public_host_and_workspace_dir_when_present(tmp_path: Path) -> None:
    """OPB-REQ-F0611, F0612: OPBASE_AGENT_PUBLIC_HOST/OPBASE_AGENT_WORKSPACE_DIR行が
    ある場合、public_host/workspace_dirへ反映する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_PUBLIC_HOST=redmine-host-1.example.com\n"
        "OPBASE_AGENT_WORKSPACE_DIR=/opt/redmine-workspaces\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.public_host == "redmine-host-1.example.com"
    assert settings.workspace_dir == "/opt/redmine-workspaces"


def test_load_leaves_public_host_and_workspace_dir_none_when_absent(tmp_path: Path) -> None:
    """OPB-REQ-F0611, F0612: 未設定の場合はNoneのまま
    （新規作成の対象ホスト選択肢に含めない判定に使われる）"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.public_host is None
    assert settings.workspace_dir is None


## ---- Proxyハブ機能（1D-DESIGN-proxyhub.md）拡張分 ----
## OPB-REQ-F0622


def test_load_reads_apache_publish_settings_when_present(tmp_path: Path) -> None:
    """OPB-REQ-F0622: OPBASE_AGENT_APACHE_PUBLISH_DIR/CONFIGTEST_CMD/RELOAD_CMD行がある
    場合、それぞれの値を反映する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_APACHE_PUBLISH_DIR=/etc/httpd/conf.d/opbase.d\n"
        "OPBASE_AGENT_APACHE_CONFIGTEST_CMD=apache2ctl configtest\n"
        "OPBASE_AGENT_APACHE_RELOAD_CMD=systemctl reload apache2\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.apache_publish_dir == "/etc/httpd/conf.d/opbase.d"
    assert settings.apache_configtest_cmd == "apache2ctl configtest"
    assert settings.apache_reload_cmd == "systemctl reload apache2"


def test_load_leaves_apache_publish_dir_none_and_uses_default_commands_when_absent(
    tmp_path: Path,
) -> None:
    """OPB-REQ-F0622: 未設定の場合、apache_publish_dirはNoneのまま
    （公開設定の自動化を行うかどうかの判断は呼び出し側の責務）、構文検証・reloadコマンドは
    Rocky Linux等のRHEL系(httpd)を既定値として使う"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.apache_publish_dir is None
    assert settings.apache_configtest_cmd == "apachectl configtest"
    assert settings.apache_reload_cmd == "systemctl reload httpd"


def test_load_raises_when_apache_publish_dir_is_relative_path(tmp_path: Path) -> None:
    """OPB-REQ-F0622: Apache側のIncludeOptionalが指すディレクトリと一致している必要が
    あり、相対パスではagentプロセスのカレントディレクトリに依存してしまい意味を持たない
    ため、起動を失敗させ理由を明示する（OPB-REQ-F0623の既存fail-fast方針に合わせる）"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_APACHE_PUBLISH_DIR=opbase.d\n",
        encoding="utf-8",
    )
    with pytest.raises(AgentConfigError):
        load(conf_path)


def test_load_reads_public_scheme_when_present(tmp_path: Path) -> None:
    """OPB-REQ-F0623: OPBASE_AGENT_PUBLIC_SCHEME=https行がある場合、その値を反映する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_PUBLIC_SCHEME=https\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.public_scheme == "https"


def test_load_defaults_public_scheme_to_http_when_absent(tmp_path: Path) -> None:
    """OPB-REQ-F0623: 未設定の場合はhttpとみなす"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.public_scheme == "http"


def test_load_raises_when_public_scheme_is_invalid(tmp_path: Path) -> None:
    """OPB-REQ-F0623: http/https以外の値が設定されている場合、起動を失敗させ理由を明示する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_PUBLIC_SCHEME=ftp\n",
        encoding="utf-8",
    )
    with pytest.raises(AgentConfigError):
        load(conf_path)


def test_load_reads_apache_includes_cmd_when_present(tmp_path: Path) -> None:
    """OPB-REQ-F0709(i): OPBASE_AGENT_APACHE_INCLUDES_CMD行がある場合、その値を反映する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_APACHE_INCLUDES_CMD=apache2ctl -t -D DUMP_INCLUDES\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.apache_includes_cmd == "apache2ctl -t -D DUMP_INCLUDES"


def test_load_defaults_apache_includes_cmd_when_absent(tmp_path: Path) -> None:
    """OPB-REQ-F0709(i): 未設定の場合はRocky Linux等のRHEL系の既定値を使う"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n",
        encoding="utf-8",
    )
    settings = load(conf_path)
    assert settings.apache_includes_cmd == "apachectl -t -D DUMP_INCLUDES"


# ---- プラグイン管理（1G-DESIGN-plugin-management.md 7.7節）: OPBASE_AGENT_BACKUP_DIR ----


def test_load_reads_backup_dir_when_present(tmp_path: Path) -> None:
    """[OPB-REQ-F0816] 正常系: OPBASE_AGENT_BACKUP_DIRの値を反映する"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_BACKUP_DIR=/srv/opbase-backup\n",
        encoding="utf-8",
    )
    assert load(conf_path).backup_dir == "/srv/opbase-backup"


def test_load_defaults_backup_dir_when_absent(tmp_path: Path) -> None:
    """[OPB-REQ-F0816] 正常系: 未設定時は/var/lib/opbase-agent/backup"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n",
        encoding="utf-8",
    )
    assert load(conf_path).backup_dir == "/var/lib/opbase-agent/backup"


def test_load_raises_when_backup_dir_is_relative_path(tmp_path: Path) -> None:
    """[OPB-REQ-F0816] 異常系: 相対パスはagentの起動を失敗させる"""
    conf_path = tmp_path / "agent.conf"
    conf_path.write_text(
        "OPBASE_URL=wss://opbase.example.com/opbase/ws/agent\n"
        "OPBASE_AGENT_SHARED_SECRET=s3cr3t\n"
        "OPBASE_AGENT_BACKUP_DIR=backup\n",
        encoding="utf-8",
    )
    with pytest.raises(AgentConfigError):
        load(conf_path)


def test_ensure_backup_dir_creates_directory_with_mode_0700(tmp_path: Path) -> None:
    """[OPB-REQ-F0816] 正常系: 保管領域が無ければ権限0700で作成する"""
    from opbase_agent.config import ensure_backup_dir

    backup_dir = tmp_path / "var" / "backup"
    settings = AgentSettings(opbase_url="ws://x", shared_secret="s", backup_dir=str(backup_dir))
    assert ensure_backup_dir(settings) == backup_dir
    assert backup_dir.is_dir()
    assert backup_dir.stat().st_mode & 0o777 == 0o700


def test_ensure_backup_dir_keeps_existing_contents(tmp_path: Path) -> None:
    """[OPB-REQ-F0819] 既存の保管領域（残存バックアップ）の中身は変更しない"""
    from opbase_agent.config import ensure_backup_dir

    backup_dir = tmp_path / "backup"
    backup_dir.mkdir(mode=0o755)
    (backup_dir / "metadata.json").write_text("{}", encoding="utf-8")
    settings = AgentSettings(opbase_url="ws://x", shared_secret="s", backup_dir=str(backup_dir))
    ensure_backup_dir(settings)
    assert (backup_dir / "metadata.json").read_text(encoding="utf-8") == "{}"
    assert backup_dir.stat().st_mode & 0o777 == 0o700

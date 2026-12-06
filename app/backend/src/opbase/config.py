"""ConfigLoader: 環境変数の読み込み・検証 (20-DESIGN-INTERNAL.md参照)

primary登録必須（旧OPB-REQ-F0001）の検証は TargetRegistry#validate 側へ移った
（tests/test_target_registry.py参照）ため、本モジュールは master/sub の接続先URLを
持たない。代わりにopbase-agentとのWebSocket認証に必須の OPBASE_AGENT_SHARED_SECRET を
読み込む。

運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分: イベント保持期間・
監視対象プロセス・CPU/メモリ/ディスクしきい値・critical通知用SMTP設定を追加で読み込む
（2026-08-24追加）。

対応要件: OPB-REQ-F0002, OPB-REQ-F0003, OPB-REQ-F0007, OPB-REQ-F0009, OPB-REQ-F0010,
OPB-REQ-F0011, OPB-REQ-F0103, OPB-REQ-F0601, OPB-REQ-F0603
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from opbase.events.thresholds import Thresholds, load_from_env as load_thresholds_from_env

DEFAULT_MONITORED_PROCESSES = ["dockerd", "sshd"]
DEFAULT_EVENT_RETENTION_DAYS = 90
DEFAULT_SMTP_PORT = 587


class ConfigError(ValueError):
    """設定値の検証エラー（未設定・不正形式）。OPB-REQ-F0103, F0601, F0603, F0011"""


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    use_tls: bool
    username: str | None
    password: str | None
    from_address: str
    to_addresses: list[str]


@dataclass(frozen=True)
class Settings:
    relative_url_root: str | None
    agent_shared_secret: str
    event_retention_days: int = DEFAULT_EVENT_RETENTION_DAYS
    monitored_processes: list[str] | None = None
    thresholds: Thresholds = Thresholds()
    smtp: SmtpSettings | None = None
    app_title: str | None = None  # OPB-REQ-F0014

    def __post_init__(self) -> None:
        if self.monitored_processes is None:
            object.__setattr__(self, "monitored_processes", list(DEFAULT_MONITORED_PROCESSES))


def validate_relative_url_root(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.startswith("/"):
        raise ConfigError(
            f"OPBASE_RELATIVE_URL_ROOT must start with '/': {value!r}"
        )
    if value.endswith("/"):
        raise ConfigError(
            f"OPBASE_RELATIVE_URL_ROOT must not end with '/': {value!r}"
        )
    return value


def _split_comma_separated(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _load_monitored_processes() -> list[str]:
    raw = os.environ.get("OPBASE_MONITORED_PROCESSES")
    if not raw:
        return list(DEFAULT_MONITORED_PROCESSES)
    return _split_comma_separated(raw)


def _load_app_title() -> str | None:
    return os.environ.get("OPBASE_APP_TITLE") or None


def _load_event_retention_days() -> int:
    raw = os.environ.get("OPBASE_EVENT_RETENTION_DAYS")
    if not raw:
        return DEFAULT_EVENT_RETENTION_DAYS
    return int(raw)


def _load_smtp_settings() -> SmtpSettings | None:
    host = os.environ.get("OPBASE_SMTP_HOST")
    if not host:
        return None

    from_address = os.environ.get("OPBASE_SMTP_FROM")
    if not from_address:
        raise ConfigError(
            "OPBASE_SMTP_FROM is required when OPBASE_SMTP_HOST is set"
        )

    alert_email_to = os.environ.get("OPBASE_ALERT_EMAIL_TO")
    if not alert_email_to:
        raise ConfigError(
            "OPBASE_ALERT_EMAIL_TO is required when OPBASE_SMTP_HOST is set"
        )

    port_raw = os.environ.get("OPBASE_SMTP_PORT")
    port = int(port_raw) if port_raw else DEFAULT_SMTP_PORT

    use_tls_raw = os.environ.get("OPBASE_SMTP_USE_TLS")
    use_tls = use_tls_raw.strip().lower() not in ("false", "0", "no") if use_tls_raw else True

    return SmtpSettings(
        host=host,
        port=port,
        use_tls=use_tls,
        username=os.environ.get("OPBASE_SMTP_USERNAME") or None,
        password=os.environ.get("OPBASE_SMTP_PASSWORD") or None,
        from_address=from_address,
        to_addresses=_split_comma_separated(alert_email_to),
    )


def load() -> Settings:
    agent_shared_secret = os.environ.get("OPBASE_AGENT_SHARED_SECRET")
    if not agent_shared_secret:
        raise ConfigError("OPBASE_AGENT_SHARED_SECRET is required but not set")

    relative_url_root = validate_relative_url_root(
        os.environ.get("OPBASE_RELATIVE_URL_ROOT") or None
    )

    return Settings(
        relative_url_root=relative_url_root,
        agent_shared_secret=agent_shared_secret,
        event_retention_days=_load_event_retention_days(),
        monitored_processes=_load_monitored_processes(),
        thresholds=load_thresholds_from_env(os.environ),
        smtp=_load_smtp_settings(),
        app_title=_load_app_title(),
    )

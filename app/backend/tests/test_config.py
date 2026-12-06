"""ConfigLoader の単体テスト

レジストリ移行（primary/fallback化）に伴い、Settings から master/sub関連フィールドを
撤去し、OPBASE_AGENT_SHARED_SECRET（新規必須）を追加した新インターフェースへ対応する
（develop/docs/20-DESIGN-INTERNAL.md 内部設計（追加）節、develop/docs/02-REQUIREMENTS-CHANGE-
agent-network-and-identifier.md 参照）。

primary登録必須（旧OPB-REQ-F0001）の検証は、Settingsではなく TargetRegistry#validate 側へ
移った（tests/test_target_registry.py 参照）ため、本ファイルからは撤去する。

対応要件: OPB-REQ-F0002, OPB-REQ-F0003, OPB-REQ-F0103, OPB-REQ-F0601, OPB-REQ-F0603
"""
from __future__ import annotations

import pytest

from opbase import config


def test_load_fails_when_agent_shared_secret_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0601, F0603: OPBASE_AGENT_SHARED_SECRET未設定で起動失敗する
    （opbase-agentとのWebSocket認証に必須のため）"""
    monkeypatch.delenv("OPBASE_AGENT_SHARED_SECRET", raising=False)
    with pytest.raises(config.ConfigError):
        config.load()


def test_relative_url_root_rejects_missing_leading_slash() -> None:
    """OPB-REQ-F0103: '/' で始まらない場合に拒否する"""
    with pytest.raises(ValueError):
        config.validate_relative_url_root("opbase")


def test_relative_url_root_rejects_trailing_slash() -> None:
    """OPB-REQ-F0103: 末尾が '/' の場合に拒否する"""
    with pytest.raises(ValueError):
        config.validate_relative_url_root("/opbase/")


def test_relative_url_root_accepts_none() -> None:
    """OPB-REQ-F0103: 未設定時はNoneとして扱いエラーとしない"""
    assert config.validate_relative_url_root(None) is None


def test_load_does_not_require_extra_cli_args(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0002: opbase.cnf(env_file経由の環境変数)以外の追加入力を要求しない"""
    monkeypatch.setenv("OPBASE_AGENT_SHARED_SECRET", "s3cr3t")
    monkeypatch.delenv("OPBASE_RELATIVE_URL_ROOT", raising=False)
    settings = config.load()
    assert settings.agent_shared_secret == "s3cr3t"
    assert settings.relative_url_root is None


def test_load_reads_relative_url_root_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0103: OPBASE_RELATIVE_URL_ROOT設定時はSettingsへ反映する"""
    monkeypatch.setenv("OPBASE_AGENT_SHARED_SECRET", "s3cr3t")
    monkeypatch.setenv("OPBASE_RELATIVE_URL_ROOT", "/opbase")
    settings = config.load()
    assert settings.relative_url_root == "/opbase"


# ---- 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分 ----
#
# Settingsへの新規フィールド名（event_retention_days, monitored_processes, thresholds,
# smtp）およびSmtpSettingsの属性名（to_addresses等）は20-DESIGN-INTERNAL.mdの環境変数
# 対応表・データモデル表からの推測であり、STEP4実装時に別の名前を採る場合はテスト側の
# 修正が必要（本STEP3時点でのAttributeErrorが意図されたRED状態）。
#
# 対応要件: OPB-REQ-F0007, F0009, F0010, F0011


def _minimal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPBASE_AGENT_SHARED_SECRET", "s3cr3t")
    monkeypatch.delenv("OPBASE_RELATIVE_URL_ROOT", raising=False)


def test_monitored_processes_defaults_to_dockerd_and_sshd(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0009: OPBASE_MONITORED_PROCESSES未設定時は["dockerd", "sshd"]として扱う"""
    _minimal_env(monkeypatch)
    monkeypatch.delenv("OPBASE_MONITORED_PROCESSES", raising=False)
    settings = config.load()
    assert settings.monitored_processes == ["dockerd", "sshd"]


def test_monitored_processes_splits_comma_separated_value_and_strips_whitespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0009: カンマ区切りの値が正しくリストへ分割される（前後の空白を除去）"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_MONITORED_PROCESSES", "dockerd, sshd , cron")
    settings = config.load()
    assert settings.monitored_processes == ["dockerd", "sshd", "cron"]


def test_smtp_host_set_without_smtp_from_fails_to_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: OPBASE_SMTP_HOST設定かつOPBASE_SMTP_FROM未設定で起動失敗する"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_SMTP_HOST", "smtp.example.com")
    monkeypatch.delenv("OPBASE_SMTP_FROM", raising=False)
    monkeypatch.setenv("OPBASE_ALERT_EMAIL_TO", "admin@example.com")
    with pytest.raises(config.ConfigError):
        config.load()


def test_smtp_host_set_without_alert_email_to_fails_to_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: OPBASE_SMTP_HOST設定かつOPBASE_ALERT_EMAIL_TO未設定で起動失敗する"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("OPBASE_SMTP_FROM", "opbase@example.com")
    monkeypatch.delenv("OPBASE_ALERT_EMAIL_TO", raising=False)
    with pytest.raises(config.ConfigError):
        config.load()


def test_smtp_host_unset_results_in_none_smtp_settings_regardless_of_other_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0011: OPBASE_SMTP_HOST未設定の場合、Settings.smtpがNoneになる
    （他のSMTP変数の値によらない）"""
    _minimal_env(monkeypatch)
    monkeypatch.delenv("OPBASE_SMTP_HOST", raising=False)
    monkeypatch.setenv("OPBASE_SMTP_USERNAME", "leftover-user")
    settings = config.load()
    assert settings.smtp is None


def test_alert_email_to_splits_comma_separated_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0011: OPBASE_ALERT_EMAIL_TOのカンマ区切りが正しくリストへ分割される"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("OPBASE_SMTP_FROM", "opbase@example.com")
    monkeypatch.setenv("OPBASE_ALERT_EMAIL_TO", "admin@example.com, ops@example.com")
    settings = config.load()
    assert settings.smtp is not None
    assert settings.smtp.to_addresses == ["admin@example.com", "ops@example.com"]


def test_event_retention_days_defaults_to_90(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0007: OPBASE_EVENT_RETENTION_DAYS未指定時は90日"""
    _minimal_env(monkeypatch)
    monkeypatch.delenv("OPBASE_EVENT_RETENTION_DAYS", raising=False)
    settings = config.load()
    assert settings.event_retention_days == 90


def test_event_retention_days_reads_custom_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0007: OPBASE_EVENT_RETENTION_DAYS設定時はその値を使う"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_EVENT_RETENTION_DAYS", "30")
    settings = config.load()
    assert settings.event_retention_days == 30


def test_settings_thresholds_reflects_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0010: Settings.thresholdsがOPBASE_THRESHOLD_*環境変数を反映する"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_THRESHOLD_CPU_WARNING_PCT", "70")
    settings = config.load()
    assert settings.thresholds.cpu_warning_pct == 70


# ---- ヘッダ領域の認証情報表示・アプリケーションタイトル設定・認証警告イベント拡張
# （19-DESIGN-header-and-auth-events.md参照）拡張分 ----
#
# 対応要件: OPB-REQ-F0014


def test_app_title_defaults_to_none_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0014: OPBASE_APP_TITLE未設定時、Settings.app_titleはNone
    （アプリ側では既定値を持たない）"""
    _minimal_env(monkeypatch)
    monkeypatch.delenv("OPBASE_APP_TITLE", raising=False)
    settings = config.load()
    assert settings.app_title is None


def test_app_title_reads_custom_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0014: OPBASE_APP_TITLE設定時はその値を使う"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_APP_TITLE", "Redmine運用基盤(opbase)")
    settings = config.load()
    assert settings.app_title == "Redmine運用基盤(opbase)"


def test_app_title_empty_string_is_treated_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0014: OPBASE_APP_TITLEが空文字の場合もNone扱い（表示しない）"""
    _minimal_env(monkeypatch)
    monkeypatch.setenv("OPBASE_APP_TITLE", "")
    settings = config.load()
    assert settings.app_title is None

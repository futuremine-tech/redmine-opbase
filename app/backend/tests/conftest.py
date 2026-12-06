from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    with open(FIXTURES_DIR / name, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture
def redmine_admin_response() -> dict:
    return load_fixture("redmine_users_current_admin.json")


@pytest.fixture
def redmine_non_admin_response() -> dict:
    return load_fixture("redmine_users_current_non_admin.json")


@pytest.fixture
def grafana_service_account_token_response() -> dict:
    return load_fixture("grafana_service_account_token.json")


@pytest.fixture
def grafana_health_ok_response() -> dict:
    return load_fixture("grafana_health_ok.json")


@pytest.fixture
def opbase_targets_valid_dir() -> Path:
    """正常なopbase-targets.d/一式（primary1件・fallback1件・URL未確定の追加インスタンス1件）"""
    return FIXTURES_DIR / "opbase_targets_valid"


@pytest.fixture
def rdc_info_result() -> dict:
    """RDCの `redmine-docker-workspace info --json` 相当のレスポンス
    (redmine-docker-workspace-tool_private 17-DESIGN-F1401-info-subcommand.md 2.2節のスキーマ準拠)"""
    return load_fixture("rdc_info_result.json")


# ---- 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）のテストデータ
# （develop/docs/20-DESIGN-INTERNAL.md「テストデータ設計」節参照） ----


@pytest.fixture
def log_check_result_clean() -> dict:
    """denylistで全除外されるsystem_log/redmine_log候補行のみを含むlog_check_result応答"""
    return load_fixture("events/log_check_result_clean.json")


@pytest.fixture
def log_check_result_anomaly() -> dict:
    """denylist通過するERROR行を含むlog_check_result応答"""
    return load_fixture("events/log_check_result_anomaly.json")


@pytest.fixture
def ignore_patterns_sample_path() -> Path:
    """IgnorePatternStoreテスト用YAMLファイルのパス"""
    return FIXTURES_DIR / "events" / "ignore_patterns_sample.yml"


@pytest.fixture
def host_metrics_over_threshold() -> dict:
    """CPU/メモリ/ディスクいずれかが閾値超過のホストメトリクス（cpu_pct/mem_pct/disk_pct）"""
    return load_fixture("events/host_metrics_over_threshold.json")


@pytest.fixture
def log_check_result_process_down() -> dict:
    """processesにfalse（dockerd不在）を含むlog_check_result応答"""
    return load_fixture("events/log_check_result_process_down.json")


@pytest.fixture
def grafana_dashboard_template_path() -> Path:
    """grafana_dashboard.render()テスト用、プレースホルダー入りテンプレートのパス"""
    return FIXTURES_DIR / "events" / "grafana_dashboard_template.json"


# ---- インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）のテストデータ ----


@pytest.fixture
def provisioning_catalog_dir() -> Path:
    """opbase-image-catalog/相当（list-all.json）。RDC
    docs/REFERENCE-JSON.mdのrepositories形式に準拠し、同一cli_option内の複数repo
    （library/redmine・futuremine/redmine等）とerror要素を含む最小サンプル"""
    return FIXTURES_DIR / "provisioning"

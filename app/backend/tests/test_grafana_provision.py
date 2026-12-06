"""GrafanaProvisionService の単体テスト

GrafanaClient / ProvisionStateStore は Mock に差し替える
（OPB-REQ-F0106のコンテナ再作成再現テストのみ、ProvisionStateStoreは実ファイルを使う）。

対応要件: OPB-REQ-F0106, OPB-REQ-F0201, OPB-REQ-F0202, OPB-REQ-F0203
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.provision.grafana_provision import (
    GrafanaProvisionService,
    GrafanaProvisionUnavailableError,
    HEALTH_CHECK_MAX_ATTEMPTS,
)
from opbase.provision.state import ProvisionState, ProvisionStateStore


def make_service() -> tuple[GrafanaProvisionService, Mock, Mock]:
    grafana_client = Mock()
    grafana_client.health = AsyncMock(return_value=True)
    grafana_client.login_as_default_admin = AsyncMock(return_value=Mock())
    grafana_client.create_service_account_token = AsyncMock(return_value="glsa_token")
    grafana_client.rotate_admin_password = AsyncMock(return_value="new-password")
    grafana_client.check_token_valid = AsyncMock(return_value=True)
    state_store = Mock()
    service = GrafanaProvisionService(grafana_client, state_store)
    return service, grafana_client, state_store


async def test_first_run_issues_token_and_rotates_password() -> None:
    """OPB-REQ-F0201: 状態ファイル未存在時にSA token発行・adminパスワードローテーション・
    状態ファイル書き込みを行う"""
    service, grafana_client, state_store = make_service()
    state_store.load.return_value = None
    await service.run()
    grafana_client.create_service_account_token.assert_called_once()
    grafana_client.rotate_admin_password.assert_called_once()
    state_store.save.assert_called_once()


async def test_second_run_skips_token_reissue() -> None:
    """OPB-REQ-F0202: 状態ファイル既存時はSA token再発行・パスワード再ローテーションを行わない（冪等性）"""
    service, grafana_client, state_store = make_service()
    state_store.load.return_value = ProvisionState(
        provisioned_at="2026-08-14T00:00:00Z",
        service_account_id=1,
        service_account_token="glsa_existing",
        admin_password="existing-password",
    )
    await service.run()
    grafana_client.create_service_account_token.assert_not_called()
    grafana_client.rotate_admin_password.assert_not_called()


async def test_health_check_failure_raises() -> None:
    """OPB-REQ-F0203: grafanaへの疎通確認が既定回数失敗した場合、理由（試行回数）を
    明示したGrafanaProvisionUnavailableErrorを送出する"""
    service, grafana_client, state_store = make_service()
    grafana_client.health = AsyncMock(return_value=False)
    state_store.load.return_value = None
    with pytest.raises(GrafanaProvisionUnavailableError, match=str(HEALTH_CHECK_MAX_ATTEMPTS)):
        await service.run()


async def test_health_check_succeeds_on_last_attempt_does_not_raise() -> None:
    """OPB-REQ-F0203境界値: 規定回数ちょうど（最後の試行）で疎通できた場合は継続し、
    例外を送出しない（規定回数未満の失敗の後に疎通できた場合）"""
    service, grafana_client, state_store = make_service()
    grafana_client.health = AsyncMock(
        side_effect=[False] * (HEALTH_CHECK_MAX_ATTEMPTS - 1) + [True]
    )
    state_store.load.return_value = None

    await service.run()

    assert grafana_client.health.await_count == HEALTH_CHECK_MAX_ATTEMPTS
    grafana_client.create_service_account_token.assert_called_once()


async def test_token_and_password_survive_container_recreation(tmp_path: Path) -> None:
    """OPB-REQ-F0106正常系: provisionで発行したtoken・ローテーション後のadmin passwordが
    永続化され、コンテナ再作成（ボリュームのみ残る）後も再利用される。ProvisionStateStoreは
    モックではなく実ファイル（tmp_path）を使い、2回目は別インスタンスのGrafanaProvisionService
    から同じファイルを読み込ませることで、プロセス再起動後の再利用を再現する"""
    state_path = tmp_path / "grafana-provision.json"
    store = ProvisionStateStore(str(state_path))

    first_grafana_client = Mock()
    first_grafana_client.health = AsyncMock(return_value=True)
    first_grafana_client.login_as_default_admin = AsyncMock(return_value=Mock())
    first_grafana_client.create_service_account_token = AsyncMock(return_value="glsa_persisted")
    first_grafana_client.rotate_admin_password = AsyncMock(return_value="persisted-password")
    first_service = GrafanaProvisionService(first_grafana_client, store)
    await first_service.run()

    persisted_state = store.load()
    assert persisted_state is not None
    assert persisted_state.service_account_token == "glsa_persisted"
    assert persisted_state.admin_password == "persisted-password"

    # 「コンテナ再作成」を、同じ状態ファイルを参照する新規インスタンスの生成で再現する
    second_grafana_client = Mock()
    second_grafana_client.health = AsyncMock(return_value=True)
    second_grafana_client.check_token_valid = AsyncMock(return_value=True)
    second_grafana_client.create_service_account_token = AsyncMock()
    second_grafana_client.rotate_admin_password = AsyncMock()
    second_service = GrafanaProvisionService(second_grafana_client, store)

    await second_service.run()

    second_grafana_client.create_service_account_token.assert_not_called()
    second_grafana_client.rotate_admin_password.assert_not_called()
    # 再作成後も、1回目に永続化したtoken・passwordがそのまま保持されている
    assert store.load() == persisted_state


async def test_invalid_existing_token_raises_unrecoverable_error() -> None:
    """状態ファイルは存在するがtoken有効性確認に失敗した場合、復旧不能エラーを送出する"""
    service, grafana_client, state_store = make_service()
    grafana_client.check_token_valid = AsyncMock(return_value=False)
    state_store.load.return_value = ProvisionState(
        provisioned_at="2026-08-14T00:00:00Z",
        service_account_id=1,
        service_account_token="glsa_invalid",
        admin_password="stale-password",
    )
    with pytest.raises(Exception):
        await service.run()

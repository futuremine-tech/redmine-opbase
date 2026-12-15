"""結合テスト: アプリ起動時の設定検証・レジストリ検証・provision冪等性・常駐タスクの起動

対応要件: OPB-REQ-F0005, OPB-REQ-F0202, OPB-REQ-F0601, OPB-REQ-F0633
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from fastapi.testclient import TestClient

from opbase import config
from opbase.config import Settings
from opbase.main import create_app
from opbase.provision.grafana_provision import GrafanaProvisionService
from opbase.provision.state import ProvisionState
from opbase.targets.registry import RegistryValidationError, load_all, validate


def test_config_load_fails_without_agent_shared_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """OPB-REQ-F0601, F0603: OPBASE_AGENT_SHARED_SECRET未設定でアプリ起動が失敗する
    （設定検証時点で例外）"""
    monkeypatch.delenv("OPBASE_AGENT_SHARED_SECRET", raising=False)
    with pytest.raises(config.ConfigError):
        config.load()


def test_registry_validation_fails_when_required_field_missing(tmp_path: Path) -> None:
    """OPB-REQ-F0005: 必須項目を欠いたファイルがある場合、起動時に理由を明示して失敗する"""
    with open(tmp_path / "extra.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {
                "display_name": "検証用Redmine",
                "host_id": "redmine-host-3",
                "workspace_path": "/opt/redmine-workspaces/extra",
            },
            f,
        )
    entries = load_all(tmp_path)
    with pytest.raises(RegistryValidationError):
        validate(entries)


def test_app_starts_without_any_registered_instance(tmp_path: Path) -> None:
    """OPB-REQ-F0005（境界値）: opbase-targets.d/にRedmineインスタンスが1件も無くても
    起動でき、ログイン画面（index）を返す"""
    settings = Settings(relative_url_root=None, agent_shared_secret="secret")
    app = create_app(settings, targets_dir=str(tmp_path))
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200


def test_targets_run_once_passes_with_empty_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OPB-REQ-F0005（境界値）: entrypointの起動時検証（targets.run_once）は登録0件でも
    非ゼロ終了しない"""
    from opbase.targets import run_once

    monkeypatch.setattr(run_once, "DEFAULT_TARGETS_DIR", str(tmp_path))
    output = tmp_path / "blackbox.json"
    monkeypatch.setattr(run_once, "DEFAULT_BLACKBOX_TARGETS_PATH", output)

    run_once.main()

    assert output.read_text(encoding="utf-8") == '[{"targets": []}]'


def test_auth_health_monitor_starts_with_lifespan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OPB-REQ-F0633: lifespan起動時に認証コンポーネントの疎通監視（run_forever）を開始する。
    サブパス公開（Mount）時も同様"""
    started = Mock()

    async def fake_run_forever(self) -> None:  # noqa: ARG001
        started(self)

    monkeypatch.setattr(
        "opbase.auth.health_monitor.AuthHealthMonitor.run_forever", fake_run_forever
    )

    settings = Settings(relative_url_root="/opbase", agent_shared_secret="secret")
    app = create_app(settings, targets_dir=str(tmp_path), auth_socket_path="/tmp/oa-x/auth.sock")

    with TestClient(app):
        pass

    started.assert_called_once()


async def test_provision_run_twice_calls_token_issue_only_once() -> None:
    """OPB-REQ-F0202: GrafanaProvisionService.run()を2回連続実行してもSA token発行APIは
    初回の1回しか呼ばれない（冪等性の結合確認）"""
    grafana_client = Mock()
    grafana_client.health = AsyncMock(return_value=True)
    grafana_client.login_as_default_admin = AsyncMock(return_value=Mock())
    grafana_client.create_service_account_token = AsyncMock(return_value="glsa_token")
    grafana_client.rotate_admin_password = AsyncMock(return_value="new-password")
    grafana_client.check_token_valid = AsyncMock(return_value=True)

    saved_state: dict[str, ProvisionState | None] = {"value": None}
    state_store = Mock()
    state_store.load.side_effect = lambda: saved_state["value"]

    def _save(state: ProvisionState) -> None:
        saved_state["value"] = state

    state_store.save.side_effect = _save

    service = GrafanaProvisionService(grafana_client, state_store)
    await service.run()
    await service.run()

    assert grafana_client.create_service_account_token.call_count == 1


def _write_entry(dir_path: Path) -> None:
    with open(dir_path / "instance.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {
                "display_name": "検証用Redmine",
                "host_id": "redmine-host-1",
                "workspace_path": "/opt/redmine-workspaces/primary",
                "url": "https://primary.example.com",
            },
            f,
        )


def test_state_cache_starts_even_when_relative_url_root_mounts_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """回帰テスト: OPBASE_RELATIVE_URL_ROOT設定時、create_app()はinner_appをouter_appへ
    Mountする。StarletteのMountはASGIの"lifespan"プロトコルをサブアプリへ伝播しないため、
    inner_app側にしかlifespanが無いと、サブパス運用時にstate_cache.run_forever()
    （enrichment・稼働状態更新の無期限ループ）が一度も起動しない（実機確認で判明したバグ、
    design_log 2026-08-20エントリ参照）。ここでは、Mountされた場合でもouter_appの
    lifespan起動時にrun_forever()が呼ばれることを確認する。"""
    _write_entry(tmp_path)
    started = Mock()

    async def fake_run_forever(self, interval: float = 30.0) -> None:  # noqa: ARG001
        started()

    monkeypatch.setattr(
        "opbase.targets.state_cache.StateCacheService.run_forever", fake_run_forever
    )

    settings = Settings(relative_url_root="/opbase", agent_shared_secret="secret")
    app = create_app(settings, targets_dir=str(tmp_path))

    with TestClient(app):
        pass

    started.assert_called_once()


def test_internal_host_metrics_reachable_at_bare_path_even_with_relative_url_root(
    tmp_path: Path,
) -> None:
    """回帰テスト（実機確認、design_log 2026-08-23エントリ参照）: OPBASE_RELATIVE_URL_ROOT
    設定時、`/internal/host-metrics`はPrometheusが内部ネットワークから固定パス
    （`app:8080/internal/host-metrics`）でscrapeする想定のため、公開用サブパス配下だけに
    存在してはならない（サブパス配下にしか無いと、Prometheusのscrapeが常に404になる）。
    サブパスなしのbareパスで到達できることを確認する。"""
    _write_entry(tmp_path)

    settings = Settings(relative_url_root="/opbase", agent_shared_secret="secret")
    app = create_app(settings, targets_dir=str(tmp_path))

    with TestClient(app) as client:
        response = client.get("/internal/host-metrics")

    assert response.status_code == 200


def test_asgi_import_configures_opbase_logger_so_app_info_logs_are_emitted() -> None:
    """OPB-REQ-F0628: `opbase.asgi`のimport時に、`opbase`名前空間のloggerへ
    ハンドラ・レベルを設定し、`opbase.*`配下のloggerのINFOログが実際に出力されることを
    確認する（20-DESIGN-INTERNAL.md「内部設計（追加8）」）。

    実機確認で判明した回帰（design_log参照）: uvicornの既定ログ設定
    （`uvicorn.config.LOGGING_CONFIG`）は`uvicorn`/`uvicorn.access`等の専用loggerにのみ
    ハンドラを設定し、root loggerには一切触れない（`root`キーが無い）。このため、uvicorn
    の既定ログ設定を先に適用した状態を再現した上で、`opbase.asgi`をimportしてもなお
    `opbase.*`配下のINFOログが出力されることを、サブプロセスで検証する（`logging`の
    グローバル状態を本テストプロセス・他のテストから隔離するため）。`create_app`・`load`は
    実際のレジストリ・grafana等への依存を避けるためサブプロセス内でスタブに差し替える。
    """
    script = textwrap.dedent(
        """
        import logging, logging.config
        from unittest.mock import Mock
        import uvicorn.config

        # uvicornの既定ログ設定を先に適用する（実際の起動順序を再現、rootには触れない）。
        logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)

        import opbase.main
        import opbase.config
        opbase.main.create_app = lambda *a, **k: Mock()
        opbase.config.load = lambda: Mock()

        import opbase.asgi  # ここでopbase名前空間のloggerへハンドラが設定されるはず

        logging.getLogger("opbase.targets.agent_routes").info("MARKER-F0628-INFO-LOG")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert "MARKER-F0628-INFO-LOG" in result.stderr, (
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )


def test_asgi_import_does_not_make_third_party_info_logs_noisy() -> None:
    """OPB-REQ-F0628: `opbase.asgi`のimportは、root loggerではなく`opbase`名前空間の
    loggerのみへハンドラを設定するため、`httpx`等のサードパーティライブラリのINFOログは
    出力されない（2026-10-08、実機確認で「正常ログが異常検知のノイズになる」との指摘を
    受けてroot loggerへの設定からopbase限定へ変更した判断の回帰テスト）"""
    script = textwrap.dedent(
        """
        import logging, logging.config
        from unittest.mock import Mock
        import uvicorn.config

        logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)

        import opbase.main
        import opbase.config
        opbase.main.create_app = lambda *a, **k: Mock()
        opbase.config.load = lambda: Mock()

        import opbase.asgi

        logging.getLogger("httpx").info("MARKER-THIRD-PARTY-NOISE")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert "MARKER-THIRD-PARTY-NOISE" not in result.stderr
    assert "MARKER-THIRD-PARTY-NOISE" not in result.stdout


def test_plugin_reflect_routes_are_registered(tmp_path: Path) -> None:
    """[OPB-REQ-F0810] プラグインの予約・反映のルーターがアプリへ登録されている
    （未ログインで401。未登録なら404になる）"""
    _write_entry(tmp_path)
    settings = Settings(relative_url_root="/opbase", agent_shared_secret="secret")
    app = create_app(settings, targets_dir=str(tmp_path))

    with TestClient(app) as client:
        assert client.get("/opbase/api/targets/primary/plugin-reservations").status_code == 401
        assert client.post("/opbase/api/plugin-reflect/cancel").status_code == 401

"""ProvisioningRoutes (opbase.targets.provisioning_routes) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

20-DESIGN-INTERNAL.md「内部設計（追加6）」#### targets/provisioning_routes.py」参照。
STEP3着手時の横断チェックで判明した記載漏れ・不整合の解消経緯はdesign_log.md
2026-08-29 18:25エントリ参照。

    def create_router(session_store, provisioning_service, catalog_dir: Path) -> APIRouter
        # image_catalogはクラスを持たない関数群モジュールのため、既存のapi_routes.pyが
        # registry.pyを直接importする慣習に倣い、provisioning_routes.py自身が
        # `from opbase.targets.image_catalog import load as load_catalog`のように
        # 直接importする（DIパラメータとしては渡さない、2026-08-29修正）。
        #
        # GET /api/provisioning/hosts   -> provisioning_service.list_eligible_hosts()
        #     （list[str]）の各要素を{"host_id": ...}へ変換したJSON配列
        #     [{"host_id": "host-a"}, ...] を返す（15-DESIGN-instance-provisioning.md
        #     3節「backend API」の[{host_id}]という表記に準拠、2026-08-29修正）。
        # GET /api/provisioning/catalog -> クエリパラメータproduct（"redmine"/"redmica"）を
        #     受け取り、load_catalog(catalog_dir, product=product)の結果を
        #     {"groups": [{"repo", "has_latest", "semver_tags", "nonsemver_tags"}, ...]}
        #     として返す（2026-09-03改訂、17-DESIGN-version-selection-filter.md参照。
        #     `all`クエリパラメータは廃止——opbaseは常にlist-all.jsonのみを読むため）。
        # POST /api/provisioning/start  -> フォーム入力一式を受け取りprovisioning_service.
        #     start(...)を呼ぶ。事前チェックNG時はエラー理由を返す。
        # POST /api/provisioning/cancel -> provisioning_service.cancel()を呼ぶ。
        # POST /api/provisioning/discard -> provisioning_service.discard()を呼ぶ（旧clear、
        #     18-DESIGN-provisioning-failure-recovery.md参照）。呼び出し後の
        #     provisioning_service.current_job()の有無からstatusを組み立てて返す
        #     （discard自体が失敗した場合、ジョブはNoneにならず維持される）。
        # POST /api/provisioning/keep   -> provisioning_service.keep()を呼ぶ（新設）。
        #
        # すべてSessionStore.verify(cookie_value)でログイン確認（api_routes.pyと同じ
        # パターン）、未ログインは401。

対応要件: OPB-REQ-F0013, F0702, F0704〜F0706, F0709, F0711
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.provisioning_routes import create_router
from opbase.targets.provisioning_service import ProvisioningError


def make_client(
    logged_in: bool, provisioning_service: Mock, catalog_dir: Path
) -> TestClient:
    session_store = Mock()
    session_store.verify.return_value = Mock() if logged_in else None

    app = FastAPI()
    app.include_router(create_router(session_store, provisioning_service, catalog_dir))
    client = TestClient(app)
    if logged_in:
        client.cookies.set(SESSION_COOKIE_NAME, "valid-session-token")
    return client


class TestStatusEndpointRemoved:
    def test_get_provisioning_status_no_longer_exists(self, tmp_path: Path) -> None:
        """OPB-REQ-F0704: GET /api/provisioning/statusはoperations_routes.pyへ移動済みで、
        provisioning_routes.py側には存在しないこと（2026-08-29決定の反映漏れが無いことの
        回帰確認、design_log.md 2026-08-29 17:30エントリ参照。2026-08-29追加、セルフ
        チェックで判明した記載漏れの解消）。ログイン済みでも404（未ログイン時の401とは
        区別する——ルート自体が存在しないことを示す）"""
        provisioning_service = Mock()
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.get("/api/provisioning/status")

        assert response.status_code == 404


class TestHostsEndpoint:
    def test_requires_login(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        client = make_client(
            logged_in=False, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.get("/api/provisioning/hosts")

        assert response.status_code == 401

    def test_returns_list_eligible_hosts_result(self, tmp_path: Path) -> None:
        """OPB-REQ-F0702: provisioning_service.list_eligible_hosts()の結果をそのまま返す。

        2026-08-29修正（セルフチェックで判明した弱いアサーションの解消）: 従来は
        `"host-a" in str(response.json())`という文字列部分一致で検証しており、実際の
        レスポンス構造を確定的に検証できていなかった（例: エラーメッセージにたまたま
        "host-a"という文字列が含まれていても誤ってパスしてしまう）。本テストでは
        レスポンスボディの構造自体をJSONとして厳密に検証する。"""
        provisioning_service = Mock()
        provisioning_service.list_eligible_hosts.return_value = ["host-a", "host-b"]
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.get("/api/provisioning/hosts")

        assert response.status_code == 200
        # 15-DESIGN-instance-provisioning.md 3節「backend API」の`[{host_id}]`という
        # レスポンス形式に準拠（バラのJSON配列、ラップしない）
        assert response.json() == [{"host_id": "host-a"}, {"host_id": "host-b"}]


class TestCatalogEndpoint:
    def test_requires_login(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        client = make_client(
            logged_in=False, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.get("/api/provisioning/catalog?product=redmine")

        assert response.status_code == 401

    def test_returns_groups_from_real_catalog_dir(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013: productクエリパラメータでimage_catalog.load()を呼び、
        groups配列として返す（実カタログフィクスチャで検証）"""
        provisioning_service = Mock()
        client = make_client(
            logged_in=True,
            provisioning_service=provisioning_service,
            catalog_dir=provisioning_catalog_dir,
        )

        response = client.get("/api/provisioning/catalog?product=redmine")

        assert response.status_code == 200
        body = response.json()
        repos = [g["repo"] for g in body["groups"]]
        assert "library/redmine" in repos
        assert "futuremine/redmine" in repos

    def test_returns_has_latest_and_semver_nonsemver_tags(
        self, provisioning_catalog_dir: Path
    ) -> None:
        """OPB-REQ-F0013（2026-09-03改訂）: レスポンスのgroupsは`has_latest`・
        `semver_tags`・`nonsemver_tags`を持つ（常にlist-all.json相当、`all`パラメータは
        存在しない）"""
        provisioning_service = Mock()
        client = make_client(
            logged_in=True,
            provisioning_service=provisioning_service,
            catalog_dir=provisioning_catalog_dir,
        )

        response = client.get("/api/provisioning/catalog?product=redmine")

        body = response.json()
        library_redmine = next(g for g in body["groups"] if g["repo"] == "library/redmine")
        assert library_redmine["has_latest"] is True
        assert "6.1.4" in library_redmine["semver_tags"]
        assert "6.1.4-bookworm" in library_redmine["nonsemver_tags"]


class TestStartEndpoint:
    def test_requires_login(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        client = make_client(
            logged_in=False, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/start", json={})

        assert response.status_code == 401

    def test_calls_provisioning_service_start_with_form_fields(self, tmp_path: Path) -> None:
        """OPB-REQ-F0702, F0703: フォーム入力一式をprovisioning_service.start()へ渡す"""
        provisioning_service = Mock()
        provisioning_service.start = AsyncMock(
            return_value=Mock(job_id="job-1", status=Mock(value="running"))
        )
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post(
            "/api/provisioning/start",
            json={
                "host_id": "host-a",
                "product": "redmine",
                "base_image": "library/redmine:6.1.4",
                "relative_url_root": "/redmine-foo",
                "include_solidqueue_plugin": False,
                "display_name": "新規Redmine",
                "description": None,
            },
        )

        assert response.status_code == 200
        provisioning_service.start.assert_awaited_once()
        call_kwargs = provisioning_service.start.await_args.kwargs
        assert call_kwargs["host_id"] == "host-a"
        assert call_kwargs["base_image"] == "library/redmine:6.1.4"

    def test_returns_error_when_preflight_fails(self, tmp_path: Path) -> None:
        """OPB-REQ-F0709: 事前チェックNG時は理由を含むエラーを返す（作成処理を開始しない）。

        2026-08-29修正（セルフチェックで判明した弱いアサーションの解消）: 従来は
        `status_code >= 400`という緩い判定で、具体的なステータスコードもレスポンス
        ボディに理由が含まれることも検証していなかった。本テストでは400固定かつ
        エラー理由がボディに含まれることを検証する（例外型は実装どおり`ProvisioningError`。
        ルーティングは例外を型によらず捕捉して400を返すため、型自体の検証は不要）。"""
        provisioning_service = Mock()
        provisioning_service.start = AsyncMock(side_effect=ProvisioningError("disk_space_ok: false"))
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post(
            "/api/provisioning/start",
            json={
                "host_id": "host-a",
                "product": "redmine",
                "base_image": "library/redmine:6.1.4",
                "relative_url_root": "/redmine-foo",
                "include_solidqueue_plugin": False,
                "display_name": "新規Redmine",
                "description": None,
            },
        )

        assert response.status_code == 400
        assert "disk_space_ok" in response.text


class TestCancelEndpoint:
    def test_requires_login(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        client = make_client(
            logged_in=False, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/cancel")

        assert response.status_code == 401

    def test_calls_provisioning_service_cancel(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        provisioning_service.cancel = AsyncMock(return_value=None)
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/cancel")

        assert response.status_code == 200
        provisioning_service.cancel.assert_awaited_once()


class TestDiscardEndpoint:
    def test_requires_login(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        client = make_client(
            logged_in=False, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/discard")

        assert response.status_code == 401

    def test_calls_provisioning_service_discard_and_returns_idle_on_success(
        self, tmp_path: Path
    ) -> None:
        """OPB-REQ-F0706: discard()呼び出し後、current_job()がNoneならstatus="idle"を返す
        （agentが成功しジョブがリセットされた場合）。"""
        provisioning_service = Mock()
        provisioning_service.discard = AsyncMock(return_value=None)
        provisioning_service.current_job = Mock(return_value=None)
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/discard")

        assert response.status_code == 200
        assert response.json() == {"status": "idle"}
        provisioning_service.discard.assert_awaited_once()

    def test_returns_failed_status_when_discard_itself_fails(self, tmp_path: Path) -> None:
        """OPB-REQ-F0706, 18-DESIGN-provisioning-failure-recovery.md: 「破棄して終了」
        自体が失敗しジョブが維持された場合（current_job()がFAILEDのまま）、
        レスポンスのstatusもそれを反映する（利用者は失敗/中止済み状態のまま
        再度選択できる）。"""
        provisioning_service = Mock()
        provisioning_service.discard = AsyncMock(return_value=None)
        provisioning_service.current_job = Mock(return_value=Mock(status=Mock(value="failed")))
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/discard")

        assert response.status_code == 200
        assert response.json() == {"status": "failed"}


class TestKeepEndpoint:
    def test_requires_login(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        client = make_client(
            logged_in=False, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/keep")

        assert response.status_code == 401

    def test_calls_provisioning_service_keep(self, tmp_path: Path) -> None:
        provisioning_service = Mock()
        provisioning_service.keep = AsyncMock(return_value=None)
        client = make_client(
            logged_in=True, provisioning_service=provisioning_service, catalog_dir=tmp_path
        )

        response = client.post("/api/provisioning/keep")

        assert response.status_code == 200
        assert response.json() == {"status": "idle"}
        provisioning_service.keep.assert_awaited_once()

"""PluginReflectRoutes (opbase.targets.plugin_reflect_routes) の単体テスト

予約のAPI（入力値の検証、導入済みプラグインとの比較による追加・更新の判定）と、反映の開始・
中止・結果の確認のAPI（サービスの例外と応答の対応）を検証する
（1G-DESIGN-plugin-management.md 7.2節）。

予約はPluginReservationStoreの実物を使い、PluginReflectServiceとstate_cacheはモックする。

対応要件: OPB-REQ-F0810, F0811, F0812, F0813, F0814, F0815, F0819
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.instance_operation_service import OperationConflictError
from opbase.targets.job_slot import JobSlotBusyError
from opbase.targets.plugin_reflect_routes import create_router
from opbase.targets.plugin_reflect_service import (
    BackupExistsError,
    NoReservationsError,
    NotRunningError,
    PreflightFailedError,
)
from opbase.targets.plugin_reservation_store import PluginReservationStore, Reservation
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import TargetState

TARGET_ID = "primary"
BASE = f"/api/targets/{TARGET_ID}"
URL_AGILE = "https://github.com/example/redmine_agile.git"
URL_BAR = "https://github.com/example/bar.git"


def make_entry() -> TargetEntry:
    return TargetEntry(
        display_name="本番Redmine",
        host_id="redmine-host-1",
        description="運用系",
        workspace_path="/opt/redmine-workspaces/primary",
        url="https://primary.example.com/primary",
        image="futuremine/redmine:6.0.3",
        target_image_tag="6.0.3",
        product="redmine",
        redmine_version="6.0.3",
        auth_delegation="primary",
        file_path=Path("/opbase-targets.d/primary.yml"),
    )


def _state(plugins: list | None) -> TargetState:
    return TargetState(
        target_id=TARGET_ID,
        runtime_state="running",
        last_updated=datetime.now(timezone.utc),
        plugins=plugins,
    )


@pytest.fixture
def ctx():
    session_store = Mock()
    session_store.verify.return_value = Mock()
    state_cache = Mock()
    state_cache.get = Mock(
        return_value=_state(
            [
                {"name": "bar", "source": URL_BAR, "ref": None},
                {"name": "manual_one", "source": None, "ref": None},
            ]
        )
    )
    reservations = PluginReservationStore()
    service = Mock()
    service.start = AsyncMock()
    service.cancel = AsyncMock()
    service.acknowledge = Mock()

    app = FastAPI()
    app.include_router(create_router(session_store, [make_entry()], state_cache, reservations, service))
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "valid-session-token")
    return SimpleNamespace(
        client=client,
        session_store=session_store,
        state_cache=state_cache,
        reservations=reservations,
        service=service,
    )


# ---- 認証・対象の存在 ----

_ALL_TARGET_ROUTES = [
    ("get", f"{BASE}/plugin-reservations", None),
    ("post", f"{BASE}/plugin-reservations", {"url": URL_AGILE}),
    ("post", f"{BASE}/plugin-reservations/delete", {"name": "bar"}),
    ("delete", f"{BASE}/plugin-reservations/bar", None),
    ("delete", f"{BASE}/plugin-reservations", None),
    ("post", f"{BASE}/plugin-reflect", {"force_discard_backup": False}),
]


def _call(client: TestClient, method: str, path: str, body: dict | None):
    if body is None:
        return getattr(client, method)(path)
    return client.request(method.upper(), path, json=body)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    _ALL_TARGET_ROUTES
    + [("post", "/api/plugin-reflect/cancel", None), ("post", "/api/plugin-reflect/acknowledge", None)],
)
def test_requires_login(ctx, method: str, path: str, body: dict | None) -> None:
    """[OPB-REQ-F0810] 権限違い: 未ログインは401"""
    ctx.session_store.verify.return_value = None
    response = _call(ctx.client, method, path, body)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthenticated"}


@pytest.mark.parametrize(("method", "path", "body"), _ALL_TARGET_ROUTES)
def test_unknown_target_returns_404(ctx, method: str, path: str, body: dict | None) -> None:
    """[OPB-REQ-F0810] 異常系: 対象が無ければ404"""
    response = _call(ctx.client, method, path.replace(TARGET_ID, "unknown"), body)
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}


# ---- 予約 ----


def test_list_reservations(ctx) -> None:
    """[OPB-REQ-F0810] 正常系: 予約の一覧"""
    ctx.reservations.upsert(TARGET_ID, Reservation(kind="delete", name="bar", url=None, ref=None))
    response = ctx.client.get(f"{BASE}/plugin-reservations")
    assert response.status_code == 200
    assert response.json() == {
        "reservations": [{"kind": "delete", "name": "bar", "url": None, "ref": None}]
    }


def test_reserve_new_plugin_as_add_with_derived_name(ctx) -> None:
    """[OPB-REQ-F0810] 正常系: 名前を省略するとURLから決め、導入済みに無ければ「追加」"""
    response = ctx.client.post(f"{BASE}/plugin-reservations", json={"url": URL_AGILE, "ref": "", "name": ""})
    assert response.status_code == 200
    assert response.json() == {
        "reservations": [{"kind": "add", "name": "redmine_agile", "url": URL_AGILE, "ref": None}]
    }


def test_reserve_installed_plugin_as_update(ctx) -> None:
    """[OPB-REQ-F0810] 正常系: 名前が導入済みのプラグインと一致すれば「更新」"""
    response = ctx.client.post(
        f"{BASE}/plugin-reservations", json={"url": URL_BAR, "ref": "v2.0.0", "name": "bar"}
    )
    assert response.status_code == 200
    assert response.json()["reservations"] == [
        {"kind": "update", "name": "bar", "url": URL_BAR, "ref": "v2.0.0"}
    ]


def test_reserve_manual_plugin_as_update(ctx) -> None:
    """[OPB-REQ-F0810] 手作業配置（[manual]）のプラグインも、名前が一致すれば「更新」"""
    response = ctx.client.post(
        f"{BASE}/plugin-reservations", json={"url": URL_AGILE, "name": "manual_one"}
    )
    assert response.status_code == 200
    assert response.json()["reservations"][0]["kind"] == "update"


def test_reserve_as_add_when_installed_plugins_unknown(ctx) -> None:
    """[OPB-REQ-F0810] 導入済みプラグインを取得できていない場合は「追加」とする"""
    ctx.state_cache.get = Mock(return_value=None)
    response = ctx.client.post(f"{BASE}/plugin-reservations", json={"url": URL_BAR, "name": "bar"})
    assert response.status_code == 200
    assert response.json()["reservations"][0]["kind"] == "add"


def test_reserve_replaces_same_name(ctx) -> None:
    """[OPB-REQ-F0810] 同じ名前への予約は後から積んだ予約で置き換える"""
    ctx.client.post(f"{BASE}/plugin-reservations/delete", json={"name": "bar"})
    response = ctx.client.post(f"{BASE}/plugin-reservations", json={"url": URL_BAR, "name": "bar"})
    assert response.status_code == 200
    assert response.json()["reservations"] == [
        {"kind": "update", "name": "bar", "url": URL_BAR, "ref": None}
    ]


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ({"url": "aaaaa"}, {"url"}),
        ({"url": "http://github.com/example/x.git"}, {"url"}),
        ({"url": URL_AGILE, "name": "../etc"}, {"name"}),
        ({"url": URL_AGILE, "ref": "--upload-pack=touch"}, {"ref"}),
        ({"url": "ext::sh", "name": "a b", "ref": "a..b"}, {"url", "name", "ref"}),
        ({"url": "https://github.com/example/.git"}, {"name"}),
        ({}, {"url"}),
        ({"url": 123}, {"url"}),
    ],
)
def test_reserve_rejects_invalid_input(ctx, body: dict, fields: set[str]) -> None:
    """[OPB-REQ-F0810] 異常系: 規則に合わない値は400 invalid_input（項目ごとの理由付き）。
    予約は追加しない"""
    response = ctx.client.post(f"{BASE}/plugin-reservations", json=body)
    assert response.status_code == 400
    payload = response.json()
    assert payload["error"] == "invalid_input"
    assert set(payload["fields"]) == fields
    assert all(isinstance(reason, str) and reason for reason in payload["fields"].values())
    assert ctx.reservations.list(TARGET_ID) == []


def test_reserve_delete_installed_plugin(ctx) -> None:
    """[OPB-REQ-F0810] 正常系: 導入済みのプラグインの削除を予約する（[manual]を含む）"""
    ctx.client.post(f"{BASE}/plugin-reservations/delete", json={"name": "bar"})
    response = ctx.client.post(f"{BASE}/plugin-reservations/delete", json={"name": "manual_one"})
    assert response.status_code == 200
    assert response.json()["reservations"] == [
        {"kind": "delete", "name": "bar", "url": None, "ref": None},
        {"kind": "delete", "name": "manual_one", "url": None, "ref": None},
    ]


@pytest.mark.parametrize("name", ["not_installed", "../bar", "", None])
def test_reserve_delete_rejects_unknown_or_invalid_name(ctx, name) -> None:  # noqa: ANN001
    """[OPB-REQ-F0810] 異常系: 導入済みでない名前・規則に合わない名前は400 invalid_input"""
    response = ctx.client.post(f"{BASE}/plugin-reservations/delete", json={"name": name})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_input"
    assert set(response.json()["fields"]) == {"name"}
    assert ctx.reservations.list(TARGET_ID) == []


def test_cancel_one_reservation(ctx) -> None:
    """[OPB-REQ-F0810] 正常系: 予約の取消"""
    ctx.client.post(f"{BASE}/plugin-reservations/delete", json={"name": "bar"})
    ctx.client.post(f"{BASE}/plugin-reservations", json={"url": URL_AGILE})
    response = ctx.client.delete(f"{BASE}/plugin-reservations/bar")
    assert response.status_code == 200
    assert [r["name"] for r in response.json()["reservations"]] == ["redmine_agile"]


def test_cancel_all_reservations(ctx) -> None:
    """[OPB-REQ-F0810] 正常系: 予約の一括取消"""
    ctx.client.post(f"{BASE}/plugin-reservations/delete", json={"name": "bar"})
    response = ctx.client.delete(f"{BASE}/plugin-reservations")
    assert response.status_code == 200
    assert response.json() == {"reservations": []}


def test_reservation_operations_do_not_touch_reflect_job(ctx) -> None:
    """[OPB-REQ-F0813] 予約の操作は反映の実行中でも受け付ける（反映ジョブの排他を参照しない）"""
    ctx.service.current_job_status_dict = Mock(return_value={"status": "running", "target_id": TARGET_ID})
    response = ctx.client.post(f"{BASE}/plugin-reservations", json={"url": URL_AGILE})
    assert response.status_code == 200
    ctx.service.start.assert_not_awaited()


# ---- 反映の開始・中止・確認 ----


def test_start_reflect(ctx) -> None:
    """[OPB-REQ-F0812] 正常系: 開始を受け付けたら200 running"""
    response = ctx.client.post(f"{BASE}/plugin-reflect", json={"force_discard_backup": False})
    assert response.status_code == 200
    assert response.json() == {"status": "running"}
    ctx.service.start.assert_awaited_once_with(TARGET_ID, force_discard_backup=False)


def test_start_reflect_passes_force_discard_backup(ctx) -> None:
    """[OPB-REQ-F0819] 「バックアップを削除して続行」の再要求"""
    ctx.client.post(f"{BASE}/plugin-reflect", json={"force_discard_backup": True})
    ctx.service.start.assert_awaited_once_with(TARGET_ID, force_discard_backup=True)


def test_start_reflect_defaults_force_discard_backup_to_false(ctx) -> None:
    """[OPB-REQ-F0819] 本文が無い・指定が無い場合は破棄しない"""
    ctx.client.post(f"{BASE}/plugin-reflect")
    ctx.service.start.assert_awaited_once_with(TARGET_ID, force_discard_backup=False)


@pytest.mark.parametrize(
    ("error", "status_code", "payload"),
    [
        (JobSlotBusyError("provisioning"), 409, {"error": "job_running"}),
        (OperationConflictError(TARGET_ID), 409, {"error": "operation_in_progress"}),
        (
            BackupExistsError({"display_name": "old", "host_id": "h", "created_at": "2026-12-08T03:21:00Z"}),
            409,
            {"error": "backup_exists", "backup": {"display_name": "old", "host_id": "h", "created_at": "2026-12-08T03:21:00Z"}},
        ),
        (NoReservationsError(), 400, {"error": "no_reservations"}),
        (
            PreflightFailedError("対象ホストのDockerデーモンに接続できません"),
            400,
            {"error": "preflight_failed", "message": "対象ホストのDockerデーモンに接続できません"},
        ),
    ],
)
def test_start_reflect_maps_errors(ctx, error: Exception, status_code: int, payload: dict) -> None:
    """[OPB-REQ-F0811, F0813, F0815, F0819] 異常系: サービスの例外を応答へ対応付ける"""
    ctx.service.start = AsyncMock(side_effect=error)
    response = ctx.client.post(f"{BASE}/plugin-reflect", json={"force_discard_backup": False})
    assert response.status_code == status_code
    assert response.json() == payload


def test_cancel_reflect(ctx) -> None:
    """[OPB-REQ-F0814] 正常系: 中止"""
    response = ctx.client.post("/api/plugin-reflect/cancel")
    assert response.status_code == 200
    ctx.service.cancel.assert_awaited_once()


def test_cancel_reflect_when_not_running(ctx) -> None:
    """[OPB-REQ-F0814] 異常系: 実行中のジョブが無ければ409 not_running"""
    ctx.service.cancel = AsyncMock(side_effect=NotRunningError())
    response = ctx.client.post("/api/plugin-reflect/cancel")
    assert response.status_code == 409
    assert response.json() == {"error": "not_running"}


def test_acknowledge_reflect(ctx) -> None:
    """[OPB-REQ-F0812] 正常系: 結果の確認"""
    response = ctx.client.post("/api/plugin-reflect/acknowledge")
    assert response.status_code == 200
    ctx.service.acknowledge.assert_called_once_with()

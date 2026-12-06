"""TargetsApiRoutes (opbase.targets.api_routes) の単体テスト

【インターフェース前提（STEP4実装者はレビューのこと）】

    def create_router(
        session_store: SessionStore,
        state_cache: StateCacheService,
        entries: list[TargetEntry],
        agent_hub: AgentHub,
    ) -> APIRouter
        # GET /api/targets      -> レジストリ内容(entries) + state_cache.get_all() を
        #                          target_idで結合したJSON配列
        # GET /api/targets/{id} -> 1E-DESIGN-instance-detail-display.md参照（実機確認での
        #   レイテンシ改善により改修、design_log参照）。target_idに一致するentryが無ければ
        #   404。見つかった場合、state_cache.get(target_id)でキャッシュ済みTargetStateを
        #   引き、entry.url（urlparseでpath部分を抽出）をrelative_url_root、
        #   cached_state.redmine_bind（未キャッシュ時None）をredmine_bindとして
        #   agent_hub.request_instance_detail(entry.host_id, workspace_path=entry.workspace_path,
        #   relative_url_root=..., redmine_bind=...)を呼ぶ。
        #   ruby_version/plugins/db_connectionはcached_stateから、redmine_container.state
        #   はcached_state.runtime_stateから、db_container（cached_state.db_runtime_stateが
        #   Noneの場合はdb_container自体もNone）も同様にcached_stateから取る。
        #   agent呼び出しがok=Trueなら、data（redmine_container_name/db_container_name/
        #   disk_usage/publish_status）をredmine_container.name/db_container.name/
        #   disk_usage/publish_statusへ展開し、publish_status=="normal"の場合のみ
        #   publish_url=entry.urlを設定する（それ以外はNone）。detail_error=None。
        #   ok=Falseの場合、ruby_version/plugins/db_connection含む詳細フィールドはすべて
        #   Noneとし、detail_error=result.errorを設定する（画面全体の失敗表示、OPB-REQ-F0804）。

- 認証はGrafanaProxyServiceと同じパターン（`opbase.auth.routes.SESSION_COOKIE_NAME` クッキーを
  `session_store.verify()` で検証、未ログインは401）を踏襲する。
- レスポンス各要素は最低限 `id`, `display_name`, `host_id`, `url`,
  `runtime_state` を含む想定（テストではこれらのキーの存在・値のみ検証し、フィールド追加は
  妨げない）。JSON上のキー名は`id`だが、内部実装（`TargetState.target_id`・`_target_id()`）は
  `target_id`のまま（frontend側がAPI境界で`target.id`を前提にしていたため、キー名不一致に
  実機確認で気づき訂正した。design_log 2026-08-20エントリ参照。内部のPython変数名は
  変更していない）。

【追加インターフェース前提（20-DESIGN-INTERNAL.md「内部設計（追加2）」節、STEP4実装者はレビューのこと）】
- レスポンスへ`product`（`TargetEntry.product`由来）・`started_at`・`service_state`
  （いずれも`TargetState`由来）を追加する（OPB-REQ-F0506, OPB-REQ-F0601, OPB-REQ-F0602）。

【追加インターフェース前提（20-DESIGN-INTERNAL.md「内部設計（追加3）」節、STEP4実装者はレビューのこと）】
- レスポンスへ`redmine_version`（`TargetEntry.redmine_version`由来）を追加する
  （OPB-REQ-F0503, OPB-REQ-F0602）。

対応要件: OPB-REQ-F0503, OPB-REQ-F0504, OPB-REQ-F0506
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.auth.routes import SESSION_COOKIE_NAME
from opbase.targets.agent_hub import AgentInfoResult
from opbase.targets.api_routes import create_router
from opbase.targets.registry import TargetEntry
from opbase.targets.state_cache import TargetState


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


def make_cached_state(**overrides) -> TargetState:
    defaults = dict(
        target_id="primary",
        runtime_state="running",
        last_updated=datetime.now(timezone.utc),
        last_error=None,
        started_at="2026-08-20T02:05:11Z",
        service_state="normal",
        ruby_version="4.0.10",
        plugins=[{"name": "x", "source": None, "ref": None}],
        db_runtime_state="running",
        db_connection={"host": "db", "port": 5432, "published_port": None},
        redmine_bind="127.0.0.1:38080",
    )
    defaults.update(overrides)
    return TargetState(**defaults)


def make_client(
    logged_in: bool,
    agent_hub: Mock | None = None,
    cached_state: TargetState | None = None,
) -> tuple[TestClient, Mock, Mock]:
    entry = make_entry()
    if cached_state is None:
        cached_state = make_cached_state()
    state_cache = Mock()
    state_cache.get_all.return_value = [cached_state]
    state_cache.get.return_value = cached_state
    session_store = Mock()
    session_store.verify.return_value = Mock() if logged_in else None

    if agent_hub is None:
        agent_hub = Mock()
        agent_hub.request_instance_detail = AsyncMock(
            return_value=AgentInfoResult(ok=True, data={}, error=None)
        )

    app = FastAPI()
    app.include_router(create_router(session_store, state_cache, [entry], agent_hub))
    client = TestClient(app)
    if logged_in:
        client.cookies.set(SESSION_COOKIE_NAME, "dummy-signed-cookie")
    return client, state_cache, agent_hub


def test_get_targets_requires_login() -> None:
    """未ログインで401"""
    client, _, _ = make_client(logged_in=False)
    response = client.get("/api/targets")
    assert response.status_code == 401


def test_get_targets_returns_combined_list_when_logged_in() -> None:
    """ログイン済みでレジストリ+キャッシュ結合済みの一覧を返す"""
    client, _, _ = make_client(logged_in=True)
    response = client.get("/api/targets")
    assert response.status_code == 200

    body = response.json()
    assert len(body) == 1
    item = body[0]
    assert item["id"] == "primary"
    assert item["display_name"] == "本番Redmine"
    assert item["host_id"] == "redmine-host-1"
    assert "locality" not in item  # 2026-09-01廃止、16-DESIGN-locality-removal.md参照
    assert item["url"] == "https://primary.example.com/primary"
    assert item["runtime_state"] == "running"
    assert item["product"] == "redmine"
    assert item["redmine_version"] == "6.0.3"
    assert item["started_at"] == "2026-08-20T02:05:11Z"
    assert item["service_state"] == "normal"


def test_get_target_detail_requires_login() -> None:
    """未ログインでは401"""
    client, _, _ = make_client(logged_in=False)
    response = client.get("/api/targets/primary")
    assert response.status_code == 401


def test_get_target_detail_returns_404_when_target_id_unknown() -> None:
    client, _, _ = make_client(logged_in=True)
    response = client.get("/api/targets/no-such-id")
    assert response.status_code == 404


def test_get_target_detail_calls_agent_hub_with_entry_fields() -> None:
    """1E-DESIGN-instance-detail-display.md: entry.urlからrelative_url_rootを、
    state_cacheのキャッシュ値からredmine_bindを渡してagent_hub.request_instance_detail
    を呼ぶ（実機確認でのレイテンシ改善により、agentへはもうinfo --jsonを依頼しない）"""
    agent_hub = Mock()
    agent_hub.request_instance_detail = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={}, error=None)
    )
    client, _, agent_hub = make_client(logged_in=True, agent_hub=agent_hub)

    response = client.get("/api/targets/primary")

    assert response.status_code == 200
    agent_hub.request_instance_detail.assert_awaited_once_with(
        "redmine-host-1",
        workspace_path="/opt/redmine-workspaces/primary",
        relative_url_root="/primary",
        redmine_bind="127.0.0.1:38080",
    )


def test_get_target_detail_calls_agent_hub_with_none_redmine_bind_when_not_cached() -> None:
    """state_cache.get()がNone（起動直後等、まだ一度もポーリングが完了していない）場合、
    redmine_bind=Noneを渡す"""
    agent_hub = Mock()
    agent_hub.request_instance_detail = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={}, error=None)
    )
    client, state_cache, agent_hub = make_client(logged_in=True, agent_hub=agent_hub)
    state_cache.get.return_value = None

    response = client.get("/api/targets/primary")

    assert response.status_code == 200
    agent_hub.request_instance_detail.assert_awaited_once_with(
        "redmine-host-1",
        workspace_path="/opt/redmine-workspaces/primary",
        relative_url_root="/primary",
        redmine_bind=None,
    )
    body = response.json()
    assert body["ruby_version"] is None
    assert body["plugins"] is None
    assert body["db_connection"] is None
    assert body["redmine_container"]["state"] == "unknown"
    assert body["db_container"] is None


def test_get_target_detail_includes_merged_fields_when_agent_hub_ok() -> None:
    """OPB-REQ-F0801〜F0803: ruby_version/plugins/コンテナ状態/db_connectionは
    state_cacheのキャッシュ値から、コンテナ名・ディスク使用量・公開設定状態は
    agentからのdataから、それぞれレスポンスへ展開する。
    publish_status=normalの場合のみpublish_urlをentry.urlとする"""
    agent_hub = Mock()
    agent_hub.request_instance_detail = AsyncMock(
        return_value=AgentInfoResult(
            ok=True,
            data={
                "redmine_container_name": "primary-redmine-1",
                "db_container_name": "primary-db-1",
                "disk_usage": {
                    "workspace_bytes": 100,
                    "db_volume_bytes": 50,
                    "disk_total_bytes": 1000,
                    "disk_used_bytes": 400,
                    "disk_avail_bytes": 600,
                },
                "publish_status": "normal",
            },
            error=None,
        )
    )
    client, _, _ = make_client(logged_in=True, agent_hub=agent_hub)

    response = client.get("/api/targets/primary")

    assert response.status_code == 200
    body = response.json()
    assert body["ruby_version"] == "4.0.10"
    assert body["plugins"] == [{"name": "x", "source": None, "ref": None}]
    assert body["redmine_container"] == {"name": "primary-redmine-1", "state": "running"}
    assert body["db_container"] == {"name": "primary-db-1", "state": "running"}
    assert body["db_connection"] == {"host": "db", "port": 5432, "published_port": None}
    assert body["disk_usage"]["workspace_bytes"] == 100
    assert body["publish_status"] == "normal"
    assert body["publish_url"] == "https://primary.example.com/primary"
    assert body["detail_error"] is None


def test_get_target_detail_db_container_none_when_db_runtime_state_not_cached() -> None:
    """cached_state.db_runtime_stateがNone（旧RDCクローン等、db稼働状態が未取得）の場合、
    agentがdb_container_nameを返してもdb_container全体をNoneとする"""
    cached_state = make_cached_state(db_runtime_state=None)
    agent_hub = Mock()
    agent_hub.request_instance_detail = AsyncMock(
        return_value=AgentInfoResult(
            ok=True,
            data={
                "redmine_container_name": "primary-redmine-1",
                "db_container_name": "primary-db-1",
                "disk_usage": None,
                "publish_status": "normal",
            },
            error=None,
        )
    )
    client, _, _ = make_client(logged_in=True, agent_hub=agent_hub, cached_state=cached_state)

    response = client.get("/api/targets/primary")

    body = response.json()
    assert body["db_container"] is None


def test_get_target_detail_omits_publish_url_when_not_normal() -> None:
    agent_hub = Mock()
    agent_hub.request_instance_detail = AsyncMock(
        return_value=AgentInfoResult(
            ok=True, data={"publish_status": "unconfigured"}, error=None
        )
    )
    client, _, _ = make_client(logged_in=True, agent_hub=agent_hub)

    response = client.get("/api/targets/primary")

    body = response.json()
    assert body["publish_status"] == "unconfigured"
    assert body["publish_url"] is None


def test_get_target_detail_sets_detail_error_when_agent_hub_not_ok() -> None:
    """OPB-REQ-F0804: instance_detail_request自体が失敗した場合、画面全体の失敗表示用に
    detail_errorを設定し、他の詳細フィールドはすべてNoneとする"""
    agent_hub = Mock()
    agent_hub.request_instance_detail = AsyncMock(
        return_value=AgentInfoResult(ok=False, data=None, error="not_connected")
    )
    client, _, _ = make_client(logged_in=True, agent_hub=agent_hub)

    response = client.get("/api/targets/primary")

    assert response.status_code == 200
    body = response.json()
    assert body["detail_error"] == "not_connected"
    assert body["ruby_version"] is None
    assert body["plugins"] is None
    assert body["redmine_container"] is None
    assert body["db_container"] is None
    assert body["db_connection"] is None
    assert body["disk_usage"] is None
    assert body["publish_status"] is None
    assert body["publish_url"] is None
    # display_name等、レジストリ由来のフィールドは取得できているので表示を継続する
    assert body["display_name"] == "本番Redmine"

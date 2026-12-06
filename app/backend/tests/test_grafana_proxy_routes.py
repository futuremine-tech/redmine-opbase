"""結合テスト: GET /grafana/{path} をアプリ全体(create_app)経由で検証する

pytest-httpserver で実際のHTTPサーバを立て、grafanaの代わりとして応答させる。
grafanaの接続先・provision状態ファイルの参照先は、create_app() の引数（DI）として
明示的に差し替える。opbase.cnf（利用者向け設定）には含まれない、テスト・内部配線専用の
パラメータであり、本番はopbase.main.DEFAULT_GRAFANA_BASE_URL / DEFAULT_STATE_PATHの
既定値がそのまま使われる（20-DESIGN-INTERNAL.md「設計判断」参照）。

レジストリ移行に伴い、`create_app` は `targets_dir` DI引数も受け取る想定へ変更した
（test_auth_routes.py 冒頭のインターフェース前提コメント参照）。本ファイルのログインは
grafanaプロキシの認証前提を満たすためだけに必要なので、primaryのみの最小構成とする。

対応要件: OPB-REQ-F0300, OPB-REQ-F0403
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import httpx
import respx
import yaml
from fastapi.testclient import TestClient
from pytest_httpserver import HTTPServer

from opbase.config import Settings
from opbase.events import store as events_store
from opbase.main import create_app

PRIMARY_URL = "https://primary.example.com"


def make_client(tmp_path: Path, httpserver: HTTPServer) -> TestClient:
    state_path = tmp_path / "grafana-provision.json"
    state_path.write_text(
        json.dumps(
            {
                "provisioned_at": "2026-08-14T00:00:00Z",
                "service_account_id": 1,
                "service_account_token": "glsa_token",
                "admin_password": "password",
            }
        ),
        encoding="utf-8",
    )
    targets_dir = tmp_path / "opbase-targets.d"
    targets_dir.mkdir()
    with open(targets_dir / "primary.yml", "w", encoding="utf-8") as f:
        yaml.safe_dump(
            {
                "display_name": "本番Redmine",
                "host_id": "redmine-host-1",
                "workspace_path": "/opt/redmine-workspaces/primary",
                "url": PRIMARY_URL,
                "auth_delegation": "primary",
            },
            f,
        )
    settings = Settings(relative_url_root=None, agent_shared_secret="s3cr3t")
    app = create_app(
        settings,
        grafana_base_url=httpserver.url_for("/"),
        state_path=str(state_path),
        targets_dir=str(targets_dir),
    )
    # OPB-REQ-F0523（2026-09-04追加）: ログイン成功時にauthイベントを記録するようになった
    # ため、events.dbを明示的に初期化する（test_auth_routes.pyと同じ理由。create_app()は
    # 本番既定パスのままevents_store.init_db()を呼び、テスト環境では書き込めず失敗して
    # 黙って未初期化のままになるため）。
    events_store.init_db(str(tmp_path / "events.db"))
    return TestClient(app)


def login(client: TestClient) -> None:
    """テスト用ログインヘルパー: /api/auth/login を実際に通してセッションcookieを取得する"""
    response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert response.status_code == 200


def test_unauthenticated_grafana_request_returns_401(
    tmp_path: Path, httpserver: HTTPServer
) -> None:
    """OPB-REQ-F0300: 未ログインで401"""
    client = make_client(tmp_path, httpserver)
    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 401


@respx.mock
def test_authenticated_grafana_request_is_proxied(
    tmp_path: Path, httpserver: HTTPServer, redmine_admin_response: dict
) -> None:
    """OPB-REQ-F0403: ログイン済みで、モックgrafanaサーバのレスポンスが透過される。
    grafanaはGF_SERVER_SERVE_FROM_SUB_PATH=trueで動作するため、"/grafana" プレフィックス付きの
    パスで受信する"""
    httpserver.expect_request("/grafana/d/host-metrics").respond_with_data(
        "<html>dashboard</html>", content_type="text/html"
    )
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    # grafana役のpytest-httpserverへのリクエストのみ実ネットワークへ通す。
    # それ以外の未モックリクエストは respx の既定どおり AllMockedAssertionError で検知する。
    respx.route(url__startswith=httpserver.url_for("/")).pass_through()

    client = make_client(tmp_path, httpserver)
    login(client)

    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 200
    assert response.text == "<html>dashboard</html>"


@respx.mock
def test_gzip_compressed_upstream_response_is_forwarded_without_stale_content_encoding(
    tmp_path: Path, httpserver: HTTPServer, redmine_admin_response: dict
) -> None:
    """回帰テスト（実機確認、design_log 2026-08-23エントリ参照）: httpx.AsyncClient()は
    既定でgzip等のレスポンスを自動解凍し、upstream_response.contentは解凍済みの平文になる。
    このcontentをそのまま返しつつ、grafanaが付けた元のContent-Encoding: gzipヘッダーまで
    転送してしまうと、ブラウザ側が「圧縮されている」と誤認して解凍に失敗し
    （net::ERR_CONTENT_DECODING_FAILED）、$hostテンプレート変数の取得やパネルデータ取得が
    断続的に失敗する原因になっていた（Grafanaがレスポンスを圧縮するかどうかはサイズ次第の
    ため、大きめのレスポンスでのみ再現していた）。Content-Encodingヘッダーを転送しない
    ことを確認する。"""
    body = gzip.compress(b'{"status":"success"}')
    httpserver.expect_request("/grafana/api/ds/query").respond_with_data(
        body, content_type="application/json", headers={"Content-Encoding": "gzip"}
    )
    respx.get(f"{PRIMARY_URL}/users/current.json").mock(
        return_value=httpx.Response(200, json=redmine_admin_response)
    )
    respx.route(url__startswith=httpserver.url_for("/")).pass_through()

    client = make_client(tmp_path, httpserver)
    login(client)

    response = client.get("/grafana/api/ds/query")

    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert response.json() == {"status": "success"}

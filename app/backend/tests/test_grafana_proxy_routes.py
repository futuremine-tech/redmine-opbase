"""結合テスト: GET /grafana/{path} をアプリ全体(create_app)経由で検証する

pytest-httpserver で実際のHTTPサーバを立て、grafanaの代わりとして応答させる。
grafanaの接続先・provision状態ファイルの参照先は、create_app() の引数（DI）として
明示的に差し替える。opbase.cnf（利用者向け設定）には含まれない、テスト・内部配線専用の
パラメータであり、本番はopbase.main.DEFAULT_GRAFANA_BASE_URL / DEFAULT_STATE_PATHの
既定値がそのまま使われる（20-DESIGN-INTERNAL.md「設計判断」参照）。

ログインはgrafanaプロキシの認証前提を満たすためだけに必要なので、認証コンポーネントは
常に許可を返すスタブ（auth_component_stub.py）で代替する。

対応要件: OPB-REQ-F0300, OPB-REQ-F0403
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pytest_httpserver import HTTPServer

from auth_component_stub import AuthComponentStub

from opbase.config import Settings
from opbase.events import store as events_store
from opbase.main import create_app

@pytest.fixture
def auth_stub():
    with AuthComponentStub() as running:
        yield running


def make_client(tmp_path: Path, httpserver: HTTPServer, auth_socket_path: str) -> TestClient:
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
    settings = Settings(relative_url_root=None, agent_shared_secret="s3cr3t")
    app = create_app(
        settings,
        grafana_base_url=httpserver.url_for("/"),
        state_path=str(state_path),
        targets_dir=str(targets_dir),
        auth_socket_path=auth_socket_path,
    )
    # ログイン成功時のauthイベントの記録先。create_app()は本番既定パスで初期化しようと
    # するため、テスト用の一時DBへ向け直す。
    events_store.init_db(str(tmp_path / "events.db"))
    return TestClient(app)


def login(client: TestClient) -> None:
    """テスト用ログインヘルパー: /api/auth/login を実際に通してセッションcookieを取得する"""
    response = client.post(
        "/api/auth/login", json={"username": "admin_user", "password": "password"}
    )
    assert response.status_code == 200


def test_unauthenticated_grafana_request_returns_401(
    tmp_path: Path, httpserver: HTTPServer, auth_stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0300: 未ログインで401"""
    client = make_client(tmp_path, httpserver, auth_stub.socket_path)
    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 401


def test_authenticated_grafana_request_is_proxied(
    tmp_path: Path, httpserver: HTTPServer, auth_stub: AuthComponentStub
) -> None:
    """OPB-REQ-F0403: ログイン済みで、モックgrafanaサーバのレスポンスが透過される。
    grafanaはGF_SERVER_SERVE_FROM_SUB_PATH=trueで動作するため、"/grafana" プレフィックス付きの
    パスで受信する"""
    httpserver.expect_request("/grafana/d/host-metrics").respond_with_data(
        "<html>dashboard</html>", content_type="text/html"
    )
    client = make_client(tmp_path, httpserver, auth_stub.socket_path)
    login(client)

    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 200
    assert response.text == "<html>dashboard</html>"


def test_gzip_compressed_upstream_response_is_forwarded_without_stale_content_encoding(
    tmp_path: Path, httpserver: HTTPServer, auth_stub: AuthComponentStub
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
    client = make_client(tmp_path, httpserver, auth_stub.socket_path)
    login(client)

    response = client.get("/grafana/api/ds/query")

    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert response.json() == {"status": "success"}

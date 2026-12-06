"""GrafanaProxyService の単体テスト

session_store / state_store は Mock に差し替え、上流grafanaへのHTTP呼び出しは respx でモックする。

対応要件: OPB-REQ-F0300
"""
from __future__ import annotations

from unittest.mock import Mock

import httpx
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.provision.state import ProvisionState
from opbase.proxy.grafana_proxy import create_router

GRAFANA_URL = "http://grafana:3000"


def make_client(logged_in: bool, relative_url_root: str | None = None) -> TestClient:
    session_store = Mock()
    session_store.verify.return_value = Mock() if logged_in else None
    state_store = Mock()
    state_store.load.return_value = ProvisionState(
        provisioned_at="2026-08-14T00:00:00Z",
        service_account_id=1,
        service_account_token="glsa_token",
        admin_password="password",
    )
    app = FastAPI()
    app.include_router(
        create_router(session_store, state_store, GRAFANA_URL, relative_url_root)
    )
    return TestClient(app)


def test_unauthenticated_request_returns_401() -> None:
    """OPB-REQ-F0300: 未ログイン状態で /grafana/* へアクセスすると401を返す"""
    client = make_client(logged_in=False)
    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 401


@respx.mock
def test_authenticated_request_forwards_with_bearer_token() -> None:
    """OPB-REQ-F0300: ログイン済みの場合、保持しているservice account tokenをBearerとして
    付与し上流へ転送する。grafanaはGF_SERVER_SERVE_FROM_SUB_PATH=trueで動作するため、
    "/grafana" プレフィックスを外さずそのまま転送する"""
    upstream = respx.get(f"{GRAFANA_URL}/grafana/d/host-metrics").mock(
        return_value=httpx.Response(200, text="ok")
    )
    client = make_client(logged_in=True)
    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 200
    assert upstream.calls.last.request.headers["authorization"] == "Bearer glsa_token"


@respx.mock
def test_authenticated_request_includes_relative_url_root_in_upstream_path() -> None:
    """grafanaのroot_url/serve_from_sub_pathは外側のOPBASE_RELATIVE_URL_ROOTも含めた
    完全なパスで設定されるため、上流へ転送するURLにもrelative_url_rootを含める必要がある
    （実機確認で判明。含めないとgrafana側で二重リダイレクトが発生する）。"""
    upstream = respx.get(f"{GRAFANA_URL}/opbase/grafana/d/host-metrics").mock(
        return_value=httpx.Response(200, text="ok")
    )
    client = make_client(logged_in=True, relative_url_root="/opbase")
    response = client.get("/grafana/d/host-metrics")
    assert response.status_code == 200
    assert upstream.calls.last.request.url.path == "/opbase/grafana/d/host-metrics"


@respx.mock
def test_post_request_forwards_content_type_header() -> None:
    """OPB-REQ-F0300: POSTボディのContent-Typeを上流へ転送する。実機確認で、Content-Typeが
    欠落するとgrafanaがJSON POSTボディ（/api/ds/query等）を解釈できず400 'bad request data'
    になることが判明した。"""
    upstream = respx.post(f"{GRAFANA_URL}/grafana/api/ds/query").mock(
        return_value=httpx.Response(200, json={"results": {}})
    )
    client = make_client(logged_in=True)
    response = client.post(
        "/grafana/api/ds/query",
        json={"queries": []},
    )
    assert response.status_code == 200
    assert upstream.calls.last.request.headers["content-type"] == "application/json"

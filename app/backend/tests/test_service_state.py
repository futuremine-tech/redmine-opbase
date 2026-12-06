"""service_state.query_probe_success の単体テスト (新規モジュール)

【インターフェース前提（STEP4実装者はレビューのこと）】

    async def query_probe_success(
        prometheus_base_url: str, target_url: str, timeout: float = 5.0
    ) -> Literal["normal", "abnormal", "unknown"]: ...

Prometheus HTTP API
`GET {prometheus_base_url}/api/v1/query?query=probe_success{instance="<target_url>"}` を
問い合わせる。レスポンス形式は
`{"status":"success","data":{"resultType":"vector","result":[{"metric":{...},"value":[<ts>,"1"]}]}}`
で、`value[1]`は文字列（"1"/"0"）であることに注意（数値ではない、20-DESIGN-INTERNAL.md
「実装エージェントへの申し送り（追加分）」参照）。

- クエリ結果`result`が空なら`"unknown"`（未スクレイプ）。
- `value[1]`が`"1"`なら`"normal"`、それ以外（`"0"`等）なら`"abnormal"`。
- HTTP例外・タイムアウトはいずれも例外を送出せず`"unknown"`へフォールバックする
  （Prometheus自体の一時的な不調でHome画面全体を巻き込まないため）。

対応要件: OPB-REQ-F0506
"""
from __future__ import annotations

import httpx
import respx

from opbase.targets.service_state import query_probe_success

PROM_BASE_URL = "http://prometheus:9090"
TARGET_URL = "http://host.docker.internal/redmine7"


def _vector_response(value: str) -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {
                    "metric": {"__name__": "probe_success", "instance": TARGET_URL},
                    "value": [1755600000, value],
                }
            ],
        },
    }


_EMPTY_VECTOR_RESPONSE = {
    "status": "success",
    "data": {"resultType": "vector", "result": []},
}


@respx.mock
async def test_query_probe_success_returns_normal_when_value_is_1() -> None:
    """probe_successが1を返す場合、"normal"を返す"""
    route = respx.get(f"{PROM_BASE_URL}/api/v1/query").mock(
        return_value=httpx.Response(200, json=_vector_response("1"))
    )

    result = await query_probe_success(PROM_BASE_URL, TARGET_URL)

    assert result == "normal"
    assert route.called
    sent_query = route.calls.last.request.url.params["query"]
    assert "probe_success" in sent_query
    assert TARGET_URL in sent_query


@respx.mock
async def test_query_probe_success_returns_abnormal_when_value_is_0() -> None:
    """probe_successが0を返す場合、"abnormal"を返す"""
    respx.get(f"{PROM_BASE_URL}/api/v1/query").mock(
        return_value=httpx.Response(200, json=_vector_response("0"))
    )

    result = await query_probe_success(PROM_BASE_URL, TARGET_URL)

    assert result == "abnormal"


@respx.mock
async def test_query_probe_success_returns_unknown_when_result_empty() -> None:
    """クエリ結果が空（result: []、まだ一度もスクレイプされていない）の場合、"unknown"を返す"""
    respx.get(f"{PROM_BASE_URL}/api/v1/query").mock(
        return_value=httpx.Response(200, json=_EMPTY_VECTOR_RESPONSE)
    )

    result = await query_probe_success(PROM_BASE_URL, TARGET_URL)

    assert result == "unknown"


@respx.mock
async def test_query_probe_success_returns_unknown_on_connection_error() -> None:
    """Prometheusへの接続失敗の場合、例外を送出せず"unknown"を返す"""
    respx.get(f"{PROM_BASE_URL}/api/v1/query").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    result = await query_probe_success(PROM_BASE_URL, TARGET_URL)

    assert result == "unknown"


@respx.mock
async def test_query_probe_success_returns_unknown_on_timeout() -> None:
    """Prometheusへの問い合わせがタイムアウトした場合、例外を送出せず"unknown"を返す"""
    respx.get(f"{PROM_BASE_URL}/api/v1/query").mock(
        side_effect=httpx.TimeoutException("timeout")
    )

    result = await query_probe_success(PROM_BASE_URL, TARGET_URL)

    assert result == "unknown"

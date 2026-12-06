"""service_state: Prometheus HTTP APIへ probe_success を問い合わせる
(20-DESIGN-INTERNAL.md「内部設計（追加2）」節参照)

`StateCacheService.run_cycle_once` から、`registry.resolve_auth_url(entry)` で解決した
URLを使って呼び出される。Prometheus自体への疎通に失敗した場合もHome画面全体を巻き込まない
よう、例外を送出せず"unknown"へフォールバックする。

対応要件: OPB-REQ-F0506
"""
from __future__ import annotations

from typing import Literal

import httpx

ServiceState = Literal["normal", "abnormal", "unknown"]


async def query_probe_success(
    prometheus_base_url: str, target_url: str, timeout: float = 5.0
) -> ServiceState:
    """`GET {prometheus_base_url}/api/v1/query?query=probe_success{instance="<target_url>"}`
    を呼ぶ。クエリ結果の`result`配列が空なら"unknown"（未スクレイプ）、値が"1"なら"normal"、
    それ以外（"0"等）なら"abnormal"を返す。HTTP例外・タイムアウトはいずれも例外を送出せず
    "unknown"へフォールバックする。

    Prometheusのレスポンス `value` は `[<timestamp>, "<value>"]` の形式で、2番目の要素は
    文字列であることに注意（数値ではない、20-DESIGN-INTERNAL.md
    「実装エージェントへの申し送り（追加分）」参照）。
    """
    query = f'probe_success{{instance="{target_url}"}}'
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                f"{prometheus_base_url}/api/v1/query", params={"query": query}
            )
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPError:
        return "unknown"

    result = body.get("data", {}).get("result", [])
    if not result:
        return "unknown"

    value = result[0]["value"][1]
    return "normal" if value == "1" else "abnormal"

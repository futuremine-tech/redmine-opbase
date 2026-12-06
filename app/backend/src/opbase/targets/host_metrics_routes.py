"""host_metrics_routes: GET /internal/host-metrics
(13-DESIGN-host-selection-and-metrics.md「3. インターフェース設計」参照)

HostMetricsCacheの内容をPrometheusのテキスト形式(exposition format)で返す、Prometheus
スクレイプ専用のエンドポイント。ホストへは非公開（OPB-REQ-F0101、内部ネットワークからのみ
到達可能なdocker-compose構成に依る。ルーティング自体に認証は設けない）。

メトリクス名・ラベルは既存F0501のPromQLが参照する名前と揃える（`node_cpu_seconds_total`・
`node_memory_MemTotal_bytes`・`node_memory_MemAvailable_bytes`・`node_filesystem_size_bytes`・
`node_filesystem_avail_bytes`）。全メトリクスへ`host`ラベルを付与する。

対応要件: OPB-REQ-F0509
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from opbase.targets.host_metrics_cache import HostMetricsCache


def _render(host_metrics_cache: HostMetricsCache) -> str:
    lines: list[str] = []
    for host_id, data in host_metrics_cache.all().items():
        for mode, value in data.get("cpu_seconds", {}).items():
            lines.append(f'node_cpu_seconds_total{{host="{host_id}",mode="{mode}"}} {value}')
        if "mem_total_bytes" in data:
            lines.append(f'node_memory_MemTotal_bytes{{host="{host_id}"}} {data["mem_total_bytes"]}')
        if "mem_available_bytes" in data:
            lines.append(
                f'node_memory_MemAvailable_bytes{{host="{host_id}"}} {data["mem_available_bytes"]}'
            )
        for fs in data.get("filesystems", []):
            mountpoint = fs["mountpoint"]
            lines.append(
                f'node_filesystem_size_bytes{{host="{host_id}",mountpoint="{mountpoint}"}} '
                f'{fs["size_bytes"]}'
            )
            lines.append(
                f'node_filesystem_avail_bytes{{host="{host_id}",mountpoint="{mountpoint}"}} '
                f'{fs["avail_bytes"]}'
            )
    return "\n".join(lines) + ("\n" if lines else "")


def create_router(host_metrics_cache: HostMetricsCache) -> APIRouter:
    router = APIRouter()

    @router.get("/internal/host-metrics")
    async def host_metrics() -> PlainTextResponse:
        return PlainTextResponse(_render(host_metrics_cache), media_type="text/plain; version=0.0.4")

    return router

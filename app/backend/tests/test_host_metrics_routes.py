"""host_metrics_routes (opbase.targets.host_metrics_routes) の単体テスト

`GET /internal/host-metrics`: HostMetricsCacheの内容をPrometheusのテキスト形式
（exposition format）で返す、Prometheusスクレイプ専用のエンドポイント
（13-DESIGN-host-selection-and-metrics.md「3. インターフェース設計」参照）。
ホストへは非公開（OPB-REQ-F0101、docker-compose上でapp:8080として内部ネットワークからのみ
到達可能。ルーティング自体に認証は設けない＝Grafanaプロキシ等の認証必須ルートとは異なる。
Prometheusの内部scrapeのみを想定する）。

【インターフェース前提（STEP4実装者はレビューのこと）】

    def create_router(host_metrics_cache: HostMetricsCache) -> APIRouter
        # GET /internal/host-metrics -> text/plain; Prometheus exposition format

- 出力するメトリクス名・ラベルは、既存F0501のPromQLが参照する名前
  （`node_cpu_seconds_total`・`node_memory_MemTotal_bytes`・`node_memory_MemAvailable_bytes`・
  `node_filesystem_size_bytes`・`node_filesystem_avail_bytes`）と揃える。全メトリクスへ
  `host`ラベルを付与し、Grafana側の`$host`テンプレート変数で絞り込めるようにする。
  `node_cpu_seconds_total`には`data["cpu_seconds"]`の各キー（"idle"/"user"/"system"/"iowait"等）
  を`mode`ラベルとして展開する。`node_filesystem_*_bytes`には`data["filesystems"]`の各要素の
  `mountpoint`を`mountpoint`ラベルとして展開する。
- キャッシュが空（`host_metrics_cache.all()`が空辞書）の場合も200 OKで空のexposition
  format（メトリクス行0件）を返す。Prometheus側でscrapeエラーにしないため。

対応要件: OPB-REQ-F0509
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.host_metrics_routes import create_router


def make_client(cache: HostMetricsCache) -> TestClient:
    app = FastAPI()
    app.include_router(create_router(cache))
    return TestClient(app)


SAMPLE_DATA = {
    "cpu_seconds": {"idle": 12345.6, "user": 234.5},
    "mem_total_bytes": 16000000000,
    "mem_available_bytes": 8000000000,
    "filesystems": [
        {"mountpoint": "/", "fstype": "ext4", "size_bytes": 500000000000, "avail_bytes": 300000000000},
    ],
}


def test_returns_200_with_text_plain_content_type() -> None:
    """スクレイプ対象としてPrometheusが期待するcontent-typeで200を返す"""
    cache = HostMetricsCache()
    client = make_client(cache)

    response = client.get("/internal/host-metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")


def test_empty_cache_returns_200_with_no_metric_lines() -> None:
    """OPB-REQ-F0509: キャッシュが空でもエラーにせず200・メトリクス行0件を返す
    （agent未接続時にPrometheus側のscrapeを失敗させないため）"""
    cache = HostMetricsCache()
    client = make_client(cache)

    response = client.get("/internal/host-metrics")

    assert "node_cpu_seconds_total" not in response.text


def test_single_host_metrics_are_exposed_with_host_label() -> None:
    """OPB-REQ-F0509: キャッシュ済みの値がhostラベル付きでPrometheus形式に変換される"""
    cache = HostMetricsCache()
    cache.set("mattani-PC", SAMPLE_DATA)
    client = make_client(cache)

    body = client.get("/internal/host-metrics").text

    assert 'node_cpu_seconds_total{host="mattani-PC",mode="idle"} 12345.6' in body
    assert 'node_cpu_seconds_total{host="mattani-PC",mode="user"} 234.5' in body
    assert 'node_memory_MemTotal_bytes{host="mattani-PC"} 16000000000' in body
    assert 'node_memory_MemAvailable_bytes{host="mattani-PC"} 8000000000' in body
    assert 'node_filesystem_size_bytes{host="mattani-PC",mountpoint="/"} 500000000000' in body
    assert 'node_filesystem_avail_bytes{host="mattani-PC",mountpoint="/"} 300000000000' in body


def test_multiple_hosts_are_each_labeled_distinctly() -> None:
    """OPB-REQ-F0509: 複数ホスト分キャッシュされている場合、それぞれhostラベルで区別される"""
    cache = HostMetricsCache()
    cache.set("host-a", {**SAMPLE_DATA, "mem_total_bytes": 1000})
    cache.set("host-b", {**SAMPLE_DATA, "mem_total_bytes": 2000})
    client = make_client(cache)

    body = client.get("/internal/host-metrics").text

    assert 'node_memory_MemTotal_bytes{host="host-a"} 1000' in body
    assert 'node_memory_MemTotal_bytes{host="host-b"} 2000' in body

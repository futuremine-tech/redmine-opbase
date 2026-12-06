"""HostMetricsCache (opbase.targets.host_metrics_cache) の単体テスト

13-DESIGN-host-selection-and-metrics.md「2. 方式設計」で新設。opbase-agentから取得した
ホスト別メトリクス（CPU/メモリ/ディスク使用量）の最新値をホスト識別子をキーにin-memoryで
保持する（Prometheusスクレイプ用エンドポイント`host_metrics_routes.py`が読み出す）。

【インターフェース前提（STEP4実装者はレビューのこと）】

    class HostMetricsCache:
        def set(self, host_id: str, data: dict) -> None: ...
        def get(self, host_id: str) -> dict | None: ...
        def all(self) -> dict[str, dict]: ...
        def mem_pct(self, host_id: str) -> float | None: ...

- `data`の形状は、opbase-agentからの`host_metrics_result`応答の`data`フィールドと同一
  （`cpu_seconds`・`mem_total_bytes`・`mem_available_bytes`・`filesystems`）。
  HostMetricsCache自身はこの中身を解釈せず、そのまま保持・返却するだけの単純なストアとする。
- ユーザー確認済み方針（2026-08-23）: 取得失敗時は既存値を保持する（本キャッシュ自体が
  失敗時にクリアする責務は持たない。呼び出し元のstate_cache.pyが、成功時のみ`set`を呼ぶ
  ことで実現する）。
- `mem_pct()`（OPB #196）: `mem_total_bytes`/`mem_available_bytes`からメモリ使用率(%)を
  算出する。保持している生データには`mem_pct`キー自体が存在しないため（上記の通り
  `metrics.collect()`と同じ形状）、`provisioning_service.run_preflight()`が誤って
  `.get("mem_pct", 0)`としてキャッシュから直接読もうとしていたのがバグの原因だった
  （常にデフォルト値0が使われ、メモリ使用率によるプリフライトブロックが恒久的に機能
  していなかった。design_log参照）。生データが無い、または`mem_total_bytes`が0の場合は
  Noneを返す。

対応要件: OPB-REQ-F0509, F0709
"""
from __future__ import annotations

from opbase.targets.host_metrics_cache import HostMetricsCache


def test_get_returns_none_for_unknown_host() -> None:
    """未知のホストIDに対してはNoneを返す"""
    cache = HostMetricsCache()
    assert cache.get("host-unknown") is None


def test_set_then_get_returns_stored_value() -> None:
    """set()で保存した値がget()で取得できる"""
    cache = HostMetricsCache()
    data = {"cpu_seconds": {"idle": 100.0}, "mem_total_bytes": 1000, "mem_available_bytes": 500}

    cache.set("host-a", data)

    assert cache.get("host-a") == data


def test_set_overwrites_existing_value_for_same_host() -> None:
    """同一ホストへの再度のset()は既存値を上書きする"""
    cache = HostMetricsCache()
    cache.set("host-a", {"mem_total_bytes": 1000})
    cache.set("host-a", {"mem_total_bytes": 2000})

    assert cache.get("host-a") == {"mem_total_bytes": 2000}


def test_all_returns_all_stored_hosts() -> None:
    """all()は保存済みの全ホスト分のhost_id -> dataマッピングを返す"""
    cache = HostMetricsCache()
    cache.set("host-a", {"mem_total_bytes": 1000})
    cache.set("host-b", {"mem_total_bytes": 2000})

    assert cache.all() == {
        "host-a": {"mem_total_bytes": 1000},
        "host-b": {"mem_total_bytes": 2000},
    }


def test_all_returns_empty_dict_when_nothing_stored() -> None:
    """何も保存されていない場合、all()は空辞書を返す"""
    cache = HostMetricsCache()
    assert cache.all() == {}


class TestMemPct:
    """OPB #196: mem_total_bytes/mem_available_bytesからのメモリ使用率(%)算出"""

    def test_computes_percentage_from_raw_bytes(self) -> None:
        cache = HostMetricsCache()
        cache.set("host-a", {"mem_total_bytes": 1_000_000, "mem_available_bytes": 150_000})

        assert cache.mem_pct("host-a") == 85.0

    def test_returns_none_for_unknown_host(self) -> None:
        cache = HostMetricsCache()
        assert cache.mem_pct("host-unknown") is None

    def test_returns_none_when_mem_total_bytes_is_zero(self) -> None:
        cache = HostMetricsCache()
        cache.set("host-a", {"mem_total_bytes": 0, "mem_available_bytes": 0})

        assert cache.mem_pct("host-a") is None

    def test_returns_none_when_mem_total_bytes_missing(self) -> None:
        cache = HostMetricsCache()
        cache.set("host-a", {"cpu_seconds": {"idle": 100.0}})

        assert cache.mem_pct("host-a") is None

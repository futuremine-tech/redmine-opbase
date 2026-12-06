"""HostMetricsCache: ホスト別メトリクスの最新値をin-memoryで保持する
(13-DESIGN-host-selection-and-metrics.md「2. 方式設計」参照)

opbase-agentから取得した`host_metrics_result`の`data`をそのまま保持・返却するだけの単純な
ストアで、値自体の解釈（メトリクス名・単位等）は行わない。取得失敗時に既存値をクリアするか
どうかの判断はstate_cache.py側の責務とし、本クラス自身はクリアの仕組みを持たない
（ユーザー確認済み方針2026-08-23: 失敗時も既存値を保持する）。

対応要件: OPB-REQ-F0509
"""
from __future__ import annotations


class HostMetricsCache:
    def __init__(self) -> None:
        self._values: dict[str, dict] = {}

    def set(self, host_id: str, data: dict) -> None:
        self._values[host_id] = data

    def get(self, host_id: str) -> dict | None:
        return self._values.get(host_id)

    def mem_pct(self, host_id: str) -> float | None:
        """OPB #196: メモリ使用率(%)を生データ（mem_total_bytes/mem_available_bytes）から
        算出する。保持している生データには`mem_pct`キー自体が存在しない
        （`metrics.collect()`と同じ形状のため）。CPU使用率と異なり前回サイクルとの
        差分が不要なため、1回のスナップショットから計算できる（state_cache.pyの
        `_pct_metrics_from_raw()`と同じ計算式、新規作成の事前チェック向け）。
        生データが無い、または`mem_total_bytes`が0の場合はNoneを返す。"""
        data = self._values.get(host_id)
        if data is None:
            return None
        mem_total = data.get("mem_total_bytes")
        mem_available = data.get("mem_available_bytes")
        if not mem_total or mem_available is None:
            return None
        return (mem_total - mem_available) / mem_total * 100

    def all(self) -> dict[str, dict]:
        return dict(self._values)

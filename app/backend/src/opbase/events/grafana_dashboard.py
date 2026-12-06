"""`host-metrics.json.template`から実効しきい値を埋め込んだ`host-metrics.json`を生成する
(20-DESIGN-INTERNAL.md「#### events/grafana_dashboard.py」参照)

対応要件: OPB-REQ-F0010, F0517
"""
from __future__ import annotations

import os

from opbase.events.thresholds import Thresholds

_PLACEHOLDERS = {
    "__CPU_WARNING_PCT__": "cpu_warning_pct",
    "__MEM_WARNING_PCT__": "mem_warning_pct",
    "__MEM_CRITICAL_PCT__": "mem_critical_pct",
    "__DISK_WARNING_PCT__": "disk_warning_pct",
    "__DISK_CRITICAL_PCT__": "disk_critical_pct",
}


def render(template_path: str, output_path: str, thresholds: Thresholds) -> None:
    """`template_path`のJSONテンプレートを読み込み、プレースホルダーを`thresholds`の
    実効値で文字列置換し、`output_path`へ書き出す。"""
    with open(template_path, encoding="utf-8") as f:
        content = f.read()

    for placeholder, field_name in _PLACEHOLDERS.items():
        value = getattr(thresholds, field_name)
        content = content.replace(f'"{placeholder}"', str(value))
        content = content.replace(placeholder, str(value))

    directory = os.path.dirname(output_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(content)

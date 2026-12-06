"""events/grafana_dashboard.py (`render`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/grafana_dashboard.py」参照)

【インターフェース前提（STEP4実装者はレビューのこと）】

    def render(template_path: str, output_path: str, thresholds: Thresholds) -> None: ...

対応要件: OPB-REQ-F0010, F0517
"""
from __future__ import annotations

import json
from pathlib import Path

from opbase.events.grafana_dashboard import render
from opbase.events.thresholds import Thresholds


def test_placeholders_are_replaced_with_effective_threshold_values(
    tmp_path: Path, grafana_dashboard_template_path: Path
) -> None:
    """OPB-REQ-F0010: テンプレートのプレースホルダーがThresholdsの実効値へ置換される"""
    output_path = tmp_path / "host-metrics.json"

    render(str(grafana_dashboard_template_path), str(output_path), Thresholds())

    content = output_path.read_text(encoding="utf-8")
    assert "__CPU_WARNING_PCT__" not in content
    assert "__MEM_WARNING_PCT__" not in content
    assert "__MEM_CRITICAL_PCT__" not in content
    assert "__DISK_WARNING_PCT__" not in content
    assert "__DISK_CRITICAL_PCT__" not in content


def test_output_file_is_valid_json(tmp_path: Path, grafana_dashboard_template_path: Path) -> None:
    """OPB-REQ-F0010: 出力ファイルが有効なJSONとしてパースできる"""
    output_path = tmp_path / "host-metrics.json"

    render(str(grafana_dashboard_template_path), str(output_path), Thresholds())

    with open(output_path, encoding="utf-8") as f:
        parsed = json.load(f)
    assert isinstance(parsed, dict)


def test_custom_thresholds_are_reflected_in_output(
    tmp_path: Path, grafana_dashboard_template_path: Path
) -> None:
    """OPB-REQ-F0010: 環境変数でカスタマイズしたしきい値が出力へ反映される
    （既定値との差分で検証）"""
    default_output = tmp_path / "default.json"
    custom_output = tmp_path / "custom.json"

    render(str(grafana_dashboard_template_path), str(default_output), Thresholds())
    render(
        str(grafana_dashboard_template_path),
        str(custom_output),
        Thresholds(cpu_warning_pct=70, mem_warning_pct=60, disk_warning_pct=50),
    )

    default_content = default_output.read_text(encoding="utf-8")
    custom_content = custom_output.read_text(encoding="utf-8")
    assert default_content != custom_content
    assert "70" in custom_content
    assert "60" in custom_content
    assert "50" in custom_content

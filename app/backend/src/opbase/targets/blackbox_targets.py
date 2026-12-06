"""blackbox_targets: レジストリからPrometheus file_sd形式のJSONを生成・書き出す
(20-DESIGN-INTERNAL.md「内部設計（追加2）」節参照)

`targets/run_once.py`（entrypoint、既存のレジストリ構造検証に続けて呼ぶ想定。構造検証が
失敗した場合は呼ばない）から呼び出される。

対応要件: OPB-REQ-F0507
"""
from __future__ import annotations

import json
from pathlib import Path

from opbase.targets import registry
from opbase.targets.registry import TargetEntry


def write_file_sd(entries: list[TargetEntry], output_path: Path) -> None:
    """各エントリの`registry.resolve_auth_url(entry)`を集め、Prometheusの
    `file_sd_configs`用ターゲットファイル形式`[{"targets": [...]}]`を`output_path`へ
    JSONとして書き出す。`resolve_auth_url`が`None`を返すエントリ（`url`欠落。通常
    `validate()`済みのため発生しない）は対象から除外する。URL解決ロジックは
    `registry.resolve_auth_url`を再利用し、本モジュールで`host.docker.internal`書き換え等を
    重複実装しない。"""
    targets = [
        resolved
        for entry in entries
        if (resolved := registry.resolve_auth_url(entry)) is not None
    ]

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump([{"targets": targets}], f)

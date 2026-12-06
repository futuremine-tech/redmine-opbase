"""CPU/メモリ/ディスクしきい値・ログイン失敗しきい値の定数
(20-DESIGN-INTERNAL.md「#### events/thresholds.py」参照)

対応要件: OPB-REQ-F0010, F0517, F0519
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class Thresholds:
    cpu_warning_pct: int = 95
    cpu_critical_streak: int = 3
    mem_warning_pct: int = 85
    mem_critical_pct: int = 95
    disk_warning_pct: int = 80
    disk_critical_pct: int = 90
    login_failure_threshold: int = 5
    login_failure_window_seconds: int = 300
    twofa_failure_threshold: int = 3
    twofa_failure_window_seconds: int = 300


_ENV_VAR_BY_FIELD = {
    "cpu_warning_pct": "OPBASE_THRESHOLD_CPU_WARNING_PCT",
    "cpu_critical_streak": "OPBASE_THRESHOLD_CPU_CRITICAL_STREAK",
    "mem_warning_pct": "OPBASE_THRESHOLD_MEM_WARNING_PCT",
    "mem_critical_pct": "OPBASE_THRESHOLD_MEM_CRITICAL_PCT",
    "disk_warning_pct": "OPBASE_THRESHOLD_DISK_WARNING_PCT",
    "disk_critical_pct": "OPBASE_THRESHOLD_DISK_CRITICAL_PCT",
    # 2026-08-26追加: login_failure_*/twofa_failure_*は元々フィールドとしては存在していたが
    # 環境変数マッピングに含まれておらず、運用者が変更する手段が無かった（実機確認・
    # ユーザー指摘による修正）。
    "login_failure_threshold": "OPBASE_THRESHOLD_LOGIN_FAILURE_COUNT",
    "login_failure_window_seconds": "OPBASE_THRESHOLD_LOGIN_FAILURE_WINDOW_SECONDS",
    "twofa_failure_threshold": "OPBASE_THRESHOLD_TWOFA_FAILURE_COUNT",
    "twofa_failure_window_seconds": "OPBASE_THRESHOLD_TWOFA_FAILURE_WINDOW_SECONDS",
}


def load_from_env(env: Mapping[str, str]) -> Thresholds:
    """OPBASE_THRESHOLD_*環境変数（設定されていれば）で既定値を上書きしたThresholdsを返す"""
    overrides: dict[str, int] = {}
    for field in fields(Thresholds):
        env_var = _ENV_VAR_BY_FIELD.get(field.name)
        if env_var is None:
            continue
        value = env.get(env_var)
        if value is not None and value != "":
            overrides[field.name] = int(value)
    return Thresholds(**overrides)

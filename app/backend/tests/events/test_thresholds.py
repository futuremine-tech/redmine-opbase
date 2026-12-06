"""events/thresholds.py の単体テスト (20-DESIGN-INTERNAL.md「#### events/thresholds.py」参照)

【インターフェース前提（STEP4実装者はレビューのこと）】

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

    def load_from_env(env: Mapping[str, str]) -> Thresholds: ...

【2026-08-26追加】login_failure_*/twofa_failure_*も、CPU/メモリ/ディスクと同様に
OPBASE_THRESHOLD_*環境変数で上書きできる（変数名は
OPBASE_THRESHOLD_LOGIN_FAILURE_COUNT/OPBASE_THRESHOLD_LOGIN_FAILURE_WINDOW_SECONDS/
OPBASE_THRESHOLD_TWOFA_FAILURE_COUNT/OPBASE_THRESHOLD_TWOFA_FAILURE_WINDOW_SECONDS。
実機確認で、当初この2フィールドだけ環境変数マッピングに含まれていなかったことが
判明したための修正、ユーザー指摘）。

対応要件: OPB-REQ-F0010, F0517, F0519
"""
from __future__ import annotations

from opbase.events.thresholds import Thresholds, load_from_env


def test_load_from_env_returns_defaults_when_unset() -> None:
    """OPB-REQ-F0010: 環境変数未設定時は既定値（CPU95/3, メモリ85/95, ディスク80/90）を返す"""
    thresholds = load_from_env({})
    assert thresholds == Thresholds(
        cpu_warning_pct=95,
        cpu_critical_streak=3,
        mem_warning_pct=85,
        mem_critical_pct=95,
        disk_warning_pct=80,
        disk_critical_pct=90,
    )


def test_load_from_env_overrides_all_when_set() -> None:
    """OPB-REQ-F0010: OPBASE_THRESHOLD_CPU_WARNING_PCT等が設定されている場合、
    その値で上書きされる"""
    env = {
        "OPBASE_THRESHOLD_CPU_WARNING_PCT": "80",
        "OPBASE_THRESHOLD_CPU_CRITICAL_STREAK": "5",
        "OPBASE_THRESHOLD_MEM_WARNING_PCT": "70",
        "OPBASE_THRESHOLD_MEM_CRITICAL_PCT": "90",
        "OPBASE_THRESHOLD_DISK_WARNING_PCT": "60",
        "OPBASE_THRESHOLD_DISK_CRITICAL_PCT": "75",
    }
    thresholds = load_from_env(env)
    assert thresholds.cpu_warning_pct == 80
    assert thresholds.cpu_critical_streak == 5
    assert thresholds.mem_warning_pct == 70
    assert thresholds.mem_critical_pct == 90
    assert thresholds.disk_warning_pct == 60
    assert thresholds.disk_critical_pct == 75


def test_load_from_env_partial_override_keeps_other_defaults() -> None:
    """OPB-REQ-F0010: 一部の変数のみ設定されている場合、残りは既定値のまま保持される"""
    thresholds = load_from_env({"OPBASE_THRESHOLD_CPU_WARNING_PCT": "80"})
    assert thresholds.cpu_warning_pct == 80
    assert thresholds.cpu_critical_streak == 3
    assert thresholds.mem_warning_pct == 85
    assert thresholds.mem_critical_pct == 95
    assert thresholds.disk_warning_pct == 80
    assert thresholds.disk_critical_pct == 90


def test_thresholds_dataclass_defaults() -> None:
    """Thresholds()を引数無しで生成した場合の既定値一式"""
    thresholds = Thresholds()
    assert thresholds.cpu_warning_pct == 95
    assert thresholds.cpu_critical_streak == 3
    assert thresholds.mem_warning_pct == 85
    assert thresholds.mem_critical_pct == 95
    assert thresholds.disk_warning_pct == 80
    assert thresholds.disk_critical_pct == 90
    assert thresholds.login_failure_threshold == 5
    assert thresholds.login_failure_window_seconds == 300
    assert thresholds.twofa_failure_threshold == 3
    assert thresholds.twofa_failure_window_seconds == 300


def test_load_from_env_overrides_login_and_twofa_failure_thresholds() -> None:
    """OPB-REQ-F0519, F0520: 実機確認で判明した不足の回帰テスト（2026-08-26）:
    login_failure_threshold/window_seconds・twofa_failure_threshold/window_secondsは
    Thresholdsのフィールドとしては存在していたが、CPU/メモリ/ディスクとは異なり
    OPBASE_THRESHOLD_*環境変数で上書きできる対象に含まれていなかった。ユーザー指摘に
    より対応する環境変数を追加した。"""
    env = {
        "OPBASE_THRESHOLD_LOGIN_FAILURE_COUNT": "10",
        "OPBASE_THRESHOLD_LOGIN_FAILURE_WINDOW_SECONDS": "600",
        "OPBASE_THRESHOLD_TWOFA_FAILURE_COUNT": "4",
        "OPBASE_THRESHOLD_TWOFA_FAILURE_WINDOW_SECONDS": "120",
    }
    thresholds = load_from_env(env)
    assert thresholds.login_failure_threshold == 10
    assert thresholds.login_failure_window_seconds == 600
    assert thresholds.twofa_failure_threshold == 4
    assert thresholds.twofa_failure_window_seconds == 120


def test_load_from_env_keeps_login_and_twofa_defaults_when_unset() -> None:
    """OPB-REQ-F0519, F0520: 未設定時は既定値（5回/300秒、3回/300秒）を維持する"""
    thresholds = load_from_env({})
    assert thresholds.login_failure_threshold == 5
    assert thresholds.login_failure_window_seconds == 300
    assert thresholds.twofa_failure_threshold == 3
    assert thresholds.twofa_failure_window_seconds == 300

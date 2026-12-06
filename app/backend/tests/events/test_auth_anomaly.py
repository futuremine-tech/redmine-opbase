"""events/auth_anomaly.py (`LoginFailureTracker`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/auth_anomaly.py」参照)

【インターフェース前提（20-DESIGN-INTERNAL.md、STEP4実装者はレビューのこと）】

    class LoginFailureTracker:
        def record_failure(self) -> bool: ...
        def record_success(self) -> None: ...

「依存先: なし（collections.deque等でsliding windowを実装）」（20-DESIGN-INTERNAL.md備考）
とあるため、本クラスはin-memory・同期実装と判断した。sliding window（既定5回/5分）の時間
経過は`time.monotonic()`を用いる実装を想定し、`opbase.events.auth_anomaly.time.monotonic`
をmonkeypatchして制御する（STEP4実装が別の時計取得方法を使う場合はテスト側の修正が必要）。

対応要件: OPB-REQ-F0519
"""
from __future__ import annotations

import pytest

from opbase.events.auth_anomaly import LoginFailureTracker


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr("opbase.events.auth_anomaly.time.monotonic", fake)
    return fake


def test_record_failure_returns_false_below_threshold(clock: FakeClock) -> None:
    """OPB-REQ-F0519: 5回未満の失敗ではrecord_failureがFalseを返す"""
    tracker = LoginFailureTracker()
    for _ in range(4):
        assert tracker.record_failure() is False


def test_record_failure_returns_true_on_fifth_within_window(clock: FakeClock) -> None:
    """OPB-REQ-F0519: 5回目の失敗（5分以内）でrecord_failureがTrueを返す"""
    tracker = LoginFailureTracker()
    results = [tracker.record_failure() for _ in range(5)]
    assert results == [False, False, False, False, True]


def test_record_failure_stays_false_after_threshold_until_reset(clock: FakeClock) -> None:
    """OPB-REQ-F0519: 6回目以降は成功/ウィンドウ経過までリセットされずFalseを返す
    （重複通知防止）"""
    tracker = LoginFailureTracker()
    for _ in range(5):
        tracker.record_failure()
    assert tracker.record_failure() is False
    assert tracker.record_failure() is False


def test_record_success_resets_and_five_more_failures_trigger_again(clock: FakeClock) -> None:
    """OPB-REQ-F0519: record_success後は再度5回でTrueを返す"""
    tracker = LoginFailureTracker()
    for _ in range(5):
        tracker.record_failure()
    tracker.record_success()

    results = [tracker.record_failure() for _ in range(5)]
    assert results == [False, False, False, False, True]


def test_failures_outside_window_are_not_counted(clock: FakeClock) -> None:
    """OPB-REQ-F0519: ウィンドウ（5分）経過後の失敗はカウントがリセットされる"""
    tracker = LoginFailureTracker()
    for _ in range(4):
        tracker.record_failure()

    clock.advance(301)  # 5分(300秒)経過、ウィンドウ外の4回は失効する

    for _ in range(4):
        assert tracker.record_failure() is False

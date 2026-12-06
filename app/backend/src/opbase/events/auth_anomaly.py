"""opbase自身のログイン失敗をsliding windowで追跡する`LoginFailureTracker`
(20-DESIGN-INTERNAL.md「#### events/auth_anomaly.py」参照)

in-memory・同期実装（`RedmineAuthService`が保持する）。`time.monotonic()`で経過時間を判定する。

対応要件: OPB-REQ-F0519
"""
from __future__ import annotations

import time
from collections import deque

DEFAULT_THRESHOLD = 5
DEFAULT_WINDOW_SECONDS = 300.0


class LoginFailureTracker:
    def __init__(
        self,
        threshold: int = DEFAULT_THRESHOLD,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
    ) -> None:
        self._threshold = threshold
        self._window_seconds = window_seconds
        self._failures: deque[float] = deque()
        self._triggered = False

    def record_failure(self) -> bool:
        """直近`window_seconds`以内の失敗回数を数え、閾値に達した時点（かつ直前に
        リセット済みの場合のみ）でTrueを返す。ウィンドウ経過で古い失敗が失効し件数が
        閾値未満へ戻った場合も、`record_success`と同様に再通知可能な状態へ暗黙的に
        リセットする（14-DESIGN-event-monitoring.md「認証異常検知」節: 「成功ログイン
        またはウィンドウ経過でリセットする」）。"""
        now = time.monotonic()
        self._failures.append(now)
        cutoff = now - self._window_seconds
        while self._failures and self._failures[0] < cutoff:
            self._failures.popleft()

        if len(self._failures) < self._threshold:
            self._triggered = False
            return False
        if self._triggered:
            return False
        self._triggered = True
        return True

    def record_success(self) -> None:
        """失敗カウントをリセットする。"""
        self._failures.clear()
        self._triggered = False

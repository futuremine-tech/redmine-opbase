"""JobSlot: 新規作成とプラグインの反映が共有する「システム全体で同時に1件まで」のジョブスロット
(1G-DESIGN-plugin-management.md 5.1節参照)

`try_acquire`は同期メソッドで、最初の`await`より前に呼ぶ。asyncioの単一スレッドでの実行を前提に、
判定と取得の間に他の要求が割り込めないようにする。

対応要件: OPB-REQ-F0701, F0813
"""
from __future__ import annotations


class JobSlotBusyError(RuntimeError):
    """他のジョブ（新規作成または反映）が実行中。`kind`は実行中のジョブの種別"""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class JobSlot:
    def __init__(self) -> None:
        self._holder: str | None = None

    def try_acquire(self, kind: str) -> None:
        """保持者がいなければkind（"provisioning" | "plugin_reflect"）で取得する。
        保持中ならJobSlotBusyError(保持者の種別)を送出する"""
        if self._holder is not None:
            raise JobSlotBusyError(self._holder)
        self._holder = kind

    def release(self, kind: str) -> None:
        """kindが保持者と一致する場合のみ解放する（他の種別の保持は解放しない）"""
        if self._holder == kind:
            self._holder = None

    @property
    def holder(self) -> str | None:
        return self._holder

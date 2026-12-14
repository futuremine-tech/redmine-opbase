"""PluginReservationStore: プラグインの追加・更新・削除の予約（backendのメモリに保持）
(1G-DESIGN-plugin-management.md 7.1節参照)

予約はインスタンス（target_id）ごとに、名前単位で1件にまとめる。SQLは経由しない。

対応要件: OPB-REQ-F0810
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal


@dataclass(frozen=True)
class Reservation:
    kind: Literal["add", "update", "delete"]
    name: str
    url: str | None  # deleteではNone
    ref: str | None  # 省略時・deleteではNone

    def to_dict(self) -> dict:
        return asdict(self)


class PluginReservationStore:
    def __init__(self) -> None:
        self._by_target: dict[str, list[Reservation]] = {}

    def list(self, target_id: str) -> list[Reservation]:
        return list(self._by_target.get(target_id, []))

    def upsert(self, target_id: str, reservation: Reservation) -> list[Reservation]:
        """同じ名前の予約を取り除いてから末尾へ追加し、一覧を返す"""
        current = [r for r in self._by_target.get(target_id, []) if r.name != reservation.name]
        current.append(reservation)
        self._by_target[target_id] = current
        return list(current)

    def remove(self, target_id: str, name: str) -> list[Reservation]:
        current = [r for r in self._by_target.get(target_id, []) if r.name != name]
        if current:
            self._by_target[target_id] = current
        else:
            self._by_target.pop(target_id, None)
        return list(current)

    def clear(self, target_id: str) -> None:
        self._by_target.pop(target_id, None)

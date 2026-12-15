"""PluginReservationStore (opbase.targets.plugin_reservation_store) の単体テスト

予約はbackendのメモリに、インスタンスごと・名前単位で1件にまとめて保持する
（1G-DESIGN-plugin-management.md 7.1節）。

対応要件: OPB-REQ-F0810
"""
from __future__ import annotations

from opbase.targets.plugin_reservation_store import PluginReservationStore, Reservation

ADD_FOO = Reservation(kind="add", name="foo", url="https://example.com/foo.git", ref=None)
DELETE_BAR = Reservation(kind="delete", name="bar", url=None, ref=None)
UPDATE_BAZ = Reservation(kind="update", name="baz", url="https://example.com/baz.git", ref="v2")


def test_list_is_empty_initially() -> None:
    """[OPB-REQ-F0810] 正常系: 予約が無ければ空"""
    assert PluginReservationStore().list("t1") == []


def test_upsert_appends_in_order() -> None:
    """[OPB-REQ-F0810] 正常系: 予約を積んだ順に保持する"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    store.upsert("t1", DELETE_BAR)
    assert store.upsert("t1", UPDATE_BAZ) == [ADD_FOO, DELETE_BAR, UPDATE_BAZ]
    assert store.list("t1") == [ADD_FOO, DELETE_BAR, UPDATE_BAZ]


def test_upsert_replaces_same_name_and_moves_to_end() -> None:
    """[OPB-REQ-F0810] 同じ名前への予約は1件にまとめ、後から積んだ予約で置き換える"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    store.upsert("t1", DELETE_BAR)
    replaced = Reservation(kind="add", name="foo", url="https://example.com/foo2.git", ref="main")
    assert store.upsert("t1", replaced) == [DELETE_BAR, replaced]


def test_remove_cancels_one_reservation() -> None:
    """[OPB-REQ-F0810] 正常系: 名前を指定して取り消す"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    store.upsert("t1", DELETE_BAR)
    assert store.remove("t1", "foo") == [DELETE_BAR]


def test_remove_unknown_name_is_noop() -> None:
    """[OPB-REQ-F0810] 異常系: 予約に無い名前の取消は何もしない"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    assert store.remove("t1", "unknown") == [ADD_FOO]
    assert store.remove("t2", "foo") == []


def test_clear_cancels_all_reservations() -> None:
    """[OPB-REQ-F0810] 正常系: 一括取消"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    store.upsert("t1", DELETE_BAR)
    store.clear("t1")
    assert store.list("t1") == []


def test_reservations_are_independent_per_target() -> None:
    """[OPB-REQ-F0810] インスタンスごとに独立して保持する"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    store.upsert("t2", DELETE_BAR)
    store.clear("t1")
    assert store.list("t1") == []
    assert store.list("t2") == [DELETE_BAR]


def test_list_returns_copy() -> None:
    """[OPB-REQ-F0810] 返した一覧を変更しても保持している予約は変わらない（反映の開始時点の写し）"""
    store = PluginReservationStore()
    store.upsert("t1", ADD_FOO)
    snapshot = store.list("t1")
    snapshot.append(DELETE_BAR)
    assert store.list("t1") == [ADD_FOO]

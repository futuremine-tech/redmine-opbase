"""JobSlot (opbase.targets.job_slot) の単体テスト

新規作成とプラグインの反映が共有する「システム全体で同時に1件まで」のジョブスロット
（1G-DESIGN-plugin-management.md 5.1節）。

対応要件: OPB-REQ-F0701, F0813
"""
from __future__ import annotations

import pytest

from opbase.targets.job_slot import JobSlot, JobSlotBusyError


def test_holder_is_none_initially() -> None:
    """[OPB-REQ-F0813] 正常系: 初期状態では誰も保持していない"""
    assert JobSlot().holder is None


def test_try_acquire_sets_holder() -> None:
    """[OPB-REQ-F0813] 正常系: 取得すると保持者になる"""
    slot = JobSlot()
    slot.try_acquire("plugin_reflect")
    assert slot.holder == "plugin_reflect"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("provisioning", "plugin_reflect"),
        ("plugin_reflect", "provisioning"),
        ("plugin_reflect", "plugin_reflect"),
        ("provisioning", "provisioning"),
    ],
)
def test_try_acquire_rejects_while_held(first: str, second: str) -> None:
    """[OPB-REQ-F0701, F0813] 異常系: 保持中は、新規作成・反映のいずれも取得できず、
    実行中のジョブの種別を伝える"""
    slot = JobSlot()
    slot.try_acquire(first)
    with pytest.raises(JobSlotBusyError) as excinfo:
        slot.try_acquire(second)
    assert excinfo.value.kind == first
    assert slot.holder == first


def test_release_allows_next_acquire() -> None:
    """[OPB-REQ-F0813] 正常系: 解放すると次のジョブが取得できる"""
    slot = JobSlot()
    slot.try_acquire("provisioning")
    slot.release("provisioning")
    assert slot.holder is None
    slot.try_acquire("plugin_reflect")
    assert slot.holder == "plugin_reflect"


def test_release_by_other_kind_is_ignored() -> None:
    """[OPB-REQ-F0813] 異常系: 保持者と異なる種別の解放では解放しない"""
    slot = JobSlot()
    slot.try_acquire("provisioning")
    slot.release("plugin_reflect")
    assert slot.holder == "provisioning"


def test_release_when_not_held_is_noop() -> None:
    """[OPB-REQ-F0813] 保持されていない状態での解放は何もしない"""
    slot = JobSlot()
    slot.release("plugin_reflect")
    assert slot.holder is None

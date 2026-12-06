"""CPU/メモリ/ディスクのしきい値評価（streak管理含む）・復旧イベント
(20-DESIGN-INTERNAL.md「#### events/threshold_detector.py」参照)

対応要件: OPB-REQ-F0010, F0517
"""
from __future__ import annotations

from datetime import datetime, timezone

from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity
from opbase.events.thresholds import Thresholds

_METRICS = ("cpu", "mem", "disk")


def _label(metric: str) -> str:
    return {"cpu": "CPU使用率", "mem": "メモリ使用率", "disk": "ディスク使用率"}[metric]


async def _evaluate_cpu(host_id: str, pct: float, thresholds: Thresholds, store) -> None:
    state_key = f"threshold:{host_id}:cpu"
    previous = await store.get_event_state(state_key) or {"streak": 0, "level": "normal"}
    streak = previous.get("streak", 0)
    level = previous.get("level", "normal")

    if pct > thresholds.cpu_warning_pct:
        streak += 1
        new_level = level
        event: Event | None = None
        # cpu_critical_streakが1に設定された場合、初回超過が即座にcriticalとなるべき
        # （streak==1とstreak==critical_streakが同時に成立しうるため、critical判定を
        # warning判定より優先する）。
        if streak >= thresholds.cpu_critical_streak:
            if level != "critical":
                new_level = "critical"
                event = _make_event(
                    host_id,
                    Severity.CRITICAL,
                    f"{_label('cpu')}の超過が{streak}回連続しました（{pct:.1f}%）",
                )
        elif streak == 1:
            new_level = "warning"
            event = _make_event(
                host_id, Severity.WARNING, f"{_label('cpu')}が{thresholds.cpu_warning_pct}%を超過しました（{pct:.1f}%）"
            )
        if event is not None:
            await recorder.record(event, store, None)
        await store.set_event_state(state_key, {"streak": streak, "level": new_level})
    else:
        if streak != 0 and level in ("warning", "critical"):
            recovery = _make_event(
                host_id, Severity.INFO, f"{_label('cpu')}が正常範囲に復旧しました（{pct:.1f}%）"
            )
            await recorder.record(recovery, store, None)
        await store.set_event_state(state_key, {"streak": 0, "level": "normal"})


async def _evaluate_single_sample(
    metric: str,
    host_id: str,
    pct: float,
    warning_pct: int,
    critical_pct: int,
    store,
) -> None:
    state_key = f"threshold:{host_id}:{metric}"
    previous = await store.get_event_state(state_key) or {"level": "normal"}
    level = previous.get("level", "normal")

    if pct > critical_pct:
        new_level = "critical"
    elif pct > warning_pct:
        new_level = "warning"
    else:
        new_level = "normal"

    if new_level == level:
        return

    if new_level == "normal":
        event = _make_event(
            host_id, Severity.INFO, f"{_label(metric)}が正常範囲に復旧しました（{pct:.1f}%）"
        )
    elif new_level == "critical":
        event = _make_event(
            host_id, Severity.CRITICAL, f"{_label(metric)}が{critical_pct}%を超過しました（{pct:.1f}%）"
        )
    else:
        event = _make_event(
            host_id, Severity.WARNING, f"{_label(metric)}が{warning_pct}%を超過しました（{pct:.1f}%）"
        )

    await recorder.record(event, store, None)
    await store.set_event_state(state_key, {"level": new_level})


def _make_event(host_id: str, severity: Severity, message: str) -> Event:
    return Event(
        id=None,
        occurred_at=datetime.now(timezone.utc),
        host_id=host_id,
        instance_key=None,
        instance_display_name=None,
        event_type=EventType.RESOURCE_THRESHOLD,
        severity=severity,
        message=message,
        detail=None,
    )


async def evaluate_host(host_id: str, metrics, thresholds: Thresholds, store) -> None:
    """`host_metrics_cache`の最新値を受け取り、CPU/メモリ/ディスクそれぞれについて
    `event_states`の前回状態と比較し、変化があれば`recorder.record()`（warning/critical/
    復旧info）し`store.set_event_state`を更新する。"""
    await _evaluate_cpu(host_id, metrics.cpu_pct, thresholds, store)
    await _evaluate_single_sample(
        "mem", host_id, metrics.mem_pct, thresholds.mem_warning_pct, thresholds.mem_critical_pct, store
    )
    await _evaluate_single_sample(
        "disk", host_id, metrics.disk_pct, thresholds.disk_warning_pct, thresholds.disk_critical_pct, store
    )

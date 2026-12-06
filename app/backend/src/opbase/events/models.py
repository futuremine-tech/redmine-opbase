"""イベントの共通データモデル (20-DESIGN-INTERNAL.md「#### events/models.py」参照)

対応要件: OPB-REQ-F0514, F0515
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class EventType(str, Enum):
    SYSTEM_LOG = "system_log"
    REDMINE_LOG = "redmine_log"
    AUTH = "auth"
    RESOURCE_THRESHOLD = "resource_threshold"
    CONTAINER = "container"
    PROCESS = "process"
    JOB = "job"  # 未使用、予約のみ（OPB-REQ-F0608はスコープ外）
    MONITORING_ERROR = "monitoring_error"


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass
class Event:
    id: int | None
    occurred_at: datetime
    host_id: str | None
    instance_key: str | None
    instance_display_name: str | None
    event_type: EventType
    severity: Severity
    message: str
    detail: str | None

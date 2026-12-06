"""SQLite（標準ライブラリ`sqlite3`）による events/log_cursors/event_states の読み書き
(20-DESIGN-INTERNAL.md「#### events/store.py」参照)

モジュール内にシングルトン的な状態（sqlite3接続、asyncio.Lock）を持つ設計（既存
`AgentHub`・`HostMetricsCache`と同じ流儀、備考参照）。`init_db`のみ、接続生成というI/Oを
起動時に一度だけ行う性質上、同期関数とする。それ以外の関数はSQLite読み書きを
`asyncio.Lock`で直列化するため非同期関数とする。

`threshold_detector`・`monitoring_error`のエッジトリガー判定は`get_event_state`→判定→
`set_event_state`の順で呼ぶ想定（各関数個別に`asyncio.Lock`で直列化されるため、SQLite書き込み
自体は安全。呼び出し側テストはstore自体をMock/AsyncMockで代替するダックタイピング前提のため、
検知ロジック側は本モジュール固有の追加APIには依存しない）。

対応要件: OPB-REQ-F0007, F0512, F0513
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from typing import Literal

from opbase.events.models import Event, EventType, Severity

_connection: sqlite3.Connection | None = None
_lock = asyncio.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  occurred_at TEXT NOT NULL,
  host_id TEXT,
  instance_key TEXT,
  instance_display_name TEXT,
  event_type TEXT NOT NULL,
  severity TEXT NOT NULL,
  message TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_occurred_at ON events(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_host ON events(host_id);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type);

CREATE TABLE IF NOT EXISTS log_cursors (
  source_key TEXT PRIMARY KEY,
  state TEXT
);

CREATE TABLE IF NOT EXISTS event_states (
  state_key TEXT PRIMARY KEY,
  state TEXT,
  updated_at TEXT
);
"""


def init_db(db_path: str) -> None:
    """`db_path`への接続を確立し、テーブル未作成時に作成する（`CREATE TABLE IF NOT EXISTS`）。

    テスト時は一時ディレクトリ配下のファイルパスを渡すことでデータ分離する
    （`AppFactory`の`state_path`と同じ流儀、実ファイルパスはDIで差し替え可能）。
    """
    global _connection
    if _connection is not None:
        _connection.close()
    connection = sqlite3.connect(db_path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.executescript(_SCHEMA)
    connection.commit()
    _connection = connection


def _conn() -> sqlite3.Connection:
    if _connection is None:
        raise RuntimeError("events.store.init_db() must be called before use")
    return _connection


def _row_to_event(row: sqlite3.Row) -> Event:
    return Event(
        id=row["id"],
        occurred_at=datetime.fromisoformat(row["occurred_at"]),
        host_id=row["host_id"],
        instance_key=row["instance_key"],
        instance_display_name=row["instance_display_name"],
        event_type=EventType(row["event_type"]),
        severity=Severity(row["severity"]),
        message=row["message"],
        detail=row["detail"],
    )


async def insert_event(event: Event) -> int:
    async with _lock:
        cursor = _conn().execute(
            """
            INSERT INTO events (
                occurred_at, host_id, instance_key, instance_display_name,
                event_type, severity, message, detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.occurred_at.isoformat(),
                event.host_id,
                event.instance_key,
                event.instance_display_name,
                event.event_type.value,
                event.severity.value,
                event.message,
                event.detail,
            ),
        )
        _conn().commit()
        return int(cursor.lastrowid)


async def query_events(
    host: str | None,
    instance: str | None,
    event_type: str | None,
    severity: str | None,
    order: Literal["asc", "desc"] = "desc",
    limit: int = 500,
) -> list[Event]:
    conditions: list[str] = []
    params: list[str] = []
    if host is not None:
        conditions.append("host_id = ?")
        params.append(host)
    if instance is not None:
        conditions.append("instance_key = ?")
        params.append(instance)
    if event_type is not None:
        conditions.append("event_type = ?")
        params.append(event_type)
    if severity is not None:
        conditions.append("severity = ?")
        params.append(severity)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    order_clause = "DESC" if order == "desc" else "ASC"
    query = (
        f"SELECT * FROM events {where_clause} "
        f"ORDER BY occurred_at {order_clause}, id {order_clause} LIMIT ?"
    )
    params.append(str(limit))

    async with _lock:
        rows = _conn().execute(query, params).fetchall()
    return [_row_to_event(row) for row in rows]


async def delete_older_than(cutoff: datetime) -> int:
    async with _lock:
        cursor = _conn().execute(
            "DELETE FROM events WHERE occurred_at < ?", (cutoff.isoformat(),)
        )
        _conn().commit()
        return cursor.rowcount


async def get_log_cursor(source_key: str) -> dict | None:
    async with _lock:
        row = _conn().execute(
            "SELECT state FROM log_cursors WHERE source_key = ?", (source_key,)
        ).fetchone()
    if row is None:
        return None
    return json.loads(row["state"])


async def set_log_cursor(source_key: str, state: dict) -> None:
    async with _lock:
        _conn().execute(
            """
            INSERT INTO log_cursors (source_key, state) VALUES (?, ?)
            ON CONFLICT(source_key) DO UPDATE SET state = excluded.state
            """,
            (source_key, json.dumps(state)),
        )
        _conn().commit()


async def get_event_state(state_key: str) -> dict | None:
    async with _lock:
        row = _conn().execute(
            "SELECT state FROM event_states WHERE state_key = ?", (state_key,)
        ).fetchone()
    if row is None:
        return None
    return json.loads(row["state"])


async def set_event_state(state_key: str, state: dict) -> None:
    async with _lock:
        _conn().execute(
            """
            INSERT INTO event_states (state_key, state, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(state_key) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at
            """,
            (state_key, json.dumps(state), datetime.now(timezone.utc).isoformat()),
        )
        _conn().commit()

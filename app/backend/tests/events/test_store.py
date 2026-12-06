"""events/store.py の単体テスト (20-DESIGN-INTERNAL.md「内部設計（追加5）」参照)

まだ存在しない opbase.events.store / opbase.events.models を import するため、本ファイルは
ImportError/ModuleNotFoundError で失敗する（STEP3のRED状態として意図的）。

【インターフェース前提（20-DESIGN-INTERNAL.md、STEP4実装者はレビューのこと）】

    def init_db(db_path: str) -> None: ...
    async def insert_event(event: Event) -> int: ...
    async def query_events(host: str | None, instance: str | None, event_type: str | None,
                            severity: str | None, order: Literal["asc", "desc"] = "desc",
                            limit: int = 500) -> list[Event]: ...
    async def delete_older_than(cutoff: datetime) -> int: ...
    async def get_log_cursor(source_key: str) -> dict | None: ...
    async def set_log_cursor(source_key: str, state: dict) -> None: ...
    async def get_event_state(state_key: str) -> dict | None: ...
    async def set_event_state(state_key: str, state: dict) -> None: ...

store.py は「モジュール内にシングルトン的な状態（DBコネクション、asyncio.Lock）を持つ」設計
（20-DESIGN-INTERNAL.md「#### events/store.py」備考参照）のため、public関数群をmodule-level
関数として扱う（クラスをインスタンス化しない）。`init_db`のみ、sqlite3接続の生成というI/Oを
起動時に一度だけ行う性質上、同期関数と判断した。それ以外の関数はSQLite読み書きを
`asyncio.Lock`で直列化する設計（備考参照）のため非同期関数と判断した（本ファイル作成時点の
STEP3実装者の判断。書き込み系のみが非同期という可能性もあるため、STEP4実装時に相違があれば
テスト側の修正が必要）。

各テストは`init_db(tmp_path配下の一時ファイル)`を最初に呼びテスト間のデータ分離を行う
（「実装エージェントへの申し送り」20-DESIGN-INTERNAL.md参照: 一時ディレクトリ・:memory:を使う）。

対応要件: OPB-REQ-F0007, F0512, F0513
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from opbase.events import store
from opbase.events.models import Event, EventType, Severity


def make_event(
    *,
    occurred_at: datetime,
    host_id: str = "host-a",
    instance_key: str | None = "primary",
    event_type: EventType = EventType.SYSTEM_LOG,
    severity: Severity = Severity.WARNING,
    message: str = "something happened",
) -> Event:
    return Event(
        id=None,
        occurred_at=occurred_at,
        host_id=host_id,
        instance_key=instance_key,
        instance_display_name="本番Redmine",
        event_type=event_type,
        severity=severity,
        message=message,
        detail=None,
    )


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    path = str(tmp_path / "events.db")
    store.init_db(path)
    return path


async def test_insert_event_then_query_events_includes_it(db_path: str) -> None:
    """OPB-REQ-F0512: insert_event後、query_events（フィルタ無し）に含まれる"""
    event = make_event(occurred_at=datetime.now(timezone.utc))
    event_id = await store.insert_event(event)
    assert isinstance(event_id, int)

    results = await store.query_events(None, None, None, None)
    assert len(results) == 1
    assert results[0].message == "something happened"


async def test_query_events_order_desc_then_asc(db_path: str) -> None:
    """OPB-REQ-F0513: query_eventsがorder="asc"/"desc"で発生日時順を切り替える"""
    base = datetime(2026, 8, 24, tzinfo=timezone.utc)
    await store.insert_event(make_event(occurred_at=base, message="first"))
    await store.insert_event(make_event(occurred_at=base + timedelta(minutes=1), message="second"))

    desc = await store.query_events(None, None, None, None, order="desc")
    assert [e.message for e in desc] == ["second", "first"]

    asc = await store.query_events(None, None, None, None, order="asc")
    assert [e.message for e in asc] == ["first", "second"]


async def test_query_events_filters_are_and_combined(db_path: str) -> None:
    """OPB-REQ-F0513: host/instance/type/severityフィルタがAND条件で機能する"""
    now = datetime.now(timezone.utc)
    await store.insert_event(
        make_event(
            occurred_at=now,
            host_id="host-a",
            instance_key="primary",
            event_type=EventType.CONTAINER,
            severity=Severity.CRITICAL,
            message="match",
        )
    )
    await store.insert_event(
        make_event(
            occurred_at=now,
            host_id="host-a",
            instance_key="primary",
            event_type=EventType.CONTAINER,
            severity=Severity.WARNING,
            message="wrong-severity",
        )
    )
    await store.insert_event(
        make_event(
            occurred_at=now,
            host_id="host-b",
            instance_key="primary",
            event_type=EventType.CONTAINER,
            severity=Severity.CRITICAL,
            message="wrong-host",
        )
    )

    results = await store.query_events("host-a", "primary", "container", "critical")
    assert [e.message for e in results] == ["match"]


async def test_query_events_limit_restricts_count(db_path: str) -> None:
    """OPB-REQ-F0513: limitで件数が制限される"""
    now = datetime.now(timezone.utc)
    for i in range(5):
        await store.insert_event(make_event(occurred_at=now + timedelta(seconds=i), message=f"e{i}"))

    results = await store.query_events(None, None, None, None, limit=2)
    assert len(results) == 2


async def test_delete_older_than_removes_only_older_events(db_path: str) -> None:
    """OPB-REQ-F0007: delete_older_thanが指定日時より古いイベントのみ削除する"""
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    recent = datetime(2026, 8, 24, tzinfo=timezone.utc)
    await store.insert_event(make_event(occurred_at=old, message="old"))
    await store.insert_event(make_event(occurred_at=recent, message="recent"))

    deleted_count = await store.delete_older_than(datetime(2026, 6, 1, tzinfo=timezone.utc))

    assert deleted_count == 1
    remaining = await store.query_events(None, None, None, None)
    assert [e.message for e in remaining] == ["recent"]


async def test_log_cursor_round_trip(db_path: str) -> None:
    """get_log_cursor/set_log_cursorの往復が一致する"""
    assert await store.get_log_cursor("system:host-a") is None
    await store.set_log_cursor("system:host-a", {"cursor": "s=abc123"})
    assert await store.get_log_cursor("system:host-a") == {"cursor": "s=abc123"}


async def test_event_state_round_trip(db_path: str) -> None:
    """get_event_state/set_event_stateの往復が一致する"""
    assert await store.get_event_state("threshold:host-a:cpu") is None
    await store.set_event_state("threshold:host-a:cpu", {"streak": 2, "level": "warning"})
    assert await store.get_event_state("threshold:host-a:cpu") == {"streak": 2, "level": "warning"}

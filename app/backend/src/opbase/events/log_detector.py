"""`log_check_request`送信・denylist適用・認証失敗シグネチャ分類・プロセス異常判定・
イベント記録 (20-DESIGN-INTERNAL.md「#### events/log_detector.py」参照)

対応要件: OPB-REQ-F0008, F0009, F0516, F0519(Redmine分), F0520, F0606, F0609
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone

from opbase.events import recorder
from opbase.events.models import Event, EventType, Severity
from opbase.events.thresholds import Thresholds

logger = logging.getLogger(__name__)

# Redmine本体への直接ログイン失敗を示す既知のログパターン(F0520の実現方法)。
# 「Failed login for '<user>' from <ip> at <timestamp> UTC」(WARNレベル)は実機確認で
# 確定した(2026-08-26追加)。
AUTH_FAILURE_SIGNATURES: list[re.Pattern] = [re.compile(r"Failed login for")]

# 二要素認証の再入力(=コード誤り。ロックアウトとなる3回目は判定不能なため対象外、
# design_log 2026-08-26エントリ参照)を示す合成マーカー。実際のRedmineログは複数行に
# またがる状態相関(リクエストUUID単位でProcessing by AccountController#twofa行と
# Redirected to .../account/twofa/confirm行を突き合わせる)が必要で単純な正規表現一致
# では判定できないため、agent側(opbase_agent/log_reader.py
# `_synthesize_twofa_failure_markers`)が相関済みの合成行として送ってくる。この
# プレフィックスは実際のRedmineログには出現しない固定文字列であり、agent側の
# `TWOFA_RETRY_MARKER_PREFIX`と手動で同期させる(両ファイルにコメントで相互参照を残す)。
TWOFA_FAILURE_SIGNATURES: list[re.Pattern] = [re.compile(r"^\[opbase-synthetic-twofa-retry\]")]


def _make_event(
    *,
    host_id: str | None,
    instance_key: str | None = None,
    instance_display_name: str | None = None,
    event_type: EventType,
    severity: Severity,
    message: str,
    detail: str | None = None,
) -> Event:
    return Event(
        id=None,
        occurred_at=datetime.now(timezone.utc),
        host_id=host_id,
        instance_key=instance_key,
        instance_display_name=instance_display_name,
        event_type=event_type,
        severity=severity,
        message=message,
        detail=detail,
    )


def _is_auth_failure(line: str) -> bool:
    return any(pattern.search(line) for pattern in AUTH_FAILURE_SIGNATURES)


def _is_twofa_failure(line: str) -> bool:
    return any(pattern.search(line) for pattern in TWOFA_FAILURE_SIGNATURES)


async def _check_failure_threshold(
    store, state_key: str, threshold: int, window_seconds: int
) -> bool:
    """`state_key`の失敗タイムスタンプ列(event_states、JSON)へ現在時刻を追加し、直近
    `window_seconds`以内の件数がthreshold以上になった最初の1回のみTrueを返す
    (`events/auth_anomaly.py`のLoginFailureTracker.record_failureと同じsliding
    window+triggeredフラグのセマンティクスを、cross-cycleで永続化する必要があるログ
    スキャン検知向けにevent_states上で再実装したもの。14-DESIGN-event-monitoring.md
    「Redmine本体ログイン失敗・二要素認証失敗のしきい値判定」節参照)。ウィンドウ経過で
    件数がthreshold未満へ戻った場合も再通知可能な状態へ暗黙的にリセットする。"""
    now = time.time()
    state = await store.get_event_state(state_key) or {}
    cutoff = now - window_seconds
    timestamps = [t for t in state.get("timestamps", []) if t > cutoff]
    timestamps.append(now)

    if len(timestamps) < threshold:
        await store.set_event_state(state_key, {"timestamps": timestamps, "triggered": False})
        return False

    already_triggered = state.get("triggered", False)
    await store.set_event_state(state_key, {"timestamps": timestamps, "triggered": True})
    return not already_triggered


# リクエストUUID(Railsのタグ付きログ、`[8-4-4-4-12桁hex]`形式)を候補行から抽出する。
# 同一UUIDを持つ候補行を1件へ統合するために使う(2026-08-26追加、ユーザー指示。
# design_log 2026-08-26エントリ参照)。
_REQUEST_UUID_PATTERN = re.compile(
    r"\[([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\]"
)


def _group_lines_by_request_uuid(lines: list[str]) -> list[str]:
    """同一リクエストUUIDを含む候補行をまとめ、改行連結した1件のテキストにする。
    RailsのFATAL例外ログは「本文なしのFATAL行」と「実内容のクラス名行」の2行に分かれ、
    従来は同一の例外が2件のredmine_logイベントとして重複記録されていた
    (design_log 2026-08-26エントリ参照)。UUIDが取れない行は単独のまま返す。順序は
    各グループ・各単独行の最初の出現位置を維持する。2FA合成マーカー
    (`[opbase-synthetic-twofa-retry] request=<uuid>`)はuuidが`[...]`で囲まれていない
    ため対象外(意図した挙動)。"""
    groups: dict[str, list[str]] = {}
    for line in lines:
        match = _REQUEST_UUID_PATTERN.search(line)
        if match is not None:
            groups.setdefault(match.group(1), []).append(line)

    result: list[str] = []
    emitted_uuids: set[str] = set()
    for line in lines:
        match = _REQUEST_UUID_PATTERN.search(line)
        if match is None:
            result.append(line)
            continue
        uuid = match.group(1)
        if uuid in emitted_uuids:
            continue
        emitted_uuids.add(uuid)
        result.append("\n".join(groups[uuid]))
    return result


async def _handle_system_log(host_id: str, system_log: dict, ignore_store, store, notifier_settings) -> None:
    for line in system_log.get("lines", []):
        if ignore_store.is_ignored("system_log", line):
            continue
        event = _make_event(
            host_id=host_id,
            event_type=EventType.SYSTEM_LOG,
            severity=Severity.WARNING,
            message=line,
        )
        await recorder.record(event, store, notifier_settings)

    cursor = system_log.get("cursor")
    if cursor is not None:
        await store.set_log_cursor(f"system:{host_id}", {"cursor": cursor})


async def _handle_instance(
    host_id: str,
    instance: dict,
    ignore_store,
    store,
    notifier_settings,
    display_name: str | None = None,
    thresholds: Thresholds | None = None,
) -> None:
    instance_key = instance.get("instance_key")
    thresholds = thresholds or Thresholds()

    for line in _group_lines_by_request_uuid(instance.get("lines", [])):
        if ignore_store.is_ignored("redmine_log", line):
            continue
        if _is_auth_failure(line):
            reached = await _check_failure_threshold(
                store,
                f"login_failure:{instance_key}",
                thresholds.login_failure_threshold,
                thresholds.login_failure_window_seconds,
            )
            if not reached:
                continue
            event = _make_event(
                host_id=host_id,
                instance_key=instance_key,
                instance_display_name=display_name,
                event_type=EventType.AUTH,
                severity=Severity.WARNING,
                message=f"instance {instance_key}: Redmineへの直接ログイン失敗が短時間に規定回数を超えました",
            )
        elif _is_twofa_failure(line):
            reached = await _check_failure_threshold(
                store,
                f"twofa_failure:{instance_key}",
                thresholds.twofa_failure_threshold,
                thresholds.twofa_failure_window_seconds,
            )
            if not reached:
                continue
            event = _make_event(
                host_id=host_id,
                instance_key=instance_key,
                instance_display_name=display_name,
                event_type=EventType.AUTH,
                severity=Severity.WARNING,
                message=f"instance {instance_key}: Redmineの二要素認証再試行が短時間に規定回数を超えました",
            )
        else:
            event = _make_event(
                host_id=host_id,
                instance_key=instance_key,
                instance_display_name=display_name,
                event_type=EventType.REDMINE_LOG,
                severity=Severity.WARNING,
                message=line,
            )
        await recorder.record(event, store, notifier_settings)

    if instance.get("log_gap"):
        gap_event = _make_event(
            host_id=host_id,
            instance_key=instance_key,
            instance_display_name=display_name,
            event_type=EventType.MONITORING_ERROR,
            severity=Severity.WARNING,
            message=f"instance {instance_key}: ログの一部を読み飛ばした可能性があります",
        )
        await recorder.record(gap_event, store, notifier_settings)

    await store.set_log_cursor(
        f"redmine:{instance_key}",
        {"inode": instance.get("inode"), "offset": instance.get("offset")},
    )


async def _handle_processes(host_id: str, processes: dict, store, notifier_settings) -> None:
    for name, present in processes.items():
        state_key = f"process:{host_id}:{name}"
        previous = await store.get_event_state(state_key)
        was_present = previous.get("present") if previous else None

        if was_present == present:
            continue

        if was_present is None and present:
            # 初回観測で存在している場合は、状態の初期記録に留め復旧イベントとしては扱わない
            await store.set_event_state(state_key, {"present": present})
            continue

        if present:
            event = _make_event(
                host_id=host_id,
                event_type=EventType.PROCESS,
                severity=Severity.INFO,
                message=f"process {name}: 復旧しました（host {host_id}）",
            )
        else:
            event = _make_event(
                host_id=host_id,
                event_type=EventType.PROCESS,
                severity=Severity.CRITICAL,
                message=f"process {name}: 停止しています（host {host_id}）",
            )
        await recorder.record(event, store, notifier_settings)
        await store.set_event_state(state_key, {"present": present})


async def _safe_get_log_cursor(store, key: str) -> dict | None:
    """`store.get_log_cursor`の読み取り失敗（一時的なDB不調、DI省略時のダブルテスト用
    ダミーstore等）を1ソース分の読み取り失敗に留め、サイクル全体を止めない。取得できな
    かった場合はカーソル無しとして扱う（journalctl側の「カーソル無効→直近5分から再開」と
    同じ安全側フォールバック）。"""
    try:
        return await store.get_log_cursor(key)
    except Exception:  # noqa: BLE001 - 1ソース分の読み取り失敗でサイクル全体を止めない
        logger.debug("events.log_detector: get_log_cursor(%s) failed, using defaults", key, exc_info=True)
        return None


async def run_cycle_once(
    agent_hub,
    targets_by_host: dict,
    ignore_store,
    store,
    monitored_processes: list[str],
    notifier_settings,
    thresholds: Thresholds | None = None,
) -> None:
    """接続中の各ホストへ`agent_hub.request_log_check(...)`を呼び、応答の候補行に
    denylist適用・認証失敗シグネチャ分類・プロセス異常判定を行い記録する。`thresholds`
    未指定時は`Thresholds()`の既定値(login_failure/twofa_failureとも既定5回・3回/300秒)
    を使う。"""
    for host_id, entries in targets_by_host.items():
        try:
            cursor_state = await _safe_get_log_cursor(store, f"system:{host_id}")
            system_log_cursor = cursor_state.get("cursor") if cursor_state else None

            instances = []
            display_names: dict[str, str | None] = {}
            for entry in entries:
                instance_key = entry.file_path.stem if entry.file_path is not None else entry.host_id
                display_names[instance_key] = entry.display_name
                cursor = await _safe_get_log_cursor(store, f"redmine:{instance_key}")
                instances.append(
                    {
                        "instance_key": instance_key,
                        "workspace_path": entry.workspace_path,
                        "inode": cursor.get("inode") if cursor else None,
                        "offset": cursor.get("offset") if cursor else 0,
                    }
                )

            result = await agent_hub.request_log_check(
                host_id, system_log_cursor, instances, monitored_processes
            )
            if not result.ok or result.data is None:
                continue

            data = result.data
            system_log = data.get("system_log")
            if system_log:
                await _handle_system_log(host_id, system_log, ignore_store, store, notifier_settings)

            for instance in data.get("instances", []):
                display_name = display_names.get(instance.get("instance_key"))
                await _handle_instance(
                    host_id, instance, ignore_store, store, notifier_settings, display_name, thresholds
                )

            processes = data.get("processes") or {}
            if processes:
                await _handle_processes(host_id, processes, store, notifier_settings)
        except Exception:  # noqa: BLE001 - 1ホスト分の失敗で他ホストの処理を止めない
            logger.exception("events.log_detector: cycle failed for host %s", host_id)

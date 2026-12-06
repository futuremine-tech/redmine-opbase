"""events/log_detector.py (`run_cycle_once`) の単体テスト
(20-DESIGN-INTERNAL.md「#### events/log_detector.py」参照)

【インターフェース前提（20-DESIGN-INTERNAL.md、STEP4実装者はレビューのこと）】

    async def run_cycle_once(
        agent_hub, targets_by_host: dict[str, list[TargetEntry]], ignore_store, store,
        monitored_processes: list[str], notifier_settings,
    ) -> None: ...
    AUTH_FAILURE_SIGNATURES: list[re.Pattern]  # モジュール定数、初期値[]

`agent_hub.request_log_check(host_id, system_log_cursor, instances, monitored_processes)`の
応答（`.ok`/`.data`を持つオブジェクト、AgentHubの他リクエストと同じ形を想定。20-DESIGN-
INTERNAL.mdの`-> LogCheckResult`という型名は明記されているがフィールド定義が無いため、本
ファイルではAgentInfoResultと同じ`.ok`/`.data`属性を持つダックタイピングオブジェクトとして
扱う。STEP4実装者はレビューのこと）を受け取り、denylist適用・認証失敗シグネチャ分類・
プロセス異常判定を行い`events/recorder.py#record()`（`opbase.events.log_detector.recorder`
経由）でイベント記録する。

`store`はevents/store.pyのget_log_cursor/set_log_cursor/get_event_state/set_event_stateへ
アクセスするダックタイピングオブジェクトとして扱う（本ファイルではMock/AsyncMockで代替し、
実DBとの結合はtests/events/test_integration.pyで確認する）。process用event_stateのJSON
スキーマ（`{"present": bool}`）は20-DESIGN-INTERNAL.mdに明記が無いため、本ファイル作成時点
のSTEP3実装者の仮定（他のevent_states同様、前回状態の判定に使う最小限の情報として
`present`のみを想定した）。

対応要件: OPB-REQ-F0008, F0009, F0516, F0519(Redmine分), F0606, F0609
"""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.events import log_detector
from opbase.events.models import EventType, Severity
from opbase.events.thresholds import Thresholds
from opbase.targets.registry import TargetEntry


def make_entry(*, host_id: str, instance_key: str = "primary") -> TargetEntry:
    return TargetEntry(
        display_name=f"{instance_key} instance",
        host_id=host_id,
        description=None,
        workspace_path=f"/opt/redmine-workspaces/{instance_key}",
        url="https://already.example.com",
        image="futuremine/redmine:6.0.3",
        auth_delegation=None,
        file_path=Path(f"/opbase-targets.d/{instance_key}.yml"),
    )


def make_agent_hub(response_data: dict) -> Mock:
    hub = Mock()
    hub.request_log_check = AsyncMock(return_value=Mock(ok=True, data=response_data))
    return hub


def make_store(event_states: dict | None = None) -> Mock:
    states = dict(event_states or {})
    store = Mock()
    store.get_event_state = AsyncMock(side_effect=lambda key: states.get(key))

    async def _set(key, value):
        states[key] = value

    store.set_event_state = AsyncMock(side_effect=_set)
    store.get_log_cursor = AsyncMock(return_value=None)
    store.set_log_cursor = AsyncMock()
    return store


def recorded_event_types(record_mock: AsyncMock) -> list[EventType]:
    return [call.args[0].event_type for call in record_mock.await_args_list]


async def test_denylisted_candidate_lines_are_not_recorded(
    monkeypatch: pytest.MonkeyPatch, log_check_result_clean: dict
) -> None:
    """OPB-REQ-F0516: denylistに一致する候補行はイベント化されない"""
    entry = make_entry(host_id="host-a")
    agent_hub = make_agent_hub(log_check_result_clean)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=True)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, ["dockerd", "sshd"], None
    )

    record_mock.assert_not_awaited()


async def test_non_denylisted_candidate_lines_are_recorded_as_log_events(
    monkeypatch: pytest.MonkeyPatch, log_check_result_anomaly: dict
) -> None:
    """OPB-REQ-F0516: denylistに一致しない候補行はredmine_log/system_logとしてイベント化される"""
    entry = make_entry(host_id="host-a")
    agent_hub = make_agent_hub(log_check_result_anomaly)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, ["dockerd", "sshd"], None
    )

    recorded_types = recorded_event_types(record_mock)
    assert EventType.SYSTEM_LOG in recorded_types
    assert EventType.REDMINE_LOG in recorded_types


async def test_candidate_lines_sharing_same_request_uuid_are_recorded_as_one_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0009, F0606: ユーザー指示（2026-08-26）により、同一リクエストUUIDを
    持つ候補行は1件のredmine_logイベントへ統合する（RailsのFATAL例外ログが「本文なしの
    FATAL行」と「実内容のクラス名行」の2行に分かれ、従来は2件の重複イベントとして
    記録されていた問題の解消）。messageは各行を改行で連結したものになる。"""
    entry = make_entry(host_id="host-a")
    line1 = (
        "F, [2026-08-25T17:30:27.023514 #1] FATAL -- : "
        "[3ae1d4ae-c2fe-4dda-9963-e42caeeede78]"
    )
    line2 = (
        '[3ae1d4ae-c2fe-4dda-9963-e42caeeede78] ActionController::RoutingError '
        '(No route matches [GET] "/assets/foo.css"):'
    )
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": "primary",
                "inode": "1",
                "offset": 10,
                "lines": [line1, line2],
                "truncated": False,
                "log_gap": False,
            }
        ],
        "processes": {},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(agent_hub, {"host-a": [entry]}, ignore_store, store, [], None)

    redmine_log_events = [
        call.args[0] for call in record_mock.await_args_list if call.args[0].event_type == EventType.REDMINE_LOG
    ]
    assert len(redmine_log_events) == 1
    assert line1 in redmine_log_events[0].message
    assert line2 in redmine_log_events[0].message


async def test_candidate_lines_with_different_request_uuids_remain_separate_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0009, F0606: 異なるリクエストUUIDを持つ候補行は統合せず、それぞれ独立した
    イベントとして記録される。"""
    entry = make_entry(host_id="host-a")
    line1 = "[11111111-1111-1111-1111-111111111111] Exception A occurred"
    line2 = "[22222222-2222-2222-2222-222222222222] Exception B occurred"
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": "primary",
                "inode": "1",
                "offset": 10,
                "lines": [line1, line2],
                "truncated": False,
                "log_gap": False,
            }
        ],
        "processes": {},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(agent_hub, {"host-a": [entry]}, ignore_store, store, [], None)

    redmine_log_events = [
        call.args[0] for call in record_mock.await_args_list if call.args[0].event_type == EventType.REDMINE_LOG
    ]
    assert len(redmine_log_events) == 2
    messages = [event.message for event in redmine_log_events]
    assert line1 in messages
    assert line2 in messages


async def test_redmine_log_event_has_instance_display_name_populated(
    monkeypatch: pytest.MonkeyPatch, log_check_result_anomaly: dict
) -> None:
    """実機確認で判明したバグの回帰テスト（2026-08-26）: redmine_logイベントの
    instance_display_nameが常にNoneのまま記録されており、イベント監視パネルの
    「発生インスタンス」列が空欄になっていた。instance_keyだけでなくdisplay_nameも
    entriesから引いて記録すること。"""
    entry = make_entry(host_id="host-a", instance_key="primary")
    agent_hub = make_agent_hub(log_check_result_anomaly)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, ["dockerd", "sshd"], None
    )

    redmine_log_events = [
        call.args[0] for call in record_mock.await_args_list if call.args[0].event_type == EventType.REDMINE_LOG
    ]
    assert len(redmine_log_events) > 0
    for event in redmine_log_events:
        assert event.instance_key == "primary"
        assert event.instance_display_name == "primary instance"


async def test_auth_failure_signature_match_is_recorded_as_auth_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0519(Redmine分): 認証失敗シグネチャに一致する行はしきい値到達時に
    event_type=authとして記録される（AUTH_FAILURE_SIGNATURESをテスト内で一時的に注入し、
    login_failure_threshold=1で単発一致でも即時記録されることを検証。2026-08-26:
    F0520を単発発火からしきい値ベースへ変更したためthresholdsを明示的に注入する形へ
    更新した）"""
    monkeypatch.setattr(
        "opbase.events.log_detector.AUTH_FAILURE_SIGNATURES",
        [re.compile(r"Failed login for")],
    )
    entry = make_entry(host_id="host-a")
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": "primary",
                "inode": "1",
                "offset": 10,
                "lines": ["Failed login for 'attacker' from 10.0.0.9"],
                "truncated": False,
                "log_gap": False,
            }
        ],
        "processes": {},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)
    thresholds = Thresholds(login_failure_threshold=1, login_failure_window_seconds=300)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
    )

    assert EventType.AUTH in recorded_event_types(record_mock)


async def test_default_auth_failure_signatures_match_real_redmine_failed_login_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0520: 実機確認で判明したRedmine本体の直接ログイン失敗ログの実際の形式
    （"W, [...] WARN -- : [uuid] Failed login for 'admin' from <ip> at <timestamp> UTC"）に、
    AUTH_FAILURE_SIGNATURESの既定値（モジュール定数、モックへ差し替えない）が一致し
    event_type=authとして記録されることを確認する（2026-08-26追加。当初は実機のログ出力が
    未検証のため空リストのままだったが、実機確認により確定した）。login_failure_threshold=1
    を明示注入し単発一致でも即時記録されることを検証する。"""
    entry = make_entry(host_id="host-a")
    real_line = (
        "W, [2026-08-25T17:03:52.935808 #1]  WARN -- : "
        "[067ad882-4cf6-451a-8d90-f7e49ee80786] Failed login for 'admin' "
        "from 172.28.160.1 at 2026-08-25 17:03:52 UTC"
    )
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": "primary",
                "inode": "1",
                "offset": 10,
                "lines": [real_line],
                "truncated": False,
                "log_gap": False,
            }
        ],
        "processes": {},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)
    thresholds = Thresholds(login_failure_threshold=1, login_failure_window_seconds=300)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
    )

    recorded = [call.args[0] for call in record_mock.await_args_list]
    assert len(recorded) == 1
    assert recorded[0].event_type == EventType.AUTH
    assert recorded[0].severity == Severity.WARNING


def make_login_check_result(*, instance_key: str = "primary", lines: list[str]) -> dict:
    return {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": instance_key,
                "inode": "1",
                "offset": 10,
                "lines": lines,
                "truncated": False,
                "log_gap": False,
            }
        ],
        "processes": {},
    }


async def test_login_failure_below_threshold_is_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0520: 2026-08-26のユーザー指示によりF0520を単発発火からしきい値ベース
    （既定5分以内に規定回数）へ変更した。しきい値未満（threshold=3で2回）の場合はauth
    イベントを記録しない（連続する2サイクルにまたがっても件数は累積される）。"""
    monkeypatch.setattr(
        "opbase.events.log_detector.AUTH_FAILURE_SIGNATURES", [re.compile(r"Failed login for")]
    )
    entry = make_entry(host_id="host-a")
    agent_hub = Mock()
    agent_hub.request_log_check = AsyncMock(
        side_effect=[
            Mock(ok=True, data=make_login_check_result(lines=["Failed login for 'a' from 1.2.3.4"])),
            Mock(ok=True, data=make_login_check_result(lines=["Failed login for 'a' from 1.2.3.4"])),
        ]
    )
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)
    thresholds = Thresholds(login_failure_threshold=3, login_failure_window_seconds=300)

    for _ in range(2):
        await log_detector.run_cycle_once(
            agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
        )

    assert EventType.AUTH not in recorded_event_types(record_mock)


async def test_login_failure_reaching_threshold_records_exactly_one_auth_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0520: しきい値到達サイクルで初めてauthイベントを1件だけ記録し、以後
    ウィンドウ内でしきい値以上の状態が続いても再発火しない
    （events/auth_anomaly.pyのLoginFailureTrackerと同じtriggeredセマンティクス）。"""
    monkeypatch.setattr(
        "opbase.events.log_detector.AUTH_FAILURE_SIGNATURES", [re.compile(r"Failed login for")]
    )
    entry = make_entry(host_id="host-a")
    agent_hub = Mock()
    agent_hub.request_log_check = AsyncMock(
        side_effect=[
            Mock(ok=True, data=make_login_check_result(lines=["Failed login for 'a' from 1.2.3.4"]))
            for _ in range(4)
        ]
    )
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)
    thresholds = Thresholds(login_failure_threshold=3, login_failure_window_seconds=300)

    for _ in range(4):
        await log_detector.run_cycle_once(
            agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
        )

    auth_events = [e for e in recorded_event_types(record_mock) if e == EventType.AUTH]
    assert len(auth_events) == 1


async def test_twofa_synthetic_marker_is_classified_as_auth_and_gated_by_own_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0520: 二要素認証再試行を示す合成マーカー行（agent側
    `_synthesize_twofa_failure_markers`が生成、TWOFA_FAILURE_SIGNATURESで分類）は、
    login_failure_thresholdとは独立したtwofa_failure_thresholdで判定される。既定と同じ
    3回/5分に対し、2回（しきい値未満）ではauthイベントを記録しない。"""
    entry = make_entry(host_id="host-a")
    agent_hub = Mock()
    agent_hub.request_log_check = AsyncMock(
        side_effect=[
            Mock(
                ok=True,
                data=make_login_check_result(
                    lines=["[opbase-synthetic-twofa-retry] uuid=abc"]
                ),
            ),
            Mock(
                ok=True,
                data=make_login_check_result(
                    lines=["[opbase-synthetic-twofa-retry] uuid=def"]
                ),
            ),
        ]
    )
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)
    thresholds = Thresholds(twofa_failure_threshold=3, twofa_failure_window_seconds=300)

    for _ in range(2):
        await log_detector.run_cycle_once(
            agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
        )

    assert EventType.AUTH not in recorded_event_types(record_mock)


async def test_twofa_failures_across_two_login_attempts_accumulate_to_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0520: ユーザー指示（2026-08-26）のシナリオ通り、1回のロックアウト
    （1回目・2回目の入力ミスで合成マーカー2件、3回目のロックアウト自体はagent側で
    マーカー化されない）だけではauthイベントは記録されず、その後別のログイン試行で
    3回目の合成マーカーが観測された時点で初めて記録される（3件目はしきい値到達サイクル
    に混ぜて1行に含める）。"""
    entry = make_entry(host_id="host-a")
    agent_hub = Mock()
    agent_hub.request_log_check = AsyncMock(
        side_effect=[
            Mock(
                ok=True,
                data=make_login_check_result(
                    lines=[
                        "[opbase-synthetic-twofa-retry] uuid=attempt1-try1",
                        "[opbase-synthetic-twofa-retry] uuid=attempt1-try2",
                    ]
                ),
            ),
            Mock(
                ok=True,
                data=make_login_check_result(
                    lines=["[opbase-synthetic-twofa-retry] uuid=attempt2-try1"]
                ),
            ),
        ]
    )
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)
    thresholds = Thresholds(twofa_failure_threshold=3, twofa_failure_window_seconds=300)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
    )
    assert EventType.AUTH not in recorded_event_types(record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, [], None, thresholds
    )
    auth_events = [e for e in recorded_event_types(record_mock) if e == EventType.AUTH]
    assert len(auth_events) == 1


async def test_log_gap_true_is_recorded_as_monitoring_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0606: 応答のlog_gap=trueがmonitoring_errorイベントとして記録される"""
    entry = make_entry(host_id="host-a")
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": "primary",
                "inode": "1",
                "offset": 10,
                "lines": [],
                "truncated": False,
                "log_gap": True,
            }
        ],
        "processes": {},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(agent_hub, {"host-a": [entry]}, ignore_store, store, [], None)

    assert EventType.MONITORING_ERROR in recorded_event_types(record_mock)


async def test_log_cursors_are_updated_with_returned_cursor_and_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """処理後、返却された新しいcursor/offsetでlog_cursorsが更新される"""
    entry = make_entry(host_id="host-a")
    response_data = {
        "system_log": {"cursor": "s=NEW", "lines": [], "truncated": False},
        "instances": [
            {
                "instance_key": "primary",
                "inode": "999",
                "offset": 4096,
                "lines": [],
                "truncated": False,
                "log_gap": False,
            }
        ],
        "processes": {},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=False)
    store = make_store()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", AsyncMock())

    await log_detector.run_cycle_once(agent_hub, {"host-a": [entry]}, ignore_store, store, [], None)

    store.set_log_cursor.assert_any_await("system:host-a", {"cursor": "s=NEW"})
    store.set_log_cursor.assert_any_await("redmine:primary", {"inode": "999", "offset": 4096})


async def test_process_transition_present_to_absent_records_critical_event(
    monkeypatch: pytest.MonkeyPatch, log_check_result_process_down: dict
) -> None:
    """OPB-REQ-F0609: 応答のprocessesで存在→不在への変化がある場合、
    process（critical）イベントが記録される"""
    entry = make_entry(host_id="host-a")
    agent_hub = make_agent_hub(log_check_result_process_down)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=True)
    store = make_store(event_states={"process:host-a:dockerd": {"present": True}})
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, ["dockerd", "sshd"], None
    )

    process_events = [
        call.args[0] for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.PROCESS
    ]
    assert len(process_events) == 1
    assert process_events[0].severity == Severity.CRITICAL


async def test_process_transition_absent_to_present_records_recovery_info_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0609: 応答のprocessesで不在→存在への変化がある場合、
    復旧infoイベントが記録される"""
    entry = make_entry(host_id="host-a")
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [],
        "processes": {"dockerd": True},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=True)
    store = make_store(event_states={"process:host-a:dockerd": {"present": False}})
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, ["dockerd"], None
    )

    process_events = [
        call.args[0] for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.PROCESS
    ]
    assert len(process_events) == 1
    assert process_events[0].severity == Severity.INFO


async def test_process_no_state_change_does_not_record_duplicate_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0609: プロセスの状態に変化が無い場合は重複記録されない"""
    entry = make_entry(host_id="host-a")
    response_data = {
        "system_log": {"cursor": "s=1", "lines": [], "truncated": False},
        "instances": [],
        "processes": {"dockerd": True},
    }
    agent_hub = make_agent_hub(response_data)
    ignore_store = Mock()
    ignore_store.is_ignored = Mock(return_value=True)
    store = make_store(event_states={"process:host-a:dockerd": {"present": True}})
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.events.log_detector.recorder.record", record_mock)

    await log_detector.run_cycle_once(
        agent_hub, {"host-a": [entry]}, ignore_store, store, ["dockerd"], None
    )

    process_events = [
        call.args[0] for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.PROCESS
    ]
    assert len(process_events) == 0

"""StateCacheService (opbase.targets.state_cache) の単体テスト

「実装エージェントへの申し送り」(20-DESIGN-INTERNAL.md) により、`run_forever` の無限ループ本体を
そのままテストしない。1サイクル分の処理を独立関数（メソッド）`run_cycle_once()` として切り出し、
本ファイルはこれを直接呼び出す（実時間で30秒待つことを避けるため）。

ただし`run_forever`が「サイクル中の例外でループごと停止しない」という耐性（下記バグ修正、
design_log参照）だけは例外的に`run_forever`自体を対象にテストする。実時間で待たないよう
`interval`を極小値にし、数サイクル分だけ動かしてからキャンセルする形にする。

【バグ修正の経緯】実機で、appコンテナ再作成直後のopbase-agent再接続の混乱（接続→切断を
繰り返すフラッピング）の最中に、`run_cycle_once()`内で想定外の例外が発生し、`run_forever`の
無限ループが例外を捕捉せずそのまま停止していたと考えられる事象が発生した。以後
`StateCacheService`は二度と更新されず、実態（RDC・Prometheusとも正常）が回復してもHome画面
には古い/デフォルト値が表示され続けた（appコンテナの再起動でのみ復旧）。20-DESIGN-INTERNAL.md
373行目の既存設計方針（「appプロセスが動作している限り無期限に継続」「自動回復できることを
優先」）に実装が追随できていなかったための修正であり、仕様・設計の変更ではない。

【インターフェース前提（STEP4実装者はレビューのこと）】

    @dataclass(frozen=True)
    class TargetState:
        target_id: str          # = entry.file_path.stem（レジストリファイル名、拡張子除く）
        runtime_state: Literal["running", "stopped", "unknown"]
        last_updated: datetime
        last_error: str | None = None

    class StateCacheService:
        def __init__(self, entries: list[TargetEntry], agent_hub: AgentHub) -> None: ...
        async def run_cycle_once(self) -> list[TargetState]: ...
        async def run_forever(self, interval: float = 30.0) -> None: ...  # 本ファイルでは未テスト
        def get_all(self) -> list[TargetState]: ...

- `run_cycle_once` は、image未確定（`entry.image is None`）のエントリについては
  `enrichment.enrich_one(entry, agent_hub, info_result=result)` へ既に取得済みの
  `AgentInfoResult` を渡すことで、対象ホストへの `request_info` 呼び出しをエントリ1件に
  つきサイクル1回にまとめる（enrichmentリトライと稼働状態取得の二重問い合わせを避ける、
  design_log 2026-08-19 03:15の修正）。urlは利用者入力の必須項目のため対象外（実装時の訂正、
  design_log 2026-08-20エントリ参照）。
- `result.ok is False`（未接続・タイムアウト）の場合、`runtime_state="unknown"`
  （Home画面上は「異常」表示、OPB-REQ-F0601）としてキャッシュする。
- `result.data["runtime"]["state"]` をそのまま `runtime_state` として採用する
  （RDC info --jsonのruntime.stateは"running"/"stopped"/"unknown"の3値）。

【追加インターフェース前提（20-DESIGN-INTERNAL.md「内部設計（追加2）」節、STEP4実装者はレビューのこと）】

- `StateCacheService.__init__`は`prometheus_base_url`を新たに受け取る（`main.py`の
  `create_inner_app`が受け取るDIパラメータ`prometheus_base_url`を、既存の
  `grafana_base_url`等と同様の流儀でここまで橋渡しする想定。この橋渡し方法自体は設計書に
  明記が無いため、本テストファイル作成時点でのSTEP3実装者の仮定。STEP4実装時に別方式
  （例: `run_cycle_once`の引数で渡す等）を採る場合はテスト側の修正が必要）。
- `run_cycle_once`は、既存の`agent_hub.request_info`呼び出しに加えて
  `opbase.targets.state_cache.service_state.query_probe_success(prometheus_base_url,
  registry.resolve_auth_url(entry))`を呼び、結果を`TargetState.service_state`へ格納する
  （URL解決ロジックの重複実装を避けるため、`resolve_auth_url`経由のURLで問い合わせる想定）。
- `result.data["runtime"].get("started_at")`を`TargetState.started_at`へ格納する
  （`runtime_state != "running"`のときは`None`のまま）。

【追加インターフェース前提（13-DESIGN-host-selection-and-metrics.md、STEP4実装者はレビューのこと）】

- `StateCacheService.__init__`は`host_metrics_cache: HostMetricsCache | None = None`を
  新たに受け取る（Noneの場合は内部で`HostMetricsCache()`を生成する。`host_metrics_routes.py`
  へ同一インスタンスを共有させるため、production配線（`main.py`）では明示的に渡す想定）。
- `run_cycle_once`は、ワークスペース単位の`agent_hub.request_info`呼び出しとは別に、
  `self._entries`から重複排除した`host_id`ごとに1回だけ`agent_hub.request_host_metrics(host_id)`
  を呼ぶ（同一ホストに複数エントリがあっても、ホスト単位のリクエストは1回にまとめる）。
  応答が`ok=True`の場合のみ`host_metrics_cache.set(host_id, result.data)`を呼ぶ。
  `ok=False`（未接続・タイムアウト等）の場合は`host_metrics_cache`を一切更新しない
  （既存値を保持する、ユーザー確認済み方針2026-08-23）。

【追加インターフェース前提（2026-08-24、複数ホスト対応の先取り。ユーザー提案。
STEP4実装者はレビューのこと）】

- 1つのopbase-agent（＝1ホスト）に対する要求は引き続き順次実行する（agentが受信メッセージを
  1件ずつ順番にしか処理できないため）。一方、**異なるホスト同士の要求は並行実行する**
  （ホストは互いに独立したWebSocket接続のため、backend側で順番に待つ理由がない）。
- `_refresh_host_metrics`: ユニークなhost_idごとの`request_host_metrics`呼び出しを
  `asyncio.gather`で並行実行する。
- `run_cycle_once`: `self._entries`をhost_idでグループ化し、**同一ホストのグループ内は
  既存通り順次**（`request_info`→`enrichment.enrich_one`→`service_state.query_probe_success`
  の順）、**異なるホストのグループ同士は`asyncio.gather`で並行**に処理する。返り値の
  `list[TargetState]`は、`self._entries`の元の登録順を維持する（ホストの完了順に依存
  しない、既存の呼び出し元の期待を壊さないため）。

【追加インターフェース前提（インスタンス作成機能、20-DESIGN-INTERNAL.md「内部設計
（追加6）」#### targets/state_cache.py（既存拡張）」参照。2026-08-29追加）】

- `_refresh_host_metrics()`が対象とするホスト集合は、`self._entries`由来のhost_idに加え、
  `self._agent_hub.connected_hostnames()`（現在WebSocket接続中の全ホスト）とのunionに
  拡張する（OPB-REQ-F0710）。`opbase-targets.d/`にエントリが1件も無い新規ホストであっても、
  接続さえされていればホスト基本メトリクス収集の対象になる（新規作成の事前チェック
  （メモリ使用率）のために必要）。
- `public_host`/`workspace_dir`の保存については、既存の`_refresh_host_metrics()`実装が
  `result.data`をまるごと`host_metrics_cache.set(host_id, result.data)`で保存している
  ため、`opbase-agent`が`host_metrics_result`にこれらを含めるようになれば
  コード変更無しで自動的に保存される（STEP3着手時の横断チェックで判明、design_log.md
  2026-08-29 18:25エントリ参照。よって本ファイルにこの点のテストは追加しない）。

対応要件: OPB-REQ-F0503, OPB-REQ-F0506, OPB-REQ-F0509, OPB-REQ-F0601, OPB-REQ-F0602,
OPB-REQ-F0710
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from unittest.mock import AsyncMock, Mock

import pytest

from opbase.targets.agent_hub import AgentInfoResult
from opbase.targets.host_metrics_cache import HostMetricsCache
from opbase.targets.registry import TargetEntry, resolve_auth_url
from opbase.targets.state_cache import StateCacheService

PROMETHEUS_BASE_URL = "http://prometheus:9090"


def make_entry(
    *,
    host_id: str,
    image: str | None,
    file_stem: str,
    target_image_tag: str | None = "1.0.0",
    product: str | None = "redmine",
    redmine_version: str | None = "1.0.0",
) -> TargetEntry:
    # target_image_tag/product/redmine_versionは既定で非Noneにしておく（2026-08-23）。
    # enrichmentの完了判定が4フィールドいずれか1件でもNoneなら再試行する方式に変更された
    # ため、runtime_state/service_state等のテストで意図せずenrich_one経由のwrite_back
    # （実ファイルへの書き込み）が走らないようにするため。enrichmentの挙動そのものを
    # 検証するテストでは、該当フィールドを明示的にNoneで上書きすること。
    return TargetEntry(
        display_name=f"{file_stem} instance",
        host_id=host_id,
        description=None,
        workspace_path=f"/opt/redmine-workspaces/{file_stem}",
        url="https://already.example.com",
        image=image,
        target_image_tag=target_image_tag,
        product=product,
        redmine_version=redmine_version,
        auth_delegation=None,
        file_path=__import__("pathlib").Path(f"/opbase-targets.d/{file_stem}.yml"),
    )


async def test_run_cycle_once_backfills_missing_product_even_when_image_already_set(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト（2026-08-23）: imageは既に設定済みだがproductが未設定のエントリでも、
    run_cycle_oneはenrich_oneを呼び不足フィールドを補完する。従来はrun_cycle_one側に
    `if entry.image is None:`という独自ゲートがあり、imageが設定済みの時点でenrich_one
    自体が呼ばれず、productが永久にバックフィルされない不具合だった（実機で発覚、
    design_log参照）。本テストではrun_cycle_one側のゲートを削除し、常にenrich_oneを呼ぶ
    （完了判定はenrich_one内の_is_fully_enrichedへ一本化する）設計に修正することを検証する"""
    entry = make_entry(
        host_id="host-a",
        image="futuremine/redmine:6.0.3",
        file_stem="target-a",
        product=None,
        redmine_version=None,
    )
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    service = StateCacheService([entry], agent_hub)
    await service.run_cycle_once()

    assert write_back_mock.call_count == 1
    assert entry.product == rdc_info_result["product"]
    assert entry.redmine_version == rdc_info_result["redmine_version"]
    # 対象ホストへの問い合わせは1回にまとまる（稼働状態取得用とenrichment用を分けて
    # 2回問い合わせない、design_log 2026-08-19 03:15の既存方針を維持）
    assert agent_hub.request_info.await_count == 1


async def test_run_cycle_once_retries_enrichment_for_unconfirmed_image(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0602: image未確定エントリがあり対応agentが接続済みの場合、
    EnrichmentService.enrich_oneが呼ばれ書き戻される"""
    entry = make_entry(host_id="host-a", image=None, file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    service = StateCacheService([entry], agent_hub)
    await service.run_cycle_once()

    assert write_back_mock.call_count == 1
    assert entry.image is not None


async def test_run_cycle_once_reflects_runtime_state_in_cache(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0503: 全エントリの稼働状態がキャッシュへ反映される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )

    service = StateCacheService([entry], agent_hub)
    states = await service.run_cycle_once()

    assert len(states) == 1
    assert states[0].target_id == "target-a"
    assert states[0].runtime_state == rdc_info_result["runtime"]["state"]
    assert service.get_all() == states


async def test_run_cycle_once_caches_instance_detail_fields_from_request_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1E-DESIGN-instance-detail-display.md（実機確認での改修）: 詳細画面向けの
    Rubyバージョン・プラグイン一覧・DBコンテナ状態・DB接続情報・redmine_bindは、
    一覧画面向けの既存request_info呼び出し結果からそのまま抽出してキャッシュする
    （詳細画面専用の追加agent問い合わせは発生しない）。"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    info_result = {
        "redmine_bind": "127.0.0.1:38080",
        "runtime": {
            "state": "running",
            "started_at": "2026-08-17T02:05:11Z",
            "db": {"state": "stopped"},
        },
        "ruby_version": "4.0.10",
        "plugins": [{"name": "redmineup_tags", "source": "https://example.com/x.git", "ref": "v2.1.0"}],
        "db_connection": {"host": "db", "port": 5432, "published_port": None},
    }
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(return_value=AgentInfoResult(ok=True, data=info_result))

    service = StateCacheService([entry], agent_hub)
    states = await service.run_cycle_once()

    assert states[0].ruby_version == "4.0.10"
    assert states[0].plugins == info_result["plugins"]
    assert states[0].db_runtime_state == "stopped"
    assert states[0].db_connection == {"host": "db", "port": 5432, "published_port": None}
    assert states[0].redmine_bind == "127.0.0.1:38080"
    assert service.get("target-a") == states[0]


async def test_run_cycle_once_caches_none_detail_fields_for_old_rdc_clone(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """旧RDCクローン（ruby_version/plugins/runtime.db/db_connectionのキーが無い）の場合、
    詳細画面向けフィールドはすべてNoneとしてキャッシュされる（redmine_bindは
    既存フィールドのためこれまで通り取得できる）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )

    service = StateCacheService([entry], agent_hub)
    states = await service.run_cycle_once()

    assert states[0].ruby_version is None
    assert states[0].plugins is None
    assert states[0].db_runtime_state is None
    assert states[0].db_connection is None
    assert states[0].redmine_bind == rdc_info_result["redmine_bind"]


async def test_get_returns_none_for_unknown_target_id() -> None:
    service = StateCacheService([], Mock())
    assert service.get("no-such-id") is None


async def test_refresh_updates_cache_entry_for_single_target(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0805: 1F-DESIGN-instance-operations.md参照。起動・停止操作直後、対象
    インスタンスのみを即時更新できる（run_cycle_once全体を待たない）。_process_entry()を
    再利用するため、抽出ロジックは重複しない"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={**rdc_info_result, "runtime": {"state": "stopped"}})
    )
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", Mock())

    service = StateCacheService([entry], agent_hub)

    state = await service.refresh(entry)

    assert state.runtime_state == "stopped"
    assert service.get("target-a") == state


async def test_run_cycle_once_marks_disconnected_agent_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0601: agent未接続のエントリは稼働状態=異常(unknown)としてキャッシュされる"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=False, error="not_connected")
    )

    service = StateCacheService([entry], agent_hub)
    states = await service.run_cycle_once()

    assert states[0].runtime_state == "unknown"
    assert states[0].last_error == "not_connected"
    assert states[0].ruby_version is None
    assert states[0].plugins is None
    assert states[0].db_runtime_state is None
    assert states[0].db_connection is None
    assert states[0].redmine_bind is None


async def test_run_cycle_once_queries_each_host_only_once(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト: image未確定エントリでも、同一サイクル内で対象ホストへの問い合わせが
    1回にまとまる（enrichmentリトライと稼働状態取得の二重問い合わせをしない、
    design_log 2026-08-19 03:15）"""
    entry = make_entry(host_id="host-a", image=None, file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    write_back_mock = Mock()
    monkeypatch.setattr("opbase.targets.enrichment.registry.write_back", write_back_mock)

    service = StateCacheService([entry], agent_hub)
    await service.run_cycle_once()

    assert agent_hub.request_info.await_count == 1


async def test_run_cycle_once_reflects_service_state_normal(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0506: probe_successが1(normal)の場合、service_stateがキャッシュへ反映される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    query_probe_success_mock = AsyncMock(return_value="normal")
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        query_probe_success_mock,
    )

    service = StateCacheService([entry], agent_hub, prometheus_base_url=PROMETHEUS_BASE_URL)
    states = await service.run_cycle_once()

    assert states[0].service_state == "normal"
    query_probe_success_mock.assert_awaited_once_with(
        PROMETHEUS_BASE_URL, resolve_auth_url(entry)
    )


async def test_run_cycle_once_reflects_service_state_abnormal(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0506: probe_successが0(abnormal)の場合、service_stateがキャッシュへ反映される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="abnormal"),
    )

    service = StateCacheService([entry], agent_hub, prometheus_base_url=PROMETHEUS_BASE_URL)
    states = await service.run_cycle_once()

    assert states[0].service_state == "abnormal"


async def test_run_cycle_once_reflects_service_state_unknown(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0506: プローブ未実施(unknown)の場合、service_stateがキャッシュへ反映される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="unknown"),
    )

    service = StateCacheService([entry], agent_hub, prometheus_base_url=PROMETHEUS_BASE_URL)
    states = await service.run_cycle_once()

    assert states[0].service_state == "unknown"


async def test_run_cycle_once_reflects_started_at_when_running(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0601: runtime_state=="running"のとき、started_atが
    result.data["runtime"]["started_at"]から反映される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    assert rdc_info_result["runtime"]["state"] == "running"
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=rdc_info_result)
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="unknown"),
    )

    service = StateCacheService([entry], agent_hub, prometheus_base_url=PROMETHEUS_BASE_URL)
    states = await service.run_cycle_once()

    assert states[0].runtime_state == "running"
    assert states[0].started_at == rdc_info_result["runtime"]["started_at"]


async def test_run_cycle_once_started_at_is_none_when_not_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0601: runtime_state!="running"のとき、started_atはNoneのままである
    （RDCのinfo --jsonはrunning以外のときstarted_atキー自体を省略するため、.get()で安全に扱う）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_info = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"runtime": {"state": "stopped"}})
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="unknown"),
    )

    service = StateCacheService([entry], agent_hub, prometheus_base_url=PROMETHEUS_BASE_URL)
    states = await service.run_cycle_once()

    assert states[0].runtime_state == "stopped"
    assert states[0].started_at is None


async def test_run_cycle_once_requests_host_metrics_once_per_unique_host(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0509: 同一host_idを持つ複数エントリがあっても、request_host_metricsは
    ホストにつき1回にまとめる（ワークスペース単位のrequest_infoとは別に、ホスト単位で1回）"""
    entry_a = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    entry_b = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-b")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_info = AsyncMock(return_value=AgentInfoResult(ok=True, data=rdc_info_result))
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )

    service = StateCacheService([entry_a, entry_b], agent_hub)
    await service.run_cycle_once()

    assert agent_hub.request_host_metrics.await_count == 1
    agent_hub.request_host_metrics.assert_awaited_once_with("host-a")


async def test_run_cycle_once_requests_host_metrics_before_request_info(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト（2026-08-23実機確認、ユーザー提案）: request_host_metricsは
    request_infoより先に呼ぶこと。request_infoはRDCのsubprocess呼び出しを伴い登録
    インスタンス数に比例して遅くなりうるが、ホストメトリクス取得はインスタンス数に
    依存せず軽量なため、待ち行列に巻き込まれてタイムアウトしないよう常に先頭で処理する
    （agentは受信メッセージを1件ずつ順番に処理する単純なループのため、backendが送る順が
    そのままagent側の処理順になる）。"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    call_order: list[str] = []

    async def fake_request_info(*args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ARG001
        call_order.append("request_info")
        return AgentInfoResult(ok=True, data=rdc_info_result)

    async def fake_request_host_metrics(*args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ARG001
        call_order.append("request_host_metrics")
        return AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})

    agent_hub.request_info = fake_request_info
    agent_hub.request_host_metrics = fake_request_host_metrics

    service = StateCacheService([entry], agent_hub)
    await service.run_cycle_once()

    assert call_order == ["request_host_metrics", "request_info"]


async def test_run_cycle_once_stores_host_metrics_result_in_cache(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0509: request_host_metricsの応答(ok=True)がhost_metrics_cacheへ保存される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_info = AsyncMock(return_value=AgentInfoResult(ok=True, data=rdc_info_result))
    metrics_data = {
        "cpu_seconds": {"idle": 100.0},
        "mem_total_bytes": 1000,
        "mem_available_bytes": 500,
        "filesystems": [],
    }
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=True, data=metrics_data))
    cache = HostMetricsCache()

    service = StateCacheService([entry], agent_hub, host_metrics_cache=cache)
    await service.run_cycle_once()

    assert cache.get("host-a") == metrics_data


async def test_run_cycle_once_keeps_existing_host_metrics_on_failure(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """ユーザー確認済み方針（2026-08-23）: request_host_metricsが失敗(ok=False)した場合、
    host_metrics_cacheの既存値をクリアせず保持する（Prometheus/Grafana標準のstaleness
    機構に委ねる。実装した「即座にクリア」案は不採用）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_info = AsyncMock(return_value=AgentInfoResult(ok=True, data=rdc_info_result))
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=False, error="not_connected")
    )
    cache = HostMetricsCache()
    existing = {"mem_total_bytes": 999}
    cache.set("host-a", existing)

    service = StateCacheService([entry], agent_hub, host_metrics_cache=cache)
    await service.run_cycle_once()

    assert cache.get("host-a") == existing


## ==== インスタンス作成機能（20-DESIGN-INTERNAL.md「内部設計（追加6）」）拡張分 ====
## OPB-REQ-F0710: エントリの無い接続中ホストもホスト基本メトリクス収集の対象に含める


async def test_refresh_host_metrics_includes_connected_host_without_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0710: opbase-targets.d/にエントリが無いホストでも、opbase-agentが現在
    WebSocket接続中であれば_refresh_host_metrics()の対象に含める
    （agent_hub.connected_hostnames()とのunion、2026-08-29追加）"""
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.connected_hostnames = Mock(return_value=["host-with-no-entry"])
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )

    service = StateCacheService([], agent_hub)
    await service._refresh_host_metrics()

    agent_hub.request_host_metrics.assert_awaited_once_with("host-with-no-entry")


async def test_refresh_host_metrics_does_not_duplicate_host_in_both_entries_and_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0710: entriesとconnected_hostnames()の両方に同じhost_idが含まれる場合、
    request_host_metricsは1回だけ呼ばれる（union、重複しない）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.connected_hostnames = Mock(return_value=["host-a"])
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )

    service = StateCacheService([entry], agent_hub)
    await service._refresh_host_metrics()

    assert agent_hub.request_host_metrics.await_count == 1


async def test_refresh_host_metrics_stores_public_host_and_workspace_dir_in_cache() -> None:
    """OPB-REQ-F0611, F0612, F0710: host_metrics_resultのpublic_host/workspace_dirが
    HostMetricsCacheへ反映される（2026-08-29追加、セルフチェックで判明した記載漏れの解消。
    既存の_refresh_host_metrics()実装がresult.dataを丸ごと保存するため、コード変更は
    不要と判断したが、この事実自体を検証する回帰テストは別途必要だったため追加する）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.connected_hostnames = Mock(return_value=[])
    metrics_data_with_agent_config = {
        "mem_total_bytes": 1000,
        "mem_available_bytes": 500,
        "public_host": "host-a.example.com",
        "workspace_dir": "/opt/redmine-workspaces",
    }
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data=metrics_data_with_agent_config)
    )
    cache = HostMetricsCache()

    service = StateCacheService([entry], agent_hub, host_metrics_cache=cache)
    await service._refresh_host_metrics()

    stored = cache.get("host-a")
    assert stored["public_host"] == "host-a.example.com"
    assert stored["workspace_dir"] == "/opt/redmine-workspaces"


async def test_refresh_host_metrics_runs_concurrently_across_hosts() -> None:
    """回帰テスト（2026-08-24、ユーザー提案）: 異なるホストへのrequest_host_metricsは
    並行実行される。各ホストへの呼び出しに人工的な遅延(0.1秒)を入れ、2ホスト分の合計所要
    時間が「遅延の合計(0.2秒)」ではなく「最も遅い1ホスト分(0.1秒)」に近いことを確認する"""
    entry_a = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="a")
    entry_b = make_entry(host_id="host-b", image="futuremine/redmine:6.0.3", file_stem="b")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])

    async def slow_request_host_metrics(host_id: str) -> AgentInfoResult:
        await asyncio.sleep(0.1)
        return AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})

    agent_hub.request_host_metrics = AsyncMock(side_effect=slow_request_host_metrics)

    service = StateCacheService([entry_a, entry_b], agent_hub)
    start = time.monotonic()
    await service._refresh_host_metrics()
    elapsed = time.monotonic() - start

    assert elapsed < 0.18
    assert service._host_metrics_cache.get("host-a") is not None
    assert service._host_metrics_cache.get("host-b") is not None


async def test_run_cycle_once_processes_different_hosts_concurrently(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト（2026-08-24、ユーザー提案）: 異なるホストのエントリは並行に処理される。
    2ホスト分、それぞれrequest_infoに0.1秒の人工的な遅延を入れ、run_cycle_once全体の所要
    時間が「遅延の合計(0.2秒)」ではなく「最も遅い1ホスト分(0.1秒)」に近いことを確認する"""
    entry_a = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="a")
    entry_b = make_entry(host_id="host-b", image="futuremine/redmine:6.0.3", file_stem="b")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )

    async def slow_request_info(host_id: str, workspace_path: str) -> AgentInfoResult:
        await asyncio.sleep(0.1)
        return AgentInfoResult(ok=True, data=rdc_info_result)

    agent_hub.request_info = AsyncMock(side_effect=slow_request_info)
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="unknown"),
    )

    service = StateCacheService([entry_a, entry_b], agent_hub)
    start = time.monotonic()
    states = await service.run_cycle_once()
    elapsed = time.monotonic() - start

    assert elapsed < 0.18
    assert len(states) == 2


async def test_run_cycle_once_processes_same_host_entries_sequentially(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト（2026-08-24、ユーザー提案）: 同一ホスト内の複数エントリは、並行化後も
    引き続き順次処理される（同時に2件以上のrequest_infoが同一ホストへ発行されないこと）。
    agentが受信メッセージを1件ずつしか処理できない制約に合わせるため"""
    entry_a1 = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="a1")
    entry_a2 = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="a2")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )

    in_flight = 0
    max_in_flight = 0

    async def tracking_request_info(host_id: str, workspace_path: str) -> AgentInfoResult:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1
        return AgentInfoResult(ok=True, data=rdc_info_result)

    agent_hub.request_info = AsyncMock(side_effect=tracking_request_info)
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="unknown"),
    )

    service = StateCacheService([entry_a1, entry_a2], agent_hub)
    await service.run_cycle_once()

    assert max_in_flight == 1


async def test_run_cycle_once_preserves_original_entry_order_regardless_of_host_completion_order(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """回帰テスト（2026-08-24）: ホストの並行処理により完了順が入れ替わっても、返り値の
    list[TargetState]はself._entriesの元の登録順を維持する（呼び出し元の既存の期待を
    壊さないため）。host-a（先に登録）をわざと遅くし、host-b（後に登録）が先に完了しても
    順序が保たれることを確認する"""
    entry_a = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="a")
    entry_b = make_entry(host_id="host-b", image="futuremine/redmine:6.0.3", file_stem="b")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )

    async def request_info(host_id: str, workspace_path: str) -> AgentInfoResult:
        if host_id == "host-a":
            await asyncio.sleep(0.05)
        return AgentInfoResult(ok=True, data=rdc_info_result)

    agent_hub.request_info = AsyncMock(side_effect=request_info)
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="unknown"),
    )

    service = StateCacheService([entry_a, entry_b], agent_hub)
    states = await service.run_cycle_once()

    assert [s.target_id for s in states] == ["a", "b"]


async def test_run_forever_continues_after_unexpected_exception_in_cycle() -> None:
    """回帰テスト: run_cycle_once()が想定外の例外を送出しても、run_foreverのループは
    死なずに継続する（20-DESIGN-INTERNAL.md 373行目「appが動いている限り自動回復できる
    ことを優先」という既存設計方針の実装漏れの修正。実機での障害事象を踏まえた回帰テスト）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    service = StateCacheService([entry], Mock())

    call_count = 0

    async def flaky_cycle() -> list:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("boom")
        return []

    service.run_cycle_once = flaky_cycle  # type: ignore[method-assign]

    task = asyncio.ensure_future(service.run_forever(interval=0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task

    # 1回目の例外後もループが継続し、2回目以降が呼ばれたことの証明
    # （継続していなければcall_countは1のまま、かつtask.cancel()を待つまでもなく
    # taskは例外を保持したまま完了しているはず）
    assert call_count >= 2


# ---- 運用イベント監視機能（20-DESIGN-INTERNAL.md「内部設計（追加5）」）拡張分 ----
#
# 14-DESIGN-event-monitoring.md「システムログ異常・Redmineログ異常検知」節・
# 「コンテナ異常検知（状態遷移検知、復旧イベントを含む）」節により、run_cycle_oneは
# 既存のrequest_info/request_host_metricsに加え、ホスト単位で1回log_check_request
# （agent_hub.request_log_check）を送り、また_process_entry内でコンテナの状態遷移を
# 検知してevents/recorder.py#record()経由でcontainerイベントを記録するよう拡張される。
#
# StateCacheServiceの新規コンストラクタ引数（events_store, ignore_pattern_store,
# monitored_processes, thresholds, notifier_settings）の名前は20-DESIGN-INTERNAL.mdに
# 明記が無いため、本ファイル作成時点でのSTEP3実装者の仮定である。STEP4実装時に別の名前・
# DI方式を採る場合、以下のテストはTypeError（未知のキーワード引数）で失敗する
# ことが本STEP3のRED状態として意図的（このケースはconftest.py等の追加なしで解決できる
# ため、そのままテスト側の修正を促す）。
#
# 対応要件: OPB-REQ-F0009, F0518, F0606


def make_events_deps() -> dict:
    return dict(
        events_store=Mock(),
        ignore_pattern_store=Mock(),
        monitored_processes=["dockerd", "sshd"],
        thresholds=Mock(),
        notifier_settings=None,
    )


def make_log_check_ok_result() -> Mock:
    return Mock(
        ok=True,
        data={
            "system_log": {"cursor": None, "lines": [], "truncated": False},
            "instances": [],
            "processes": {},
        },
    )


async def test_run_cycle_once_dispatches_log_check_request_once_per_host(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0009, F0606: run_cycle_oneは既存のrequest_info/request_host_metricsに
    加え、ホスト単位で1回log_check_request（agent_hub.request_log_check）を送る
    （14-DESIGN-event-monitoring.md「システムログ異常・Redmineログ異常検知」節）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_info = AsyncMock(return_value=AgentInfoResult(ok=True, data=rdc_info_result))
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )
    agent_hub.request_log_check = AsyncMock(return_value=make_log_check_ok_result())

    service = StateCacheService([entry], agent_hub, **make_events_deps())
    await service.run_cycle_once()

    assert agent_hub.request_log_check.await_count == 1


async def test_run_cycle_once_passes_thresholds_to_log_detector(
    monkeypatch: pytest.MonkeyPatch, rdc_info_result: dict
) -> None:
    """OPB-REQ-F0520: 2026-08-26追加。login_failure_threshold/twofa_failure_threshold等の
    しきい値評価をlog_detector側で行うため、StateCacheServiceが保持するthresholdsを
    log_detector.run_cycle_onceへそのまま渡すこと（渡し忘れは常にThresholds()既定値へ
    フォールバックしてしまい、運用者が設定したしきい値が無視される回帰につながるため）。"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_info = AsyncMock(return_value=AgentInfoResult(ok=True, data=rdc_info_result))
    agent_hub.request_host_metrics = AsyncMock(
        return_value=AgentInfoResult(ok=True, data={"mem_total_bytes": 1000})
    )
    agent_hub.request_log_check = AsyncMock(return_value=make_log_check_ok_result())
    log_detector_run_cycle_once = AsyncMock()
    monkeypatch.setattr(
        "opbase.targets.state_cache.log_detector.run_cycle_once", log_detector_run_cycle_once
    )
    deps = make_events_deps()
    service = StateCacheService([entry], agent_hub, **deps)

    await service.run_cycle_once()

    assert log_detector_run_cycle_once.await_args.args[-1] is deps["thresholds"]


async def test_run_cycle_once_records_container_event_on_stop_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0518: runtime_stateが「停止」以外から「停止」へ変化した場合、
    containerイベントが記録される（14-DESIGN-event-monitoring.md「コンテナ異常検知」節）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_log_check = AsyncMock(return_value=make_log_check_ok_result())
    running_data = {"runtime": {"state": "running", "started_at": "2026-08-20T00:00:00Z"}}
    stopped_data = {"runtime": {"state": "stopped"}}
    agent_hub.request_info = AsyncMock(
        side_effect=[
            AgentInfoResult(ok=True, data=running_data),
            AgentInfoResult(ok=True, data=stopped_data),
        ]
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="normal"),
    )
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.targets.state_cache.recorder.record", record_mock)

    service = StateCacheService([entry], agent_hub, **make_events_deps())
    await service.run_cycle_once()  # 1回目: running（初期状態、遷移なし）
    await service.run_cycle_once()  # 2回目: stopped（遷移あり）

    from opbase.events.models import EventType

    container_events = [
        call.args[0]
        for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.CONTAINER
    ]
    assert len(container_events) == 1


async def test_run_cycle_once_records_recovery_info_event_when_container_returns_to_normal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """14-DESIGN-event-monitoring.md「コンテナ異常検知」節: 異常状態から正常
    （runtime_stateが稼働、かつservice_stateが正常）へ復帰した場合、
    info重要度の復旧イベントが記録される"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_log_check = AsyncMock(return_value=make_log_check_ok_result())
    stopped_data = {"runtime": {"state": "stopped"}}
    running_data = {"runtime": {"state": "running", "started_at": "2026-08-24T00:00:00Z"}}
    agent_hub.request_info = AsyncMock(
        side_effect=[
            AgentInfoResult(ok=True, data=stopped_data),
            AgentInfoResult(ok=True, data=running_data),
        ]
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(return_value="normal"),
    )
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.targets.state_cache.recorder.record", record_mock)

    service = StateCacheService([entry], agent_hub, **make_events_deps())
    await service.run_cycle_once()  # 1回目: stopped
    record_mock.reset_mock()
    await service.run_cycle_once()  # 2回目: running + service_state=normal（復旧）

    from opbase.events.models import EventType, Severity

    container_events = [
        call.args[0]
        for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.CONTAINER
    ]
    assert len(container_events) == 1
    assert container_events[0].severity == Severity.INFO


async def test_run_cycle_once_records_container_event_when_only_service_state_turns_abnormal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPB-REQ-F0518異常系: runtime_stateは「停止」以外（稼働中）のまま、service_stateだけが
    正常から異常へ変化した場合、停止遷移とは別のCONTAINERイベントが記録される
    （14-DESIGN-event-monitoring.md「コンテナ異常検知」節）"""
    entry = make_entry(host_id="host-a", image="futuremine/redmine:6.0.3", file_stem="target-a")
    agent_hub = Mock()
    agent_hub.connected_hostnames = Mock(return_value=[])
    agent_hub.request_host_metrics = AsyncMock(return_value=AgentInfoResult(ok=False, error="not_connected"))
    agent_hub.request_log_check = AsyncMock(return_value=make_log_check_ok_result())
    running_data = {"runtime": {"state": "running", "started_at": "2026-08-20T00:00:00Z"}}
    agent_hub.request_info = AsyncMock(
        side_effect=[
            AgentInfoResult(ok=True, data=running_data),
            AgentInfoResult(ok=True, data=running_data),
        ]
    )
    monkeypatch.setattr(
        "opbase.targets.state_cache.service_state.query_probe_success",
        AsyncMock(side_effect=["normal", "abnormal"]),
    )
    record_mock = AsyncMock()
    monkeypatch.setattr("opbase.targets.state_cache.recorder.record", record_mock)

    service = StateCacheService([entry], agent_hub, **make_events_deps())
    await service.run_cycle_once()  # 1回目: running + service_state=normal（初期状態、遷移なし）
    await service.run_cycle_once()  # 2回目: running（停止ではない）+ service_state=abnormal（遷移あり）

    from opbase.events.models import EventType, Severity

    container_events = [
        call.args[0]
        for call in record_mock.await_args_list
        if call.args[0].event_type == EventType.CONTAINER
    ]
    assert len(container_events) == 1
    assert container_events[0].severity == Severity.WARNING
    assert "サービス状態が異常になりました" in container_events[0].message


# ---------------------------------------------------------------------------
# `_pct_metrics_from_raw` / `_evaluate_thresholds`（OPB-REQ-F0010, F0517）
#
# STEP4実装時点でSTEP3のどのテストにも直接カバーされていなかった、host_metrics_cacheの
# 生データ（agent自己計測、`metrics.collect()`と同じ形）をCPU/メモリ/ディスク使用率(%)へ
# 換算するロジック。ユーザー指摘によりSTEP4完了後に追加した（design_log参照）。
# ---------------------------------------------------------------------------


def make_raw_metrics(
    *,
    cpu_seconds: dict[str, float] | None = None,
    mem_total_bytes: int = 1_000_000_000,
    mem_available_bytes: int = 200_000_000,
    filesystems: list[dict] | None = None,
) -> dict:
    return {
        "cpu_seconds": cpu_seconds if cpu_seconds is not None else {"idle": 1000.0, "user": 100.0, "system": 50.0, "iowait": 10.0},
        "mem_total_bytes": mem_total_bytes,
        "mem_available_bytes": mem_available_bytes,
        "filesystems": filesystems
        if filesystems is not None
        else [{"mountpoint": "/", "fstype": "ext4", "size_bytes": 1_000_000_000, "avail_bytes": 100_000_000}],
    }


def make_bare_service() -> StateCacheService:
    """しきい値換算ロジックのみを対象にするテスト用に、agent_hub等への実際の問い合わせを
    伴わない最小構成のStateCacheServiceを作る（entriesは空）。"""
    return StateCacheService([], Mock())


def test_pct_metrics_from_raw_returns_none_on_first_sample() -> None:
    """CPU使用率の算出には前回サイクルとの差分(rate)が必要なため、初回サンプル
    （前回値が無い場合）はNoneを返す（14-DESIGNの「データ不足時はスキップ」方針）"""
    service = make_bare_service()

    result = service._pct_metrics_from_raw("host-a", make_raw_metrics())

    assert result is None


def test_pct_metrics_from_raw_computes_correct_percentages_on_second_sample() -> None:
    service = make_bare_service()
    first = make_raw_metrics(cpu_seconds={"idle": 1000.0, "user": 100.0, "system": 50.0, "iowait": 10.0})
    second = make_raw_metrics(
        cpu_seconds={"idle": 1010.0, "user": 150.0, "system": 90.0, "iowait": 10.0},
        mem_total_bytes=1_000_000_000,
        mem_available_bytes=200_000_000,
        filesystems=[{"mountpoint": "/", "fstype": "ext4", "size_bytes": 1_000_000_000, "avail_bytes": 100_000_000}],
    )
    service._pct_metrics_from_raw("host-a", first)

    result = service._pct_metrics_from_raw("host-a", second)

    # delta_total = (1010+150+90+10) - (1000+100+50+10) = 1260 - 1160 = 100
    # delta_idle = 1010 - 1000 = 10
    # cpu_pct = (1 - 10/100) * 100 = 90.0
    assert result.cpu_pct == pytest.approx(90.0)
    # mem_pct = (1_000_000_000 - 200_000_000) / 1_000_000_000 * 100 = 80.0
    assert result.mem_pct == pytest.approx(80.0)
    # disk_pct = (1_000_000_000 - 100_000_000) / 1_000_000_000 * 100 = 90.0
    assert result.disk_pct == pytest.approx(90.0)


@pytest.mark.parametrize(
    "missing_field",
    ["cpu_seconds", "mem_total_bytes", "mem_available_bytes", "filesystems"],
)
def test_pct_metrics_from_raw_returns_none_when_required_field_missing(missing_field: str) -> None:
    service = make_bare_service()
    data = make_raw_metrics()
    del data[missing_field]

    result = service._pct_metrics_from_raw("host-a", data)

    assert result is None


def test_pct_metrics_from_raw_returns_none_when_mem_total_is_zero() -> None:
    """0除算を避けるため、mem_total_bytes=0はデータ不足と同様にNoneを返す"""
    service = make_bare_service()

    result = service._pct_metrics_from_raw("host-a", make_raw_metrics(mem_total_bytes=0))

    assert result is None


def test_pct_metrics_from_raw_returns_none_when_cpu_counter_did_not_advance() -> None:
    """delta_total<=0（カウンタが進んでいない、または巻き戻った）場合はrate計算が
    成立しないためNoneを返す"""
    service = make_bare_service()
    same = make_raw_metrics(cpu_seconds={"idle": 1000.0, "user": 100.0, "system": 50.0, "iowait": 10.0})
    service._pct_metrics_from_raw("host-a", same)

    result = service._pct_metrics_from_raw("host-a", same)

    assert result is None


def test_pct_metrics_from_raw_prefers_root_filesystem_when_multiple_present() -> None:
    service = make_bare_service()
    filesystems = [
        {"mountpoint": "/data", "fstype": "ext4", "size_bytes": 500_000_000, "avail_bytes": 10_000_000},
        {"mountpoint": "/", "fstype": "ext4", "size_bytes": 1_000_000_000, "avail_bytes": 500_000_000},
    ]
    first = make_raw_metrics(filesystems=filesystems)
    service._pct_metrics_from_raw("host-a", first)

    result = service._pct_metrics_from_raw(
        "host-a",
        make_raw_metrics(
            cpu_seconds={"idle": 1010.0, "user": 150.0, "system": 90.0, "iowait": 10.0},
            filesystems=filesystems,
        ),
    )

    # "/" のsize/availから算出: (1_000_000_000 - 500_000_000) / 1_000_000_000 * 100 = 50.0
    # "/data"（30_000_000 - 10_000_000等）が選ばれていないことを数値で確認する
    assert result.disk_pct == pytest.approx(50.0)


def test_pct_metrics_from_raw_falls_back_to_first_filesystem_when_no_root_mountpoint() -> None:
    service = make_bare_service()
    filesystems = [{"mountpoint": "/data", "fstype": "ext4", "size_bytes": 400_000_000, "avail_bytes": 100_000_000}]
    first = make_raw_metrics(filesystems=filesystems)
    service._pct_metrics_from_raw("host-a", first)

    result = service._pct_metrics_from_raw(
        "host-a",
        make_raw_metrics(
            cpu_seconds={"idle": 1010.0, "user": 150.0, "system": 90.0, "iowait": 10.0},
            filesystems=filesystems,
        ),
    )

    # (400_000_000 - 100_000_000) / 400_000_000 * 100 = 75.0
    assert result.disk_pct == pytest.approx(75.0)


def test_pct_metrics_from_raw_clamps_cpu_pct_to_0_100_range() -> None:
    """idleが前回より大きく減った異常な入力（delta_idleがdelta_totalを上回る等）でも、
    cpu_pctは0〜100の範囲にクランプされる"""
    service = make_bare_service()
    first = make_raw_metrics(cpu_seconds={"idle": 1000.0, "user": 0.0, "system": 0.0, "iowait": 0.0})
    service._pct_metrics_from_raw("host-a", first)

    # delta_idle(200) > delta_total(100) となるような不整合な入力
    result = service._pct_metrics_from_raw(
        "host-a",
        make_raw_metrics(cpu_seconds={"idle": 1200.0, "user": 50.0, "system": 50.0, "iowait": 0.0}),
    )

    assert 0.0 <= result.cpu_pct <= 100.0


def test_pct_metrics_from_raw_tracks_previous_value_per_host_independently() -> None:
    """複数ホストが混在しても、各ホストの直前値は互いに独立して保持される
    （あるホストの初回サンプルが別ホストの既存基準値を上書きしない）"""
    service = make_bare_service()
    service._pct_metrics_from_raw("host-a", make_raw_metrics())
    service._pct_metrics_from_raw(
        "host-a", make_raw_metrics(cpu_seconds={"idle": 1010.0, "user": 150.0, "system": 90.0, "iowait": 10.0})
    )

    # host-bは初回サンプルのため、host-aの基準値の有無に関わらずNoneを返すはず
    result_b = service._pct_metrics_from_raw("host-b", make_raw_metrics())

    assert result_b is None


async def test_evaluate_thresholds_does_nothing_when_events_store_is_none() -> None:
    service = StateCacheService(
        [], Mock(), host_metrics_cache=_cache_with("host-a"), thresholds=Mock(), events_store=None
    )

    with _patched_evaluate_host() as evaluate_host_mock:
        await service._evaluate_thresholds()

    evaluate_host_mock.assert_not_awaited()


async def test_evaluate_thresholds_does_nothing_when_thresholds_is_none() -> None:
    service = StateCacheService(
        [], Mock(), host_metrics_cache=_cache_with("host-a"), thresholds=None, events_store=Mock()
    )

    with _patched_evaluate_host() as evaluate_host_mock:
        await service._evaluate_thresholds()

    evaluate_host_mock.assert_not_awaited()


async def test_evaluate_thresholds_calls_evaluate_host_with_converted_metrics() -> None:
    """OPB-REQ-F0517: host_metrics_cacheの最新値がCPU/メモリ/ディスク使用率(%)へ換算されて
    threshold_detector.evaluate_hostへ渡される（14-DESIGN「リソースしきい値超過検知」節）"""
    cache = HostMetricsCache()
    cache.set("host-a", make_raw_metrics(cpu_seconds={"idle": 1000.0, "user": 100.0, "system": 50.0, "iowait": 10.0}))
    events_store = Mock()
    thresholds = Mock()
    service = StateCacheService([], Mock(), host_metrics_cache=cache, thresholds=thresholds, events_store=events_store)
    # 1回目でCPUのrate計算の基準値を確立する（1回目は必ずNoneでスキップされる）
    with _patched_evaluate_host():
        await service._evaluate_thresholds()
    cache.set(
        "host-a",
        make_raw_metrics(cpu_seconds={"idle": 1010.0, "user": 150.0, "system": 90.0, "iowait": 10.0}),
    )

    with _patched_evaluate_host() as evaluate_host_mock:
        await service._evaluate_thresholds()

    evaluate_host_mock.assert_awaited_once()
    call_args = evaluate_host_mock.await_args
    assert call_args.args[0] == "host-a"
    metrics = call_args.args[1]
    assert metrics.cpu_pct == pytest.approx(90.0)
    assert metrics.mem_pct == pytest.approx(80.0)
    assert metrics.disk_pct == pytest.approx(90.0)
    assert call_args.args[2] is thresholds
    assert call_args.args[3] is events_store


async def test_evaluate_thresholds_skips_host_when_conversion_returns_none() -> None:
    """初回サンプル等でpct換算がNoneを返すホストは、evaluate_hostを呼ばずスキップする"""
    cache = _cache_with("host-a")
    service = StateCacheService([], Mock(), host_metrics_cache=cache, thresholds=Mock(), events_store=Mock())

    with _patched_evaluate_host() as evaluate_host_mock:
        await service._evaluate_thresholds()

    evaluate_host_mock.assert_not_awaited()


async def test_evaluate_thresholds_continues_other_hosts_when_one_host_evaluation_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1ホスト分の評価が例外を送出しても、他ホストの評価は継続する
    （既存の`run_cycle_once`の例外耐性方針と同じ考え方）"""
    cache = HostMetricsCache()
    raw_first = make_raw_metrics(cpu_seconds={"idle": 1000.0, "user": 100.0, "system": 50.0, "iowait": 10.0})
    raw_second = make_raw_metrics(cpu_seconds={"idle": 1010.0, "user": 150.0, "system": 90.0, "iowait": 10.0})
    cache.set("host-a", raw_first)
    cache.set("host-b", raw_first)
    service = StateCacheService([], Mock(), host_metrics_cache=cache, thresholds=Mock(), events_store=Mock())
    with _patched_evaluate_host():
        await service._evaluate_thresholds()  # 両ホストとも基準値を確立
    cache.set("host-a", raw_second)
    cache.set("host-b", raw_second)

    async def _raise_for_host_a(host_id, *args, **kwargs):
        if host_id == "host-a":
            raise RuntimeError("boom")

    monkeypatch.setattr(
        "opbase.targets.state_cache.threshold_detector.evaluate_host",
        AsyncMock(side_effect=_raise_for_host_a),
    )

    # 例外がrun_cycle_once/_evaluate_thresholds自体を停止させないことを確認する
    await service._evaluate_thresholds()


def _cache_with(host_id: str) -> HostMetricsCache:
    cache = HostMetricsCache()
    cache.set(host_id, make_raw_metrics())
    return cache


def _patched_evaluate_host():
    from unittest.mock import patch

    return patch("opbase.targets.state_cache.threshold_detector.evaluate_host", new_callable=AsyncMock)
